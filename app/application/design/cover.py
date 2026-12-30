"""计算与当前版互补的画幅。所有坐标都在 1600 像素的交付空间中。"""

from app.domain.design.art import ArtDirection, Candidate, Composition
from app.domain.design.models import Kind


def alternate(plan, shot):
    p, k = plan.production, shot.kind
    locked = p.anchors.get(k, p.locked_anchor)
    board = p.director
    rows = p.candidates[k]
    first = rows[0]
    ratio = board.ratio
    prior = plan.checks[k]
    real_view = any(p.takes[i].use == "view" for i in prior.take_ids)

    def existing():
        return next(
            (
                r
                for r in rows[1:]
                if r.frame and r.photo == first.photo and (not locked or r.frame.anchor == locked)
            ),
            None,
        )

    # 保留有器皿、独立实拍、实景和指定装饰的方案，不覆盖已验证的取景和偏好。
    if (
        not shot.text
        or ratio < 0.15
        or ratio > 5
        or first.photo
        or real_view
        or prior.particles
        or p.fixed_dish
        or p.mood in ("garden", "pop")
        or k in p.repairs
        or (plan.source.food and any(t.rim or t.use == "whole" for t in p.takes))
    ):
        return existing()
    frame = getattr(plan.creative.story, k).model_copy(deep=True)
    feature = k == Kind.FEATURE
    detail = k == Kind.DETAIL
    title = len(shot.text.headline)
    window = None
    idx = None
    if detail and p.props and k not in p.omit_props:
        usable = [
            (t.source == "detail", t.quality, i)
            for i, t in enumerate(p.takes)
            if t.use == "macro"
            and not t.rim
            and min(t.box[2] - t.box[0], t.box[3] - t.box[1]) >= 122
        ]
        if not usable:
            return existing()
        idx = max(usable)[2]
    anchor = locked or (
        "center"
        if ratio > 1.23 or (ratio >= 0.86 and not detail)
        else "left"
        if first.anchor == "right"
        else "right"
    )
    if frame.scale and frame.scale > 91 and ratio > 0.66 and anchor != "center":
        return existing()
    frame.anchor = anchor
    angle = 0
    if anchor == "center":
        # 画面越宽，横向主视觉上方可容纳的标题越高。
        top = max(312, min(506, round(1470 - 1410 / ratio)))
        cap = (112, top - 104, 1488, top - 33)
        heading = (97, 53, 1503, cap[1] - 24)
        if idx is not None:
            return existing()
        height = min(1474 - top, 1370 / ratio)
        bottom = round((top + 1492 + height) / 2)
        product = (75, top, 1525, bottom)
        flow = "band"
        lines = 1
    else:
        # 侧排字号取决于剩余宽度和字数。细节单独预留实拍区域。
        width = max(640, min(966, round(1370 * ratio), 1030 - 25 * title))
        textwidth = 1416 - width
        x = 72 if anchor == "left" else 1528 - width
        col = 1528 - textwidth if anchor == "left" else 72
        lines = 2 if title >= 5 or textwidth < 510 else 1
        height = min(1410, width / ratio)
        base = round(812 + height / 2)
        if feature and board.tone == "鲜明活力" and not locked:
            angle = 5 if anchor == "left" else -5
        product = (x, 74, x + width, base)
        t = 132 if idx is not None else max(177, round(679 - height * 0.22))
        end = t + min(435, round(textwidth / max(2, title / lines) * lines))
        heading = (col, t, col + textwidth, end)
        cap = (col, end + 48, col + textwidth, end + 218)
        if idx is not None:
            side = min(textwidth - 25, 1450 - cap[3] - 70, 620)
            if side < 245:
                return existing()
            window = (col, cap[3] + 70, col + side, cap[3] + 70 + side)
        flow = "orbit" if idx is not None else "diagonal" if angle else "column"
    frame.flow = flow
    if frame.stage:
        frame.stage = frame.stage.model_copy(update={"palette": board.palette})
    c = Composition(
        layout="daylight" if k == Kind.SCENE else "editorial" if detail else "broadside",
        free=True,
        palette=board.palette,
        product=product,
        heading=heading,
        caption=cap,
        indices=[idx] if idx is not None else [],
        windows=[window] if window else [],
        angle=angle,
        flow=flow,
        lines=lines,
    )
    art = ArtDirection(
        finish="vault",
        mood="quiet",
        material="sidelight",
        accent="none",
        face=p.title_face if p.title_face != "auto" else "heavy" if feature else "book",
        frame="none",
        composition=c,
    )
    return Candidate(
        treatment=art,
        frame=frame,
        setting=frame.setting,
        stage=frame.stage,
        title="色面光影 · "
        + {"column": "对页", "band": "横幅", "orbit": "特写", "diagonal": "动势"}[flow],
        anchor=anchor,
        variant=0,
        score=0,
        metrics={},
    )
