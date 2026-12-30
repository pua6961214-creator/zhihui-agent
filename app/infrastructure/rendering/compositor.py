"""高分辨率原图合成。场景、阴影、主体、可重绘文字按顺序绘制。"""

import os
from functools import lru_cache
from io import BytesIO
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

from app.domain.design.models import SIZE, DesignPlan, Kind, Shot, StudioError, Style
from app.infrastructure.config import ASSETS

PALETTE = {
    Style.GARDEN: ("#24382a", "#e2e7d8", "#b0bfa6"),
    Style.WARM: ("#553b29", "#f4e6d5", "#d7b99b"),
    Style.COOL: ("#193b54", "#e0ecf5", "#a2bed9"),
}


@lru_cache(maxsize=96)
def font(px, face="sans"):
    override = os.environ.get("STUDIO_FONT")
    if face == "latin":
        path = "/System/Library/Fonts/Supplemental/Arial Bold.ttf"
        if Path(path).is_file():
            return ImageFont.truetype(path, px)
    if override:
        return ImageFont.truetype(override, px)
    if face == "serif" and Path("/System/Library/Fonts/Supplemental/Songti.ttc").is_file():
        return ImageFont.truetype("/System/Library/Fonts/Supplemental/Songti.ttc", px, index=1)
    paths = [
        ("/System/Library/Fonts/Hiragino Sans GB.ttc", 2 if face == "bold" else 0),
        ("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc", 2),
        ("C:/Windows/Fonts/msyh.ttc", 0),
        (str(ASSETS / "fonts/NotoSansSC-VF.ttf"), 0),
    ]
    for file, index in paths:
        if Path(file).is_file():
            return ImageFont.truetype(file, px, index=index)
    raise StudioError("没有找到中文字体，请在 .env 配置 STUDIO_FONT。")


def fit_text(draw, text, xy, width, size, ink, face="sans", maxlines=1, anchor="lt"):
    # 同步测量真实中文字形边界，保留整段文案，避免静默截字。
    if not text:
        return
    for px in range(size, 16, -2):
        f = font(px, face)
        if f.getlength(text) <= width:
            lines = [text]
        elif maxlines == 2:
            mid = (len(text) + 1) // 2
            lines = [text[:mid], text[mid:]]
            if any(f.getlength(line) > width for line in lines):
                continue
        else:
            continue
        for j, line in enumerate(lines):
            draw.text((xy[0], xy[1] + int(j * px * 1.28)), line, font=f, fill=ink, anchor=anchor)
        return
    raise StudioError("文字过长，请缩短文案后再试。")


def gradient(top, bottom):
    return ImageOps.colorize(Image.linear_gradient("L"), top, bottom).resize((SIZE, SIZE))


def backdrop(style, studio=False):
    _, pale, base = PALETTE[style]
    if not studio:
        scene = {Style.GARDEN: "daylight.png", Style.WARM: "warm.png", Style.COOL: "cool.png"}[
            style
        ]
        with Image.open(ASSETS / scene) as bg:
            return bg.convert("RGB").resize((SIZE, SIZE), Image.Resampling.LANCZOS)
    canvas = gradient(base, pale)
    beams = Image.new("L", canvas.size)
    draw = ImageDraw.Draw(beams)
    if style == Style.WARM:
        draw.rounded_rectangle((170, -210, 1170, 2000), radius=500, fill=165)
        beams = beams.rotate(-28)
    else:
        draw.ellipse((-700, -800, 1300, 1300), fill=185)
        draw.polygon([(1490, 0), (1600, 0), (1600, 1250), (420, 1580)], fill=80)
    canvas.paste("#fffdf7", (0, 0, SIZE, SIZE), beams.filter(ImageFilter.GaussianBlur(65)))
    # 构建有真实落点的弧形台面
    d = ImageDraw.Draw(canvas)
    y = 1140
    d.ellipse((-720, y, 2570, 2290), fill=pale)
    d.arc((-720, y, 2570, 2290), 180, 360, fill="#ffffff", width=3)
    return canvas


