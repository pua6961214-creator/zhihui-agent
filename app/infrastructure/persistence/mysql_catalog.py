"""智绘关系库。保留网页商品标识和原图字节，每件商品及其有效图片一起提交。"""

import io
from dataclasses import dataclass
from hashlib import sha256

import pymysql
from PIL import Image

from app.domain.catalog.catalog import FileRejected
from app.domain.catalog.discovery import Offer
from app.infrastructure.commerce.public_catalog import PublicCatalog, decode_photo
from app.infrastructure.config import ROOT


def connect():
    config = ROOT / "runtime/mysql/client.cnf"
    if not config.is_file():
        raise FileNotFoundError(config)
    return pymysql.connect(
        read_default_file=str(config),
        charset="utf8mb4",
        binary_prefix=True,
        autocommit=True,
        connect_timeout=4,
        read_timeout=30,
        write_timeout=30,
        cursorclass=pymysql.cursors.DictCursor,
    )


@dataclass(frozen=True)
class Photo:
    role: str
    position: int
    url: str
    digest: bytes
    mime: str
    width: int
    height: int
    content: bytes


def photo(role, position, url, content):
    # 先完整解码和检查尺寸，入库的仍是未转码的原文件。
    with decode_photo(content) as decoded:
        width, height = decoded.size
    with Image.open(io.BytesIO(content)) as src:
        mime = Image.MIME[src.format]
    return Photo(role, position, url, sha256(content).digest(), mime, width, height, content)


def fetch_photos(product, reader):
    photos, failures = [], []
    seen = set()
    for role, urls in (("main", product.main_images), ("detail", product.detail_images)):
        for position, url in enumerate(urls, 1):
            try:
                data = reader.photo_bytes(product.platform, url)
                if role == "main" and isinstance(reader, PublicCatalog):
                    url, data = reader.catalog_original(product.platform, url, data)
                item = photo(role, position, url, data)
            except FileRejected as exc:
                failures.append(f"{role}#{position} {exc}")
                continue
            if (role, item.digest) not in seen:
                seen.add((role, item.digest))
                photos.append(item)
    return photos, failures


UPSERT = """
    INSERT INTO products
        (platform, product_id, sku_id, title, category, brand,
         description, price_text, currency, source_url)
    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) AS incoming
    ON DUPLICATE KEY UPDATE
        id=LAST_INSERT_ID(id), title=incoming.title, category=incoming.category,
        brand=COALESCE(NULLIF(incoming.brand,''),products.brand),
        description=COALESCE(NULLIF(incoming.description,''),products.description),
        price_text=incoming.price_text, currency=incoming.currency,
        source_url=incoming.source_url, collected_at=CURRENT_TIMESTAMP
"""


def save(db, offer: Offer, photos: list[Photo]):
    if not photos:
        raise ValueError("商品缺少可用图片")
    p = offer.product
    db.begin()
    try:
        with db.cursor() as cur:
            cur.execute(
                UPSERT,
                (
                    p.platform,
                    p.product_id,
                    p.sku_id or "",
                    p.title,
                    p.category,
                    p.brand,
                    offer.description,
                    offer.price,
                    offer.currency,
                    p.source,
                ),
            )
            ident = cur.lastrowid
            for item in photos:
                cur.execute(
                    """INSERT INTO images (sha256,mime_type,width,height,content)
                       VALUES (%s,%s,%s,%s,%s) ON DUPLICATE KEY UPDATE sha256=sha256""",
                    (item.digest, item.mime, item.width, item.height, item.content),
                )
                cur.execute(
                    """INSERT INTO product_images
                           (product_pk,image_sha256,image_role,sort_order,source_url)
                       VALUES (%s,%s,%s,%s,%s) AS incoming
                       ON DUPLICATE KEY UPDATE sort_order=incoming.sort_order,
                       source_url=incoming.source_url, collected_at=CURRENT_TIMESTAMP""",
                    (ident, item.digest, item.role, item.position, item.url),
                )
        db.commit()
    except Exception:
        db.rollback()
        raise
    return ident


def catalog_state(db):
    with db.cursor() as cur:
        cur.execute("SELECT COUNT(*) AS n FROM products")
        total = cur.fetchone()["n"]
        cur.execute("SELECT DISTINCT image_sha256 FROM product_images WHERE image_role='main'")
        mains = {row["image_sha256"] for row in cur}
    return total, mains


def known_products(db):
    """京东可能有多个网址对应同一商品，网址与平台标识都要比较。"""
    with db.cursor() as cur:
        cur.execute("SELECT platform,product_id,sku_id,source_url FROM products")
        known = set()
        for row in cur:
            key = f"{row['platform']}:{row['product_id']}"
            if row["sku_id"]:
                key += ":" + row["sku_id"]
            known.update((key, row["source_url"]))
        return known


def summary(db):
    with db.cursor() as cur:
        cur.execute("""
            SELECT p.platform,p.category,COUNT(DISTINCT p.id) AS products,
                   COUNT(IF(i.image_role='main',1,NULL)) AS main_images,
                   COUNT(IF(i.image_role='detail',1,NULL)) AS detail_images
            FROM products p JOIN product_images i ON i.product_pk=p.id
            GROUP BY p.platform,p.category ORDER BY p.category,p.platform
        """)
        groups = list(cur.fetchall())
        cur.execute("""SELECT (SELECT COUNT(*) FROM products) AS products,
                       COUNT(*) AS images, COALESCE(SUM(size_bytes),0) AS bytes_count FROM images""")
        totals = cur.fetchone()
        totals["bytes_count"] = int(totals["bytes_count"])
        return {**totals, "groups": groups}


def read_image(db, digest):
    with db.cursor() as cur:
        cur.execute("SELECT * FROM images WHERE sha256=%s", (digest,))
        row = cur.fetchone()
    if not row:
        raise FileRejected("missing_image")
    content = row["content"]
    meta = photo("", 0, "", content)
    if (
        meta.digest != digest
        or meta.mime != row["mime_type"]
        or (meta.width, meta.height) != (row["width"], row["height"])
        or len(content) != row["size_bytes"]
    ):
        raise FileRejected("image_mismatch")
    return content
