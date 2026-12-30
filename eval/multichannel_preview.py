"""Static figure for the paired report; choose an example by absolute hit-count change."""

import base64
import io
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageOps


def highlight(items):
    # Largest absolute change, including regressions. Prefer the holdout on a tie.
    def key(pair):
        item, space = pair
        a, b = (item[x]["stats"] for x in ("clip", "rrf"))
        return (
            abs(b[space] - a[space]),
            b[space] < a[space],
            item["id"][0] == "B",
            b["identified"] != a["identified"],
            b[space] < 5,
            space == "subject",
        )

    return max(((i, k) for i in items for k in ("subject", "design")), key=key)


def preview(dest, summary, items, images):
    fonts = (
        "/System/Library/Fonts/Hiragino Sans GB.ttc",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    )
    path = next((f for f in fonts if Path(f).exists()), None)
    if not path:
        return
    canvas = Image.new("RGB", (1460, 970), "#f3f5fa")
    draw = ImageDraw.Draw(canvas)
    ink, muted, blue, gray, red = (
        "#142341",
        "#51627e",
        "#304fcb",
        "#97aac9",
        "#b13e25",
    )

    def text(x, y, s, size=22, color=ink, bold=False):
        f = ImageFont.truetype(path, size)
        draw.text(
            (x, y), s, font=f, fill=color, anchor="lm", stroke_width=int(bold), stroke_fill=color
        )

    def rect(x, y, w, h, fill="white", radius=16, outline=None):
        draw.rounded_rectangle((x, y, x + w, y + h), radius, fill=fill, outline=outline, width=2)

    def photo(ident, x, y, size, error=False):
        rect(x, y, size, size, radius=11, outline=red if error else "#dce3ef")
        with Image.open(io.BytesIO(base64.b64decode(images[ident]))) as img:
            pic = ImageOps.contain(img, (size - 10, size - 10), Image.Resampling.LANCZOS)
            canvas.paste(pic, (x + (size - pic.width) // 2, y + (size - pic.height) // 2))

    text(44, 46, "智绘  /  检索回归", 23, blue, True)
    text(44, 109, "商品识别与 Top 5 同类率", 40, ink, True)
    for x, c, label in [(938, gray, "原 CLIP 混合检索"), (1208, blue, "多路 RRF 融合")]:
        rect(x, 99, 24, 15, c, 5)
        text(x + 34, 106, label, 21, muted)
    for group, x, title in [("P", 40, "100 款回归集"), ("B", 742, "42 款原盲测集")]:
        data = summary[group]
        rect(x, 160, 678, 327)
        text(x + 26, 201, title, 26, ink, True)
        for n, (key, label) in enumerate(
            (("identified", "识别准确率"), ("subject", "主体 Top 5"), ("design", "设计 Top 5"))
        ):
            y = 265 + n * 80
            text(x + 26, y, label, 21)
            for arm, offset, c in [("clip", -15, gray), ("rrf", 15, blue)]:
                count = data[arm][key]
                total = data[arm]["count"] * (1 if key == "identified" else 5)
                val = count / total
                rect(x + 164, y + offset - 6, 235, 12, "#edf0f7", 5)
                if val:
                    rect(x + 164, y + offset - 6, round(235 * val), 12, c, 5)
                text(
                    x + 423,
                    y + offset,
                    f"{val:.2%}",
                    21,
                    muted if arm == "clip" else blue,
                    arm == "rrf",
                )
                text(x + 544, y + offset, f"{count}/{total}", 19, muted)
    item, space = highlight(items)
    rect(40, 510, 1380, 390)
    ident = item["id"]
    label = "主体" if space == "subject" else "设计"
    text(68, 550, f"{ident}　{item['truth']}　/　{label} Top 5", 25, ink, True)
    text(875, 550, "按同类命中数变化绝对值选例　·　红框为跨类", 19, muted)
    photo(ident, 76, 597, 209)
    text(82, 845, "商品底图", 21, muted)
    for y, arm, name in [(587, "clip", "原 CLIP"), (742, "rrf", "多路 RRF")]:
        row = item[arm]
        text(340, y + 32, name, 24, blue if arm == "rrf" else muted, True)
        text(340, y + 69, "识别为" + row["label"], 21)
        text(340, y + 106, f"同类 {row['stats'][space]} / 5", 21, muted)
        for j in range(5):
            x = 566 + 166 * j
            if j < len(row[space]):
                h = row[space][j]
                photo(h["id"], x, y, 131, h["label"] != item["truth"])
            else:
                text(x, y + 60, "缺位", 22, red)
    text(
        46,
        937,
        "排除同款、同源与近重复图片。缺位按未命中计，品类一致不代表款式相同或设计更佳。",
        20,
        muted,
    )
    canvas.save(dest)
