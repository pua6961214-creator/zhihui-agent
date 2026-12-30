"""批量采集公开商品页或已授权网页归档，直接接入智绘双库。"""

import argparse
import json
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

from app.application.usecases.product_collection import collect
from app.domain.catalog.catalog import FileRejected
from app.domain.design.models import StudioError
from app.infrastructure.commerce.page_archive import ArchiveCatalog
from app.infrastructure.commerce.product_pages import listing
from app.infrastructure.commerce.public_catalog import PublicCatalog
from app.infrastructure.config import ROOT
from scripts.import_products import catalog_session, data_directory


def inputs(args):
    urls = list(args.url)
    if args.urls_file:
        if not args.urls_file.is_file() or args.urls_file.stat().st_size > 512 * 1024:
            raise StudioError("链接清单需要是 512 KiB 以内的本地文本文件。")
        with args.urls_file.open(encoding="utf-8-sig") as stream:
            for line in stream:
                line = line.strip()
                if line and not line.startswith("#"):
                    urls.append(line)
                    if len(urls) > 100:
                        raise StudioError("每批最多 100 个入口，请拆分清单。")
    if not 1 <= len(urls) + len(args.archive) <= 100:
        raise StudioError("请指定 1 至 100 个商品链接或归档。")
    unique = {}
    for raw in urls:
        try:
            key = listing(raw).url
        except FileRejected:
            key = raw  # 由采集器逐条报告，避免一条无效链接影响整批。
        unique.setdefault(key, raw)
    return list(unique.values()), list(dict.fromkeys(args.archive))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", action="append", default=[], help="商品页 HTTPS 链接，可重复")
    parser.add_argument("--urls-file", type=Path, help="UTF-8 文件，每行一个商品链接")
    parser.add_argument(
        "--archive",
        action="append",
        type=Path,
        default=[],
        help="Safari .webarchive 或 .mhtml，可重复。归档不联网",
    )
    parser.add_argument(
        "--category", default="", help="同类商品批次可指定统一品类，默认按商品名识别"
    )
    parser.add_argument(
        "--main-limit",
        type=int,
        choices=range(1, 7),
        default=3,
        help="每款最多采集的主图数，默认 3",
    )
    parser.add_argument(
        "--detail-limit",
        type=int,
        choices=range(1, 13),
        default=6,
        help="每款最多采集的详情图数，默认 6",
    )
    parser.add_argument("--report", type=Path, help="新建 JSONL 商品信息及逐图处理报告")
    parser.add_argument("--data-dir", type=Path, help="默认使用智绘数据目录")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument(
        "--dry-run", action="store_true", help="联网或读归档，在临时快照完整试运行，不写正式库"
    )
    mode.add_argument(
        "--approved", action="store_true", help="确认有权采集、存储和展示本批素材，写入目标库"
    )
    args = parser.parse_args(argv)
    try:
        urls, archives = inputs(args)
        with (
            catalog_session(
                data_directory(args.data_dir), args.dry_run, args.report, ROOT / "runtime/vision"
            ) as (importer, index, emit),
            closing(PublicCatalog()) as public,
        ):
            offline = ArchiveCatalog()
            entries = [(public, u) for u in urls] + [(offline, p) for p in archives]
            report = collect(
                importer,
                entries,
                # 临时快照中的模拟发布不会将试运行授权保留至下一批。
                approved=args.approved or args.dry_run,
                category=args.category,
                main_limit=args.main_limit,
                detail_limit=args.detail_limit,
                emit=emit,
            )
            partial = sum(bool(p["notice"]) for p in report["products"])
            result = {
                "dry_run": args.dry_run,
                **report,
                "partial_products": partial,
                "totals": index.counts(),
            }
    except FileExistsError:
        print("报告文件已存在，请选择新文件名。", file=sys.stderr)
        return 2
    except StudioError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except (OSError, ValueError, sqlite3.Error):
        print("无法读取清单或写入本地目录，请检查文件和权限。", file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return int(
        bool(
            result["invalid_rows"]
            or result["failed"]
            or result["pending"]
            or not (result["subject"] + result["design"] + result["duplicate"])
        )
    )


if __name__ == "__main__":
    sys.exit(main())
