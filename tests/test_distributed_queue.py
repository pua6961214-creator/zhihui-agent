"""仅连接测试自身创建的临时 MySQL 和 Redis 实例，使用回环 TCP 和不同的节点目录。"""

import io
import os
import secrets
import shutil
import socket
import subprocess
import tempfile
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path

import pymysql
import pytest
from fastapi.testclient import TestClient
from PIL import Image
from pydantic import ValidationError

from app.application.harness import execution
from app.cluster import check
from app.composition import Studio
from app.domain.design.models import StudioError
from app.domain.session.chat import ThreadBusy
from app.domain.session.memory import Conflict, ProfileSettings, Rules
from app.infrastructure.config import ASSETS, QueueConfig, Settings
from app.infrastructure.persistence.cluster_db import initialize, upgrade
from app.infrastructure.queue.task_state import attempt
from app.launch import halt, redis_binary
from app.presentation.server import create_app
from app.worker import Worker


def port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def wait_until(predicate, seconds=25):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if predicate():
            return
        time.sleep(0.05)
    pytest.fail("测试服务未在预期时间内就绪")


@pytest.fixture(scope="module")
def servers():
    if not os.getenv("MOPIAN_TEST_CLUSTER"):
        pytest.skip("设置 MOPIAN_TEST_CLUSTER=1 启用隔离集群测试")
    mysql = shutil.which("mysqld")
    assert mysql and redis_binary()
    with tempfile.TemporaryDirectory(dir="/tmp") as temp:
        root = Path(temp)
        database = root / "mysql"
        password = secrets.token_hex(20)
        sock = root / "mysql.sock"
        binary = Path(mysql).resolve()
        base = [
            mysql,
            "--no-defaults",
            "--basedir=" + str(binary.parents[1]),
            "--datadir=" + str(database),
            "--log-error=" + str(root / "mysql.log"),
        ]
        subprocess.run([*base, "--initialize-insecure"], check=True, timeout=90, cwd=root)
        sql = root / "init.sql"
        sql.write_text(f"ALTER USER 'root'@'localhost' IDENTIFIED BY '{password}';\n")
        mysql_port = port()
        db = subprocess.Popen(
            [
                *base,
                "--bind-address=127.0.0.1",
                f"--port={mysql_port}",
                "--mysqlx=OFF",
                "--max-allowed-packet=256M",
                "--innodb-buffer-pool-size=32M",
                "--socket=" + str(sock),
                "--pid-file=" + str(root / "mysql.pid"),
                "--init-file=" + str(sql),
            ],
            cwd=root,
        )
        cache = None
        try:

            def ready():
                assert db.poll() is None
                try:
                    with (
                        pymysql.connect(user="root", password=password, unix_socket=str(sock)) as c,
                        c.cursor() as cur,
                    ):
                        cur.execute("SELECT @@datadir")
                        return Path(cur.fetchone()[0]).resolve() == database.resolve()
                except pymysql.MySQLError:
                    return False

            wait_until(ready)
            redis_port = port()
            config = root / "redis.conf"
            config.write_text(
                f'bind 127.0.0.1\nport {redis_port}\nrequirepass {password}\nsave ""\n'
            )
            cache = subprocess.Popen(
                [redis_binary(), str(config)], cwd=root, stdout=subprocess.DEVNULL
            )
            yield sock, password, mysql_port, redis_port
        finally:
            halt(cache)
            halt(db)


@pytest.fixture
def nodes(servers, tmp_path):
    sock, password, mysql, redis = servers
    name = "mopian_" + secrets.token_hex(8)
    with (
        pymysql.connect(unix_socket=str(sock), user="root", password=password) as c,
        c.cursor() as cur,
    ):
        cur.execute(f"CREATE DATABASE {name}")
    queue = QueueConfig(
        backend="redis",
        cluster="isolated",
        node="api",
        mysql_url=f"mysql://root:{password}@127.0.0.1:{mysql}/{name}",
        url=f"redis://:{password}@127.0.0.1:{redis}/0",
        lease=4,
        timeout=120,
    )
    initialize(queue)

    def config(node):
        return Settings(
            data=tmp_path / node,
            vector_search=False,
            aesthetic_model=False,
            queue=queue.model_copy(update={"node": node}),
        )

    return config("api"), config("west"), config("east")


