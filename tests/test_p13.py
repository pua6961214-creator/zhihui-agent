"""Exercise real SDK loops with deterministic HTTP tool responses. No external models."""

import json
from types import SimpleNamespace

import httpx
import pytest
from langchain_core.tools import StructuredTool
from langchain_core.utils.function_calling import convert_to_openai_tool
from langgraph.graph.state import CompiledStateGraph

from app.application.agents.graph import GRAPH
from app.application.agents.react import PROBES, RoleAgent
from app.application.agents.supervisor import OWNER
from app.application.harness import Harness
from app.application.prompts.registry import prompt
from app.application.tools.product_tools import ProductTools
from app.domain.design.models import Kind, StudioError
from app.domain.execution import Limits
from app.infrastructure.config import Settings
from app.infrastructure.llm.provider import ModelProvider


def mocked(limit=5, *, response="ok", requests=16):
    cfg = Settings(
        chat_model="mock-chat",
        chat_key="test-key",
        chat_url="https://mock.invalid/chat",
        native_tools=True,
        agent_decisions=limit,
        limits=Limits(requests=requests),
    )
    calls = []

    def reply(req):
        body = json.loads(req.content)
        calls.append(body)
        fn = body["tools"][0]["function"]
        props = fn["parameters"]["properties"]
        args = {k: v["enum"][-1] for k, v in props.items()}
        call = {
            "type": "function",
            "id": "c",
            "function": {"name": fn["name"], "arguments": json.dumps(args)},
        }
        if response == "injection":
            call["function"]["name"] = "generate_plate"
        elif response == "invalid":
            call["function"]["arguments"] = '{"shot":"other","variant":"free"}'
        elif response == "busy":
            return httpx.Response(429, json={"error": {"code": "1305"}})
        msg = {"tool_calls": [call] * (2 if response == "multiple" else 1)}
        return httpx.Response(
            200, json={"choices": [{"message": msg}], "usage": {"total_tokens": 14}}
        )

    run = Harness(cfg)
    run.supervisor.provider = ModelProvider(cfg, httpx.MockTransport(reply))
    return run, calls


def test_langchain_preserves_explicit_default(monkeypatch):
    registry = ProductTools(SimpleNamespace(cfg=None))
    monkeypatch.setattr(registry, "invoke", lambda name, fields: fields)
    tool = registry.toolkit["search_designs"]
    assert tool.invoke({}) == {}
    assert tool.invoke({"top_k": 4}) == {"top_k": 4}


def test_sdk_roles_and_declared_tools():
    team = Harness(None).supervisor

    def names(toolkit):
        return {convert_to_openai_tool(t)["function"]["name"] for t in toolkit}

    assert isinstance(GRAPH, CompiledStateGraph)
    assert set(PROBES) | {"decide", "fulfillment"} <= set(GRAPH.nodes)
    assert names(t.tool for t in team.tools.values()) == {"delegate_" + role for role in PROBES}
    agents = []
    for role, tool in team.tools.items():
        assert isinstance(tool.tool, StructuredTool) and isinstance(tool.agent, RoleAgent)
        agents.append(tool.agent)
        assert names(tool.agent.toolkit.values()) == {PROBES[role][0]} | {
            k for k, v in OWNER.items() if v == role
        }
    assert len({id(a.toolkit) for a in agents}) == 5
    assert len({id(a.lock) for a in agents}) == 5
    for agent in agents:
        with pytest.raises(StudioError, match="不一致"):
            agent.toolkit[agent.tools[0]].invoke({})
    assert len({prompt(a.prompt_key) for a in agents}) == 5


def apply(team, name="inspect_product", shot="", **facts):
    selected = []
    team.dispatch(
        (name, shot),
        lambda: {"候选图数": 3, "private": "not-to-share"},
        probe=lambda goal: facts,
        configure=selected.append,
    )
    assert len(selected) == 1
    return selected[0]


def sequence(team):
    apply(team, small=False)
    apply(team, "search_designs", thin=False)
    apply(team, "selling_copy", facts=3)
    frontier = [("compose_candidates", Kind.SCENE), ("compose_candidates", Kind.DETAIL)]

    def goal():
        if frontier:
            return team.mission(tuple(frontier), lead=Kind.SCENE)[1]

    def act(task, variant, policy, probe):
        team.execute(
            task,
            lambda: frontier.remove(task),
            ready=tuple(frontier),
            variant=variant,
            policy=policy,
            probe=probe,
        )
        return team.events[-1]

    team.cycle("visual", goal, act, lambda goal: {"strategy": "auto"})
    apply(team, "evaluate_layout", Kind.SCENE, reading=0.73)
    apply(team, "evaluate_layout", Kind.DETAIL, reading=0.95)


