"""方案卡和对话统一为增量修改。未提及的字段保留当前值。"""

import re

from pydantic import ValidationError

from app.application.agents.agent import SCENE_NAMES
from app.application.design.creative import lock_style
from app.application.evaluation.commercial import unverified_claim
from app.application.usecases.conversation import SHOT_WORDS, STYLE_WORDS
from app.domain.design.models import Copy, Kind, StudioError
from app.domain.session.drafts import LayoutConflict, ShotEdit

ADS = (Kind.SCENE, Kind.FEATURE, Kind.DETAIL)
TARGET = re.compile("|".join(f"(?P<{key}>{pattern})" for key, pattern in SHOT_WORDS.items()))
COPY = re.compile(
    r"(副标题|辅助句|主标题|标题|文案|文字)\s*(?:改为|改成|写成|写|用|换成|换为|设为|是|为|[：:])"
    r"\s*(?:[「『“‘\"']([^」』”’\"']+)[」』”’\"']|([^，。；,;\n]+))"
)
ANCHOR = re.compile(
    r"(?:放在|放到|移到|靠|偏|居|在|排在|置于|向)(左|右|中)|自动(?:排版|布局|构图|位置)|恢复自动"
)
NEGATIVE = re.compile(
    r"(?:不要|别|不想|不再|不用|取消|避免)(?:再|用|选|换成|改成|让主体|让商品)*\s*$"
)
GUIDE = "请指明要改的图片和内容，例如「卖点图标题改成『随手拎起』，细节图去掉文字」。"


def parse(message, *, initial=False):
    """按子句解析。引号内的图名、色调和标点都属于文案。"""
    style = target = None
    changes = {}
    literals = []

    def capture(match):
        field = "subtitle" if match[1] in {"副标题", "辅助句"} else "headline"
        value = (match[2] or match[3]).strip()
        literals.append((field, value))
        return f"\0{len(literals) - 1}\0"

    text = COPY.sub(capture, message.replace("\0", ""))
    for clause in re.split(r"[，。；,;\n]|(?:然后|同时|并且|再把)", text):
        if not clause.strip():
            continue
        edits = {}
        styles = {key: m for key, p in STYLE_WORDS.items() if (m := re.search(p, clause))}
        targets = {Kind(m.lastgroup) for m in TARGET.finditer(clause)}
        if len(targets) > 1 or len(styles) > 1:
            if initial:
                continue
            raise StudioError(GUIDE)
        whole = re.search("整套|所有图|全部图|全套", clause)
        if targets:
            target = next(iter(targets))
        elif whole:
            target = None
        if styles and not initial:
            tone, match = next(iter(styles.items()))
            if NEGATIVE.search(clause[: match.start()]):
                raise StudioError("请直接指定整套想要的色调，例如「整套换成暖调」。")
            if style and style != tone:
                raise StudioError("整套图片请选择一种色调。")
            style = tone
        clause = TARGET.sub("", clause)
        for index in re.findall(r"\0(\d+)\0", clause):
            field, value = literals[int(index)]
            edits[field] = value
            edits["hidden"] = False
        if re.search(
            r"(?:删除|去掉|移除|清空|取消|不要|去除|隐藏|无)(?:所有|全部|的)?(?:副标题|辅助句)",
            clause,
        ):
            edits["subtitle"] = ""
        if re.search(
            r"(?:删除|去掉|移除|取消|不要|去除|隐藏|不加|无)(?:所有|全部|的)?(?:文案|文字|标题|字)",
            clause,
        ):
            edits["hidden"] = True
        if re.search(r"(?:恢复|显示|加回)(?:文案|文字|标题|字)", clause):
            edits["hidden"] = False
        for m in ANCHOR.finditer(clause):
            anchor = {"左": "left", "右": "right", "中": "center"}.get(m[1], "auto")
            if NEGATIVE.search(clause[: m.start()]) or edits.get("anchor", anchor) != anchor:
                raise StudioError("请为每张图指定一个主体位置，可选靠左、居中、靠右或自动排版。")
            edits["anchor"] = anchor
        if not edits:
            if not initial and not styles:
                raise StudioError(GUIDE)
            continue
        if whole and not targets:
            target = "all"
        if not target:
            if not initial:
                raise StudioError(GUIDE)
            target = "all" if "anchor" in edits else Kind.SCENE
        for kind in ADS if target == "all" else [target]:
            current = changes.setdefault(kind, {})
            if not initial and any(current[k] != edits[k] for k in current.keys() & edits.keys()):
                raise StudioError("同一张图的修改要求有冲突，请明确保留哪个版本。")
            current.update(edits)
    try:
        return style, {k: ShotEdit(**v) for k, v in changes.items()}
    except ValidationError:
        raise StudioError("请将主标题控制在 16 字内，副标题控制在 36 字内。") from None


def change_style(draft, style):
    plan = draft.plan
    prod = plan.production
    draft.direction.style = style
    lock_style(plan, style)
    plan.background = SCENE_NAMES[style] + " · 本地"
    if draft.plate_ready:
        prod.steps = [s for s in prod.steps if s.tool not in {"generate_plate", "screen_plate"}]
        prod.background, prod.screening, prod.verified_sha256 = "local", "", ""
        plan.scene_checks.clear()
        draft.plate_ready = False


