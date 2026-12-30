"""运行真实的 LangGraph 循环，使用确定的 HTTP 响应，不调用外部服务。"""

import io
import json
import time

import httpx
import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

from app.application.retrieval.research import Candidates
from app.domain.retrieval.references import Study
from app.infrastructure.config import Settings
from app.infrastructure.llm.provider import ModelProvider
from app.infrastructure.vision.local import LocalVision
from app.presentation.server import create_app


def tool(name, **arguments):
    return {
        "id": "call_0",
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(arguments, ensure_ascii=False)},
    }


def attachment():
    photo = Image.new("RGBA", (480, 600))
    ImageDraw.Draw(photo).rectangle((60, 30, 420, 570), fill="#4f938b")
    buf = io.BytesIO()
    photo.save(buf, "PNG")
    return {"image": ("private.png", buf.getvalue(), "image/png")}


def wait_job(client, turn):
    for _ in range(160):
        result = client.get("/api/jobs/" + turn["job"]["id"]).json()
        if result["state"] == "done":
            return result["plan"]
        assert result["state"] != "failed", result
        time.sleep(0.05)
    pytest.fail("制图超时")


@pytest.fixture
def studio(tmp_path):
    calls, searches, answers = [], [], []
    cfg = Settings(
        data=tmp_path,
        shopping=True,
        native_tools=True,
        chat_url="https://model.example/chat",
        chat_model="backend-model",
        chat_key="private-key",
        chat_name="设计助手",
    )

    def reply(req):
        assert req.headers["authorization"] == "Bearer private-key"
        body = json.loads(req.content)
        assert body["model"] == "backend-model"
        assert not any(
            v in str(body) for v in ["private.png", "base64", "private-key", "model.example"]
        )
        calls.append(body)
        return httpx.Response(200, json={"choices": [{"message": answers.pop(0)}]})

    class Search:
        def retrieve(self, profile, subject, *, market):
            searches.append(profile.name)
            return Candidates("随行杯", count=1, gallery=[("sample", "image", "展示图")])

        def analyze(self, batch, subject, folder, step):
            return Study(status="empty")

    with TestClient(
        create_app(
            cfg,
            vision=LocalVision(None),
            research=Search(),
            provider=ModelProvider(cfg, transport=httpx.MockTransport(reply)),
        )
    ) as api:
        yield api, calls, searches, answers


def names(body):
    return {t["function"]["name"] for t in body.get("tools", [])}


def test_image_alone_completes_despite_greeting(studio):
    api, calls, searches, answers = studio
    answers.append({"content": "收到图片了，请描述创意。"})
    result = api.post("/api/chat", data={"search": "false"}, files=attachment())
    assert result.status_code == 200
    turn = result.json()["turns"][0]
    assert turn["attached"] and not turn["prompt"]
    assert len(wait_job(api, turn)["shots"]) == 4
    assert not searches and len(calls) == 1