def add_subject(bg, subject, box, shadow=True):
    x, y, w, h = box
    scale = min(w / subject.width, h / subject.height)
    sw, sh = max(1, round(subject.width * scale)), max(1, round(subject.height * scale))
    obj = subject.resize((sw, sh), Image.Resampling.LANCZOS)
    left = x + (w - sw) // 2
    bottom = y + h
    if shadow:
        for strength, blur, dx, rx, ry in [
            (46, 42, 0.12, 0.54, 0.071),
            (87, 13, 0, 0.365, 0.023),
        ]:
            a = Image.new("L", bg.size)
            cx = left + sw * (0.5 + dx)
            ImageDraw.Draw(a).ellipse(
                (cx - sw * rx, bottom - sw * ry - 6, cx + sw * rx, bottom + sw * ry - 6),
                fill=strength,
            )
            bg.paste("#27241f", (0, 0, SIZE, SIZE), a.filter(ImageFilter.GaussianBlur(blur)))
    bg.paste(obj, (left, bottom - sh), obj)
    # 通过主体上部的实际轮廓留出标题安全区。矩形包装与拱形头梁的可用宽度不同。
    if bottom - sh >= 470:
        return 1320
    upper = obj.getchannel("A").crop((0, 0, sw, min(sh, 470 - (bottom - sh))))
    bounds = upper.point(lambda v: 255 if v > 32 else 0).getbbox()
    return left + (bounds[0] if bounds else 0) - 140


def label(draw, xy, text, ink):
    x, y = xy
    draw.line((x, y + 9, x + 58, y + 9), ink, width=3)
    fit_text(draw, " ".join(text), (x + 84, y), 640, 24, ink, "latin")


def cut_detail(subject):
    # 对大幅镂空的主体，选择下半区前景密度最高的裁剪中心。
    mask = np.asarray(subject.getchannel("A").resize((32, 32)))
    y, x = max(
        ((y, x) for y in (18, 22, 14, 10) for x in (16, 20, 12)),
        key=lambda c: mask[c[0] - 7 : c[0] + 7, c[1] - 8 : c[1] + 8].mean(),
    )
    side = min(subject.size) * 0.76
    # 先截取局部，避免细长商品在放大后占用过多内存。
    cx = subject.width * x / 32
    cy = subject.height * y / 32
    left = max(0, min(subject.width - side, cx - side / 2))
    top = max(0, min(subject.height - side, cy - side / 2))
    return subject.resize(
        (SIZE, SIZE),
        Image.Resampling.LANCZOS,
        box=(left, top, min(left + side, subject.width), min(top + side, subject.height)),
    )


def reference_poster(bg, subject, study, copy, ink):
    # 全幅主体置于留白的反侧。移动商品而不翻转商品标签。
    layout = study.layout
    center = layout == "center"
    cx = {"center": 800, "left": 1310, "right": 290}[layout]
    veil = Image.new("L", bg.size)
    ImageDraw.Draw(veil).ellipse((cx - 1020, -520, cx + 1020, 650), fill=212)
    bg.paste("#fffef9", (0, 0, SIZE, SIZE), veil.filter(ImageFilter.GaussianBlur(155)))
    if not copy:
        add_subject(bg, subject, (160, 135, 1280, 1265))
        return
    if center:
        height = 1050 if study.close_up else 946
        add_subject(bg, subject, (150, 1440 - height, 1300, height))
        d = ImageDraw.Draw(bg)
        d.line((544, 99, 642, 99), fill=ink, width=2)
        d.line((958, 99, 1056, 99), fill=ink, width=2)
        fit_text(d, "C O L L E C T I O N", (800, 86), 290, 25, ink, "latin", anchor="mt")
        fit_text(d, copy.headline, (800, 152), 1340, 114, ink, "serif", anchor="mt")
        fit_text(d, copy.subtitle, (800, 301), 1290, 39, ink, anchor="mt")
    else:
        height = 1170 if study.close_up else 1020
        add_subject(bg, subject, (82 if layout == "left" else 654, 1420 - height, 864, height))
        x = 990 if layout == "left" else 86
        d = ImageDraw.Draw(bg)
        label(d, (x, 165), "STUDIO", ink)
        fit_text(d, copy.headline, (x, 252), 520, 99, ink, "serif", maxlines=2)
        fit_text(d, copy.subtitle, (x, 550), 520, 40, ink, maxlines=2)


