"""商家方案的本地、排队、断点与质检回退。只使用生成的样图和模拟服务。"""

import base64
import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

import httpx
import pytest
from fastapi.testclient import TestClient

from app.application.memory.selector import STYLES
from app.application.tools.design_tools import DesignTools
from app.application.usecases.drafts import parse
from app.composition import Studio
from app.dispatch import execute
from app.domain.design.art import VisualVerdict
from app.domain.design.models import Kind, StudioError
from app.domain.session.chat import RunOptions
from app.infrastructure.config import ASSETS, QueueConfig, Settings
from app.infrastructure.llm.provider import ModelProvider
from app.infrastructure.persistence import drafts
from app.infrastructure.queue.checkpoints import Checkpoints
from app.infrastructure.queue.task_ledger import Ledger
from app.infrastructure.rendering.layout import UnsafeLayout
from app.infrastructure.vision.local import LocalVision
from app.presentation.server import create_app
from scripts.demo_catalog import N, encoded, fixture
from scripts.smoke_demo import bundle


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    monkeypatch.setattr(Studio, "prepare_demo", lambda self: None)
    return Settings(
        data=tmp_path, vector_search=False, semantic_search=False, aesthetic_model=False
    )


def studio(settings, **adapters):
    return TestClient(create_app(settings, vision=LocalVision(None), **adapters))


def test_draft_configuration(monkeypatch):
    for raw in ["0", "-2", "三天"]:
        monkeypatch.setenv("STUDIO_DRAFT_DAYS", raw)
        with pytest.raises(StudioError, match="DRAFT_DAYS"):
            Settings.load()
    monkeypatch.setenv("STUDIO_DRAFT_DAYS", "15")
    assert Settings.load().draft_days == 15


def submit(api, *, queued=False, extra=False, kind="bottle", **options):
    data = {
        "message": "给这款水瓶做一套高端简约的商品图",
        "creation_mode": "preview",
        "chat_model_id": "local",
        "image_model_id": "local",
        "search_mode": "off",
        **options,
    }
    photo = (f"{kind}.png", encoded(fixture(kind, N)), "image/png")
    files = {"image": photo}
    if extra:
        files["side"] = photo
    response = api.post("/api/runs" if queued else "/api/chat", data=data, files=files)
    assert response.status_code == (202 if queued else 200), response.text[:300]
    return response.json()


def latest(api, thread):
    return api.get("/api/threads/" + thread).raise_for_status().json()["turns"]


def wait(api, record):
    run = record["turns"][-1]["run"]["id"]
    events = api.get(f"/api/runs/{run}/events").raise_for_status().text
    assert "RUN_FINISHED" in events and "RUN_ERROR" not in events, events[-900:]
    return latest(api, record["id"])[-1]


def draft_info(record):
    turn = record["turns"][0]
    assert not turn["job"] and turn["run"]["state"] == "done"
    card = turn["draft"]
    return "/api/drafts/" + card["id"], {"thread": record["id"], "version": card["version"]}