def test_agent_tool_selection_and_single_execution(studio):
    client, calls, searches, answers = studio
    answers.append({"content": "推荐自然光。"})
    chat = client.post("/api/chat", data={"message": "推荐什么光线？"}).json()
    assert not names(calls[0])
    assert chat["turns"][0]["answer"] == "推荐自然光。"
    assert not chat["turns"][0]["job"]
    thread = chat["id"]
    answers.append({"tool_calls": [tool("search_products", name_ignored="bad")]})
    fail = client.post("/api/chat", data={"message": "制图", "thread": thread}, files=attachment())
    assert fail.status_code == 422 and not client.get("/api/jobs").json()
    assert not searches
    answers.extend(
        [
            {"tool_calls": [tool("search_products")]},
            {"tool_calls": [tool("analyze_references")]},
            {"tool_calls": [tool("create_product_set", style="warm", headline="每日随行")]},
        ]
    )
    result = client.post(
        "/api/chat", data={"message": "先搜同类参考再制图", "thread": thread}, files=attachment()
    )
    assert result.status_code == 200, result.text
    assert names(calls[-3]) == {"search_products"}
    assert names(calls[-2]) == {"analyze_references"}
    assert names(calls[-1]) == {"create_product_set"}
    evidence = json.loads(calls[-1]["messages"][-1]["content"])["工具结果"]
    assert [e["tool"] for e in evidence] == [
        "inspect_product",
        "search_products",
        "analyze_references",
    ]
    assert evidence[0]["result"]["主体颜色"] and evidence[1]["result"]["候选图数"] == 1
    assert evidence[2]["result"]["状态"] == "empty"
    assert json.loads(calls[-1]["messages"][-1]["content"])["本轮"] == "先搜同类参考再制图"
    assert calls[-1]["messages"][1]["content"] == "推荐什么光线？"
    turn = result.json()["turns"][-1]
    assert turn["model"] == "设计助手" and "backend-model" not in result.text
    plan = wait_job(client, turn)
    assert plan["brief"]["style"] == "warm" and plan["brief"]["search"]
    audit = plan["execution"]
    assert audit["requests"] == 3 and audit["images"] == 0
    assert audit["tools"] == [
        "inspect_product",
        "search_products",
        "analyze_references",
        "create_product_set",
    ]
    assert "agent" in audit["prompts"] and audit["estimated"] == audit["tokens"] > 0
    assert "private-key" not in json.dumps(audit)
    assert plan["shots"][0]["text"]["headline"] == "每日随行"
    assert len(searches) == 1 and len(calls) == 5
    answers.append({"tool_calls": [tool("show_product_image", target="detail")]})
    view = client.post("/api/chat", data={"message": "看看细节", "thread": thread}).json()["turns"][
        -1
    ]
    assert names(calls[-1]) == {"show_product_image"}
    assert not view["job"] and view["reference"]["kind"] == "detail"
    answers.append({"tool_calls": [tool("revise_product_set", headline="轻盈出发")]})
    revised = client.post("/api/chat", data={"message": "改个标题", "thread": thread}).json()[
        "turns"
    ][-1]
    assert names(calls[-1]) == {"revise_product_set", "show_product_image"}
    assert wait_job(client, revised)["shots"][0]["text"]["headline"] == "轻盈出发"
    assert len(searches) == 1 and len(calls) == 7
    assert len(client.get("/api/jobs").json()) == 2


def test_native_model_can_skip_search(studio):
    client, calls, searches, answers = studio
    answers.append({"tool_calls": [tool("create_product_set")]})
    result = client.post("/api/chat", data={"message": "直接做一套"}, files=attachment())
    assert result.status_code == 200, result.text
    assert len(names(calls[0])) == 2
    assert wait_job(client, result.json()["turns"][0])["references"] is None
    assert not searches and len(calls) == 1


def test_reject_unavailable_and_multiple_calls(studio):
    client, calls, searches, answers = studio
    for request in (
        [tool("open_url")],
        [tool("revise_product_set")],
        [tool("search_products")],
        [tool("create_product_set", url="http://bad.example/")],
        [tool("create_product_set", job_id="123")],
        [tool("create_product_set", action="show")],
        [tool("create_product_set")] * 2,
    ):
        answers.append({"tool_calls": request})
        result = client.post(
            "/api/chat", data={"message": "不要搜索，直接制图"}, files=attachment()
        )
        assert result.status_code == 422, result.text
        assert names(calls[-1]) == {"create_product_set"}
    assert not client.get("/api/threads").json()
    assert not client.get("/api/jobs").json()
    assert not searches


def test_local_never_reaches_external_services(tmp_path):
    cfg = Settings(
        data=tmp_path,
        shopping=True,
        chat_url="https://example.org/chat",
        chat_key="private-key",
        chat_model="chat",
        image_url="https://example.org/draw",
        image_key="private-key",
        image_model="image",
        vision_url="https://example.org/vl",
        vision_model="vision",
        vision_key="private-key",
    )

    def reject(req):
        pytest.fail("离线模式访问了网络")

    class Search:
        def run(self, *args):
            pytest.fail("离线模式进行了检索")

    with TestClient(
        create_app(
            cfg,
            vision=LocalVision(None),
            research=Search(),
            provider=ModelProvider(cfg, transport=httpx.MockTransport(reject)),
        )
    ) as c:
        result = c.post(
            "/api/chat",
            data={"model_id": "local", "message": "先检索再制作套图"},
            files=attachment(),
        )
        assert result.status_code == 200, result.text
        plan = wait_job(c, result.json()["turns"][0])
        assert not plan["brief"]["search"] and plan["brief"]["mode"] == "local"
        assert plan["references"] is None


