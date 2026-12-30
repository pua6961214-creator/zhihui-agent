"""LangChain 角色工具。每个委派只允许在服务端给出的动作和参数中选择。"""

import json
from collections.abc import Callable
from dataclasses import dataclass
from threading import Lock

from langchain.tools import tool
from pydantic import BaseModel, ConfigDict

from app.domain.design.models import StudioError


class Empty(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Args(Empty):
    shot: str = ""
    variant: str = "auto"


PROBES = {
    "product": ("measure_source", "读取原片尺寸和清晰度指标"),
    "retrieval": ("measure_coverage", "查看同类商品召回覆盖"),
    "marketing": ("compare_evidence", "检查文案依据与已指定偏好"),
    "visual": ("read_composition", "查看优先画面、构图策略和返工目标"),
    "quality": ("measure_legibility", "核对阅读与构图质量指标"),
}
VARIANTS = {
    "inspect_product": ("detailed",),
    "search_designs": ("wide",),
    "selling_copy": ("产品说明", "日常对话", "设计叙事"),
    "evaluate_layout": ("strict",),
}


@dataclass
class Order:
    goal: Callable
    act: Callable
    decide: Callable
    probe: Callable | None = None
    pending: tuple | None = None
    observation: dict | None = None
    count: int = 0
    entered: bool = False

    def choices(self, goal):
        for name, shot in goal.ready:
            yield name, shot, "auto"
            if self.observation is not None and not self.observation.get("locked"):
                for variant in VARIANTS.get(name, ()):
                    yield name, shot, variant


class RoleAgent:
    """每轮独立的工具、授权和短期回执。模型只能观察投影后的事实。"""

    def __init__(self):
        self.prompt_key = "role_" + self.role
        self.history = ()
        self.order = None
        self.lock = Lock()
        self.toolkit = {name: self.bind_tool(name) for name in self.tools}
        name, description = PROBES[self.role]
        self.toolkit[name] = self.bind_tool(name, description, probe=True)

    def bind_tool(self, name, description="", *, probe=False):
        @tool(
            name,
            description=description or self.label + " · " + name,
            args_schema=Empty if probe else Args,
        )
        def execute(shot="", variant="auto"):
            order = self.order
            if not order or not order.pending or order.pending[:3] != (name, shot, variant):
                raise StudioError("工具请求与本次决策不一致。")
            _, shot, variant, policy = order.pending
            order.pending = None
            goal = order.goal()
            if not goal:
                raise StudioError("角色的工具授权已过期。")
            if probe:
                if not order.probe or order.observation is not None:
                    raise StudioError("重复或未授权的取证。")
                order.observation = order.probe(goal)
                return order.observation
            if (name, shot, variant) not in set(order.choices(goal)):
                raise StudioError("角色的工具授权已过期。")
            evidence = PROBES[self.role][0] if order.observation is not None else ""
            order.observation = None
            event = order.act((name, shot), variant, policy, evidence)
            order.count += 1
            return {"status": event.status, "count": event.count, "shot": event.shot}

        return execute

    def solve(self):
        order = self.order
        if not order or order.entered:
            raise StudioError("重复或未授权的委派。")
        order.entered = True
        for _ in range(32):
            goal = order.goal()
            if not goal:
                if not order.count or order.pending or order.observation is not None:
                    raise StudioError("角色未交回完整的工具结果。")
                return {"completed": order.count}
            choice = self.decide(goal)
            if choice.task not in goal.ready or choice.task[0] not in self.tools:
                raise StudioError("角色提出了未授权的操作。")
            name, shot = choice.task
            variant, policy = "auto", "local"
            if order.probe and name in (*VARIANTS, "compose_candidates"):
                probe = PROBES[self.role][0]
                order.pending = (probe, "", "auto", policy)
                facts = self.toolkit[probe].invoke({})
                choices = list(order.choices(goal))
                if name == "inspect_product" and facts.get("small"):
                    variant = "detailed"
                if name == "search_designs" and facts.get("thin") and not facts.get("locked"):
                    variant = "wide"
                decision, policy = order.decide(self, goal, choices, facts)
                if decision:
                    name, shot, variant = decision
                if (name, shot, variant) not in choices:
                    raise StudioError("角色参数超出允许范围。")
            order.pending = (name, shot, variant, policy)
            self.toolkit[name].invoke({"shot": str(shot), "variant": variant})
            if order.pending:
                raise StudioError("角色工具未执行，不允许重复请求。")
        raise StudioError("角色工具调用已达上限。")

    def brief(self, goal, facts=None):
        return json.dumps(
            {
                "可用动作": goal.ready,
                "首选画面": goal.lead,
                "待重排": goal.fixes,
                "观察": facts or {},
                "本角色记录": [
                    [h.tool, h.shot, h.status, h.count, h.variant] for h in self.history
                ],
            },
            ensure_ascii=False,
            sort_keys=True,
        )


class SubAgentTool:
    def __init__(self, agent):
        self.agent = agent
        self.tool = tool("delegate_" + agent.role, description=agent.label, args_schema=Empty)(
            agent.solve
        )

    def propose(self, mission):
        if not mission.ready or any(t[0] not in self.agent.tools for t in mission.ready):
            raise StudioError("超出子 Agent 的工具权限。")
        return self.agent.decide(mission)

    def run(self, order):
        with self.agent.lock:
            self.agent.order = order
            try:
                receipt = self.tool.invoke({})
                if not order.entered or not order.count or receipt != {"completed": order.count}:
                    raise StudioError("子 Agent 未执行。")
            finally:
                self.agent.order = None
