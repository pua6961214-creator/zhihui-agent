"""Versioned, procedural fixtures. No merchant content, remote images or credentials."""

import io

from PIL import Image, ImageDraw

from app.domain.catalog.catalog import ProductRecord
from app.domain.catalog.discovery import Offer
from app.infrastructure.persistence.mysql_catalog import photo

SOURCE = "mopian_demo_v1"
KINDS = {"bottle": "水瓶", "speaker": "音箱", "tote": "手提包"}
COLORS = ("#215C51", "#CF643D", "#294B84", "#9C475C", "#756399", "#288097")
BACKS = ("#E2EEDB", "#FFE6C5", "#D7E4F7", "#F5D9D2", "#E5DFFD", "#C8ECE9")
N = len(COLORS) - 1  # The final colour is reserved for queries, never indexed.


def fixture(kind, i, detail=False):
    """Draw a deterministic synthetic test fixture, including a distinct detail composition."""
    ink = COLORS[i]
    image = Image.new("RGB", (576, 576), BACKS[i] if detail else "white")
    draw = ImageDraw.Draw(image)
    dx = 0
    if detail:
        dx = 87 if i % 2 else -80
        draw.ellipse((dx - 36, 35, dx + 560, 614), fill="#FFF9ED")
        draw.polygon([(0, 494), (576, 380), (576, 576), (0, 576)], fill=ink)
        left = 30 if dx > 0 else 430
        for row in range(3 if kind != "tote" else 0):
            y = 65 + row * 25
            draw.rounded_rectangle((left, y, left + 100 - row * 18, y + 10), 5, fill=ink)
    x = 288 + dx
    if kind == "bottle":
        w = 89 + 6 * i
        draw.rounded_rectangle((x - 68, 44, x + 68, 142), 17, fill="#293849")
        draw.rounded_rectangle((x - w, 119, x + w, 520), 40, fill=ink)
        draw.rounded_rectangle((x - w + 20, 155, x - w + 32, 405), 6, fill="#CBCAD0")
        for y in range(185, 408, 45):
            draw.line((x + 32, y, x + 69, y), fill="white", width=5)
        draw.ellipse((x - 22, 425, x + 22, 469), outline="#FEECCB", width=7)
    elif kind == "speaker":
        w = 138 + 6 * i
        draw.rounded_rectangle((x - w, 60, x + w, 515), 38, fill=ink)
        for y, r in [(187, 75), (376, 107)]:
            draw.ellipse((x - r, y - r, x + r, y + r), fill="#283442", outline="#FBE9CE", width=7)
            draw.ellipse(
                (x - r // 2, y - r // 2, x + r // 2, y + r // 2),
                fill=ink,
                outline="#161F29",
                width=9,
            )
    elif kind == "tote":
        w = 147 + i * 6
        if detail:
            draw.rectangle((0, 430, 576, 576), fill="#D5B595")
            draw.ellipse((x - w - 35, 466, x + w + 35, 530), fill="#A78568")
        draw.rounded_rectangle((x - 92, 52, x + 92, 301), 83, outline="#684833", width=24)
        draw.polygon([(x - w, 189), (x + w, 189), (x + w + 24, 499), (x - w - 24, 499)], fill=ink)
        draw.rounded_rectangle((x - 96, 261, x + 96, 418), 20, outline="#FDEDD4", width=6)
        if detail:
            # Contrast seams, leather tabs and a clasp distinguish this panel from a UI icon.
            draw.rectangle((x - w - 20, 456, x + w + 20, 499), fill="#674938")
            draw.rectangle((x - w, 186, x + w, 213), fill="#674938")
            for y in (195, 466):
                for k in range(x - w + 4, x + w - 3, 10):
                    draw.line((k, y, k + 5, y), fill="#DEB687", width=2)
            for px in (x - 80, x + 80):
                draw.rounded_rectangle(
                    (px - 17, 166, px + 17, 248), 9, fill="#83583E", outline="#E9BC82", width=2
                )
            draw.rounded_rectangle((x - 26, 265, x + 26, 333), 10, fill="#624433")
            draw.ellipse((x - 13, 297, x + 13, 323), fill="#EBC088", outline="#C59258", width=4)
        for sign in (-1, 1):
            draw.ellipse((x + sign * 78 - 9, 203, x + sign * 78 + 9, 221), fill="#FCDBA4")
    else:
        raise ValueError(kind)
    return image


def encoded(image):
    output = io.BytesIO()
    image.save(output, "PNG")
    return output.getvalue()


def catalog():
    for kind, category in KINDS.items():
        for i in range(N):
            key = f"{kind}-{i + 1:02d}"
            source = f"https://example.invalid/{SOURCE}/{key}"
            product = ProductRecord(
                platform=SOURCE,
                product_id=key,
                category=category,
                brand="智绘示例",
                title=f"{category} · 演示款 {i + 1:02d}",
                source=source,
                approved=True,
                main_images=[source + "/main.png"],
                detail_images=[source + "/detail.png"],
                license="MIT",
            )
            offer = Offer(product, "程序生成的合成样例，仅供本地验收", lambda _: None, SOURCE)
            yield (
                offer,
                [
                    photo(
                        role,
                        1,
                        source + f"/{role}.png",
                        encoded(fixture(kind, i, role == "detail")),
                    )
                    for role in ("main", "detail")
                ],
            )
