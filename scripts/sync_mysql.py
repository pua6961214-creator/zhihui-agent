"""将授权用于本地检索的 MySQL 商品图增量同步到智绘双库。"""

import argparse
import json
import sqlite3
from pathlib import Path

import pymysql

from app.infrastructure.config import ROOT
from app.infrastructure.persistence.mysql_catalog import connect
from app.infrastructure.persistence.mysql_sync import sync
from scripts.import_products import catalog_session, data_directory


def run_sync(db, *, dry_run=False, data_dir=None, report=None, limit=None):
    with catalog_session(data_directory(data_dir), dry_run, report, ROOT / "runtime/vision") as (
        importer,
        index,
        emit,
    ):
        result = sync(
            db,
            importer,
            index,
            limit=limit,
            emit=emit,
            progress=lambda n, c: print(n, dict(c), flush=True),
        )
        print(json.dumps({"dry_run": dry_run, **result}, ensure_ascii=False), flush=True)
        return int(
            any(
                result["results"].get(k)
                for k in ("pending", "failed", "invalid_rows", "unapproved_rows")
            )
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument(
        "--apply", action="store_true", help="将库中商品用于本地检索，提交到实际向量库"
    )
    mode.add_argument("--dry-run", action="store_true", help="仅在临时数据库副本中执行")
    parser.add_argument("--limit", type=int, help="最多处理多少条未同步图片关联")
    parser.add_argument("--report", type=Path, help="新建逐条 JSONL 结果")
    parser.add_argument("--data-dir", type=Path)
    args = parser.parse_args()
    if args.limit is not None and args.limit < 1:
        parser.error("limit 需要大于零")
    try:
        with connect() as db:
            return run_sync(
                db,
                dry_run=args.dry_run,
                data_dir=args.data_dir,
                report=args.report,
                limit=args.limit,
            )
    except FileExistsError:
        raise SystemExit("报告已存在，请选择新路径。") from None
    except (OSError, pymysql.MySQLError, sqlite3.Error) as exc:
        raise SystemExit(f"同步中断（{type(exc).__name__}），可重新运行同一命令续传。") from None


if __name__ == "__main__":
    raise SystemExit(main())
