"""一张串行图驱动对话和镜头制作。模型、文件、预算只存在于本轮运行上下文。"""

from collections.abc import Callable
from dataclasses import dataclass
from typing import TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime

from app.domain.design.models import StudioError

from .specialists import TEAM


class State(TypedDict):
    node: str
    steps: int


@dataclass(frozen=True)
class Session:
    decide: Callable[[], str | None]
    execute: Callable[[str], None]


def decide(state: State, runtime: Runtime[Session]):
    return {"node": runtime.context.decide() or END}


def handler(name):
    def execute(state: State, runtime: Runtime[Session]):
        if state["node"] != name:
            raise StudioError("当前操作与已授权步骤不一致。")
        runtime.context.execute(name)
        return {"steps": state["steps"] + 1}

    return execute


def build_graph():
    graph = StateGraph(State, context_schema=Session)
    graph.add_node("decide", decide)
    graph.add_edge(START, "decide")
    nodes = [role.role for role in TEAM] + ["fulfillment"]
    for name in nodes:
        graph.add_node(name, handler(name))
        graph.add_edge(name, "decide")
    graph.add_conditional_edges("decide", lambda state: state["node"], [*nodes, END])
    return graph.compile(name="mopian")


GRAPH = build_graph()


def run_graph(decision, execute):
    # 每次决策后只运行一个角色，再根据真实回执重新选择。业务断点由队列统一保存。
    return GRAPH.invoke(
        {"node": START, "steps": 0},
        context=Session(decision, execute),
        config={"recursion_limit": 48},
    )
