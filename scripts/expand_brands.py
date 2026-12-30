"""从智绘固定品牌集合补充官网产品主图与商品描述中明确提供的详情图。"""

import argparse
import json
import re
from collections import Counter
from contextlib import closing
from html.parser import HTMLParser
from itertools import zip_longest
from pathlib import Path

from app.domain.catalog.catalog import FileRejected, ProductRecord
from app.domain.catalog.discovery import Offer
from app.domain.design.models import MAX_BYTES
from app.domain.retrieval.references import category_for
from app.infrastructure.commerce.public_catalog import PublicCatalog
from app.infrastructure.commerce.shops import COLLECTIONS, STORES, shop_image, text_only
from app.infrastructure.persistence.mysql_catalog import (
    catalog_state,
    connect,
    known_products,
    photo,
    save,
)


class Description(HTMLParser):
    def __init__(self):
        super().__init__()
        self.images = []

    def handle_starttag(self, tag, attrs):
        if tag == "img":
            url = shop_image(dict(attrs).get("src"))
            if url and url not in self.images:
                self.images.append(url)


def records(items, brand, category):
    for item in items:
        title = text_only(item.get("title"), 100)
        name = item.get("handle", "")
        ident = str(item.get("id", ""))
        if (
            not title
            or not re.fullmatch(r"[a-zA-Z0-9_-]{1,145}", name)
            or not re.fullmatch(r"\d{4,25}", ident)
        ):
            continue
        if re.search(
            r"\b(gift cards?|replacement|accessor(?:y|ies)|refills?|ear pads|cables?|ear tips|spare|sample|straps? only|keycaps?)\b",
            title,
            re.IGNORECASE,
        ):
            continue
        if category_for(title) not in ("", category):
            continue
        if brand == "Native Union" and item.get("product_type") not in (
            "iPhone Cases",
            "Power Adapters",
            "Power",
        ):
            continue
        if category == "水瓶" and not re.search(r"bottle|jug|canteen|flask", title, re.IGNORECASE):
            continue
        if category == "运动裤" and "legging" not in item.get("product_type", "").lower():
            continue
        images = item.get("images") or []
        main = shop_image(images[0].get("src")) if images else ""
        if not main:
            continue
        html = str(item.get("body_html") or "")[:50000]
        detail = Description()
        detail.feed(html)
        p = ProductRecord(
            platform="brand",
            product_id=ident,
            title=title,
            brand=brand,
            category=category,
            source=f"https://{STORES[brand]}/products/{name}",
            approved=False,
            main_images=[main],
            detail_images=[u for u in detail.images if u != main][:2],
        )
        yield p, text_only(html, 500)


def feeds(reader, cache):
    for category, stores in COLLECTIONS.items():
        for brand, slug in stores:
            try:
                local = cache / (brand + "_" + slug + ".json") if cache else None
                if local and local.is_file() and local.stat().st_size <= 10_000_000:
                    raw = local.read_bytes()
                else:
                    raw, _ = reader._read(
                        f"https://{STORES[brand]}/collections/{slug}/products.json?limit=100",
                        10_000_000,
                    )
                items = json.loads(raw)["products"][:100]
                yield list(records(items, brand, category))
            except (FileRejected, ValueError, KeyError, TypeError, AttributeError):
                print("目录不可用", brand, category, flush=True)


def expand(db, reader, cache, limit, target):
    known = known_products(db)
    total, mains = catalog_state(db)
    counts = Counter()
    seen_titles = set()
    for group in zip_longest(*feeds(reader, cache)):
        for row in group:
            if not row:
                continue
            if counts["saved"] >= limit:
                return counts
            p, desc = row
            if p.key in known or p.source in known or (p.brand, p.title) in seen_titles:
                continue
            images = []
            for role, links in (("main", p.main_images), ("detail", p.detail_images)):
                for n, url in enumerate(links, 1):
                    try:
                        raw, _ = reader._read(url, MAX_BYTES)
                        image = photo(role, n, url, raw)
                        if role == "main" and image.digest in mains:
                            counts["shared_main"] += 1
                            break
                        if all(x.digest != image.digest for x in images):
                            images.append(image)
                    except FileRejected as exc:
                        counts[str(exc)] += 1
                        if str(exc) == "robots_denied" or "cdn.shopify.com" in reader.stopped:
                            return counts
                if not images:
                    break
            if not images:
                continue
            if counts["saved"] % 10 == 0 or total >= target - 20:
                total, _ = catalog_state(db)
            if total >= target:
                return counts
            save(db, Offer(p, desc, reader.photo, "品牌官网"), images)
            known.update((p.key, p.source))
            seen_titles.add((p.brand, p.title))
            mains.add(images[0].digest)
            counts["saved"] += 1
            total += 1
            print(total, p.brand, p.category, p.product_id, len(images), flush=True)
    return counts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, help="复用先前下载的官方 JSON 目录")
    parser.add_argument("--limit", type=int, required=True)
    parser.add_argument("--target", type=int, required=True)
    args = parser.parse_args()
    with connect() as db, closing(PublicCatalog()) as reader:
        print(expand(db, reader, args.cache, args.limit, args.target))


if __name__ == "__main__":
    main()
