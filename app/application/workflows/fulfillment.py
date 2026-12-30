"""作品创建、修订和交付。"""

import logging
import shutil
import time
import uuid
from contextvars import copy_context

from app.application.agents.agent import SCENE_NAMES
from app.application.harness import active
from app.application.harness.trace import stage
from app.application.memory.selector import STYLES
from app.application.retrieval.research import adapt
from app.domain.design.models import Kind, StudioError, Style
from app.domain.session.chat import Direction
from app.domain.session.drafts import Draft, LayoutConflict

logger = logging.getLogger(__name__)


def render(turn, d, proposals=None):
    store = turn.studio.store
    folder = store.workdir(turn.job_id) if turn.queued else store.root / turn.job_id

    def step(percent, message):
        store.update(turn.job_id, "running", percent, message)
        turn.trace.progress(percent, message)

    if d.action == "revise":
        if turn.search_mode == "off" and d.style:
            turn.plan.references = None
            turn.plan.brief.search = False
        with store.published(turn.prior["id"], turn.prior["version"]) as original:
            turn.workflow.revise(
                turn.job_id,
                folder,
                original,
                turn.plan,
                d,
                turn.mode,
                turn.trace.progress,
            )
        row = store.get(turn.job_id)
        if row["state"] == "failed":
            raise StudioError(row["message"])
        return
    plan = compose_plan(turn, folder, d, proposals)
    turn.workflow.render(
        turn.job_id, folder, plan, d, step, turn.image, turn.text, turn.extras, recall=turn.recall
    )


def compose_plan(turn, folder, d, proposals):
    turn.subject.save(folder / "cutout.png", compress_level=3)
    plan = active.get().supervisor.perform(
        "draft_copy",
        turn.workflow.agent.compose,
        turn.brief(d),
        turn.profile,
        turn.idea,
        subject=turn.subject,
        proposals=proposals,
        request=turn.text,
    )
    if turn.study:
        plan.references = turn.study
        adapt(plan)
        if folder != turn.folder:
            turn.copy_references(folder)
    return plan


def prepare(turn, direction, proposals, result, edits):
    """只执行到创意分镜。此时尚未创建作品，也不会调用生图工具。"""
    from app.application.tools.design_tools import DesignTools
    from app.application.usecases.drafts import apply_request

    if turn.recovery_note:
        # 空回复已触发本地兜底。即使最初选了在线生图，也不再发起外部请求。
        turn.render_route = turn.studio.registry.combine("local", "local", "off")
        direction.scene_prompt = ""
        if turn.trace.selection:
            turn.trace.selection["image"] = turn.render_route.image_name
    plan = compose_plan(turn, turn.folder, direction, proposals)
    DesignTools(
        turn.workflow,
        turn.folder,
        plan,
        direction,
        turn.trace.progress,
        turn.image,
        turn.text,
        turn.extras,
        turn.recall,
        planning=True,
    ).run()
    draft = Draft(
        plan=plan,
        request=turn.text,
        direction=direction,
        image_id=turn.render_route.image_id,
        image_name=turn.render_route.image_name,
        enhanced=turn.enhanced,
        review_mode=turn.render_route.search_mode,
    )
    apply_request(draft, edits)
    if turn.options.creation == "preview":
        turn.studio.drafts.prepare(turn, draft, turn.folder)
        result["detail"] = "四图方案已保存，确认后开始制作"
        direction.answer = "四张图的方案已排好。可以直接改卡片，也可以告诉我想调整哪张图。"
        return
    produce(turn, draft, result)


def schedule(turn, task, *args):
    """确认和直接制作共用原有的本地并发上限。队列模式已由 Worker 限流。"""
    queued = time.monotonic()

    def execute():
        with stage(
            "render.execute",
            job_id=turn.job_id,
            queue_ms=round(1000 * (time.monotonic() - queued)),
        ):
            task(turn, *args)

    if turn.queued:
        execute()
    else:
        turn.studio.pool.submit(copy_context().run, execute).result()


