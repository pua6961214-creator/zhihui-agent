"""真实 LangChain 工具调用与双库，电商页面使用内存 HTTP 替身。"""

import io
import json
import plistlib
from urllib.parse import unquote

import httpx
import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

from app.application.retrieval.library import VisualLibrary
from app.application.usecases.discovery import coverage, enough
from app.domain.catalog.catalog import FileRejected
from app.domain.retrieval.visual import Asset, Hit
from app.infrastructure.commerce.category_search import CategorySearch, search_links
from app.infrastructure.commerce.market_queue import MarketQueue
from app.infrastructure.config import MarketSettings, Settings
from app.infrastructure.embedding.visual_encoder import VisualEncoder
from app.infrastructure.llm.provider import ModelProvider
from app.infrastructure.vector.vector_index import SQLiteVectorIndex
from app.infrastructure.vision.local import LocalVision
from app.presentation.server import create_app

SITES = ("taobao", "jd", "amazon")
PAGES = {
    "taobao": "https://item.taobao.com/item.htm?id=123456",
    "jd": "https://item.jd.com/987654.html",
    "amazon": "https://www.amazon.com/dp/B012345678",
}
CDNS = ["img.alicdn.com", "img13.360buyimg.com", "m.media-amazon.com"]
LISTS = {
    "s.taobao.com": '<a href="//item.taobao.com/item.htm?id=123456&spm=tracker">水杯</a>',
    "search.jd.com": '<li data-sku="987654"></li>',
    "www.amazon.com": '<div data-component-type="s-search-result" data-asin="B012345678"></div>',
}


def pic(i=0, design=False):
    x = 90 + i * 20
    bg = ["#c4ccaa", "#eecca0", "#bddafa"][i] if design else "white"
    img = Image.new("RGB", (400, 400), bg)
    ImageDraw.Draw(img).rounded_rectangle(
        (x, 46, x + 170, 331), 24, fill=["#167162", "#136859", "#217370"][i]
    )
    return img


def encoded(image):
    buf = io.BytesIO()
    image.save(buf, "PNG")
    return buf.getvalue()


def page(i):
    host = CDNS[i]
    main = ["J_ImgBooth", "spec-img", "landingImage"][i]
    zone = ["J_DivItemDesc", "J-detail-content", "aplus"][i]
    return f'<title>随行杯 Cup</title><img id="{main}" src="https://{host}/main.png"><div id="{zone}"><img data-src="https://{host}/design.png"></div>'


class Sites:
    def __init__(self):
        self.requests = []
        self.blocked = set()

    def factory(self, data):
        return CategorySearch(
            data, transport=httpx.MockTransport(self.handle), pause=lambda _: None
        )

    def handle(self, r):
        assert r.method == "GET" and not r.content
        assert "authorization" not in r.headers and "cookie" not in r.headers
        u = r.url
        self.requests.append(str(u))
        assert not any(x in unquote(str(u)) for x in ("保密", "private", "secret", "tracker"))
        if u.path == "/robots.txt":
            return httpx.Response(
                200,
                text="User-agent: *\nDisallow: /"
                if u.host in self.blocked
                else "User-agent: *\nAllow: /",
            )
        if str(u) in PAGES.values():
            return httpx.Response(200, text=page(list(PAGES.values()).index(str(u))))
        if u.host in LISTS:
            assert list(u.params.values()) in (["随行杯"], ["travel mug"])
            return httpx.Response(200, text=LISTS[u.host])
        if u.host in CDNS:
            return httpx.Response(
                200, content=encoded(pic(CDNS.index(u.host), u.path == "/design.png"))
            )
        pytest.fail("访问了未授权的地址")


def config(data, **kw):
    return Settings(data=data, shopping=True, discovery=SITES, market_ingest=SITES, **kw)


def post(client, text, model="public", **extra):
    res = client.post(
        "/api/chat",
        data={"message": text, "model_id": model, **extra},
        files={"image": ("private.png", encoded(pic()), "image/png")},
    )
    assert res.status_code == 200, res.text
    return res.json()["turns"][-1]


def calls(turn):
    return [e["name"] for e in turn["run"]["events"] if e["type"] == "TOOL_CALL_START"]