def test_model_cannot_repeat_search_or_render_analysis_request(studio):
    client, calls, searches, answers = studio
    for blocked in ("search_products", "create_product_set"):
        answers.extend([{"tool_calls": [tool("search_products")]}, {"tool_calls": [tool(blocked)]}])
        result = client.post(
            "/api/chat", data={"message": "只分析同类参考，先别出图"}, files=attachment()
        )
        assert result.status_code == 422
        assert [names(c) for c in calls[-2:]] == [{"search_products"}, {"analyze_references"}]
    assert len(searches) == 2
    assert not client.get("/api/jobs").json()


def test_inspect_only_has_no_external_tools(studio):
    client, calls, searches, answers = studio
    answers.append({"content": "主体为青绿色，适合浅色背景。"})
    response = client.post(
        "/api/chat", data={"message": "只分析商品底图，适合什么背景？"}, files=attachment()
    )
    assert response.status_code == 200
    turn = response.json()["turns"][-1]
    assert not names(calls[-1]) and not searches and turn["job"] is None
    assert "浅色背景" in turn["answer"]
    assert json.loads(calls[-1]["messages"][-1]["content"])["仅查看或分析"]


def test_disabled_source_stops_without_fallback(studio):
    client, calls, searches, _ = studio
    response = client.post(
        "/api/chat", data={"message": "参考京东的同类商品做一套图"}, files=attachment()
    )
    assert response.status_code == 200
    turn = response.json()["turns"][-1]
    assert not calls and not searches and not turn["job"]
    assert "京东检索未启用" in turn["answer"]
    assert [e["name"] for e in turn["run"]["events"] if e["type"] == "TOOL_CALL_START"] == [
        "inspect_product"
    ]


PHOTO_REQUEST = "这是商品的底图，帮我制作可以放在电商平台的套图"


@pytest.mark.parametrize("decisions", [0, 5])
def test_batched_searches_are_validated_then_serialized_before_one_render(tmp_path, decisions):
    from app.application.retrieval.library import VisualLibrary
    from app.application.retrieval.research import ReferenceSearch
    from app.domain.retrieval.references import Product
    from app.domain.retrieval.visual import Asset
    from app.infrastructure.embedding.visual_encoder import VisualEncoder
    from app.infrastructure.vector.vector_index import SQLiteVectorIndex

    cfg = Settings(
        data=tmp_path,
        shopping=True,
        chat_url="https://api.deepseek.com/chat/completions",
        chat_name="DeepSeek Flash",
        chat_key="local-secret",
        chat_model="deepseek-flash",
        native_tools=True,
        agent_decisions=decisions,
    )
    library = VisualLibrary(SQLiteVectorIndex(tmp_path), VisualEncoder())
    for space in ("subject", "design"):
        img = Image.open(io.BytesIO(attachment()["image"][1])).convert("RGBA")
        library.add(Asset(space, "sample", "1", "随行杯", "本地测试"), img, LocalVision(None))

    class Shops:
        def find(self, category):
            return [Product("示例", "随行杯", "https://example.org/cup", "", ("image",))]

        def photos(self, urls):
            pic = Image.new("RGB", (400, 400), "#f3dcb8")
            ImageDraw.Draw(pic).rectangle((45, 60, 225, 340), fill="#6a4739")
            return {"image": pic}

    calls = []
    search = tool("search_products")
    search["function"]["arguments"] = {"name": "随行杯"}
    design = tool("search_designs") if decisions else tool("search_designs", top_k=2)
    batch = [search, design, tool("search_subjects")]
    roles = []

    # 同一 HTTP 响应里的两个本地工具和一个电商工具，不可提前运行分析或制图。
    def provider(req):
        body = json.loads(req.content)
        if any(
            "variant" in t["function"]["parameters"]["properties"] for t in body.get("tools", [])
        ):
            f = body["tools"][0]["function"]
            roles.append(f["name"])
            args = {k: v["enum"][-1] for k, v in f["parameters"]["properties"].items()}
            return httpx.Response(
                200, json={"choices": [{"message": {"tool_calls": [tool(f["name"], **args)]}}]}
            )
        calls.append(body)
        result = [batch, [tool("analyze_references")], [tool("create_product_set")]][len(calls) - 1]
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "finish_reason": "tool_calls",
                        "message": {"content": None, "tool_calls": result},
                    }
                ]
            },
        )

    with TestClient(
        create_app(
            cfg,
            library=library,
            vision=LocalVision(None),
            research=ReferenceSearch(Shops()),
            provider=ModelProvider(cfg, httpx.MockTransport(provider)),
        )
    ) as api:
        res = api.post("/api/runs", data={"message": PHOTO_REQUEST}, files=attachment())
        assert res.status_code == 202
        initial = res.json()
        run = initial["turns"][0]["run"]["id"]
        events = api.get("/api/runs/" + run + "/events").text
        assert "RUN_FINISHED" in events and "RUN_ERROR" not in events
        turn = api.get("/api/threads/" + initial["id"]).json()["turns"][0]
        assert turn["run"]["execution"] == turn["job"]["plan"]["execution"]
        actions = [e["name"] for e in turn["run"]["events"] if e["type"] == "TOOL_CALL_RESULT"]
        assert actions == [
            "inspect_product",
            "search_designs",
            "search_subjects",
            "search_products",
            "analyze_references",
            "create_product_set",
        ]
        assert len(calls) == 3 and names(calls[1]) == {"analyze_references"}
        delegated = [e for e in turn["run"]["execution"]["delegations"] if e["policy"] == "model"]
        assert [e["tool"] for e in delegated] == roles
        assert len(roles) == len({e["agent"] for e in delegated}) == decisions
        if decisions:
            assert {e["variant"] for e in delegated} == {
                "detailed",
                "wide",
                "设计叙事",
                "auto",
                "strict",
            }
        assert [
            e["tool"] for e in json.loads(calls[1]["messages"][-1]["content"])["工具结果"]
        ] == actions[:4]
        assert len(api.get("/api/jobs").json()) == 1
        assert turn["job"]["state"] == "done" and "商品的底图" not in str(turn["job"]["plan"])