def set_shot(draft, kind, edit):
    if kind == Kind.WHITE:
        raise StudioError("白底主图固定为纯白、居中、无字，请选择其他图片。")
    plan = draft.plan
    shot = next(s for s in plan.shots if s.kind == kind)
    if edit.anchor:
        if edit.anchor == "auto":
            plan.production.anchors.pop(kind, None)
        else:
            plan.production.anchors[kind] = edit.anchor
    if edit.headline is None and edit.subtitle is None and edit.hidden is None:
        return
    old = shot.text or draft.hidden.get(kind)
    hide = edit.hidden if edit.hidden is not None else shot.text is None and edit.headline is None
    headline = edit.headline if edit.headline is not None else (old.headline if old else "")
    subtitle = edit.subtitle if edit.subtitle is not None else (old.subtitle if old else "")
    if not headline and not hide:
        raise StudioError(f"{shot.label}需要主标题，也可以选择隐藏文字。")
    copy = Copy(headline=headline, subtitle=subtitle) if headline else None
    if hide and copy:
        draft.hidden[kind] = copy
    else:
        draft.hidden.pop(kind, None)
    shot.text = None if hide else copy


def split_request(text, direction):
    """多张图分开落字，避免旧版单个 target 把标题与隐藏要求套到同一张图上。"""
    _, edits = parse(text, initial=True)
    if any(e.model_fields_set - {"anchor"} for e in edits.values()):
        direction.headline, direction.subtitle, direction.hide_text = "", None, False
    return edits


def apply_request(draft, edits):
    """把商家的明确要求落到单张图上。一键出图只固定这些指定内容。"""
    plan, d = draft.plan, draft.direction
    p = plan.production
    if not any(e.anchor for e in edits.values()) and p.locked_anchor:
        p.anchors = {k: p.locked_anchor for k in ADS}
    p.locked_anchor = None
    if d.style:
        change_style(draft, d.style)
    if d.headline or d.subtitle is not None or d.hide_text:
        p.protected_copy.append(d.target)
    for key, edit in edits.items():
        if key == Kind.WHITE and edit.hidden and not edit.headline and not edit.subtitle:
            continue
        set_shot(draft, key, edit)
        if edit.headline is not None or edit.subtitle is not None or edit.hidden is not None:
            p.protected_copy.append(key)


def edit_draft(draft, change):
    if change.message.strip():
        if change.shots or change.style:
            raise StudioError("请先保存卡片上的修改，再发送对话。")
        style, edits = parse(change.message.strip())
    else:
        style, edits = change.style, change.shots
    if not style and not edits:
        raise StudioError(GUIDE)
    prior = draft.model_dump_json()
    if style and style != draft.plan.brief.style:
        change_style(draft, style)
    for kind, edit in edits.items():
        set_shot(draft, kind, edit)
    if prior == draft.model_dump_json():
        return False
    draft.problem = ""
    draft.last_edit = change.message.strip() or "已保存卡片修改"
    return True


def protect(draft):
    lock_style(draft.plan, draft.plan.brief.style)
    draft.plan.production.protected_copy = list(Kind)


def check_copy(plan):
    """先用现有商品依据核对规格和宣传承诺，避免明知无法交付仍调用生图。"""
    for shot in plan.shots:
        if shot.kind in plan.production.protected_copy and unverified_claim(plan, shot):
            raise LayoutConflict(f"{shot.label}的规格或承诺缺少商品资料支持，请核对并修改文案。")


def retain_plate(draft, rendered):
    """文字和主体位置冲突时保留已获取的底片，避免因重新排版再次调用生图。"""
    prod = rendered.production
    saved = draft.plan.production
    if draft.plate_ready or not any(s.tool == "generate_plate" for s in prod.steps):
        return
    draft.plate_ready = True
    draft.plan.background = rendered.background
    draft.plan.scene_checks = rendered.scene_checks
    saved.background = prod.background
    saved.verified_sha256 = prod.verified_sha256
    saved.screening = prod.screening
    saved.steps.extend(s for s in prod.steps if s.tool in {"generate_plate", "screen_plate"})


def review_approval(original, plan):
    """核对最终选版与实物检查，禁止交付被后续优化改掉的确认内容。"""
    if original.brief.style != plan.brief.style:
        raise LayoutConflict("整套色调与方案不一致，请重新选择风格。")
    prod = original.production
    for shot in plan.shots:
        k = shot.kind
        before = next(s for s in original.shots if s.kind == k)
        if (k in prod.protected_copy or k == Kind.WHITE) and shot.text != before.text:
            raise LayoutConflict(f"{shot.label}无法保留原文案，请缩短文字或调整位置。")
        anchor = prod.anchors.get(k)
        candidates = plan.production.candidates.get(k)
        if anchor and (not candidates or candidates[0].anchor != anchor):
            raise LayoutConflict(f"{shot.label}无法保留指定的主体位置，请调整位置或缩短标题。")
        if prod.locked_palette and candidates:
            chosen = candidates[0]
            frame = chosen.frame
            composition = chosen.treatment.composition if chosen.treatment else None
            stage = frame.stage if frame else None
            if any(
                layer and layer.palette != prod.locked_palette for layer in (stage, composition)
            ):
                raise LayoutConflict(f"{shot.label}未能保持确认的色调，请调整整套风格。")
        check = plan.checks.get(k)
        if check and (
            not check.source_match or (check.contrast is not None and check.contrast < 4.5)
        ):
            raise LayoutConflict(f"{shot.label}的商品或文字不够清晰，请调整布局或文案。")