def submit(studio, thread=""):
    return studio.tasks.enqueue(
        studio.registry.combine("local", "local", "off"),
        None,
        {},
        text="你好，测试跨节点。",
        thread=thread,
    )


def test_config_requires_all_fields():
    with pytest.raises(ValidationError):
        QueueConfig(backend="redis", cluster="a", node="local")
    with pytest.raises(ValidationError):
        QueueConfig(
            backend="redis", node="bad/slash", cluster="a", mysql_url="mysql://bad", url="redis://x"
        )


def test_isolation_and_memory(nodes):
    api, a, b = nodes
    check(api)
    with pytest.raises(StudioError, match="必须为空"):
        initialize(api.queue)
    with pytest.raises(StudioError, match="不匹配"):
        Worker(replace(b, queue=b.queue.model_copy(update={"cluster": "another"})))
    studio = Studio(api)
    worker = Worker(a)
    remote = Studio(b)
    assert len({studio.tasks.bus.stream, worker.bus.stream, remote.tasks.bus.stream}) == 1
    assert not any((cfg.data / "studio.sqlite3").exists() for cfg in nodes)
    prefs = ProfileSettings(personal=Rules(face="heavy"))
    saved = studio.memory.save("owner", prefs)
    assert remote.memory.backend.read("owner") == saved
    with pytest.raises(Conflict):
        remote.memory.save("owner", prefs)
    assert remote.memory.backend.read("unrelated").revision == 0
    key, thread = submit(studio)
    with pytest.raises(ThreadBusy):
        submit(remote, thread)
    worker.bus.setup()
    assert worker.step()
    assert remote.chat.log.read(thread)[0]["run"]["state"] == "done"
    assert remote.chat.log.journal.read(key)["state"] == "done"
    assert remote.chat.log.delete(thread)
    assert not studio.chat.log.read(thread)


def test_preview_and_confirmation_on_different_nodes(nodes, monkeypatch):
    """策划、编辑和确认分布在不同的进程目录，素材从共享库恢复。"""
    from scripts.demo_catalog import N, encoded, fixture
    from scripts.smoke_demo import bundle

    api, west, east = nodes
    monkeypatch.setattr(Studio, "prepare_demo", lambda self: None)
    first, second = Worker(west), Worker(east)
    first.bus.setup()
    second.bus.setup()
    with TestClient(create_app(api)) as client, TestClient(create_app(east)) as other:
        data = {
            "message": "给水瓶做一套图",
            "creation_mode": "preview",
            "chat_model_id": "local",
            "image_model_id": "local",
            "search_mode": "off",
        }
        files = {"image": ("bottle.png", encoded(fixture("bottle", N)), "image/png")}
        thread = client.post("/api/runs", data=data, files=files).raise_for_status().json()["id"]
        assert first.step()
        url = "/api/threads/" + thread
        card = other.get(url).json()["turns"][0]["draft"]
        assert other.get(card["preview_url"]).status_code == 200
        path = "/api/drafts/" + card["id"]
        ref = {"thread": thread, "version": 1}
        other.patch(path, json={**ref, "message": "卖点图标题改成「随手拎起」"}).raise_for_status()
        upgrade(api.queue)
        assert client.post(path + "/confirm", json=ref).status_code == 409
        ref["version"] = 2

        def confirm(c):
            r = c.post(path + "/confirm", json=ref).raise_for_status()
            return r.json()["turns"][-1]["run"]["id"]

        with ThreadPoolExecutor(max_workers=2) as callers:
            assert len(set(callers.map(confirm, (client, other)))) == 1
        assert second.step()
        history = client.get(url).json()["turns"]
        assert len(history) == 2 and "draft" not in history[0]
        job = history[-1]["job"]
        assert job["plan"]["shots"][2]["text"]["headline"] == "随手拎起"
        assert len(bundle(client.get("/api/jobs/" + job["id"] + "/download").content)) == 4
        assert other.get(card["preview_url"]).status_code == 404
        assert not (api.data / "studio.sqlite3").exists()


