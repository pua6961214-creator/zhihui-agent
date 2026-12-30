"""生成工具内部的受限任务规划器。所有输入绑定本轮资源，决策不接受远端文件路径。"""

from hashlib import sha256
from io import BytesIO

from PIL import Image

from app.application.design.art import plan_campaign, prepare_copy
from app.application.design.art_direction import art_direct
from app.application.design.creative import direct
from app.application.evaluation.campaign import review_campaign
from app.application.evaluation.set_review import review_set
from app.application.harness import active
from app.application.harness.trace import stage
from app.application.memory.selector import Recall
from app.application.product.materials import packaging_only, prepare_materials
from app.application.product.product_source import bind_source
from app.application.usecases.conversation import apply_direction
from app.domain.design.art import DesignStep, Production
from app.domain.design.models import Kind, StudioError
from app.domain.session.drafts import LayoutConflict


def inspect_plate(provider, folder, plan):
    """低频采光可退回本地。唯有独立复核过的同一份背景可作为摄影底片。"""
    p = plan.production
    check = plan.scene_checks[Kind.SCENE]
    path = folder / "background.png"
    if not check.accepted or check.reasons or check.observed != "空景" or not path.is_file():
        p.background = "local"
        return "、".join(check.reasons or ["未确认空景"]) + "，使用本地布景"
    p.background = "light"
    if check.mark_region != "none" or not (
        getattr(provider, "can_analyze_art", False)
        and hasattr(provider, "screen_scene")
        and hasattr(provider, "review_set")
    ):
        return "缺少独立空景复核，仅提取光色"
    run = active.get()
    if run:
        stats = run.budget.report()
        if (
            stats["limits"].requests - stats["requests"] < 2
            or stats["limits"].tokens - stats["tokens"] < 9000
        ):
            return "为成品质检预留额度，仅提取光色"
    try:
        raw = path.read_bytes()
        with Image.open(BytesIO(raw)) as scene:
            verdict = provider.screen_scene(scene)
    except (StudioError, OSError):
        verdict = "uncertain"
    if verdict == "reject":
        check.accepted = False
        check.reasons.append("视觉复核发现空景含其他内容")
        p.background = "local"
        plan.background = "本地空景"
        return "空景未通过视觉复核，整张弃用"
    if verdict != "empty":
        return "视觉复核未确认空景，仅提取光色"
    p.verified_sha256 = sha256(raw).hexdigest()
    p.background = "photo"
    return "空景通过文字、实物及视觉复核，可参与原景合成"


def assess(plan, kind, *, strict=False):
    """返回单个最影响阅读的问题。极长或极宽商品不会因面积小无限放大。"""
    rows = plan.production.candidates.get(kind)
    if not rows:
        return ""
    row = rows[0]
    check = plan.checks[kind]
    if row.metrics.get("reading", 1) < (0.78 if strict else 0.71):
        return "weak_type"
    if check.contrast is not None and check.contrast < 5.6:
        return "weak_type"
    if check.long_edge < 0.68 or row.metrics.get("distribution", 1) < 0.56:
        return "sparse"
    if row.metrics.get("quiet", 1) < (0.46 if strict else 0.40):
        return "crowded"
    return ""