def test_preview_edit_reload_confirm_and_download_once(cfg, monkeypatch):
    with studio(cfg) as api:
        record = submit(api, extra=True)
        path, ref = draft_info(record)
        turn = record["turns"][0]
        audit = turn["run"]["execution"]
        assert audit["images"] == audit["requests"] == 0 and not api.get("/api/jobs").json()
        steps = [row["tool"] for row in audit["delegations"]]
        assert steps[-1] == "direct_shots" and "verify_materials" in steps
        assert not any(s.startswith(("generate", "compose")) for s in steps)
        preview = turn["draft"]["preview_url"]
        assert api.get(preview).headers["content-type"] == "image/png"
        assert api.get(path + "/preview?thread=" + "0" * 32).status_code == 404
        response = api.patch(
            path, json={**ref, "shots": {"feature": {"headline": "随手拎起", "anchor": "left"}}}
        )
        assert response.json()["turns"][0]["draft"]["version"] == 2
        assert api.post(path + "/confirm", json=ref).status_code == 409
        assert api.patch(path, json={**ref, "style": "cool"}).status_code == 409
        ref["version"] = 2
        updated = api.patch(path, json={**ref, "message": "整套换成暖调，细节图去掉文字"})
        assert updated.status_code == 200 and not api.get("/api/jobs").json()

    # 模拟重启，恢复完成的分镜且不依赖上一进程中的图片和对象。
    with studio(cfg) as api:
        card = latest(api, record["id"])[0]["draft"]
        assert card["style"] == "warm" and card["version"] == 3
        assert card["shots"][2]["headline"] == "随手拎起"
        assert card["shots"][2]["anchor"] == "left" and card["shots"][3]["hidden"]
        ref["version"] = 3
        monkeypatch.setattr(DesignTools, "direct", lambda *_: pytest.fail("重复策划"))
        with ThreadPoolExecutor(max_workers=3) as pool:
            responses = list(pool.map(lambda _: api.post(path + "/confirm", json=ref), range(3)))
        assert all(r.status_code == 202 for r in responses)
        assert len({r.json()["turns"][-1]["run"]["id"] for r in responses}) == 1
        done = wait(api, responses[0].json())
        plan = done["job"]["plan"]
        assert plan["shots"][2]["text"]["headline"] == "随手拎起"
        assert plan["production"]["candidates"]["feature"][0]["anchor"] == "left"
        assert plan["shots"][1]["text"] is None and plan["shots"][3]["text"] is None
        assert plan["materials"][0]["role"] == "side"
        assert len(api.post(path + "/confirm", json=ref).json()["turns"]) == 2
        assert api.get(preview).status_code == 404
        with api.app.state.studio.store.session() as db:
            assert (
                db.execute("SELECT count(*) FROM studio_files WHERE scope='drafts'").fetchone()[0]
                == 0
            )
        assert len(api.get("/api/jobs").json()) == 1
        url = "/api/jobs/" + done["job"]["id"] + "/download"
        assert len(bundle(api.get(url).content)) == 4
        assert api.delete("/api/threads/" + record["id"]).status_code == 200
        assert len(bundle(api.get(url).content)) == 4


def test_approval_locks_the_displayed_style_even_when_automatically_planned(cfg):
    with studio(cfg) as api:
        record = submit(api, kind="tote", message="给这款手提包做一套高端简约的商品图")
        path, ref = draft_info(record)
        style = record["turns"][0]["draft"]["style"]
        revised = api.patch(path, json={**ref, "message": "卖点图主体靠右"}).raise_for_status()
        ref["version"] = revised.json()["turns"][0]["draft"]["version"]
        done = wait(api, api.post(path + "/confirm", json=ref).raise_for_status().json())
        assert done["job"], done["answer"]
        plan = done["job"]["plan"]
        prod = plan["production"]
        assert STYLES[prod["locked_palette"]] == style == plan["brief"]["style"]
        assert prod["candidates"]["feature"][0]["anchor"] == "right"
        for kind in ["scene", "feature", "detail"]:
            selected = prod["candidates"][kind][0]
            assert selected["frame"]["stage"]["palette"] == prod["locked_palette"]