def test_multi_node_pull_and_capacity(nodes):
    api, a, b = nodes
    studio = Studio(replace(api, queue=api.queue.model_copy(update={"capacity": 2})))
    west, east = Worker(a), Worker(b)
    for worker in (west, east):
        worker.bus.setup()
        worker.bus.pulse()
    assert studio.tasks.stats()["workers"] == 2
    assert set(studio.tasks.stats()["nodes"]) == {"west", "east"}
    keys = [submit(studio)[0] for _ in range(2)]
    with pytest.raises(StudioError, match="已满"):
        submit(studio)
    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs = [pool.submit(worker.step) for worker in (west, east)]
        wait_until(
            lambda: sum(node["busy"] for node in studio.tasks.stats()["nodes"].values()) == 2
        )
        assert studio.tasks.stats()["counts"] == {"running": 2}
        assert all(job.result() for job in jobs)
    for key in keys:
        assert west.ledger.result(key)["attempt"] == 1
        assert east.ledger.result(key)["state"] == "done"
    west.bus.disconnect()
    assert studio.tasks.stats()["nodes"] == {"east": {"workers": 1, "busy": 0}}


def test_stale_token_and_pending_call(nodes):
    api, a, b = nodes
    studio = Studio(api)
    first, second = Worker(a), Worker(b)
    key, _ = submit(studio)
    token = first.ledger.claim(key)
    with first.ledger.store.session() as db:
        db.execute("UPDATE queue_tasks SET lease=0 WHERE id=?", (key,))
    replacement = second.ledger.claim(key)
    assert replacement and replacement != token
    assert not first.ledger.renew(key, token)
    with attempt(first.ledger.store, key, token), execution(a) as run:
        with pytest.raises(RuntimeError, match="执行权"):
            run.checkpoints.save(run, "design", "迟到的断点", {})
        with pytest.raises(RuntimeError, match="执行权"):
            run.checkpoints.begin_call("example", {}, "image")
    with attempt(second.ledger.store, key, replacement), execution(b) as run:
        run.checkpoints.begin_call("example", {}, "image")
    with second.ledger.store.session() as db:
        db.execute("UPDATE queue_tasks SET lease=0 WHERE id=?", (key,))
    assert first.ledger.claim(key) is None
    assert first.ledger.result(key)["reason"] == "guarded_interrupted"


def render_with_stub(cfg, key, token, parent, sender):
    import base64

    from app.application.retrieval.library import VisualLibrary
    from app.domain.retrieval.visual import Asset, Hit
    from app.infrastructure.llm.provider import ModelProvider
    from app.infrastructure.queue.checkpoints import Checkpoints
    from app.worker import run_attempt

    def lookup(_, space, *args, **kwargs):
        with (cfg.data / "lookups").open("a") as log:
            print(space, file=log)
        buf = io.BytesIO()
        # A resized copy of the query is correctly discarded by the same-photo filter.
        with Image.open(ASSETS.parent / "examples/verified-local/scene.jpg") as im:
            im.thumbnail((240, 240))
            im.convert("RGB").save(buf, "JPEG")
        sample = Asset(space, space, "product", "耳机", "耳机")
        return [Hit(sample, 0.92, buf.getvalue(), "test")]

    def stub(*args):
        with (cfg.data / "requests").open("a") as log:
            print("model", file=log)
        return {
            "data": [
                {"b64_json": base64.b64encode((ASSETS / "daylight.png").read_bytes()).decode()}
            ]
        }

    original = Checkpoints.complete_call

    def intercept(cp, *args):
        original(cp, *args)
        if cfg.queue.node == "west":
            (cfg.data / "receipt").touch()
            time.sleep(90)

    Checkpoints.complete_call = intercept
    ModelProvider._send = stub
    VisualLibrary.search = lookup
    run_attempt(cfg, key, token, parent, sender)


def worker_process(cfg):
    worker = Worker(cfg, target=render_with_stub)
    worker.bus.setup()
    worker.step()