def confirm(turn):
    """从已认领的版本继续制作，跳过识别、检索与策划。"""
    with turn.trace.call("create_product_set", "制作已确认的四张图") as result:
        draft = turn.studio.drafts.restore(turn, turn.folder)
        active.get().enter("create_product_set", draft.direction)
        schedule(turn, produce, draft, result)
        if turn.job_id:
            draft.direction.answer = "已按确认的方案完成四张图。可以查看大图，或下载整套作品。"
            result["detail"] = "4 张商品图 · 1600 × 1600 px"
        turn.final = draft.direction
        return turn.final


def produce(turn, draft, result):
    """一键与确认共用制作步骤，质检通过后才发布成品。"""
    from app.application.usecases.drafts import check_copy, protect, retain_plate, review_approval

    route = turn.render_route
    workflow = turn.studio.workflow_for(route.settings)
    run = active.get()
    run.supervisor.provider = workflow.agent.provider
    store = turn.studio.store
    key = turn.trace.id
    folder = store.workdir(key) if turn.queued else turn.folder
    if folder != turn.folder:
        for item in turn.folder.iterdir():
            if item.is_file() and item.name not in {"input.png", "mask.png"}:
                shutil.copyfile(item, folder / item.name)
    if turn.options.draft:
        protect(draft)
    plan = draft.plan.model_copy(deep=True)
    for kind, anchor in plan.production.anchors.items():
        getattr(plan.creative.story, kind).anchor = anchor
    plan.brief.mode = route.mode
    if route.mode == "model" and not draft.plate_ready:
        plan.background = "模型生成"
    try:
        check_copy(plan)
        workflow.produce(
            folder,
            plan,
            draft.direction,
            turn.trace.progress,
            turn.image,
            draft.request,
            prepared=True,
        )
        review_approval(draft.plan, plan)
    except LayoutConflict as exc:
        draft.problem = str(exc)
        retain_plate(draft, plan)
        turn.studio.drafts.prepare(turn, draft, folder)
        draft.direction.answer = draft.problem + " 已保留方案，请调整后重新确认。"
        result.update(status="warning", detail=draft.problem)
        return
    store.create(key)
    if not turn.queued:
        target = store.workdir(key)
        for item in folder.iterdir():
            if item.is_file() and item.name not in {"input.png", "mask.png"}:
                shutil.copyfile(item, target / item.name)
    store.update(key, "done", 100, "套图已完成", plan)
    turn.job_id = key