def test_edits_are_atomic_and_white_is_not_editable(cfg):
    with studio(cfg) as api:
        record = submit(api)
        path, ref = draft_info(record)
        for invalid in [
            {"shots": {"white": {"headline": "不应出现"}}},
            {"style": "warm", "shots": {"feature": {"anchor": "other"}}},
            {"shots": {"detail": {"subtitle": "字" * 37}}},
            {"shots": {"scene": {"headline": "字" * 17}}},
            {"message": "标题改成「不知道哪张」"},
            {"message": "场景海报靠左，白底图加文字"},
            {"message": "整套换成暖调，细节图标题改为「一二三四五六七八九十一二三四五六七」"},
            {"message": "卖点图去掉文字", "shots": {"scene": {"hidden": True}}},
            {"job_id": "invalid", "image_id": "image"},
        ]:
            assert api.patch(path, json={**ref, **invalid}).status_code == 422
        assert latest(api, record["id"])[0]["draft"] == record["turns"][0]["draft"]
        update = api.patch(
            path,
            json={
                **ref,
                "message": "海报主标题改成「自然，随行」，卖点图靠右，细节图副标题改成「观察轮廓」",
            },
        )
        card = update.json()["turns"][0]["draft"]
        assert card["style"] == record["turns"][0]["draft"]["style"]
        assert card["shots"][0]["headline"] == "自然，随行"
        assert card["shots"][2]["anchor"] == "right" and card["shots"][3]["subtitle"] == "观察轮廓"
        assert api.request("DELETE", path, json=ref).status_code == 409
        assert api.request("DELETE", path, json={**ref, "version": 2}).status_code == 200
        assert api.post(path + "/confirm", json={**ref, "version": 2}).status_code == 404
        canceled = latest(api, record["id"])[0]
        assert "draft" not in canceled and "preview_url" not in canceled
        assert "已取消" in canceled["answer"]


@pytest.mark.parametrize("days", [1, 7])
def test_expiry_uses_last_real_change_and_preserves_inflight(cfg, monkeypatch, days):
    now = 1_770_000_000
    monkeypatch.setattr(drafts, "clock", lambda db: now)
    with studio(replace(cfg, draft_days=days)) as api:
        a, b = submit(api), submit(api)
        path, ref = draft_info(a)
        other, old = draft_info(b)
        until = now + days * 86400
        assert a["turns"][0]["draft"]["expires"] == until
        now += max(1, days - 1) * 86400 - 1
        assert latest(api, a["id"])[0]["draft"]["expires"] == until
        nop = api.patch(other, json={**old, "style": b["turns"][0]["draft"]["style"]})
        assert nop.json()["turns"][0]["draft"]["expires"] == until
        assert nop.json()["turns"][0]["draft"]["version"] == 1
        update = api.patch(path, json={**ref, "message": "细节图主标题改成「杯盖一角」"})
        assert update.json()["turns"][0]["draft"]["expires"] == now + days * 86400
        now = until
        assert api.post(other + "/confirm", json=old).status_code == 404
        assert "draft" not in latest(api, b["id"])[0]
        assert api.get(b["turns"][0]["preview_url"]).status_code == 404
        assert latest(api, a["id"])[0]["draft"]["version"] == 2
        api.delete("/api/threads/" + a["id"]).raise_for_status()
        with api.app.state.studio.store.session() as db:
            assert db.execute("SELECT count(*) FROM design_drafts").fetchone()[0] == 0
            assert (
                db.execute("SELECT count(*) FROM studio_files WHERE scope='drafts'").fetchone()[0]
                == 0
            )


def cloud(cfg):
    return replace(
        cfg,
        chat_model="chat",
        chat_key="test-chat",
        native_tools=True,
        chat_url="https://models.invalid/chat",
        image_model="glm-image",
        image_url="https://models.invalid/images",
        image_key="test-image",
        shopping=True,
    )


def test_online_enhancement_is_explicit_and_offline_instruction_wins(cfg):
    cfg = cloud(cfg)
    calls = []

    def reply(request):
        calls.append(request.url.path)
        assert request.url.path == "/chat"
        decision = {"name": "create_product_set", "arguments": "{}"}
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "tool_calls": [{"type": "function", "id": "c", "function": decision}]
                        }
                    }
                ]
            },
        )

    with studio(cfg, provider=ModelProvider(cfg, httpx.MockTransport(reply))) as api:
        original = submit(api, chat_model_id="chat", image_model_id="image", search_mode="web")
        assert not calls and original["turns"][0]["draft"]["online_image"]
        assert original["turns"][0]["run"]["execution"]["requests"] == 0
        offline = submit(
            api,
            message="全程离线，不要搜索，给水瓶做一套图",
            planning_mode="online",
            chat_model_id="chat",
            image_model_id="image",
            search_mode="web",
        )
        assert not calls and not offline["turns"][0]["draft"]["online_image"]
        assert not offline["turns"][0]["draft"]["enhanced"]
        online = submit(api, chat_model_id="chat", image_model_id="image", planning_mode="online")
        assert calls == ["/chat"] and online["turns"][0]["draft"]["enhanced"]
        assert not online["turns"][0]["job"]
        assert "test-image" not in json.dumps(online) and "models.invalid" not in str(online)
        readonly = submit(
            api, message="只分析商品，不要出图", chat_model_id="chat", image_model_id="image"
        )
        assert not readonly["turns"][0]["job"] and "draft" not in readonly["turns"][0]
        assert calls == ["/chat"]


