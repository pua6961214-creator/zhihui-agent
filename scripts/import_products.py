"""从本地 JSON、JSONL 或 CSV 商品清单向智绘双库批量导入图片。全程离线。"""

import argparse
import csv
import json
import os
import sqlite3
import sys
from contextlib import ExitStack, closing, contextmanager
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory

from dotenv import dotenv_values

from app.application.retrieval.library import VisualLibrary
from app.application.usecases.catalog_import import CatalogImporter
from app.domain.design.models import StudioError
from app.infrastructure.commerce.local_catalog import read_catalog, read_photo
from app.infrastructure.commerce.market_queue import MarketQueue
from app.infrastructure.config import ROOT
from app.infrastructure.embedding.visual_encoder import VisualEncoder
from app.infrastructure.vector.vector_index import SQLiteVectorIndex
from app.infrastructure.vision.local import LocalVision


def data_directory(data):
    """与服务共用数据目录，独立于模型和图搜配置。"""
    if data:
        return data.resolve()
    configured = os.getenv("STUDIO_DATA_DIR")
    if configured is None:
        configured = dotenv_values(ROOT / ".env").get("STUDIO_DATA_DIR")
    return Path((configured or "").strip() or ROOT / "runtime").resolve()


@contextmanager
def catalog_session(data_dir, dry_run, report_file, binary):
    with ExitStack() as stack:
        target = SQLiteVectorIndex(data_dir)
        index = target
        if dry_run:
            # 临时库也包含已入库的指纹，批内和跨批去重与实际运行一致。
            scratch = Path(stack.enter_context(TemporaryDirectory(prefix="mopian-catalog-")))
            index = SQLiteVectorIndex(scratch)
            if target.path.is_file():
                with target.connect() as source, closing(sqlite3.connect(index.path)) as dest:
                    source.backup(dest)
        emit = None
        if report_file:
            if report_file.resolve() == target.path.resolve():
                raise StudioError("报告文件不能与向量库同名。")
            output = stack.enter_context(report_file.open("x", encoding="utf-8"))

            def emit(event):
                output.write(json.dumps(event, ensure_ascii=False) + "\n")

        importer = CatalogImporter(
            MarketQueue(index), VisualLibrary(index, VisualEncoder(binary)), LocalVision(binary)
        )
        yield importer, index, emit


def import_catalog(manifest: Path, data_dir: Path, *, dry_run=False, report_file=None, binary=None):
    manifest = manifest.resolve()
    if not manifest.is_file():
        raise StudioError("找不到商品清单。")
    with catalog_session(data_dir, dry_run, report_file, binary) as (importer, index, emit):
        report = importer.run(read_catalog(manifest), partial(read_photo, manifest.parent), emit)
        return {"dry_run": dry_run, **report.model_dump(), "totals": index.counts()}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path, help="清单路径，图片路径相对于清单目录")
    parser.add_argument("--data-dir", type=Path, help="指定向量库目录，默认使用智绘的数据目录")
    parser.add_argument(
        "--dry-run", action="store_true", help="在临时快照中执行完整导入，不改动目标库"
    )
    parser.add_argument("--report", type=Path, help="新建 JSONL 逐项报告，已有文件不会覆盖")
    args = parser.parse_args(argv)
    try:
        # 仅使用数据目录，不初始化服务端模型、平台客户端或导出 .env 中的凭据。
        result = import_catalog(
            args.manifest,
            data_directory(args.data_dir),
            dry_run=args.dry_run,
            report_file=args.report,
            binary=ROOT / "runtime/vision",
        )
    except FileExistsError:
        print("目标文件已存在，请为报告选择新文件名。", file=sys.stderr)
        return 2
    except StudioError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except (OSError, ValueError, RecursionError, csv.Error, sqlite3.Error):
        print(
            "请检查清单格式、UTF-8 编码及本地目录权限。已提交的素材保留，可修复后重跑。",
            file=sys.stderr,
        )
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2))
    usable = result["subject"] + result["design"] + result["duplicate"]
    return int(bool(result["invalid_rows"] or result["failed"] or result["pending"] or not usable))


if __name__ == "__main__":
    sys.exit(main())
