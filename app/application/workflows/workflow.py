import logging
from pathlib import Path
from threading import Lock

from PIL import Image

from app.application.agents.agent import DesignAgent
from app.application.design.copywriting import category
from app.application.design.marketing import plan_copy
from app.application.evaluation.commercial import review_exports
from app.application.evaluation.scene_quality import is_food
from app.application.evaluation.set_review import invalidate_review
from app.application.harness import active, workflow_scope
from app.application.harness.trace import handled
from app.application.product.materials import recognition_image
from app.application.product.product_source import bind_source, verify_cutout
from app.application.retrieval.research import ReferenceSearch, adapt
from app.domain.design.models import Brief, Copy, DesignPlan, Kind, StudioError
from app.domain.design.ports import Compositor, Jobs, ProductVision

logger = logging.getLogger(__name__)


class GenerateSet:
    def __init__(
        self,
        agent: DesignAgent,
        vision: ProductVision,
        renderer: Compositor,
        store: Jobs,
        research: ReferenceSearch | None = None,
    ):
        self.agent = agent
        self.vision = vision
        self.renderer = renderer
        self.store = store
        self.propagate_failures = False
        self.edit_lock = Lock()
        self.research = research

    @workflow_scope
    def run(
        self,
        job_id: str,
        folder: Path,
        image: Image.Image,
        brief: Brief,
        direction=None,
        reference_lookup=None,
        extras=None,
    ):
        def step(progress, message):
            self.store.update(job_id, "running", progress, message)

        try:
            run = active.get()
            cp = run.checkpoints
            saved = cp.load(run, "job", folder) if cp else None
            if saved:
                plan = saved["plan"]
                plan.profile._packaging = saved["packaging"]
                plan.profile._copy_cues = tuple(saved.get("copy_cues", ()))
                with Image.open(folder / "cutout.png") as source:
                    subject = source.convert("RGBA")
            else:
                step(8, "正在识别商品并分离背景")
                path = folder / "input.png"
                image.save(path, compress_level=2)

                def inspect():
                    profile, subject = self.vision.analyze(path, image, brief.name)
                    subject.save(folder / "cutout.png", compress_level=3)
                    step(21, "正在确认商品信息与品类")
                    product = recognition_image(profile, image, subject)
                    return profile, subject, self.agent.recognize(brief, profile, product)

                profile, subject, idea = run.supervisor.perform("inspect_product", inspect)
                plan = run.supervisor.perform(
                    "draft_copy", self.agent.compose, brief, profile, idea, subject=subject
                )
                if cp:
                    cp.save(
                        run,
                        "job",
                        "商品识别",
                        {
                            "plan": plan,
                            "packaging": profile._packaging,
                            "copy_cues": profile._copy_cues,
                            "ready": False,
                        },
                        folder,
                    )
            if brief.search and self.research and not (saved and saved["ready"]):
                prior_key = category(plan.profile)
                if reference_lookup:
                    # The turn adapter delegates each individual retrieval to the team.
                    plan.references = reference_lookup(plan, subject, folder, step)
                else:
                    plan.references = run.supervisor.perform(
                        "lookup_catalog", self.research.run, plan, subject, folder, step
                    )
                # /jobs 的混合检索晚于初稿。品类得到修正时，撤下上一品类的自动文案。
                if category(plan.profile) != prior_key:
                    selection = run.supervisor.perform(
                        "revise_copy", plan_copy, brief, plan.profile, None, subject
                    )
                    updated = selection.winner.copy
                    plan.marketing = selection.summary
                    for shot in plan.shots:
                        if shot.kind in updated:
                            shot.text = updated[shot.kind]
                from app.application.design.art import analyze_art

                if cp:
                    cp.phase = "job/reference"
                if plan.references and not plan.references.art:
                    run.supervisor.perform(
                        "study_layout",
                        analyze_art,
                        plan.references,
                        subject,
                        folder,
                        self.agent.provider if brief.mode == "model" else None,
                        step,
                        design_library=self.agent.design_library,
                    )
                adapt(plan)
                if cp:
                    cp.save(
                        run,
                        "job",
                        "参考图分析",
                        {"plan": plan, "packaging": plan.profile._packaging, "ready": True},
                        folder,
                        completed=True,
                    )
            self.render(job_id, folder, plan, direction, step, image, extras=extras)
        except StudioError as exc:
            handled(exc)
            if self.propagate_failures:
                raise
            self.store.update(job_id, "failed", 0, str(exc))
        except Exception as exc:
            handled(exc)
            if self.propagate_failures:
                raise
            logger.warning("生成失败 %s", job_id)
            self.store.update(job_id, "failed", 0, "图片处理失败，请检查底图、中文字体和本地存储。")
        finally:
            image.close()
            for photo in (extras or {}).values():
                photo.close()
            # 完整底图不重复保存，已生成的任务只需要独立主体与背景即可改字。
            for temp in ("input.png", "mask.png"):
                (folder / temp).unlink(missing_ok=True)

    @workflow_scope
    def render(
        self, job_id, folder, plan, direction, step, upload, request="", extras=None, *, recall=None
    ):
        self.produce(folder, plan, direction, step, upload, request, extras, recall=recall)
        self.store.update(job_id, "done", 100, "套图已完成", plan)

    def produce(
        self,
        folder,
        plan,
        direction,
        step,
        upload,
        request="",
        extras=None,
        *,
        recall=None,
        prepared=False,
    ):
        from app.application.tools.design_tools import DesignTools

        DesignTools(
            self, folder, plan, direction, step, upload, request, extras, recall, prepared=prepared
        ).run()
        active.get().supervisor.perform("check_delivery", review_exports, folder, plan)
        plan.execution = active.get().audit()

    def check_existing(self, folder, plan, was_food=False):
        if plan.source:
            with Image.open(folder / "cutout.png") as im:
                verify_cutout(plan, im.convert("RGBA"))
        if (is_food(plan) or was_food) and not (plan.source and plan.source.food):
            # 历史食品作品不得复用没有来源记录的背景和预渲染图。
            bind_source(plan, folder, request="食品")
            plan.layout_version = 2
            plan.scene_checks.clear()
            plan.background = "本地空景 · 归档包装"
            return True
        return False

    def rewrite(
        self, job_id: str, folder: Path, plan: DesignPlan, kind: Kind, text: Copy, *, version=None
    ):
        shot = next(s for s in plan.shots if s.kind == kind)
        if shot.text is None:
            raise StudioError("白底主图不添加文案。")
        refresh = self.check_existing(folder, plan)
        invalidate_review(plan)
        shot.text = text
        for item in plan.shots if refresh else [shot]:
            self.renderer.render(folder, plan, item)
        review_exports(folder, plan)
        self.store.publish_edit(job_id, folder, plan, version)

    @workflow_scope
    def revise(self, job_id, folder, original, plan, direction, mode, progress=None):
        """每次修改保存新版本。纯文案编辑只渲染变化的图片，不调用生图模型。"""
        import shutil

        from app.application.agents.agent import SCENE_NAMES
        from app.application.usecases.conversation import apply_direction

        def step(percent, message):
            self.store.update(job_id, "running", percent, message)
            if progress:
                progress(percent, message)

        try:
            run = active.get()
            cp = run.checkpoints
            saved = cp.load(run, "revision", folder) if cp else None
            if saved:
                plan, before, refresh, rename, finished = saved
            else:
                finished = 0
                if cp:
                    cp.phase = "revision"
                step(15, "正在读取上一版主体")
                before = plan.model_copy(deep=True)
                invalidate_review(plan)
                shutil.copyfile(original / "cutout.png", folder / "cutout.png")
                for material in plan.materials:
                    if material.accepted:
                        name = f"material-{material.role}.png"
                        shutil.copyfile(original / name, folder / name)
                was_food = is_food(plan)
                run.supervisor.perform("revise_copy", apply_direction, plan, direction)
                refresh = run.supervisor.perform(
                    "verify_revision", self.check_existing, folder, plan, was_food
                )
                # 旧版活动图可能带独立品名标签，重绘时同步撤下。
                rename = plan.campaign and before.profile.name != plan.profile.name
                if plan.references and plan.references.status == "ready":
                    for index in range(len(plan.references.samples)):
                        thumb = f"reference-{index}.jpg"
                        if (original / thumb).is_file():
                            shutil.copyfile(original / thumb, folder / thumb)
                    if direction.style:
                        plan.references.visual = f"{plan.references.visual.split('。')[0]}。此版按要求改用{SCENE_NAMES[direction.style]}。"
                    if (
                        direction.selling_points
                        or direction.target == Kind.FEATURE
                        and (
                            direction.headline
                            or direction.subtitle is not None
                            or direction.hide_text
                        )
                    ):
                        plan.references.writing = f"{plan.references.writing.split('。')[0]}。此版按你的要求调整了卖点图。"
                if direction.style:
                    if plan.production:
                        from app.domain.design.art import Production

                        plan.production = Production(
                            edition=plan.production.edition,
                            fixed_dish=plan.production.fixed_dish,
                            takes=plan.production.takes.copy(),
                            locked_anchor=plan.production.locked_anchor,
                            anchors=plan.production.anchors.copy(),
                            protected_copy=plan.production.protected_copy.copy(),
                            props=plan.production.props,
                            omit_props=plan.production.omit_props.copy(),
                            title_face=plan.production.title_face,
                            strategy=plan.production.strategy,
                            unified=plan.production.unified,
                        )
                    if plan.creative:
                        from app.application.design.creative import lock_style, select_style

                        if plan.production and (
                            before.production.locked_palette or before.production.protected_copy
                        ):
                            lock_style(plan, direction.style)
                        else:
                            select_style(plan.creative.story, direction.style)
                        plan.creative.options.clear()
                    plan.brief.auto_style = False
                    plan.brief.style = direction.style
                    plan.brief.mode = mode
                    plan.background = (
                        "模型生成" if mode == "model" else SCENE_NAMES[direction.style] + " · 本地"
                    )
                    step(35, "正在调整背景和配色")
                    if plan.production and plan.production.edition >= 10 and plan.creative:
                        from app.application.design.shoot import commission

                        plan.production.shoot = commission(plan, direction.scene_prompt)
                    run.supervisor.perform(
                        "generate_plate",
                        self.agent.prepare_scene,
                        folder,
                        plan,
                        direction.scene_prompt,
                    )
                    if (
                        plan.production
                        and (report := plan.scene_checks.get(Kind.SCENE))
                        and report.accepted
                    ):
                        plan.production.background = "light"
                        plan.production.screening = "换景修订仅提取光色，未重新核验原始底图"
                elif not refresh:
                    for asset in ("background.png", "feature-background.png"):
                        if (original / asset).is_file():
                            shutil.copyfile(original / asset, folder / asset)
                if cp:
                    cp.save(
                        run,
                        "revision",
                        "修订背景",
                        (plan, before, refresh, rename, finished),
                        folder,
                    )
            for i, (prior, shot) in enumerate(zip(before.shots, plan.shots, strict=True)):
                if i < finished:
                    continue
                step(50 + i * 12, "正在排版" + shot.label)
                if (
                    refresh
                    or ((direction.style or rename) and shot.kind != Kind.WHITE)
                    or prior != shot
                ):
                    run.supervisor.perform(
                        "render_revision",
                        self.renderer.render,
                        folder,
                        plan,
                        shot,
                        shot_id=shot.kind,
                    )
                else:
                    for ext in (".jpg", "-small.jpg"):
                        name = shot.kind + ext
                        shutil.copyfile(original / name, folder / name)
                if cp:
                    cp.save(
                        run, "revision", shot.label, (plan, before, refresh, rename, i + 1), folder
                    )
            run.supervisor.perform("check_delivery", review_exports, folder, plan)
            plan.execution = run.audit()
            self.store.update(job_id, "done", 100, "修改已保存", plan)
        except StudioError as exc:
            handled(exc)
            if self.propagate_failures:
                raise
            self.store.update(job_id, "failed", 0, str(exc))
        except Exception as exc:
            handled(exc)
            if self.propagate_failures:
                raise
            logger.warning("更新失败 %s", job_id)
            self.store.update(job_id, "failed", 0, "修改失败，请检查原图是否完整。")