def commit(turn, name, data, result):
    action = {
        "create_product_set": "create",
        "revise_product_set": "revise",
        "show_product_image": "show",
    }[name]
    fields = data.model_dump()
    proposals = {k: fields.pop(f"ad_{k}", "") for k in (Kind.SCENE, Kind.FEATURE, Kind.DETAIL)}
    d = turn.merge(Direction(action=action, **fields))
    if action == "create":
        from app.application.agents.agent import ground_direction

        ground_direction(d, turn.hint, turn.profile)
        if turn.profile.source == "本品包装识别" and not turn.hint.name:
            d.name = ""
        if not turn.text:
            d = turn.hint.model_copy(deep=True)
        d.name = d.name or turn.hint.name
        rules = turn.recall.rules
        if rules.palette:
            d.style = STYLES[rules.palette]
        elif turn.hint.style:
            d.style = turn.hint.style
        if rules.strategy:
            d.strategy = rules.strategy
        d.selling_points = d.selling_points or turn.hint.selling_points
        # 用户明确指定的文案、目标图或隐藏要求始终优先。
        if turn.hint.headline or turn.hint.subtitle is not None or turn.hint.hide_text:
            d.target = turn.hint.target
            d.headline = turn.hint.headline
            d.subtitle = turn.hint.subtitle
            d.hide_text = turn.hint.hide_text
    if action == "show":
        shot = next(s for s in turn.plan.shots if s.kind == d.target)
        d.answer = f"这是{turn.plan.profile.name}最新一版的{shot.label}。"
        turn.final = d
        result["detail"] = shot.label
        return {"图片": shot.label}
    guided = action == "create" and turn.options.creation
    if guided:
        from app.application.usecases.drafts import split_request

        edits = split_request(turn.text, d)
    if d.target == Kind.WHITE:
        if (d.headline or d.subtitle is not None) and not d.hide_text:
            raise StudioError("白底主图保持无字，请指定其他图片。")
        d.hide_text = False
    if action == "revise":
        if d.scene_prompt:
            d.style = d.style or turn.plan.brief.style
        if not (
            d.style
            or d.name
            or d.selling_points
            or d.headline
            or d.subtitle is not None
            or d.hide_text
        ):
            styles = list(Style)
            d.style = styles[(styles.index(turn.plan.brief.style) + 1) % len(styles)]
    if not guided:
        turn.job_id = turn.trace.id if turn.queued else uuid.uuid4().hex
        turn.studio.store.create(turn.job_id)
    try:
        if guided:
            schedule(turn, prepare, d, proposals, result, edits)
        else:
            schedule(turn, render, d, proposals)
    except Exception as exc:
        logger.warning("制图 %s 失败 %s", turn.job_id, type(exc).__name__)
        if turn.queued or guided:
            raise
        msg = str(exc) if isinstance(exc, StudioError) else "图片处理失败，请检查底图或本地存储。"
        turn.studio.store.update(turn.job_id, "failed", 0, msg)
        raise StudioError(msg) from None
    if turn.trace.publish_draft:
        turn.final = d
        return {"状态": "待确认", "张数": 0}
    if action == "create":
        d.answer = "已完成四张商品图。可以点开任意一张查看大图，或继续告诉我需要调整的地方。"
    else:
        d.answer = (
            "已按你的描述重新生成场景背景。"
            if d.scene_prompt
            else "已切换为" + SCENE_NAMES[d.style] + "。"
            if d.style
            else "已根据要求更新套图。"
        ) + "上一版仍保留在对话中。"
    result["detail"] = "4 张商品图 · 1600 × 1600 px"
    if action == "create" and turn.recall.sources:
        turn.trace.memory = {"sources": list(turn.recall.sources), "choices": turn.recall.labels()}
        result["detail"] += " · 设计记忆 · " + turn.recall.labels()
    job = turn.studio.store.get(turn.job_id)
    if job and job.get("plan"):
        if action == "create" and (strategy := job["plan"].marketing):
            if strategy.cases:
                result["detail"] += f" · 检索 {len(strategy.cases)} 条广告案例"
            if strategy.research and strategy.research.sources:
                hits = sum(h.kind == "评价" for h in strategy.research.sources)
                result["detail"] += f" · {hits} 条评价线索" if hits else " · 已核对商品资料"
            if strategy.selling and (process := strategy.selling.process):
                result["detail"] += (
                    f" · 商品取证{process.observation} · 文案创作{process.writing} · {strategy.selling.reviewer}"
                )
            elif strategy.copy_model != "未调用":
                result["detail"] += " · 视觉文案" + strategy.copy_model
            if strategy.selling and strategy.selling.choice:
                result["detail"] += " · 卖点文案选用" + strategy.selling.choice
            elif strategy.review_score is not None:
                result["detail"] += f" · 文案评审选用{strategy.selected}"
            result["detail"] += f" · 比较 {strategy.groups} 组文案 · {strategy.emotion}"
        review = job["plan"].review
        if review:
            result["detail"] += " · " + review.summary
            if review.status in {"edited", "manual"}:
                result["status"] = "warning"
                d.answer += review.summary
            elif review.changes:
                d.answer += review.summary
        source = job["plan"].source
        if source and source.food:
            d.answer += source.note
            result["detail"] += " · " + source.note
        check = job["plan"].scene_checks.get(Kind.SCENE)
        if check and not check.accepted and (action == "create" or d.style):
            notice = "、".join(check.reasons) + "，已改用本地背景。"
            result.update(status="warning", detail=notice + " " + result["detail"])
            d.answer += notice
    if turn.recovery_note:
        result.update(status="warning", detail=turn.recovery_note + " " + result["detail"])
        d.answer = turn.recovery_note + d.answer
    turn.final = d
    return {"状态": "完成", "张数": 4}
