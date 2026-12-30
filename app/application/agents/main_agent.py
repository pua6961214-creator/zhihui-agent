"""主 Agent 使用受限的 LangChain 工具，由 LangGraph 根据业务观察逐步调度。"""

from app.application.agents.graph import run_graph
from app.application.agents.orchestrator import Orchestrator
from app.application.agents.supervisor import OWNER
from app.application.harness import MAX_STEPS, execution
from app.application.harness.trace import stage
from app.application.prompts.registry import prompt
from app.application.tools.product_tools import ProductTools
from app.application.workflows.resume import restore_turn, save_turn
from app.domain.design.models import StudioError
from app.domain.session.chat import Direction


def run_agent(turn):
    with stage("mopian.agent", "agent"), execution(turn.cfg) as run:
        try:
            if turn.options.draft:
                from app.application.workflows.fulfillment import confirm

                return confirm(turn)
            command = turn.studio.memory.command(turn)
            if command is not None:
                return command
            return _reply(turn)
        finally:
            turn.trace.execution = run.audit()


def _reply(turn):
    registry = ProductTools(turn)
    director = Orchestrator(turn, registry)
    saved = restore_turn(registry, director)
    pending = None
    prompt("agent")

    def decide():
        nonlocal saved, pending
        if turn.final is not None:
            return None
        steps = len(turn.observations)
        if steps >= MAX_STEPS:
            raise StudioError("本轮工具调用已达上限。")
        with stage("agent.decide", step=steps + 1):
            if cp := registry.harness.checkpoints:
                cp.phase = f"decide/{steps}"
            choice = saved or director.decide(registry.toolkit.values(), steps)
        if isinstance(choice, Direction):
            turn.final = choice
            return None
        name, args = choice
        data = registry.validate(name, args)
        if cp and not saved:
            save_turn(registry, "下一步工具决策", choice)
        saved = None
        pending = name, data.model_dump(mode="json", exclude_unset=True)
        return OWNER.get(name, "fulfillment")

    def execute(role):
        nonlocal pending
        name, args = pending
        pending = None
        before = len(turn.observations)
        if OWNER.get(name, "fulfillment") != role:
            raise StudioError("当前角色没有此工具的权限。")
        registry.toolkit[name].invoke(args)
        if registry.failed:
            raise registry.failed
        if len(turn.observations) != before + 1:
            raise StudioError("工具未正常返回，已停止本轮操作。")

    run_graph(decide, execute)
    if turn.final is None:
        raise StudioError("主 Agent 未完成本轮操作，请重试。")
    return turn.final
