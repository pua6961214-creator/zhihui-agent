"""检查内层依赖、HTTP 契约、应用隔离及旧数据兼容性。"""

import ast
import os
from importlib.util import resolve_name
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.composition import Studio
from app.infrastructure.config import Settings
from app.infrastructure.embedding.design_embedding import DesignEncoder
from app.infrastructure.observability.tracing import TraceConfig
from app.presentation.routers import assets, drafts, jobs, memory, runs, system, threads
from app.presentation.server import create_app

ROOT = Path(__file__).resolve().parents[1]
LAYERS = {
    "domain": {"domain"},
    "application": {"application", "domain"},
    "infrastructure": {"infrastructure", "application", "domain"},
    "presentation": {"presentation", "application", "domain", "composition"},
}
DRIVERS = {"fastapi", "starlette", "sqlite3", "redis", "pymysql", "httpx", "onnxruntime"}


def imports(path):
    package = ".".join(path.parent.relative_to(ROOT).parts)
    for node in ast.walk(ast.parse(path.read_text("utf-8"))):
        if isinstance(node, ast.Import):
            for name in node.names:
                yield node.lineno, name.name
        elif isinstance(node, ast.ImportFrom):
            source = resolve_name("." * node.level + (node.module or ""), package)
            for name in node.names:
                yield node.lineno, f"{source}.{name.name}"


@pytest.mark.parametrize("layer", LAYERS)
def test_dependency_direction(layer):
    errors = []
    for file in (ROOT / "app" / layer).rglob("*.py"):
        allowed = LAYERS[layer]
        if file == ROOT / "app/presentation/server.py":
            allowed = allowed | {"infrastructure"}
        for line, target in imports(file):
            top, _, rest = target.partition(".")
            if (
                (top == "app" and rest.split(".")[0] not in allowed)
                or (layer in {"domain", "application"} and top in DRIVERS)
                or (file.parent.name == "routers" and target.startswith("app.composition."))
            ):
                errors.append(f"{file.relative_to(ROOT)}:{line} -> {target}")
    assert not errors, errors


def test_http_contract():
    expected = {
        "/api/queue": {"get"},
        "/api/models": {"get"},
        "/api/model-options": {"get"},
        "/api/memory": {"get", "put", "delete"},
        "/api/memory/feedback": {"post"},
        "/api/threads": {"get"},
        "/api/threads/{thread}": {"get", "delete"},
        "/api/threads/{thread}/turns/{seq}/preview": {"get"},
        "/api/runs": {"post"},
        "/api/drafts/{draft_id}": {"patch", "delete"},
        "/api/drafts/{draft_id}/preview": {"get"},
        "/api/drafts/{draft_id}/confirm": {"post"},
        "/api/chat": {"post"},
        "/api/runs/{run_id}/events": {"get"},
        "/api/runs/{run_id}/references/{index}": {"get"},
        "/api/styles/{style}": {"get"},
        "/api/sample": {"get"},
        "/api/jobs": {"post", "get"},
        "/api/jobs/{job_id}": {"get"},
        "/api/jobs/{job_id}/files/{file}": {"get"},
        "/api/jobs/{job_id}/takes/{index}": {"get"},
        "/api/jobs/{job_id}/shots/{kind}": {"patch"},
        "/api/jobs/{job_id}/download": {"get"},
    }
    schema = create_app(Settings()).openapi()
    assert {path: set(ops) for path, ops in schema["paths"].items()} == expected
    routes = [
        (method, route.path)
        for module in (system, memory, threads, runs, drafts, assets, jobs)
        for route in module.router.routes
        for method in route.methods
    ]
    assert len(routes) == len(set(routes)) == 29
    assert ("GET", "/api/config") in routes
    common = {
        "chat_model_id",
        "image_model_id",
        "search_mode",
        "model_id",
        "search",
        "image",
        "master",
        "loose",
        "detail",
        "side",
        "back",
        "view_job",
        "style",
    }
    for path in ("/api/runs", "/api/chat", "/api/jobs"):
        method = schema["paths"][path]["post"]
        assert ("200" if path == "/api/chat" else "202") in method["responses"]
        body = method["requestBody"]["content"]["multipart/form-data"]["schema"]
        form = schema["components"]["schemas"][body["$ref"].split("/")[-1]]
        extra = (
            {"name", "selling_points"}
            if path == "/api/jobs"
            else {"thread", "message", "creation_mode", "planning_mode"}
        )
        assert set(form["properties"]) == common | extra
        assert "master" not in form.get("required", [])


def test_studio_scope_and_storage_contract(tmp_path, monkeypatch):
    monkeypatch.setattr(Studio, "prepare_demo", lambda self: None)
    left = create_app(Settings(data=tmp_path / "left", vector_search=False))
    right = create_app(Settings(data=tmp_path / "right", vector_search=False))
    with TestClient(left) as a, TestClient(right) as b:
        studio = left.state.studio
        assert studio is not right.state.studio
        assert a.get("/api/config").json() == a.get("/api/models").json()
        assert a.get("/api/jobs/demo/download").status_code == 404
        assert a.patch("/api/jobs/demo/shots/scene", json={"headline": "示例"}).status_code == 409
        studio.store.create("isolated")
        assert a.get("/api/jobs/isolated").status_code == 200
        assert b.get("/api/jobs/isolated").status_code == 404
        with studio.store.session() as db:
            tables = {
                row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
            }
            assert tables == {
                "jobs",
                "turns",
                "turn_previews",
                "detached_jobs",
                "runs",
                "queue_tasks",
                "queue_inputs",
                "queue_calls",
                "queue_checkpoints",
                "queue_artifacts",
                "design_drafts",
                "studio_files",
            }
            assert db.execute("SELECT * FROM standalone_jobs LIMIT 0").description
            columns = [row[1] for row in db.execute("PRAGMA table_info(turn_previews)")]
            assert columns == ["turn_seq", "preview", "thumbnail"]
        expected = None if os.getenv("STUDIO_DESIGN_SEMANTIC") == "0" else DesignEncoder
        assert studio.workflow.agent.design_library().encoder_factory is expected


def test_legacy_worker_config_symbol():
    from app.infrastructure.tracing import TraceConfig as LegacyTraceConfig

    assert LegacyTraceConfig is TraceConfig
