"""Per-run Supervisor. A worker is a typed tool with a private session, never a Turn."""

import tomllib
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from time import monotonic
from types import MappingProxyType

from langchain_core.runnables import RunnableLambda

from app.application.harness.trace import stage
from app.application.prompts.registry import prompt
from app.domain.design.models import Kind, StudioError
from app.domain.execution import AgentQuota, AgentUsage, Delegation

from .react import Args, Order, SubAgentTool
from .specialists import TEAM, Choice, Mission, Task


def load_limits(path):
    data = tomllib.loads(path.read_text("utf-8"))
    if set(data) != {agent.role for agent in TEAM}:
        raise ValueError("子 Agent 预算清单与注册表不一致")
    limits = {role: AgentQuota.model_validate(row) for role, row in data.items()}
    if any(q.images for role, q in limits.items() if role != "visual"):
        raise ValueError("只有视觉设计可以分配生图额度")
    return MappingProxyType(limits)


LIMITS = load_limits(Path(__file__).resolve().parents[3] / "configs/agents.toml")
OWNER = MappingProxyType({name: cls.role for cls in TEAM for name in cls.tools})
if len(OWNER) != sum(len(cls.tools) for cls in TEAM):
    raise ValueError("同一工具不能授权给多个角色")


_deciding = ContextVar("planning_agent", default=None)