def test_cross_host_crash_and_delivery(nodes, monkeypatch):
    import multiprocessing

    api, west, east = [
        replace(
            cfg,
            image_url="https://example.org/v1/images/generations",
            image_model="glm-image",
            image_key="test-only",
            vector_search=True,
            semantic_search=False,
        )
        for cfg in nodes
    ]
    studio = Studio(api)
    route = studio.registry.combine("local", "image", "local")
    with Image.open(ASSETS / "headphones.png") as img:
        key, thread = studio.tasks.enqueue(
            route, img.convert("RGBA"), {}, text="给这款头戴式耳机制作商品套图"
        )
    proc = multiprocessing.get_context("spawn").Process(target=worker_process, args=(west,))
    proc.start()
    try:
        wait_until(lambda: (west.data / "receipt").exists() or not proc.is_alive(), 60)
        assert (west.data / "receipt").exists()
        proc.kill()
    finally:
        if proc.is_alive():
            proc.terminate()
        proc.join(10)
    second = Worker(east, target=render_with_stub)
    second.bus.setup()
    assert second.ledger.result(key)["state"] == "running"
    wait_until(lambda: key in second.ledger.due())
    wait_until(lambda: second.step(100))
    turn = studio.chat.log.read(thread)[0]
    assert second.ledger.result(key)["attempt"] == 2
    assert turn["run"]["state"] == "done", turn["answer"]
    assert turn["run"]["execution"]["images"] == 1
    events = turn["run"]["execution"]["delegations"]
    assert any(e["tool"] == "analyze_references" and e["count"] > 0 for e in events)
    assert (west.data / "requests").read_text().splitlines() == ["model"]
    assert not (east.data / "requests").exists()
    assert sorted((west.data / "lookups").read_text().splitlines()) == ["design", "subject"]
    assert not (east.data / "lookups").exists()
    assert not any((cfg.data / "jobs" / key).exists() for cfg in nodes)
    assert studio.tasks.bus.client.xlen(studio.tasks.bus.stream) == 0
    with studio.store.session() as db:
        for table in ("queue_artifacts", "queue_calls", "queue_inputs", "queue_checkpoints"):
            assert db.execute("SELECT COUNT(*) FROM " + table).fetchone()[0] == 0
    monkeypatch.setattr(Studio, "prepare_demo", lambda _: None)
    with TestClient(create_app(api)) as client:
        base = f"/api/jobs/{key}"
        history = client.get("/api/threads/" + thread).json()
        assert client.get(history["turns"][0]["preview_url"]).status_code == 200
        assert client.get(base + "/files/reference-0.jpg").status_code == 200
        assert "RUN_FINISHED" in client.get(f"/api/runs/{key}/events").text
        photo = client.get(base + "/files/scene.jpg").content
        with Image.open(io.BytesIO(photo)) as im:
            assert im.size == (1600, 1600)
        archive = client.get(base + "/download")
        with zipfile.ZipFile(io.BytesIO(archive.content)) as z:
            assert len(z.namelist()) == 5
        edit = client.patch(base + "/shots/scene", json={"headline": "安静日常"})
        assert edit.status_code == 200, edit.text
        assert client.get(base + "/files/scene.jpg").content != photo
    local = studio.registry.combine("local", "local", "off")
    revision, _ = studio.tasks.enqueue(
        local, None, {}, thread=thread, text="把海报标题改为「听见春天」"
    )
    other = Worker(west)
    other.bus.setup()
    assert other.step()
    assert other.ledger.result(revision)["state"] == "done"
    assert not list((west.data / "jobs").glob(".stage-*"))
    assert studio.store.asset("jobs", revision, "scene.jpg") != studio.store.asset(
        "jobs", key, "scene.jpg"
    )


