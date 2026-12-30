"""把受限的视觉建议和本轮真实素材转换成可执行分镜。"""

import re
import time

from PIL import Image

from app.application.design.scenery import compose_stage, recolor
from app.application.harness import active
from app.application.product.materials import material, packaging_only
from app.application.retrieval.design_rag import ROLES, family_for, knowledge, vision_context
from app.domain.design.art import CreativePlan, Storyboard
from app.domain.design.models import Kind, StudioError


def family_of(plan):
    return family_for(plan.profile.name, plan.profile.category, food=plan.source.food)


def resolve_frames(story, evidence, ratio, request, study, library):
    advice = study.art.advice if study and study.art else None
    sample = (
        study.samples[advice.reference - 1]
        if advice and advice.reference <= len(study.samples)
        else None
    )
    used = set()
    for role in ROLES:
        frame = getattr(story, role)
        default = library.frame(evidence[role])
        frame.stage = compose_stage(frame, default, role, request, ratio, sample, used)
        used.add(frame.stage.pattern)
        if frame.scale is None:
            frame.scale = default.scale
            if role == "scene" and advice:
                frame.scale = min(94, round((default.scale + advice.height) / 2))
        if frame.split is None:
            split = default.split + round((ratio - 0.57) * 14)
            if sample and role in ("scene", "feature"):
                # 以首选海报实测跨度调整分区，避免目标长边被窄列再次截限。
                split += max(-5, min(5, round((sample.span - 82) / 3)))
            frame.split = max(45, min(65, split))
        frame.lift = frame.lift if frame.lift is not None else default.lift
        frame.typeface = frame.typeface or default.typeface
        if not frame.light_axis:
            frame.light_axis = default.light_axis
            if sample and role in ("scene", "feature"):
                frame.light_axis = {
                    "warm": "window",
                    "garden": "window",
                    "contrast": "diagonal",
                    "neutral": "halo",
                    "cool": "halo",
                }[advice.light]
        if re.search(r"大字|大标题|粗体", request):
            frame.typeface = "bold"
            frame.split = max(45, frame.split - 3)
        if re.search(r"(主体|商品|包装)(?:再|更|要)?(?:大|放大)|少留白", request):
            frame.scale = 94
    match = re.search(r"(?:主体|商品|包装)(?:位置)?(?:放在|靠|偏|居|放)?([左右中])", request)
    if match:
        anchor = {"左": "left", "中": "center", "右": "right"}[match[1]]
        if anchor != "center" or story.prop not in ("plate", "boat"):
            story.scene.anchor = anchor
    if "统一风格" in request:
        story.feature.stage = story.detail.stage = story.scene.stage


def select_style(story, style):
    story.scene.setting = {"garden": "botanical", "warm": "sunlit", "cool": "prism"}[style]
    if story.scene.stage:
        story.scene.stage = recolor(story.scene.stage, style)


def lock_style(plan, style):
    """将商家确认的冷暖选择同步到分镜、摄影与候选版式。兼容同色系的品牌色板。"""
    from app.application.memory.selector import STYLES

    prod = plan.production
    plan.brief.style = style
    plan.brief.auto_style = False
    prod.mood = {"garden": "garden", "warm": "warm", "cool": "prism"}[style]
    if STYLES.get(prod.locked_palette) != style:
        prod.locked_palette = {"garden": "jade", "warm": "amber", "cool": "cobalt"}[style]
    if prod.shoot:
        prod.shoot.palette = prod.locked_palette
    if prod.director:
        prod.director.palette = prod.locked_palette
    for kind in (Kind.SCENE, Kind.FEATURE, Kind.DETAIL):
        frame = getattr(plan.creative.story, kind)
        frame.setting = {"garden": "botanical", "warm": "sunlit", "cool": "prism"}[style]
        if frame.stage:
            frame.stage = frame.stage.model_copy(update={"palette": prod.locked_palette})


