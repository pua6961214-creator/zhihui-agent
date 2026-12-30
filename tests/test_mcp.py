"""用真实 MCP 客户端连接 stdio 子进程。所有商品、索引和任务都在临时目录中。"""

import asyncio
import base64
from io import BytesIO

from PIL import Image

from app.application.retrieval.library import VisualLibrary
from app.domain.design.models import SIZE, Brief, Copy, DesignPlan, Kind, Shot
from app.domain.retrieval.visual import Asset
from app.infrastructure.embedding.visual_encoder import VisualEncoder
from app.infrastructure.persistence.storage import JobStore
from app.infrastructure.vector.vector_index import SQLiteVectorIndex
from app.infrastructure.vision.local import LocalVision
from scripts.demo_catalog import encoded, fixture
from scripts.mcp_client import analyze, connect

DONE, RUNNING = "a" * 32, "b" * 32


def test_mcp_local_tools_and_read_only_review(tmp_path):
    photo = fixture("bottle", 0)
    args = {"image_base64": base64.b64encode(encoded(photo)).decode(), "name": "水瓶"}
    vision = LocalVision(None)
    library = VisualLibrary(SQLiteVectorIndex(tmp_path), VisualEncoder())
    for space in ("subject", "design"):
        for i in range(2):
            asset = Asset(space, f"{space}-{i}", f"p{i}", "水瓶", "通勤水瓶")
            library.add(asset, fixture("bottle", i), vision)

    store = JobStore(tmp_path)
    store.create(RUNNING)
    store.update(RUNNING, "running", 30, "正在制作")
    store.create(DONE)
    profile, _ = vision.analyze(tmp_path / "input.png", photo.convert("RGBA"), "水瓶")
    shots = [Shot(kind=k, label=k.value) for k in Kind]
    shots[0].text = Copy(headline="全网第一")
    plan = DesignPlan(brief=Brief(name="水瓶"), profile=profile, shots=shots, background="本地")
    for kind in Kind:
        photo.resize((SIZE, SIZE)).save(store.workdir(DONE) / f"{kind}.jpg")
    store.update(DONE, "done", 100, "完成", plan)
    before = {f: f.read_bytes() for f in tmp_path.rglob("*") if f.is_file()}

    async def exercise():
        async with connect(tmp_path) as c:
            tools = (await c.list_tools()).tools
            assert {t.name for t in tools} == {
                "inspect_product",
                "search_references",
                "evaluate_design",
            }
            assert all(t.annotations.read_only_hint for t in tools)

            results = await analyze(c, encoded(photo), "水瓶", DONE)
            assert list(results) == ["inspect_product", "search_references", "evaluate_design"]
            profile = results["inspect_product"]
            assert profile["name"] == "水瓶" and profile["original_size"] == list(photo.size)
            assert profile["source_bounds"] and profile["color"]

            preview = await c.call_tool("inspect_product", {**args, "include_cutout": True})
            assert preview.structured_content == profile
            assert preview.content[1].mime_type == "image/png"
            with Image.open(BytesIO(base64.b64decode(preview.content[1].data))) as cutout:
                assert cutout.mode == "RGBA" and max(cutout.size) <= 512
                assert cutout.getchannel("A").getextrema() == (0, 255)

            found = await c.call_tool("search_references", {**args, "top_k": 1})
            assert not found.is_error
            for space in ("subject", "design"):
                (item,) = found.structured_content[space]
                assert set(item) == {"asset_id", "title", "category", "score", "demo"}
                assert item["asset_id"] == f"{space}-0" and item["score"] > 0.95
                assert item["category"] == "水瓶" and item["title"] == "通勤水瓶"

            reviewed = results["evaluate_design"]
            assert "set.repeated" in reviewed["flags"]
            assert "scene.claim" in reviewed["layout_flags"]
            assert (await c.call_tool("evaluate_design", {"job_id": RUNNING})).is_error

    asyncio.run(exercise())
    assert store.get(RUNNING)["state"] == "running"
    assert {f: f.read_bytes() for f in tmp_path.rglob("*") if f.is_file()} == before


def test_mcp_rejects_invalid_requests_and_keeps_session_usable(tmp_path):
    photo = base64.b64encode(encoded(fixture("bottle", 1))).decode()

    async def exercise():
        async with connect(tmp_path) as c:
            for tool, args in (
                ("inspect_product", {"image_base64": "%%%"}),
                ("inspect_product", {"image_base64": "YWJj"}),
                ("search_references", {"image_base64": photo, "top_k": 7}),
                ("search_references", {"image_base64": photo, "style": "unknown"}),
                ("evaluate_design", {"job_id": "../invalid"}),
                ("evaluate_design", {"job_id": DONE}),
            ):
                rejected = await c.call_tool(tool, args)
                assert rejected.is_error and not rejected.structured_content
            empty = await c.call_tool("search_references", {"image_base64": photo})
            assert not empty.is_error
            assert empty.structured_content["subject"] == empty.structured_content["design"] == []

    asyncio.run(exercise())
    assert not list(tmp_path.iterdir())