def test_split_launcher_and_api(nodes):
    import sys

    import httpx

    api, worker, _ = nodes
    listen = port()

    def start(cfg, cmd):
        env = {k: v for k, v in os.environ.items() if not k.startswith("STUDIO_")}
        env.update(
            PYTHON_DOTENV_DISABLED="1",
            STUDIO_DATA_DIR=str(cfg.data),
            STUDIO_REDIS_URL=cfg.queue.url,
            STUDIO_CLUSTER_MYSQL_URL=cfg.queue.mysql_url,
            STUDIO_CLUSTER_ID=cfg.queue.cluster,
            STUDIO_NODE_ID=cfg.queue.node,
            STUDIO_QUEUE_LEASE="4",
            STUDIO_QUEUE_WORKERS="1",
            STUDIO_SHOPPING="0",
            STUDIO_TRACE_EXPORT="off",
            STUDIO_VECTOR_SEARCH="0",
            STUDIO_AESTHETIC_MODEL="0",
        )
        return subprocess.Popen([sys.executable, *cmd], env=env)

    host = start(api, ["-c", f"from app.launch import launch;launch({listen},'api')"])
    proc = None
    try:
        with httpx.Client(base_url=f"http://127.0.0.1:{listen}", trust_env=False) as client:

            def ready():
                assert host.poll() is None
                try:
                    return client.get("/api/queue").is_success
                except httpx.ConnectError:
                    return False

            wait_until(ready, 60)
            assert client.get("/api/queue").json()["workers"] == 0
            assert client.get("/api/jobs/demo/files/scene.jpg").status_code == 200
            message = {
                "message": "你好",
                "chat_model_id": "local",
                "image_model_id": "local",
                "search_mode": "off",
            }
            resp = client.post("/api/runs", data=message)
            assert resp.status_code == 202, resp.text
            run = resp.json()["turns"][0]["run"]["id"]
            assert client.get("/api/queue").json()["counts"] == {"queued": 1}
            proc = start(worker, ["-m", "app.launch", "--role", "workers"])

            def done():
                assert proc.poll() is None
                return client.get("/api/queue").json()["counts"] == {"done": 1}

            wait_until(done)
            status = client.get("/api/queue").json()
            assert status["mode"] == "distributed" and status["storage"] == "mysql"
            assert set(status["nodes"]) == {"west"}
            assert "RUN_FINISHED" in client.get(f"/api/runs/{run}/events").text
    finally:
        halt(proc)
        halt(host)


def test_redis_loss_and_stale_ack(nodes):
    api, a, b = nodes
    studio = Studio(api)
    first, second = Worker(a), Worker(b)
    key, _ = submit(studio)
    first.bus.setup()
    mid, _ = first.bus.receive()
    token = first.ledger.claim(key)
    from app.infrastructure.queue.streams import GROUP

    # 模拟另一消费者接管待确认消息。原消费者不能再续 Redis 心跳或移除这条消息。
    second.bus.client.xclaim(second.bus.stream, GROUP, second.bus.consumer, 0, [mid], justid=True)
    first.bus.heartbeat(mid)
    assert not first.bus.ack(mid, key)
    assert second.bus.client.xpending(second.bus.stream, GROUP)["pending"] == 1
    assert not second.ledger.claim(key)
    assert first.ledger.renew(key, token)
    # 仅移除测试自己的临时 Stream 和去重索引，模拟 Redis 丢失全部队列信息。
    first.bus.client.delete(first.bus.stream, first.bus.index)
    second.bus.setup()
    second.repair()
    assert second.bus.client.xlen(second.bus.stream) == 0
    with studio.store.session() as db:
        db.execute("UPDATE queue_tasks SET lease=0 WHERE id=?", (key,))
    wait_until(lambda: second.step(100))
    assert second.ledger.result(key)["state"] == "done"
    assert second.ledger.result(key)["attempt"] == 2


def test_atomic_capacity_and_misconfigured_node(nodes):
    api, west, east = nodes

    def one(node):
        return Studio(replace(node, queue=node.queue.model_copy(update={"capacity": 1})))

    def send(studio):
        try:
            return submit(studio)[0]
        except StudioError as e:
            assert "已满" in str(e)
            return None

    with ThreadPoolExecutor(2) as pool:
        keys = list(filter(None, pool.map(send, [one(api), one(west)])))
    assert len(keys) == 1
    bad = Worker(replace(east, limits=east.limits.model_copy(update={"requests": 1})))
    bad.bus.setup()
    assert bad.step()
    assert bad.ledger.result(keys[0])["reason"] == "invalid"


def test_existing_standalone_parent_can_spawn_after_upgrade(tmp_path):
    from app.dispatch import execute

    cfg = Settings(data=tmp_path, vector_search=False, queue=QueueConfig(backend="redis"))
    studio = Studio(cfg)
    key, thread = submit(studio)
    token = Worker(cfg).ledger.claim(key)
    old = cfg.queue.model_copy()
    for field in ("cluster", "node", "mysql_url", "mysql_ca"):
        vars(old).pop(field)
    execute(replace(cfg, queue=old), key, token)
    assert studio.chat.log.read(thread)[0]["run"]["state"] == "done"