def test_enhanced_planning_without_a_decision_does_not_start_online_rendering(cfg):
    cfg = cloud(cfg)
    calls = []

    def empty(request):
        calls.append(request.url.path)
        return httpx.Response(
            200, json={"choices": [{"finish_reason": "stop", "message": {"content": " "}}]}
        )

    with studio(cfg, provider=ModelProvider(cfg, httpx.MockTransport(empty))) as api:
        record = submit(api, planning_mode="online", chat_model_id="chat", image_model_id="image")
        path, ref = draft_info(record)
        assert not record["turns"][0]["draft"]["online_image"]
        done = wait(api, api.post(path + "/confirm", json=ref).raise_for_status().json())
        assert done["job"]["plan"]["brief"]["mode"] == "local" and calls == ["/chat"]


def test_confirmation_keeps_optional_review_and_does_not_rewrite_copy(cfg, monkeypatch):
    cfg = replace(
        cloud(cfg),
        reference_model="quality",
        reference_url="https://models.invalid/review",
        reference_key="test-reference",
    )
    calls = []

    def reply(request):
        calls.append(request.url.path)
        data = base64.b64encode((ASSETS / "daylight.png").read_bytes()).decode()
        return httpx.Response(200, json={"data": [{"b64_json": data}]})

    def review(self, upload, folder, shots):
        calls.append("review")
        return VisualVerdict(scene=[], white=[], feature=["flat_copy"], detail=[])

    monkeypatch.setattr(ModelProvider, "screen_scene", lambda *_: "empty")
    monkeypatch.setattr(ModelProvider, "review_set", review)
    with studio(cfg, provider=ModelProvider(cfg, httpx.MockTransport(reply))) as api:
        record = submit(api, image_model_id="image", search_mode="auto")
        assert calls == []
        path, ref = draft_info(record)
        title = record["turns"][0]["draft"]["shots"][2]["headline"]
        done = wait(api, api.post(path + "/confirm", json=ref).raise_for_status().json())
        assert "卖点" in done["answer"] and not done["job"]
        revised = latest(api, ref["thread"])[0]["draft"]
        assert revised["shots"][2]["headline"] == title and revised["problem"]
        assert calls == ["/images", "review"]


def test_qa_returns_draft_preserves_background_and_never_replans(cfg, monkeypatch):
    cfg = cloud(cfg)
    paid = []

    def reply(request):
        paid.append(request.url.path)
        data = base64.b64encode((ASSETS / "daylight.png").read_bytes()).decode()
        return httpx.Response(200, json={"data": [{"b64_json": data}]})

    with studio(cfg, provider=ModelProvider(cfg, httpx.MockTransport(reply))) as api:
        record = submit(api, chat_model_id="chat", image_model_id="image")
        path, ref = draft_info(record)
        assert paid == []
        render = DesignTools.compose

        def blocked(self, shot):
            if shot.kind == Kind.FEATURE:
                raise UnsafeLayout("遮挡")
            return render(self, shot)

        monkeypatch.setattr(DesignTools, "compose", blocked)
        request = api.post(path + "/confirm", json=ref).raise_for_status().json()
        problem = wait(api, request)
        assert not problem["job"] and "卖点" in problem["answer"]
        revised = latest(api, ref["thread"])[0]["draft"]
        assert revised["plate_ready"] and revised["version"] == 2 and paid == ["/images"]
        assert not api.get("/api/jobs").json()
        assert api.post(path + "/confirm", json=ref).status_code == 409
        ref["version"] = 2
        assert api.post(path + "/confirm", json=ref).status_code == 409
        api.patch(path, json={**ref, "message": "卖点图标题改成「随手拎起」"}).raise_for_status()
        ref["version"] = 3
        monkeypatch.setattr(DesignTools, "compose", render)
        done = wait(api, api.post(path + "/confirm", json=ref).raise_for_status().json())
        assert done["job"]["plan"]["brief"]["mode"] == "model"
        assert done["job"]["plan"]["shots"][2]["text"]["headline"] == "随手拎起"
        assert paid == ["/images"]