class Supervisor:
    def __init__(self, run):
        self.run = run
        self.tools = MappingProxyType({cls.role: SubAgentTool(cls()) for cls in TEAM})
        self.events = []
        self.provider = None
        run.budget.agents = {role: AgentUsage(limits=q) for role, q in LIMITS.items()}

    def restore(self, state):
        # Only primitive counters and validated outcomes survive a process boundary.
        # A new deployment may tighten a limit but must never grow a saved allowance.
        meters = {role: AgentUsage(limits=q) for role, q in LIMITS.items()}
        for role, raw in state.get("agents", {}).items():
            meter = AgentUsage.model_validate(raw)
            meter.limits = AgentQuota(
                **{
                    key: min(value, getattr(LIMITS[role], key))
                    for key, value in meter.limits.model_dump().items()
                }
            )
            meters[role] = meter
        self.run.budget.agents = meters
        self.events = []
        for tool in self.tools.values():
            tool.agent.history = ()
        for raw in state.get("delegations", []):
            self._observe(Delegation.model_validate(raw))

    def _observe(self, event):
        self.tools[event.agent].agent.remember(event)
        self.events.append(event)

    @contextmanager
    def authorize(self, operation):
        actor = self.run.budget.actor
        if operation == "agent_decision":
            if _deciding.get() != (self, actor):
                self.run.reject("agent_operation", "当前子 Agent 无权发起额外决策。")
        elif actor != "supervisor" and operation not in self.tools[actor].agent.operations:
            self.run.reject("agent_operation", "当前子 Agent 无权使用此模型操作。")
        yield

    def mission(self, ready: tuple[Task, ...], *, lead="", fixes=(), thin=False):
        if not ready or any(t[0] not in OWNER or (t[1] and t[1] not in Kind) for t in ready):
            self.run.reject("agent_unknown", "任务图包含未知工具或目标。")
        # Immediately inspect a finished shot. Never put any other role's tools in the brief.
        role = next(
            (OWNER[name] for name, _ in ready if name == "evaluate_layout"), OWNER[ready[0][0]]
        )
        options = tuple(t for t in ready if OWNER[t[0]] == role)
        goal = Mission(
            options,
            lead if role == "visual" else "",
            tuple(fixes) if role == "visual" else (),
            thin if role == "retrieval" else False,
        )
        return role, goal

    def propose(self, ready, **options):
        role, goal = self.mission(ready, **options)
        options = goal.ready
        choice = self.tools[role].propose(goal)
        if not isinstance(choice, Choice) or choice.task not in options:
            self.run.reject("agent_scope", "子 Agent 选择了未授权或尚未就绪的任务。")
        return choice

    def execute(
        self, task: Task, invoke, *, ready, feedback=None, variant="auto", policy="local", probe=""
    ):
        """Only the broker owns the closure with the file, settings and validated parameters."""
        name, shot = task
        if task not in ready or name not in OWNER:
            self.run.reject("agent_prerequisite", "任务未就绪，已停止执行。")
        role = OWNER[name]
        issued = False
        output = receipt = None
        start = monotonic()

        def event(status, count=0):
            return Delegation(
                agent=role,
                tool=name,
                shot=shot,
                status=status,
                count=count,
                policy=policy,
                variant=variant,
                probe=probe,
                turn=self.run.budget.agents[role].steps,
                elapsed_ms=round((monotonic() - start) * 1000),
            )

        def use(request):
            nonlocal issued, output, receipt
            if issued or request != task or self.run.budget.actor != role:
                self.run.reject("agent_capability", "越权、重复或过期的工具委派。")
            issued = True
            output = invoke()
            if name.startswith("search_") or name == "analyze_references":
                count = output["入选图数" if name == "analyze_references" else "候选图数"]
                receipt = event("done" if count else "empty", count)
            else:
                receipt = event("repair" if feedback and feedback() else "done")
            return receipt

        with (
            self.run.budget.delegate(role),
            stage("agent." + role, "agent", agent=role, tool=name, shot=str(shot)),
        ):
            try:
                result = self.tools[role].agent.execute(task, use)
                if receipt is None or result is not receipt:
                    self.run.reject("agent_receipt", "子 Agent 没有返回本次委派的真实回执。")
            except BaseException:
                self._observe(event("failed"))
                raise
            finally:
                issued = True
            self.events.append(receipt)
            return output

    def perform(self, name, func, *args, shot_id="", **kwargs):
        return self.dispatch((name, shot_id), lambda: func(*args, **kwargs))

    def _decision(self, agent, goal, choices, facts):
        provider = self.provider
        cfg = getattr(provider, "cfg", None)
        limit = min(5, getattr(cfg, "agent_decisions", 0))
        budget = self.run.budget
        if (
            not limit
            or not cfg.chat_model
            or not cfg.native_tools
            or not hasattr(provider, "role_action")
            or len(choices) < 2
        ):
            return None, "local"
        meter = budget.agents[agent.role]
        if (
            meter.requests + 1 >= meter.limits.requests
            or budget.requests + 3 >= budget.limits.requests
            or budget.tokens + 8500 > budget.limits.tokens
            or not budget.claim_decision(agent.role, limit)
        ):
            return None, "local"
        schemas = []
        for name in dict.fromkeys(t[0] for t in choices):
            options = [c for c in choices if c[0] == name]
            props = {
                "shot": {"type": "string", "enum": list(dict.fromkeys(x[1] for x in options))},
                "variant": {"type": "string", "enum": list(dict.fromkeys(x[2] for x in options))},
            }
            schemas.append(
                {
                    "type": "function",
                    "function": {
                        "name": name,
                        "description": agent.label + " · " + name,
                        "parameters": {
                            "type": "object",
                            "properties": props,
                            "additionalProperties": False,
                            "required": ["shot", "variant"],
                        },
                    },
                }
            )
        token = _deciding.set((self, agent.role))
        cp = self.run.checkpoints
        previous_phase = cp.phase if cp else None
        if cp:
            cp.phase = f"role/{agent.role}/{meter.steps}"
        try:
            with budget.delegate(agent.role, planning=True), stage("agent.decide." + agent.role):
                brief = agent.brief(goal, facts)
                model = RunnableLambda(
                    lambda system: provider.role_action(system, brief, schemas), name="role_action"
                )
                reply = model.invoke(prompt(agent.prompt_key))
            if isinstance(reply, tuple) and len(reply) == 2:
                args = Args.model_validate(reply[1])
                chosen = (reply[0], args.shot, args.variant)
                if chosen in choices:
                    return next(c for c in choices if c == chosen), "model"
        except (StudioError, ValueError, OSError):
            budget.check_time()
        finally:
            if cp:
                cp.phase = previous_phase
            _deciding.reset(token)
        self.run.record("agent_fallback", agent.label + "决策不可用，按已核验条件继续")
        return None, "fallback"

    def cycle(self, role, goal, act, probe=None):
        if self.run.budget.actor != "supervisor":
            self.run.reject("agent_capability", "不允许嵌套委派。")
        worker = self.tools[role]
        with self.run.bind(), stage("delegate." + role, "agent", agent=role):
            prompt(worker.agent.prompt_key)
            worker.run(Order(goal, act, self._decision, probe))

    def dispatch(
        self, task: Task, invoke, *, ready=None, feedback=None, probe=None, configure=None
    ):
        if ready is not None and task not in ready:
            self.run.reject("agent_prerequisite", "任务未就绪，已停止执行。")
        role, mission = self.mission((task,))
        output = []

        def act(selected, variant, policy, evidence):
            if output or selected != task:
                self.run.reject("agent_capability", "工具超出当前任务。")

            def perform():
                if configure:
                    configure(variant)
                return invoke()

            output.append(
                self.execute(
                    task,
                    perform,
                    ready=mission.ready,
                    feedback=feedback,
                    policy=policy,
                    variant=variant,
                    probe=evidence,
                )
            )
            return self.tools[role].agent.history[-1]

        self.cycle(role, lambda: None if output else mission, act, probe)
        return output[0]