@pytest.mark.parametrize("limit", [0, 2, 5, 50])
def test_react_subagents_choose_options_and_replan(limit):
    run, calls = mocked(limit)
    sequence(run.supervisor)
    events = run.audit().delegations
    n = min(5, limit)
    assert len(calls) == run.audit().requests == n
    assert run.audit().tokens == 14 * n
    assert len(events) == 7 and len([e for e in events if e.policy == "model"]) == n
    assert [e.shot for e in events[3:5]] == (["detail", "scene"] if n >= 4 else ["scene", "detail"])
    assert [e.variant for e in events[:3]] == ["detailed", "wide", "设计叙事"][:n] + ["auto"] * max(
        0, 3 - n
    )
    assert events[-2].variant == ("strict" if n == 5 else "auto")
    assert events[-1].policy == "local" and events[-1].turn == 2
    assert {e.probe for e in events} == {p[0] for p in PROBES.values()}
    for body, role, call in zip(calls, list(PROBES)[:n], run.audit().calls, strict=True):
        assert call.agent == role and call.operation == "agent_decision"
        assert body["messages"][0]["content"] == prompt("role_" + role)
        brief = json.loads(body["messages"][1]["content"])
        assert "观察" in brief and not brief["本角色记录"]
        assert all(OWNER[f["function"]["name"]] == role for f in body["tools"])
        assert "not-to-share" not in str(body) and "test-key" not in str(body)
    assert all(t.agent.order is None for t in run.supervisor.tools.values())


@pytest.mark.parametrize("response", ["busy", "injection", "invalid", "multiple"])
def test_invalid_choices_fall_back_once_and_survive_resume(response):
    run, calls = mocked(response=response)
    assert apply(run.supervisor, small=False) == "auto"
    assert run.supervisor.events[-1].policy == "fallback"
    assert len(calls) == 1 and run.audit().images == 0
    restored, other = mocked()
    restored.restore(run.snapshot())
    assert apply(restored.supervisor, small=True) == "detailed"
    assert not other and restored.supervisor.events[-1].policy == "local"
    assert restored.audit().requests == 1
    assert not restored.supervisor.tools["visual"].agent.history


def test_no_optional_request_on_tight_budget_or_locked_action():
    run, calls = mocked(requests=3)
    assert apply(run.supervisor, "selling_copy") == "auto" and not calls
    run, calls = mocked()
    assert apply(run.supervisor, "search_designs", locked=True, thin=True) == "auto" and not calls
    with pytest.raises(StudioError, match="无权"):
        run.supervisor.provider.role_action("system", "brief", [])
    assert not calls


def test_no_tool_replay_on_error():
    run, calls = mocked()

    def failing():
        raise OSError("source read error")

    with pytest.raises(OSError, match="source read error"):
        run.supervisor.dispatch(("inspect_product", ""), failing, probe=lambda m: {"small": True})
    assert len(calls) == len(run.supervisor.events) == 1
    assert run.supervisor.events[-1].status == "failed"
    assert apply(run.supervisor, small=False) == "auto" and len(calls) == 1


@pytest.mark.parametrize(("value", "expected"), [("-1", 0), ("0", 0), ("3", 3), ("5", 5), ("8", 5)])
def test_settings_clamp_and_local_route(monkeypatch, tmp_path, value, expected):
    from app.infrastructure import config
    from app.infrastructure.llm.model_registry import ModelRegistry

    monkeypatch.setattr(config, "ROOT", tmp_path)
    monkeypatch.setenv("PYTHON_DOTENV_DISABLED", "1")
    monkeypatch.setenv("STUDIO_AGENT_DECISIONS", value)
    monkeypatch.setenv("STUDIO_CHAT_URL", "https://mock.invalid/chat")
    monkeypatch.setenv("STUDIO_CHAT_KEY", "test-key")
    monkeypatch.setenv("STUDIO_CHAT_MODEL", "chat")
    monkeypatch.setenv("STUDIO_CHAT_NATIVE_TOOLS", "1")
    (tmp_path / "configs").mkdir()
    (tmp_path / "configs/models.toml").write_text("models = []")
    cfg = Settings.load()
    reg = ModelRegistry(cfg)
    assert cfg.agent_decisions == expected
    assert reg.combine("chat", "local", "off").settings.agent_decisions == expected
    local = reg.combine("local", "local", "off").settings

    def reject(req):
        pytest.fail("unexpected model call")

    run = Harness(local)
    run.supervisor.provider = ModelProvider(local, httpx.MockTransport(reject))
    apply(run.supervisor, small=True)
    assert run.audit().requests == 0 and run.supervisor.events[-1].policy == "local"


def test_report_requires_role_prompts_probes_and_sequential_receipts():
    from copy import deepcopy

    from eval.p13_report import validate_react

    run, _ = mocked(0)
    for name, shot in (
        ("inspect_product", ""),
        ("search_designs", ""),
        ("selling_copy", ""),
        ("compose_candidates", Kind.FEATURE),
        ("evaluate_layout", Kind.FEATURE),
    ):
        apply(run.supervisor, name, shot)
    audit = run.audit().model_dump(mode="json")
    assert sum(validate_react(audit).values()) == 5
    for key, value in [
        ("probe", ""),
        ("probe", "measure_coverage"),
        ("policy", "model"),
        ("turn", 3),
    ]:
        altered = deepcopy(audit)
        altered["delegations"][0][key] = value
        with pytest.raises(ValueError):
            validate_react(altered)
    audit["prompts"].pop("role_quality")
    with pytest.raises(ValueError):
        validate_react(audit)
