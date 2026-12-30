"""Offline review of actual delivered pixels. A warning requests inspection, never redraws."""

import re
from itertools import combinations

import numpy as np
from PIL import Image

from app.domain.design.models import SIZE, CommercialCheck, Kind

FACT = re.compile(
    r"\d+(?:[.]\d+)?\s*(?:小时|分钟|毫安|瓦|克|年|mah|hz|w\b|ml\b|db\b|%)"
    r"|全网第一|百分百|永久|零风险|国家级|有机认证|医用级|绝对防水|[Ii][Pp]\d{2}",
    re.IGNORECASE,
)


def review_pixels(folder):
    """All cross-version metrics must be derivable without historic plan metadata."""
    flags = []
    ads = []
    for kind in Kind:
        with Image.open(folder / f"{kind}.jpg") as pic:
            if pic.size != (SIZE, SIZE):
                flags.append(f"{kind}.size")
            pic.draft("RGB", (256, 256))
            sample = np.asarray(pic.convert("RGB").resize((256, 256)), dtype=np.float32)
        if kind == Kind.WHITE:
            white = sample
        else:
            ads.append(sample)
            if sample.std(axis=(0, 1)).mean() < 10:
                flags.append(f"{kind}.flat")
    # Area is diagnostic only: a bottle and a compact cannot share an area target.
    tone = white.min(axis=2)
    strong = tone < 225
    rim = np.ones_like(strong)
    rim[6:-6, 6:-6] = False
    clean = float((tone[rim] >= 245).mean())
    y, x = np.nonzero(strong)
    extent = 0.0
    offset = 0.0
    if len(x):
        lo, hi = np.percentile(np.stack([x, y]), [0.3, 99.7], axis=1)
        extent = float((hi - lo).max() / 256)
        offset = float(np.abs((hi + lo) / 2 - 127.5).max() / 256)
    if clean < 0.99:
        flags.append("white.border")
    if extent < 0.65:
        flags.append("white.small")
    if extent > 0.97:
        flags.append("white.cropped")
    if offset > 0.09:
        flags.append("white.off_center")
    minimum = min(float(np.abs(a - b).mean() / 255) for a, b in combinations(ads, 2))
    if minimum < 0.035:
        flags.append("set.repeated")
    return CommercialCheck(
        white_occupancy=round(float(strong.mean()), 5),
        white_extent=round(extent, 5),
        border_clean=round(clean, 5),
        center_offset=round(offset, 5),
        minimum_difference=round(minimum, 5),
        flags=flags,
    )


def unverified_claim(plan, shot):
    if not shot.text:
        return False
    facts = (plan.brief.name + " " + plan.brief.selling_points).casefold()
    copy = f"{shot.text.headline} {shot.text.subtitle or ''}"
    return any(m[0].casefold() not in facts for m in FACT.finditer(copy))


def review_exports(folder, plan):
    # Legacy and test renderers can omit previews or export only one shot.
    plan.commercial = None
    if not all((folder / f"{k}.jpg").is_file() for k in Kind):
        return
    audit = review_pixels(folder)
    for shot in plan.shots:
        kind = shot.kind
        layout = plan.checks.get(kind)
        if layout:
            if not layout.source_match:
                audit.layout_flags.append(f"{kind}.identity")
            if layout.contrast is not None and layout.contrast < 4.5:
                audit.layout_flags.append(f"{kind}.contrast")
            if not layout.crop and layout.long_edge < 0.62:
                audit.layout_flags.append(f"{kind}.sparse")
        if unverified_claim(plan, shot):
            audit.layout_flags.append(f"{kind}.claim")
    plan.commercial = audit