def test_unverified_claim_stops_before_paid_generation(cfg):
    cfg = cloud(cfg)

    def reject(request):
        pytest.fail("商品依据不明时不能调用在线生图")

    with studio(cfg, provider=ModelProvider(cfg, httpx.MockTransport(reject))) as api:
        record = submit(
            api, image_model_id="image", message="给水瓶做一套图，海报标题改成「全网第一」"
        )
        path, ref = draft_info(record)
        turn = wait(api, api.post(path + "/confirm", json=ref).raise_for_status().json())
        assert "海报" in turn["answer"] and "缺少商品资料" in turn["answer"]
        assert not turn["job"] and not api.get("/api/jobs").json()
        assert latest(api, ref["thread"])[0]["draft"]["shots"][0]["headline"] == "全网第一"


def test_preview_assigns_each_sentence_to_its_own_shot(cfg):
    with studio(cfg) as api:
        record = submit(
            api,
            message="给水瓶做一套图，海报标题改成『冷调，自然』，卖点图标题改成随手拎起，细节图不要文字",
        )
        path, ref = draft_info(record)
        shots = record["turns"][0]["draft"]["shots"]
        assert shots[0]["headline"] == "冷调，自然" and not shots[0]["hidden"]
        assert shots[2]["headline"] == "随手拎起" and not shots[2]["hidden"]
        assert shots[3]["hidden"]
        response = api.patch(path, json={**ref, "message": "卖点图靠左，去掉海报的文字"})
        changed = response.raise_for_status().json()["turns"][0]["draft"]["shots"]
        assert changed[0]["hidden"] and changed[2]["anchor"] == "left"
        response = api.patch(
            path, json={**ref, "version": 2, "message": "卖点图恢复自动布局，海报恢复文字"}
        )
        restored = response.raise_for_status().json()["turns"][0]["draft"]["shots"]
        assert restored == shots


@pytest.mark.parametrize("completed", [False, True])
def test_local_restart_does_not_lose_a_completed_set_or_retry_a_claim(cfg, monkeypatch, completed):
    def stop(*args):
        raise SystemExit

    with studio(cfg) as api:
        host = api.app.state.studio
        record = submit(api)
        path, ref = draft_info(record)
        card = record["turns"][0]["draft"]
        if completed:
            # 已保存成品，尚未把作品编号写回对话。
            monkeypatch.setattr(host.chat.log, "complete", stop)
        else:
            monkeypatch.setattr(host.drafts, "restore", stop)
        route = host.registry.combine("local", "local", "off")
        _, task = host.chat.start(
            record["id"],
            "确认方案",
            None,
            "",
            route,
            False,
            True,
            options=RunOptions(draft=card["id"], version=ref["version"]),
        )
        with pytest.raises(SystemExit):
            task.result(timeout=120)
        key = latest(api, record["id"])[-1]["run"]["id"]

    with studio(cfg) as api:
        first, last = latest(api, record["id"])
        if completed:
            assert "draft" not in first
            assert last["run"]["state"] == "done"
            assert last["run"]["events"][-1]["type"] == "RUN_FINISHED"
            assert "找回" in last["answer"]
            assert last["job"]["id"] == key
            assert len(bundle(api.get(f"/api/jobs/{key}/download").raise_for_status().content)) == 4
            assert api.post(path + "/confirm", json=ref).status_code == 202
            assert len(latest(api, record["id"])) == 2
        else:
            assert last["run"]["state"] == "failed" and not last["job"]
            assert last["run"]["events"][-1]["type"] == "RUN_ERROR"
            assert first["draft"]["version"] == ref["version"] + 1
            assert api.get(card["preview_url"]).status_code == 200
            assert api.post(path + "/confirm", json=ref).status_code == 409