def reference_feature(bg, subject, copy, ink, pale):
    # 一张真实局部放大图和整体外观同屏，细节只从上传底图裁切。
    if not copy:
        add_subject(bg, subject, (135, 130, 1330, 1260))
        return
    d = ImageDraw.Draw(bg)
    # 参考色仅影响空景，保留原图颜色。
    d.line((102, 118, 1498, 118), fill=ink, width=2)
    fit_text(d, "P R O D U C T    F O C U S", (104, 155), 640, 25, ink, "latin")
    fit_text(d, "0 3   /   0 4", (1496, 155), 290, 25, ink, "latin", anchor="rt")
    portrait = subject.width / subject.height <= 1.18
    width = 500 if portrait else 910
    fit_text(d, copy.headline, (96, 276), width, 108, ink, "bold", maxlines=2 if portrait else 1)
    fit_text(
        d,
        copy.subtitle,
        (105, (452 if len(copy.headline) <= 4 else 586) if portrait else 438),
        width,
        43,
        ink,
        maxlines=2,
    )
    if portrait:
        add_subject(bg, subject, (630, 262, 870, 1145))
        x, y = 108, 892
    else:
        add_subject(bg, subject, (152, 656, 1296, 750))
        x, y = 1148, 246
    side = 360 if portrait else 318
    clip = cut_detail(subject).resize((side, side), Image.Resampling.LANCZOS)
    disk = Image.new("RGB", clip.size, pale)
    disk.paste(clip, mask=clip)
    mask = Image.new("L", (side * 3, side * 3))
    ImageDraw.Draw(mask).ellipse((0, 0, side * 3 - 1, side * 3 - 1), fill=255)
    bg.paste(disk, (x, y), mask.resize(disk.size, Image.Resampling.LANCZOS))
    d.ellipse((x - 12, y - 12, x + side + 12, y + side + 12), outline="#ffffff", width=4)
    if portrait:
        label(d, (x + 16, 1329), "CLOSE UP", ink)