def test_first_turn_ingests_and_renders_second_turn_is_offline(tmp_path):
    sites = Sites()
    cfg = config(
        tmp_path,
        markets=MarketSettings(amazon=True, scrapely_key="dummy"),
        chat_url="https://invalid.example",
        chat_model="unused",
        chat_key="secret",
    )
    index = SQLiteVectorIndex(tmp_path)
    library = VisualLibrary(index, VisualEncoder())
    with TestClient(
        create_app(cfg, discovery_factory=sites.factory, library=library, vision=LocalVision(None))
    ) as api:
        assert "public" in [r["id"] for r in api.get("/api/models").json()["models"]]
        turn = post(api, "给这款水杯做一套暖色商品图，保密")
        assert calls(turn) == [
            "inspect_product",
            "search_subjects",
            "search_designs",
            "search_products",
            "analyze_references",
            "create_product_set",
        ]
        job = turn["job"]
        assert job["state"] == "done" and len(job["plan"]["shots"]) == 4
        study = job["plan"]["references"]
        assert study["category"] == "随行杯" and study["status"] == "ready"
        assert len(study["platforms"]) == 3 and all(
            p["ingestion"]["design"] == 1 for p in study["platforms"]
        )
        assert index.counts() == {"subject": 3, "design": 3}
        assert MarketQueue(index).status()["origins"] == 6
        assert len([u for u in sites.requests if u.endswith(".png")]) == 6
        sites.requests.clear()
        turn = post(api, "水杯，先查双库，样本不足再搜索淘宝、京东和 Amazon 采集，先别出图")
        assert not turn["job"] and not sites.requests
        assert calls(turn) == [
            "inspect_product",
            "search_subjects",
            "search_designs",
            "analyze_references",
        ]
        assert {s["library"] for s in turn["run"]["report"]["samples"]} == {"subject", "design"}
        assert "跳过联网" in str(turn["run"]["events"])


def test_no_write_scope_and_no_network_controls(tmp_path):
    sites = Sites()
    with TestClient(
        create_app(config(tmp_path), discovery_factory=sites.factory, vision=LocalVision(None))
    ) as api:
        turn = post(api, "商品名是水杯，只搜索 Amazon 的同类商品，不要入库")
        assert {httpx.URL(u).host for u in sites.requests} == {"www.amazon.com", CDNS[2]}
        assert not turn["job"] and turn["run"]["report"]["platforms"][0]["ingestion"] is None
        assert not SQLiteVectorIndex(tmp_path).path.exists()
        sites.requests.clear()
        post(api, "水杯，只查本地双库")
        post(api, "水杯，只分析同类参考", "local")
        post(api, "水杯，只搜索同类参考", search="false")
        post(api, "水杯，离线生成套图")
        post(api, "水杯，不要搜索，直接制图")
        unknown = post(api, "只搜同类商品，先别出图")
        assert not sites.requests and unknown["run"]["report"]["status"] == "unknown"


def test_signal_from_subject_and_wrong_category_does_not_fill_gap(tmp_path):
    sites = Sites()
    lib = VisualLibrary(SQLiteVectorIndex(tmp_path), VisualEncoder())
    lib.add(Asset("subject", "original", "known", "随行杯", "杯子"), pic(), LocalVision(None))
    for i in range(2):
        lib.add(Asset("design", f"other{i}", "other", "背包", "背包"), pic(i, True), None)
    with TestClient(
        create_app(
            config(tmp_path), library=lib, discovery_factory=sites.factory, vision=LocalVision(None)
        )
    ) as api:
        turn = post(api, "只搜同类参考，不要入库")
        assert sites.requests and turn["run"]["report"]["category"] == "随行杯"
        assert all(s["title"] != "背包" for s in turn["run"]["report"]["samples"])
        assert lib.index.counts() == {"subject": 1, "design": 2}


def test_blocked_site_uses_authorized_archive_and_other_sites_continue(tmp_path):
    sites = Sites()
    sites.blocked.add("s.taobao.com")
    folder = tmp_path / "approved-pages" / "taobao" / "随行杯"
    folder.mkdir(parents=True)

    def part(url, mime, data):
        return {"WebResourceURL": url, "WebResourceMIMEType": mime, "WebResourceData": data}

    archive = {
        "WebMainResource": part(PAGES["taobao"], "text/html", page(0).encode()),
        "WebSubresources": [
            part(f"https://{CDNS[0]}/{name}.png", "image/png", encoded(pic(0, name == "design")))
            for name in ("main", "design")
        ],
    }
    (folder / "sample.webarchive").write_bytes(plistlib.dumps(archive))
    with TestClient(
        create_app(config(tmp_path), discovery_factory=sites.factory, vision=LocalVision(None))
    ) as api:
        turn = post(api, "水杯，只查同类商品参考")
        rows = turn["run"]["report"]["platforms"]
        assert "授权归档" in rows[0]["message"] and "站点规则" in rows[0]["message"]
        assert [p["candidates"] for p in rows] == [1, 1, 1]
        assert all(CDNS[0] not in u and "item.taobao.com" not in u for u in sites.requests)