def test_queued_draft_restarts_from_confirmed_layout(cfg, monkeypatch):
    cfg = replace(cfg, queue=QueueConfig(backend="redis", lease=90))
    with studio(cfg) as api:
        host = api.app.state.studio
        monkeypatch.setattr(host.tasks.bus, "publish", lambda _: None)
        ledger = Ledger(host.store, cfg.queue)

        def run(key):
            execute(cfg, key, ledger.claim(key))

        record = submit(api, queued=True)
        run(record["turns"][0]["run"]["id"])
        path, ref = draft_info({"turns": latest(api, record["id"]), "id": record["id"]})
        a, b = [api.post(path + "/confirm", json=ref).raise_for_status().json() for _ in range(2)]
        key = a["turns"][-1]["run"]["id"]
        assert key == b["turns"][-1]["run"]["id"]
        assert api.patch(path, json={**ref, "style": "warm"}).status_code == 409
        original = Checkpoints.save

        def abort(cp, run, slot, label, state, *args, **kwargs):
            original(cp, run, slot, label, state, *args, **kwargs)
            if slot == "design" and any(n.startswith("compose") for n, _ in state["done"]):
                raise InterruptedError("停止本次执行")

        monkeypatch.setattr(Checkpoints, "save", abort)
        with pytest.raises(InterruptedError):
            run(key)
        monkeypatch.setattr(Checkpoints, "save", original)
        with host.store.session() as db:
            db.execute("UPDATE queue_tasks SET lease=0 WHERE id=?", (key,))
            db.execute("UPDATE design_drafts SET expires=1 WHERE task=?", (key,))
        host.drafts.collect()
        run(key)
        done = latest(api, ref["thread"])[-1]
        assert done["job"]["state"] == "done"
        tools = [e["tool"] for e in done["run"]["execution"]["delegations"]]
        assert "direct_shots" not in tools and tools.count("compose_candidates") == 3
        assert not ledger.due()


def test_instant_protects_explicit_requests(cfg):
    with studio(cfg) as api:
        r = submit(
            api,
            creation_mode="instant",
            message="给水瓶做一套图，卖点图标题改成「随手拎起」，卖点图主体靠左，细节图去掉文字",
        )
        turn = r["turns"][0]
        assert not turn.get("draft") and turn["job"]["state"] == "done"
        plan = turn["job"]["plan"]
        assert plan["shots"][2]["text"]["headline"] == "随手拎起" and not plan["shots"][3]["text"]
        assert plan["production"]["candidates"]["feature"][0]["anchor"] == "left"
        assert plan["production"]["anchors"] == {"feature": "left"}


def test_unambiguous_multi_edits():
    style, changes = parse("整套换成暖调，细节图去掉文字，卖点图居中，场景海报去掉副标题")
    assert style == "warm" and changes["detail"].hidden and changes["feature"].anchor == "center"
    assert changes["scene"].subtitle == ""
    with pytest.raises(StudioError):
        parse("海报和卖点图改成「随手拎起」")


@pytest.mark.parametrize(
    "message",
    [
        "卖点图不要靠左",
        "整套不要换成暖调",
        "海报靠左还是靠右",
        "卖点图靠左，第三张靠右",
        "细节图去掉文字，第四张显示文字",
    ],
)
def test_unclear_change_is_not_automatically_applied(message):
    with pytest.raises(StudioError):
        parse(message)