class PillowCompositor:
    def __init__(self, judge=None):
        self.judge = judge

    def render(
        self, folder: Path, plan: DesignPlan, shot: Shot, *, destination: Path | None = None
    ):
        style = plan.brief.style
        ink, pale, base = PALETTE[style]
        with Image.open(folder / "cutout.png") as source:
            subject = source.convert("RGBA")
        copy = shot.text
        if plan.layout_version >= 2:
            from app.infrastructure.rendering.layout import compose

            if plan.creative and shot.kind != Kind.WHITE:
                from app.infrastructure.rendering.edition import select_layout

                # 一张图的所有候选和重排共享同一位置限制，不影响其他分镜。
                prod = plan.production
                prior = prod.locked_anchor if prod else None
                if prod:
                    prod.locked_anchor = prod.anchors.get(shot.kind, prior)
                try:
                    bg = select_layout(
                        folder, plan, shot, subject, judge=getattr(self, "judge", None)
                    )
                finally:
                    if prod:
                        prod.locked_anchor = prior
            else:
                bg = compose(folder, plan, shot, subject)
        elif shot.kind == Kind.WHITE:
            bg = Image.new("RGB", (SIZE, SIZE), "white")
            thumb = ImageOps.contain(subject, (1360, 1360), Image.Resampling.LANCZOS)
            bg.paste(thumb, ((SIZE - thumb.width) // 2, (SIZE - thumb.height) // 2), thumb)
        elif shot.kind == Kind.SCENE:
            if (folder / "background.png").is_file():
                with Image.open(folder / "background.png") as src:
                    bg = ImageOps.fit(src.convert("RGB"), (SIZE, SIZE))
            else:
                bg = backdrop(style)
            if plan.references and plan.references.status == "ready":
                reference_poster(bg, subject, plan.references, copy, ink)
            else:
                # 在文字区铺柔光，保持深色文字的对比度。
                veil = Image.new("L", bg.size)
                ImageDraw.Draw(veil).ellipse(
                    (-1100, -710, 980, 760), fill=190 if plan.brief.mode == "model" else 110
                )
                bg.paste("#fffef6", (0, 0, SIZE, SIZE), veil.filter(ImageFilter.GaussianBlur(190)))
                portrait = subject.height / subject.width > 1.13
                if portrait:
                    safe_width = add_subject(bg, subject, (552, 247, 948, 1165))
                else:
                    safe_width = add_subject(bg, subject, (185, 472, 1290, 932))
                if copy:
                    d = ImageDraw.Draw(bg)
                    label(d, (107, 116), "LIFESTYLE", ink)
                    fit_text(
                        d,
                        copy.headline,
                        (100, 195),
                        min(safe_width, 685 if portrait else 1320),
                        126,
                        ink,
                        "serif",
                    )
                    fit_text(
                        d,
                        copy.subtitle,
                        (108, 365),
                        min(safe_width, 540 if portrait else 1320),
                        41,
                        ink,
                        maxlines=2,
                    )
        elif shot.kind == Kind.FEATURE:
            bg = backdrop(style, studio=True)
            if plan.references and plan.references.status == "ready":
                if plan.brief.auto_style:
                    tint = Image.new("RGB", bg.size, plan.references.samples[0].color)
                    bg = Image.blend(bg, tint, 0.09)
                reference_feature(bg, subject, copy, ink, pale)
            else:
                add_subject(bg, subject, (318, 445, 1160, 974))
            if copy and not (plan.references and plan.references.status == "ready"):
                d = ImageDraw.Draw(bg)
                label(d, (104, 102), "PRODUCT", ink)
                fit_text(d, copy.headline, (98, 179), 1400, 113, ink, "bold")
                fit_text(d, copy.subtitle, (104, 340), 1390, 44, ink, maxlines=2)
        else:
            bg = gradient(base, pale)
            detail = cut_detail(subject)
            bg.paste(detail, mask=detail)
            if copy:
                fade = (
                    Image.linear_gradient("L")
                    .point(lambda x: int(max(0, x - 126) * 1.85))
                    .resize(bg.size)
                )
                bg.paste("#121d19", (0, 0, SIZE, SIZE), fade)
                d = ImageDraw.Draw(bg)
                label(d, (107, 1100), "DETAILS", "#ffffff")
                fit_text(d, copy.headline, (103, 1194), 1390, 108, "#ffffff", "serif")
                fit_text(d, copy.subtitle, (108, 1388), 1380, 42, "#ffffff", maxlines=2)
        for suffix, picture in [
            ("", bg),
            ("-small", bg.resize((380, 380), Image.Resampling.LANCZOS)),
        ]:
            file = (destination or folder) / f"{shot.kind}{suffix}.jpg"
            tmp = file.with_suffix(".tmp")
            picture.save(tmp, "JPEG", quality=95 if not suffix else 88, subsampling=0)
            tmp.replace(file)


@lru_cache(maxsize=3)
def style_preview(style: Style) -> bytes:
    output = BytesIO()
    sample = backdrop(style).resize((320, 320), Image.Resampling.LANCZOS)
    sample.save(output, "JPEG", quality=90)
    return output.getvalue()