class DesignTools:
    """主 Agent 的一次提交内调度本地工具，共享 Harness、预算和进度通道。"""

    def __init__(
        self,
        workflow,
        folder,
        plan,
        direction,
        step,
        upload,
        request,
        extras,
        recall=None,
        *,
        planning=False,
        prepared=False,
    ):
        self.agent = workflow.agent
        self.renderer = workflow.renderer
        self.folder, self.plan, self.direction = folder, plan, direction
        self.step, self.upload, self.request, self.extras = step, upload, request, extras
        self.scene_prompt = direction.scene_prompt if direction else ""
        self.recall = recall or Recall()
        self.planning = planning
        self.prepared = prepared
        self.slot = "planning" if planning else "design"
        self.prod = plan.production = (
            plan.production
            if prepared
            else Production(
                edition=13,
                selling_version=1,
                fixed_dish=any(word in request for word in ("盘", "碗", "纸船", "纸托")),
                props=not self.recall.rules.props
                and not packaging_only(request)
                and not any(
                    term in request
                    for term in ("不要道具", "不加道具", "无装饰", "不要装饰", "纯背景")
                ),
                strategy=getattr(direction, "strategy", "auto"),
                unified="统一风格" in request or self.recall.rules.series == "unified",
                locked_palette=self.recall.rules.palette,
            )
        )
        self.variant = "auto"
        self.done = {(step.tool, step.role) for step in self.prod.steps}
        self.evidence = None
        self.pending = {}
        self.actions = {
            "verify_source": self.source,
            "verify_materials": self.materials,
            "plan_campaign": self.campaign,
            "edit_campaign": self.edit,
            "selling_copy": self.selling,
            "direct_shots": self.direct,
            "generate_plate": self.background,
            "screen_plate": self.screen,
            "compose_white": self.compose,
            "compose_candidates": self.compose,
            "evaluate_layout": self.evaluate,
            "repair_layout": self.repair,
            "review_campaign": self.campaign_review,
            "review_exports": self.review,
        }

    def frontier(self):
        from app.application.agents.planning import design_graph

        if self.planning and ("direct_shots", "") in self.done:
            return ()
        return tuple(design_graph(self).ready(self.done))

    def next_task(self):
        ready = self.frontier()
        if not ready:
            return None
        if not (run := active.get()):
            return ready[0]
        lead = {"graphic": Kind.FEATURE, "editorial": Kind.DETAIL}.get(
            self.prod.strategy, Kind.SCENE
        )
        fixes = tuple(k for k, issue in self.pending.items() if issue)
        return run.supervisor.propose(ready, lead=lead, fixes=fixes).task

    def mission(self, run):
        ready = self.frontier()
        if not ready:
            return None, None
        lead = {"graphic": Kind.FEATURE, "editorial": Kind.DETAIL}.get(
            self.prod.strategy, Kind.SCENE
        )
        fixes = tuple(k for k, v in self.pending.items() if v)
        return run.supervisor.mission(ready, lead=lead, fixes=fixes)

    def probe(self, goal):
        name, k = goal.ready[0]
        if name == "evaluate_layout":
            rows = self.prod.candidates.get(k)
            metrics = rows[0].metrics if rows else {}
            return {
                key: round(float(metrics.get(key, 1)), 3)
                for key in ("quiet", "reading", "distribution")
            }
        if name == "selling_copy":
            m = self.plan.marketing
            return {
                "locked": bool(self.recall.voice_scores or self.plan.brief.selling_points),
                "facts": len(m.visual_facts) if m else 0,
                "label": bool(m and m.label_fact),
                "has_consumer_evidence": bool(m and m.research and m.research.sources),
                "tone": self.prod.director.tone if self.prod.director else "",
            }
        return {
            "strategy": self.prod.strategy,
            "reference_count": len(self.plan.references.samples) if self.plan.references else 0,
            "lead": goal.lead,
            "fixes": goal.fixes,
        }

    def _step(self, task, variant="auto", policy="local", evidence=""):
        run = active.get()
        cp = run.checkpoints if run else None
        self.variant = variant
        name, role = task
        if (
            name not in self.actions
            or task in self.done
            or len(self.done) >= 19 + int(bool(self.prod.selling_version))
        ):
            raise StudioError("设计工具重复调用或超出步骤限制。")
        ready = self.frontier()
        self.done.add(task)
        if cp:
            cp.phase = f"design/{name}/{role}"
        shot = next((s for s in self.plan.shots if s.kind == role), None)
        with stage("design." + name, "tool", role=str(role)) as span:

            def execute(name=name, shot=shot):
                try:
                    value = self.actions[name](shot)
                except StudioError as exc:
                    if self.prepared and getattr(exc, "layout_rejected", False):
                        label = shot.label if shot else "套图复核时"
                        raise LayoutConflict(
                            f"{label}重排后仍无法让文字避开商品，请缩短标题或调整主体位置。"
                        ) from exc
                    raise
                if not isinstance(value, str):
                    raise StudioError("设计工具未返回有效的执行摘要。")
                return value

            result = (
                run.supervisor.execute(
                    task,
                    execute,
                    ready=ready,
                    variant=variant,
                    policy=policy,
                    probe=evidence,
                    feedback=lambda name=name, role=role: (
                        name == "evaluate_layout" and self.pending.get(role)
                    ),
                )
                if run
                else execute()
            )
            if name == "evaluate_layout":
                span.set_attribute("mopian.repair_required", bool(self.pending.get(role)))
            if name == "screen_plate":
                span.set_attribute("mopian.plate", self.prod.background)
        self.prod.steps.append(DesignStep(tool=name, role=role, result=result))
        if cp:
            label = {
                "verify_source": "实物核对",
                "plan_campaign": "文案策划",
                "edit_campaign": "整套文案精修",
                "selling_copy": "分析卖点与评审品牌文案",
                "direct_shots": "创意分镜",
                "verify_materials": "补充素材",
                "generate_plate": "场景背景",
                "screen_plate": "背景复核",
                "review_campaign": "套图审美复核",
                "review_exports": "成品质检",
            }.get(name, shot.label if shot else "设计")
            cp.save(
                run,
                self.slot,
                label,
                {
                    "plan": self.plan,
                    "done": self.done,
                    "pending": self.pending,
                    "progress": getattr(self, "progress", 0),
                    "evidence": self.evidence,
                },
                self.folder,
            )

        if run:
            return run.supervisor.events[-1]

    def _group(self, run, role):
        def goal():
            current, mission = self.mission(run)
            return mission if current == role else None

        run.supervisor.cycle(role, goal, self._step, self.probe)

    def run(self):
        run = active.get()
        cp = run.checkpoints if run else None
        if cp and (saved := cp.load(run, self.slot, self.folder)):
            for field in type(self.plan).model_fields:
                setattr(self.plan, field, getattr(saved["plan"], field))
            self.prod = self.plan.production
            self.done = saved["done"]
            self.pending = saved["pending"]
            self.progress = saved["progress"]
            self.evidence = saved["evidence"]
            self.step(self.progress or 43, "已恢复设计进度，继续处理剩余图片")
        from app.application.agents.graph import run_graph
        from app.application.agents.supervisor import OWNER

        def decide():
            if run:
                return self.mission(run)[0]
            task = self.next_task()
            return OWNER[task[0]] if task else None

        def execute(role):
            if run:
                self._group(run, role)
            else:
                self._step(self.next_task())

        run_graph(decide, execute)
        plan = self.plan
        if plan.checks:
            partial = {
                i
                for rows in self.prod.candidates.values()
                if rows and rows[0].treatment and rows[0].treatment.composition
                for i in rows[0].treatment.composition.rim_ids
            }
            if partial:
                plan.source.note = (
                    f"从袋内取了 {len(partial)} 处实拍局部，用前景遮住缺口，未补画食品。"
                )
            if (
                plan.source.food
                and plan.source.particles
                and not any(c.particles for c in plan.checks.values())
                and not any(m.accepted and m.role == "loose" for m in plan.materials)
            ):
                plan.source.note = "颗粒无安全摆放空间，仅展示原包装。"
            self.step(99, plan.review.summary if plan.review else "已核对实物来源、合成像素与排版")

    def source(self, _):
        self.step(43, "正在核对底图与商品实物")
        p, a, d = self.plan, self.agent, self.direction
        self.evidence = prepare_copy(p, self.folder, a.package_reader)
        bind_source(
            p,
            self.folder,
            self.upload,
            a.food_check,
            " ".join([self.request or self.scene_prompt, d.name, d.headline])
            if d
            else self.request,
            segmenter=a.segmenter,
            provider=a.provider if p.brief.mode == "model" else None,
            reader=a.package_reader,
            progress=self.step,
        )
        return p.source.note or "已确认原图实物"

    def materials(self, _):
        self.step(45, "正在核对商品视角、散装实拍和细节图")
        prepare_materials(
            self.plan,
            self.folder,
            self.extras,
            self.agent.food_check,
            self.agent.package_reader,
            self.request,
        )
        return f"通过 {sum(m.accepted for m in self.plan.materials)} 张补充实拍"

    def campaign(self, _):
        plan_campaign(self.plan, self.evidence, self.request)
        buyer = self.plan.marketing.research if self.plan.marketing else None
        if buyer and buyer.sources:
            reviews = sum(e.kind == "评价" for e in buyer.sources)
            return f"核对商品线索 · {reviews} 条评价 · " + (buyer.angle or "保留可证实的商品特征")
        return "按商品事实确定文案与套图分工"

    def edit(self, _):
        from app.application.design.editorial import edit_campaign

        self.step(45, "正在核对卖点依据、比较文案与分镜")
        from app.application.design.director import analyze

        with stage("design.brand_direction"):
            board = analyze(
                self.plan, self.folder, self.request, self.recall.rules, self.recall.sources
            )
        self.step(45, f"创意总监 · {board.tone} · {board.origin}")
        result = edit_campaign(
            self.plan,
            self.request,
            self.direction,
            self.evidence,
            cutout=self.folder / "cutout.png",
        )
        if run := active.get():
            run.record(
                "edit_campaign",
                result,
                ["selling_copy" if self.prod.selling_version else "direct_shots"],
            )
        return result

    def selling(self, _):
        from app.application.tools.selling_copy import selling_copy

        self.step(45, "正在对照同类广告，分析购买动机并评审品牌文案")
        result = selling_copy(
            self.plan,
            self.request,
            self.direction,
            self.evidence,
            self.recall.rules.copy_mode,
            provider=getattr(self.agent, "provider", None),
            weights=self.recall.voice_scores,
            suggested_voice=self.variant,
            subject=self.folder / "cutout.png",
        )
        if run := active.get():
            run.record("selling_copy", result, ["direct_shots"])
        return result

    def direct(self, _):
        from app.application.design.shoot import commission
        from app.application.product.takes import inventory

        self.prod.takes = inventory(self.folder, self.plan)
        # 只有枚举翻译出的视觉条件进入设计检索。原始需求仍单独用于核验商品事实。
        design_request = self.request
        if self.recall.sources:
            design_request += "\n设计偏好：" + self.recall.labels()
        direct(
            self.plan,
            self.folder,
            self.agent.provider,
            design_request,
            self.step,
            library=self.agent.design_library(),
        )
        if self.direction:
            apply_direction(self.plan, self.direction)
        art_direct(self.plan, self.request)
        if self.recall.sources:
            from app.application.memory.selector import apply_rules

            with stage("memory.apply", fields=len(self.recall.rules.values_set())):
                apply_rules(self.plan, self.recall.rules)
        from app.application.evaluation.relevance import review_print

        review_print(self.plan)
        self.prod.shoot = commission(self.plan, self.request + " " + self.scene_prompt)
        from app.application.design.director import direct_campaign

        direct_campaign(self.plan)
        if self.prod.strategy == "auto":
            family = self.plan.creative.story.family
            self.prod.strategy = (
                "studio"
                if self.plan.brief.mode == "model"
                else "graphic"
                if family == "snack"
                else "editorial"
            )
        self.step(45, self.plan.source.note or "已核对上传底图与商品主体")
        return {"graphic": "动感海报优先", "studio": "摄影布光优先", "editorial": "细节编排优先"}[
            self.prod.strategy
        ]

    def background(self, _):
        self.step(46, "正在生成场景背景")
        if (run := active.get()) and not run.budget.can_request_image():
            run.record("local_scene", "生图或请求预算已用完，改用本地布景")
            self.prod.background = "local"
            self.plan.background = "本地布景"
            self.plan.profile.warnings.append("预算不足，未发出生图请求。")
            return self.plan.background
        self.agent.prepare_scene(self.folder, self.plan, self.scene_prompt)
        return self.plan.background

    def screen(self, _):
        self.step(54, "正在复核空景中的实物、文字与标识")
        self.prod.screening = inspect_plate(self.agent.provider, self.folder, self.plan)
        if self.prod.background != "photo" and (run := active.get()):
            run.record("scene_fallback", "空景未获独立确认，弃用背景实物，仅使用本地布景或光色")
        self.step(56, self.prod.screening)
        return self.prod.screening

    def compose(self, shot):
        self.progress = 59 + 9 * sum(
            name.startswith("compose_") and k != shot.kind for name, k in self.done
        )
        self.step(
            self.progress,
            ("正在合成" if shot.kind == Kind.WHITE else "正在比较候选版式 · ") + shot.label,
        )
        self.renderer.render(self.folder, self.plan, shot)
        if shot.kind == Kind.FEATURE and self.prod.selling_version:
            from app.application.evaluation.selling_review import trial_layout

            trial_layout(self.renderer, self.folder, self.plan, shot)
        return shot.label + (
            " · 白底实物"
            if shot.kind == Kind.WHITE
            else f" · {len(self.prod.candidates.get(shot.kind, []))} 版通过校验"
        )

    def evaluate(self, shot):
        k = shot.kind
        issue = self.pending[k] = (
            "" if k in self.prod.repairs else assess(self.plan, k, strict=self.variant == "strict")
        )
        if issue:
            if run := active.get():
                run.record(issue, shot.label + "触发局部重排", ["repair_layout"])
            return {
                "weak_type": "文字对比或主副句层级不足",
                "sparse": "视觉重心偏小",
                "crowded": "文字区干扰偏高",
            }[issue]
        rows = self.prod.candidates.get(k)
        label = "综合评分" if rows and rows[0].aesthetic is not None else "排版评分"
        result = f"{rows[0].title} · {label} {rows[0].score:g}" if rows else "已核对排版"
        self.step(self.progress + 4, shot.label + " · " + result)
        return result

    def repair(self, shot):
        k = shot.kind
        old = self.prod.candidates[k]
        self.plan.creative.options.pop(k, None)
        self.prod.repairs[k] = self.pending[k]
        self.step(self.progress + 5, "正在局部重排 · " + shot.label)
        self.renderer.render(self.folder, self.plan, shot)
        if self.prod.candidates[k][0].score < old[0].score and assess(
            self.plan, k, strict=self.variant == "strict"
        ):
            self.prod.candidates[k] = old
            self.plan.creative.options[k] = old[:2]
            self.prod.repairs[k] = "retained"
            self.renderer.render(self.folder, self.plan, shot)
            return "重排未改善，已保留初版"
        return "已重排并复查实物与文字"

    def campaign_review(self, _):
        result = review_campaign(self.renderer, self.plan, self.upload, self.folder, self.step)
        if not self.prod.director:
            return result
        from app.application.evaluation.portfolio import select_campaign

        with stage("design.portfolio", "tool"):
            return select_campaign(self.renderer, self.plan, self.upload, self.folder, self.step)

    def review(self, _):
        review_set(
            self.agent.provider, self.renderer, self.plan, self.upload, self.folder, self.step
        )
        if self.plan.commercial_review and self.plan.review.changes:
            if self.prod.director:
                self.prod.director.revised = True
            self.plan.commercial_review.status = "superseded"
            self.plan.commercial_review.summary = "一致性复核已修改画面，首轮审美评分仅供追溯"
        return self.plan.review.summary