def test_bad_batch_has_no_partial_execution(studio):
    client, calls, searches, answers = studio
    for bad in [
        tool("search_subjects"),
        tool("create_product_set"),
        tool("search_products"),
        tool("open_url"),
    ]:
        answers.append({"tool_calls": [tool("search_products"), bad]})
        res = client.post("/api/chat", data={"message": PHOTO_REQUEST}, files=attachment())
        assert res.status_code == 422
    assert len(calls) == 4 and not searches and not client.get("/api/jobs").json()


@pytest.mark.parametrize("finish", ["stop", "length"])
def test_empty_decision_recovers_explicit_creation_without_external_retry(tmp_path, finish):
    cfg = Settings(
        data=tmp_path,
        shopping=True,
        chat_url="https://model.example/chat",
        chat_key="private-key",
        chat_model="chat",
        native_tools=True,
        image_url="https://model.example/images",
        image_model="image",
        image_key="private-key",
    )
    requests = []

    def provider(req):
        requests.append(req.url.path)
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "finish_reason": finish,
                        "message": {"content": "  ", "reasoning_content": "private-reasoning"},
                    }
                ]
            },
        )

    class Shops:
        def find(self, *args):
            pytest.fail("不能自动发起电商请求")

    from app.application.retrieval.research import ReferenceSearch

    with TestClient(
        create_app(
            cfg,
            vision=LocalVision(None),
            research=ReferenceSearch(Shops()),
            provider=ModelProvider(cfg, httpx.MockTransport(provider)),
        )
    ) as api:
        res = api.post(
            "/api/chat", files=attachment(), data={"message": PHOTO_REQUEST + "，使用暖调影棚"}
        )
        assert res.status_code == 200, res.text
        turn = res.json()["turns"][0]
        plan = turn["job"]["plan"]
        assert plan["brief"]["mode"] == "local" and plan["brief"]["style"] == "warm"
        assert len(plan["shots"]) == 4 and "本地背景" in turn["answer"]
        assert "private-reasoning" not in res.text
        assert requests == ["/chat"]


