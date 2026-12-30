"""从输入和已完成的观察决定下一步，不直接执行工具。"""

import json
import re

from langchain_core.runnables import RunnableLambda

from app.application.agents.planning import plan_guided
from app.application.harness import MAX_STEPS
from app.application.harness.budget import BudgetExceeded
from app.application.prompts.registry import prompt
from app.application.tools.product_tools import TOOLS
from app.domain.design.models import StudioError
from app.domain.session.chat import Direction, MissingDecision, ToolBatch


class Orchestrator:
    def __init__(self, turn, registry):
        self.turn, self.registry = turn, registry
        self.plan = None
        self.queued: list[tuple[str, dict]] = []

    def choose(self, tools, steps):
        t = self.turn
        if t.image is not None and not t.profile:
            return "inspect_product", {}
        # 自动发现的先后顺序由真实召回量确定，模型无法绕开本地检索或自行指定外部目标。
        if t.guided_search and (action := plan_guided(t, self.registry.harness)):
            return action
        if self.queued:
            return self.queued.pop(0)
        if self.plan is None and t.cfg.chat_model and t.cfg.native_tools:
            current = json.dumps(
                {
                    "本轮": t.text,
                    "有新图": t.image is not None,
                    "上次商品": t.product,
                    "仅查看或分析": t.read_only,
                    "工具结果": t.observations,
                    "本轮可用": sorted(self.registry.allowed()),
                    "剩余工具步数": MAX_STEPS - steps,
                },
                ensure_ascii=False,
            )
            try:
                schemas = self.registry.schemas(tools)
                model = RunnableLambda(
                    lambda system: t.provider.choose_tool(system, t.history, current, schemas),
                    name="studio_chat",
                )
                decision = model.invoke(prompt("agent"))
            except (MissingDecision, BudgetExceeded) as exc:
                if not t.recover_locally(str(exc), budget=isinstance(exc, BudgetExceeded)):
                    raise
                self.registry.harness.record(
                    "local_recovery", "对话决策不可用，按明确要求使用本地方案"
                )
                self.plan = t.hint
            else:
                if (
                    isinstance(decision, Direction)
                    and t.image is not None
                    and not t.text
                    and not t.read_only
                ):
                    # 只传图即制图。模型若只返回寒暄，继续按用户选择的检索与生图配置执行。
                    self.plan = t.hint
                elif (
                    isinstance(decision, Direction)
                    and t.image is not None
                    and t.study
                    and t.study.status == "ready"
                    and not t.read_only
                    and not t.job_id
                    and not t.collect_requested
                    and re.search(r"已(?:经)?(?:生成|完成|制作|做好|为你生成)", decision.answer)
                    and "create_product_set" in self.registry.allowed()
                    and t.recover_locally("模型回复与实际交付状态不符")
                ):
                    self.registry.harness.record(
                        "missing_output", "核对发现尚未交付，使用已有分析在本地完成制图"
                    )
                    self.plan = t.hint
                elif not isinstance(decision, ToolBatch):
                    return decision
                else:
                    if steps + len(decision.calls) > MAX_STEPS:
                        raise StudioError("本批检索将超过本轮工具调用上限，已停止。")
                    self.queued = self.registry.validate_batch(decision)
                    return self.queued.pop(0)
        # JSON 兼容与离线路径也执行同一组真实工具，依据候选和分析结果决定下一步。
        if self.plan is None:
            try:
                self.plan = t.direction()
            except BudgetExceeded as exc:
                if not t.recover_locally(str(exc), budget=True):
                    raise
                self.plan = t.hint
        d = self.plan
        if d.action == "answer" and not (t.image is not None and t.read_only and t.require_search):
            return d
        if t.image is not None:
            if t.vector_pending:
                return next(iter(t.vector_pending)), {}
            if not t.batch and t.sources and (not t.read_only or t.require_search):
                return "search_products", {"name": d.name}
            if t.batch or t.hits:
                return "analyze_references", {}
            if t.read_only:
                return Direction(answer=t.summary())
            name = "create_product_set"
        elif not t.prior:
            return Direction(answer="请先上传商品底图，我会沿用当前对话的要求。")
        elif d.action == "show":
            name = "show_product_image"
        elif t.read_only:
            return Direction(answer="本轮已保留原图，没有修改已有作品。")
        else:
            name = "revise_product_set"
        return name, d.model_dump(
            mode="json", include=set(TOOLS[name].schema.model_fields), exclude_defaults=True
        )

    def decide(self, tools, steps):
        t = self.turn
        if t.profile and t.blocked_sources and t.collect_requested:
            choice = Direction(
                answer="、".join(t.unavailable)
                + "采集未启用。本轮没有向平台发送底图，也没有入库或生成套图。"
            )
        elif t.profile and t.blocked_sources:
            choice = Direction(
                answer="、".join(t.unavailable)
                + "检索未启用。本轮没有生成套图。可以更换检索来源，或说「不要搜索，直接制图」。"
            )
        elif (
            t.read_only
            and t.profile
            and not t.batch
            and not t.hits
            and not t.vector_pending
            and not t.sources
            and (t.study or t.require_search or not t.cfg.chat_model)
        ):
            choice = Direction(answer=t.summary())
        else:
            choice = self.choose(tools or [], steps)
        return choice
