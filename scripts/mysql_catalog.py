"""智绘 MySQL 商品库。采集公开商品，查看库内统计或逐图读回核验。"""

import argparse
import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pymysql

from app.domain.catalog.catalog import FileRejected
from app.domain.catalog.discovery import QUERIES
from app.infrastructure.commerce.category_search import SEARCH, CategorySearch
from app.infrastructure.config import ROOT
from app.infrastructure.persistence.mysql_catalog import (
    connect,
    fetch_photos,
    known_products,
    read_image,
    save,
    summary,
)
from scripts.catalog_preview import export


def collect(db, reader, categories, platforms, *, limit=2, new_only=False):
    saved = 0
    known = known_products(db) if new_only else None
    for category in dict.fromkeys(categories):
        for platform in dict.fromkeys(platforms):
            result = reader.find(
                platform, category, include_archives=False, limit=limit, exclude=known
            )
            if not result.offers:
                print(platform, category, result.reason or "没有匹配商品", flush=True)
            for offer in result.offers:
                p = offer.product
                photos, issues = fetch_photos(p, reader)
                if photos:
                    ident = save(db, offer, photos)
                    if known is not None:
                        known.update((p.source, p.key))
                    saved += 1
                    print(
                        f"#{ident} {p.key} {category} · {len(photos)} 张 · {p.title[:48]}",
                        flush=True,
                    )
                for issue in filter(None, [offer.note, *issues]):
                    print(f"  {p.key} {issue}", flush=True)
    return saved


def verify(db):
    with db.cursor() as cur:
        cur.execute("""SELECT p.id FROM products p LEFT JOIN product_images i ON p.id=i.product_pk
                       WHERE i.product_pk IS NULL LIMIT 1""")
        if cur.fetchone():
            raise FileRejected("missing_product_image")
        cur.execute("""SELECT DISTINCT i.sha256 FROM images i
                       LEFT JOIN product_images pi ON pi.image_sha256=i.sha256
                       WHERE pi.product_pk IS NULL LIMIT 1""")
        if cur.fetchone():
            raise FileRejected("orphan_image")
        cur.execute("SELECT sha256 FROM images")
        digests = cur.fetchall()
    for row in digests:
        read_image(db, row["sha256"])
    print(f"读回校验通过 · {len(digests)} 张原图")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    harvest = commands.add_parser("collect", help="按品类采集，默认每平台每类最多两款商品")
    harvest.add_argument("--new-only", action="store_true", help="跳过已入库的商品链接和商品编号")
    harvest.add_argument(
        "--sync", action="store_true", help="采集后将 MySQL 全库的未同步素材增量写入本机双库"
    )
    harvest.add_argument(
        "--limit", type=int, choices=range(1, 7), default=2, help="每平台每品类的商品数上限"
    )
    harvest.add_argument("categories", nargs="+", choices=QUERIES)
    harvest.add_argument("--platforms", nargs="+", choices=SEARCH, default=["jd", "amazon"])
    commands.add_parser("status", help="查看本地商品与图片统计")
    commands.add_parser("verify", help="核对关联、原图摘要和尺寸")
    preview = commands.add_parser("export", help="从数据库导出离线预览、原图和待审核清单")
    preview.add_argument("destination", type=Path, help="新建的导出目录")
    args = parser.parse_args()
    try:
        with connect() as db:
            if args.action == "collect":
                budget = (
                    (25 + 15 * args.limit) * len(set(args.categories)) * len(set(args.platforms))
                )
                with closing(CategorySearch(ROOT / "runtime", budget=budget)) as reader:
                    if not collect(
                        db,
                        reader,
                        args.categories,
                        args.platforms,
                        limit=args.limit,
                        new_only=args.new_only,
                    ):
                        if not args.sync:
                            raise SystemExit("本批未获取可用商品。")
                        print("本批没有新增商品，继续处理库内待同步图片。")
                if args.sync:
                    from scripts.sync_mysql import run_sync

                    if run_sync(db):
                        raise SystemExit("部分图片尚未入库，请检查同步结果。")
            elif args.action == "verify":
                verify(db)
            elif args.action == "export":
                export(db, args.destination)
                print((args.destination / "index.html").resolve())
            print(json.dumps(summary(db), ensure_ascii=False))
    except FileExistsError:
        raise SystemExit("目标目录已存在，请使用新目录。") from None
    except FileRejected as exc:
        raise SystemExit(f"图片校验失败（{exc}）。") from None
    except (OSError, sqlite3.Error, pymysql.MySQLError) as exc:
        code = exc.args[0] if isinstance(exc, pymysql.MySQLError) else type(exc).__name__
        raise SystemExit(
            f"本地商品库操作失败（{code}），请检查 scripts.local_mysql start 和文件权限。"
        ) from None


if __name__ == "__main__":
    main()