def test_empty_decision_never_upgrades_readonly_or_bypasses_required_search(studio):
    api, _, searches, answers = studio
    for text in ("只分析底图，先不要生成", "请先搜索同类参考，生成一套商品图", "怎么制作商品图？"):
        answers.append({"content": None})
        result = api.post("/api/chat", data={"message": text}, files=attachment())
        assert result.status_code == 422 and "空回复" in result.text
    assert not api.get("/api/jobs").json() and not searches


def test_empty_decision_does_not_download_pending_references(studio):
    api, calls, searches, answers = studio
    answers.extend([{"tool_calls": [tool("search_products")]}, {"content": None}])
    result = api.post("/api/chat", data={"message": PHOTO_REQUEST}, files=attachment())
    assert result.status_code == 422 and "空回复" in result.text
    assert len(calls) == 2 and len(searches) == 1 and not api.get("/api/jobs").json()


def test_decision_content_and_malformed_results(studio):
    api, _, _, answers = studio
    answers.append({"content": [{"type": "text", "text": "已收到图片。"}]})
    res = api.post("/api/chat", data={"message": "你好"})
    assert res.json()["turns"][0]["answer"] == "已收到图片。"
    for message in (
        {"content": None, "refusal": "private"},
        {"content": [{"type": "refusal", "refusal": "private"}]},
        {"content": None, "tool_calls": {}},
        {"role": "assistant"},
        {
            "tool_calls": [
                {
                    "type": "function",
                    "function": {"name": "create_product_set", "arguments": "{private"},
                }
            ]
        },
    ):
        answers.append(message)
        res = api.post("/api/chat", data={"message": PHOTO_REQUEST}, files=attachment())
        assert res.status_code == 422 and "private" not in res.text
    assert not api.get("/api/jobs").json()


def test_copy_suggestions_are_separate_from_user_input(studio):
    client, calls, searches, answers = studio
    answers.append(
        {
            "tool_calls": [
                tool(
                    "create_product_set",
                    headline="手机壳",
                    subtitle="手机壳",
                    ad_scene="翻过来也上镜｜对镜自拍换个新造型",
                    ad_feature="全能防摔｜材质升级",
                    ad_detail="再看镜头旁｜边角也在画面里",
                )
            ]
        }
    )
    result = client.post(
        "/api/chat",
        data={"message": "商品名是手机壳，卖点是可折叠，直接制图", "search": "false"},
        files=attachment(),
    )
    assert result.status_code == 200, result.text
    plan = wait_job(client, result.json()["turns"][0])
    assert len(calls) == 1 and not searches
    assert "ad_scene" in calls[0]["tools"][0]["function"]["parameters"]["properties"]
    assert plan["shots"][0]["text"] == {
        "headline": "翻过来也上镜",
        "subtitle": "对镜自拍换个新造型",
    }
    assert plan["shots"][1]["text"] is None
    assert plan["shots"][2]["text"] == {"headline": "用完折起来", "subtitle": "可折叠"}
    assert plan["shots"][3]["text"]["headline"] == "再看镜头旁"
    assert "手机壳" not in str(plan["shots"]) and "防摔" not in str(plan["shots"])
    assert plan["brief"]["selling_points"] == "可折叠"


def test_marketing_intent_ranking_runs_in_create_without_extra_model_calls(studio):
    client, calls, searches, answers = studio
    answers.append(
        {
            "tool_calls": [
                tool(
                    "create_product_set",
                    ad_scene="全网第一｜防摔神器；下班就开黑｜今天朋友都上线",
                    ad_feature="超长续航｜整夜不掉电；开局有默契｜宿舍一起组队",
                    ad_detail="；耳边有个弧｜顺着头梁往下看",
                )
            ]
        }
    )
    result = client.post(
        "/api/chat",
        data={
            "message": "商品名是游戏耳机，给宿舍组队的朋友做一套展示图，直接制图",
            "search": "false",
        },
        files=attachment(),
    )
    assert result.status_code == 200, result.text
    turn = result.json()["turns"][0]
    plan = wait_job(client, turn)
    assert len(calls) == 1 and not searches
    assert plan["marketing"]["groups"] >= 4
    assert "默契" in plan["marketing"]["emotion"]
    assert "全网第一" not in str(plan) and "防摔" not in str(plan)
    assert plan["shots"][2]["text"]["headline"] == "开局有默契"
    assert plan["shots"][1]["text"] is None
    assert plan["brief"]["selling_points"] == ""