def test_only_typed_category_queries_and_matching_product_pages(tmp_path):
    for site, link in PAGES.items():
        assert search_links(
            site, f'<a href="https://localhost/x"></a><a href="{link}"></a><a href="{link}"></a>'
        ) == [link]
    assert search_links("amazon", LISTS["s.taobao.com"]) == []
    with pytest.raises(FileRejected, match="access_challenge"):
        search_links("amazon", "<title>Robot Check</title>")

    def respond(r):
        if r.url.path == "/robots.txt":
            return httpx.Response(404)
        if r.url.path == "/s":
            return httpx.Response(200, text=LISTS["www.amazon.com"])
        return httpx.Response(200, text=page(2).replace("随行杯 Cup", "双肩背包"))

    reader = CategorySearch(tmp_path, transport=httpx.MockTransport(respond), pause=lambda _: None)
    assert not reader.find("amazon", "随行杯").offers
    assert reader.find("amazon", "private").reason == "unknown"
    reader.close()


def test_native_agent_uses_local_first_and_limits_model_context(tmp_path):
    sites = Sites()
    cfg = config(
        tmp_path,
        chat_url="https://planner.example/v1",
        chat_model="planner",
        chat_key="secret",
        native_tools=True,
    )
    decisions = []

    def plan(req):
        body = json.loads(req.content)
        names = [t["function"]["name"] for t in body["tools"]]
        decisions.append(names)
        assert "item.jd.com" not in str(body) and "private.png" not in str(body)
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "tool_calls": [
                                {
                                    "id": "ok",
                                    "type": "function",
                                    "function": {"name": "create_product_set", "arguments": "{}"},
                                }
                            ]
                        }
                    }
                ]
            },
        )

    with TestClient(
        create_app(
            cfg,
            discovery_factory=sites.factory,
            vision=LocalVision(None),
            provider=ModelProvider(cfg, transport=httpx.MockTransport(plan)),
        )
    ) as api:
        turn = post(api, "给这款水杯做一套图", "auto")
        assert decisions == [["create_product_set"]]
        assert calls(turn)[-3:] == ["search_products", "analyze_references", "create_product_set"]

        sites.requests.clear()
        decisions.clear()
        response = api.post(
            "/api/chat",
            data={
                "message": "参考京东，给这款水杯做一套图",
                "chat_model_id": "chat",
                "image_model_id": "local",
                "search_mode": "off",
            },
            files={"image": ("private.png", encoded(pic()), "image/png")},
        )
        assert response.status_code == 200
        assert calls(response.json()["turns"][-1]) == ["inspect_product", "create_product_set"]
        assert decisions == [["create_product_set"]] and not sites.requests


def test_demo_and_repeat_hits_do_not_hide_shortage():
    def hit(space, ident, product, demo=False):
        return Hit(Asset(space, ident, product, "随行杯", "杯子", demo), 0.95, b"", "v1")

    hits = [
        hit("subject", "a", "p1"),
        hit("subject", "b", "p1"),
        hit("subject", "c", "other", True),
        hit("design", "x", "p2"),
        hit("design", "y", "p2"),
    ]
    assert coverage(hits, "随行杯") == (1, 2) and not enough(hits, "随行杯")
    assert enough([*hits, hit("subject", "d", "p3")], "随行杯")


def test_split_search_modes_drive_agent_and_direct_jobs(tmp_path):
    """在同一份双库上比较四个检索范围，命中充足时仍可强制查线上。"""
    import time

    sites = Sites()
    cfg = config(tmp_path, semantic_search=False)
    upload = {"image": ("sample.png", encoded(pic()), "image/png")}
    options = {"chat_model_id": "local", "image_model_id": "local"}
    with TestClient(
        create_app(cfg, discovery_factory=sites.factory, vision=LocalVision(None))
    ) as api:

        def lookup(mode, prompt="为水杯搜索参考图，先别出图"):
            sites.requests.clear()
            reply = api.post(
                "/api/chat",
                data={**options, "message": prompt, "search_mode": mode},
                files=upload,
            )
            assert reply.status_code == 200, reply.text
            return reply.json()["turns"][-1]

        local = ["inspect_product", "search_subjects", "search_designs"]
        assert calls(lookup("local")) == local
        assert not sites.requests
        assert calls(lookup("auto")) == local + ["search_products", "analyze_references"]
        assert sites.requests
        assert calls(lookup("auto")) == local + ["analyze_references"]
        assert not sites.requests
        assert calls(lookup("web")) == ["inspect_product", "search_products", "analyze_references"]
        assert sites.requests
        assert calls(lookup("off", "给这款水杯做一套图")) == [
            "inspect_product",
            "create_product_set",
        ]
        assert not sites.requests
        assert calls(lookup("web", "水杯，别联网，只查本地双库，先别出图")) == local + [
            "analyze_references"
        ]
        assert not sites.requests
        response = api.post(
            "/api/jobs", data={**options, "search_mode": "local", "name": "水杯"}, files=upload
        )
        assert response.status_code == 202
        for _ in range(200):
            job = api.get("/api/jobs/" + response.json()["id"]).json()
            if job["state"] in ("done", "failed"):
                break
            time.sleep(0.05)
        assert job["state"] == "done", job
        assert job["plan"]["references"]["status"] == "ready"
        assert not sites.requests