def direct(plan, folder, provider, request, step, *, library=None):
    library = library or knowledge()
    family = family_of(plan)
    art = plan.references.art if plan.references else None
    x, y, r, b = plan.source.package
    ratio = (r - x) / (b - y)
    facts = " ".join(
        [
            plan.profile.name,
            plan.profile.category,
            plan.profile.color,
            plan.references.lighting if plan.references else "",
        ]
    )
    plain = packaging_only(request)
    loose = bool(material(plan, "loose")) or (
        bool(plan.source.particles) and not any(i.status == "detail" for i in plan.source.instances)
    )
    evidence = library.retrieve(
        family,
        ratio,
        facts,
        request,
        loose=plan.source.food and loose and not plain,
        with_stage=True,
    )
    first = evidence["scene"][0]
    method = (
        "设计知识库 · 语义与关键词混合检索"
        if first.encoder
        else f"设计知识库 · 关键词检索（{first.fallback}）"
    )
    step(45, method + " · " + " / ".join(evidence[k][-1].title for k in ROLES))
    story = None
    source = "local"
    if art:
        if art.source in ("vision", "reviewed") and art.advice.story:
            story = art.advice.story.model_copy(deep=True)
        elif art.source in ("vision", "fallback"):
            source = "fallback"
    recover = bool(art and art.source in ("vision", "reviewed") and not story)
    planner = getattr(provider, "recover_story" if recover else "plan_story", None)
    run = active.get()
    if recover and run:
        budget = run.budget
        if budget.limits.requests - budget.requests < 7 or budget.deadline - time.monotonic() < 45:
            planner = None
    if (
        (not art or recover)
        and plan.brief.mode == "model"
        and getattr(provider, "can_analyze_art", False)
        and planner
    ):
        step(45, "参考版式有效，单独补充分镜" if recover else "正在根据商品实拍规划三张宣传图")
        try:
            with Image.open(folder / "cutout.png") as subject:
                context = vision_context(
                    evidence,
                    library=library,
                    ratio=ratio,
                    request=request,
                    takes=plan.production.takes if plan.production else None,
                )
                story = planner(subject, context=context)
        except (StudioError, OSError):
            source = "fallback"
    if story:
        source = "vision"
        # 视觉分类不授予添加食物、改变商品或生成事实的权限。
        if family == "general" and story.family != "snack":
            family = story.family
            evidence = library.retrieve(family, ratio, facts, request, with_stage=True)
        story.family = family
        if story.recovered_roles:
            labels = {"scene": "场景海报", "feature": "卖点图", "detail": "细节图"}
            for role in story.recovered_roles:
                setattr(story, role, library.frame(evidence[role], with_craft=False))
            step(
                45,
                "已保留有效视觉分镜，设计库补齐"
                + "、".join(labels[r] for r in story.recovered_roles),
            )
            if "scene" in story.recovered_roles:
                story.prop = "none"
    else:
        story = Storyboard(
            family=family,
            prop="none" if plan.source.food else "plinth",
            **{role: library.frame(evidence[role], with_craft=False) for role in ROLES},
        )
        if art and not plan.campaign:
            story.scene.anchor = art.advice.anchor
            story.feature.anchor = "right" if art.advice.anchor == "left" else "left"
            story.feature.setting = {
                "warm": "sunlit",
                "neutral": "linen",
                "garden": "botanical",
                "cool": "prism",
                "contrast": "comic",
            }[art.advice.light]
    if source == "fallback":
        plan.profile.warnings.append("视觉分镜不可用，已按本品特征在本地策划。")
    if "统一风格" in request:
        story.feature.setting = story.detail.setting = story.scene.setting
    if plan.source.food:
        rim = bool(
            plan.production
            and plan.production.edition >= 11
            and plan.production.props
            and any(t.rim for t in plan.production.takes)
        )
        if not (loose or rim) or plain:
            story.prop = "none"
        elif "纸船" in request or "纸托" in request:
            story.prop = "boat"
        elif "碗" in request:
            story.prop = "plate"
        elif "盘" in request or story.prop not in ("plate", "boat"):
            story.prop = (
                "boat" if story.scene.setting == "comic" and "盘" not in request else "plate"
            )
    elif plain or story.prop in ("plate", "boat"):
        story.prop = "none"
    if (r - x) / (b - y) > 0.70 and not art and source != "vision" and not plan.source.food:
        story.feature.anchor = "left"
        story.detail.anchor = "right"
    for shot in plan.shots:
        if shot.kind == Kind.WHITE:
            continue
        frame = getattr(story, shot.kind)
        if shot.kind == Kind.SCENE and story.prop in ("plate", "boat") and frame.anchor == "center":
            frame.anchor = "right"
        elif (
            (r - x) / (b - y) > 0.70
            and shot.kind == Kind.SCENE
            and story.prop not in ("plate", "boat")
        ):
            frame.anchor = "center"
        elif (
            shot.kind == Kind.DETAIL or (frame.focus == "detail" and shot.kind == Kind.FEATURE)
        ) and frame.anchor == "center":
            frame.anchor = "left"
        if not shot.text:
            continue
        if plan.brief.selling_points:
            continue
        if (
            source == "vision"
            and frame.focus == "occasion"
            and shot.kind == Kind.FEATURE
            and plan.campaign
            and 0 < len(shot.text.subtitle) <= 16
            and shot.text.headline == "到点了开吃啦"
        ):
            # 保留原包装卖点，生活情景短句放到主标题。
            shot.text.headline, shot.text.subtitle = shot.text.subtitle, shot.text.headline
    # 分镜的 name 只决定视觉重心，标题和副标题由文案策划及用户指令决定。
    resolve_frames(story, evidence, ratio, request, plan.references, library)
    if plan.brief.auto_style and art and not request.strip() and source != "vision":
        # 只传图时，主图须沿用参考分析已向用户说明的色温。
        story.scene.stage = recolor(story.scene.stage, plan.brief.style)
    if not plan.brief.auto_style:
        select_style(story, plan.brief.style)
        if "统一风格" in request:
            story.feature.stage = story.detail.stage = story.scene.stage
    plan.creative = CreativePlan(source=source, story=story, evidence=evidence)
