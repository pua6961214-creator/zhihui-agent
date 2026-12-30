"""入队和还原任务的持久化数据。任务仅保存路由 ID，模型连接由 Worker 从本机解析。"""

import hashlib
import io
import json
import logging
import uuid

from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator
from PIL import Image
from redis import RedisError

from app.application.product.previews import make_previews
from app.application.workflows.activity import RunTrace
from app.domain.design.models import StudioError
from app.domain.session.chat import Direction, ThreadBusy
from app.infrastructure.persistence.drafts import claim
from app.infrastructure.queue.streams import Streams
from app.infrastructure.queue.task_ledger import ACTIVE
from app.infrastructure.queue.task_state import check_lease, clock, lock

log = logging.getLogger(__name__)
propagator = TraceContextTextMapPropagator()


def route_digest(route):
    """防止相同的公开模型 ID 在另一台机器被解析为不同服务或预算。"""
    cfg = route.settings
    fields = [
        (name, getattr(cfg, name + "_url"), getattr(cfg, name + "_model"))
        for name in ("chat", "image", "edit", "vision", "reference")
    ]
    policy = [
        fields,
        cfg.native_tools,
        cfg.context_window,
        cfg.chat_thinking,
        cfg.glm_watermark_free,
        cfg.edit_feature,
        cfg.shopping,
        cfg.vector_search,
        cfg.semantic_search,
        cfg.markets.enabled_platforms(),
        cfg.market_ingest,
        cfg.discovery,
        cfg.limits.model_dump(),
    ]
    if not cfg.multichannel:
        policy.append("clip-only")
    return hashlib.sha256(json.dumps(policy, sort_keys=True).encode()).hexdigest()


def encode(photo):
    photo.info.clear()
    buf = io.BytesIO()
    photo.save(buf, "PNG", compress_level=2)
    return buf.getvalue()


class Dispatcher:
    def __init__(self, studio, cfg):
        self.store = studio.store
        self.journal = studio.chat.log.journal
        self.journal.cross_process = True
        self.cfg = cfg.queue
        self.bus = Streams(cfg, self.store.store_id)

    def stats(self):
        with self.store.session() as db:
            counts = dict(db.execute("SELECT state,count(*) FROM queue_tasks GROUP BY state"))
        try:
            nodes = self.bus.load() if self.cfg.cluster else {}
            workers = (
                sum(n["workers"] for n in nodes.values())
                if self.cfg.cluster
                else self.bus.live_workers()
            )
            connected = True
        except RedisError:
            nodes = {}
            connected = False
            workers = None
        return {
            "backend": "redis",
            "connected": connected,
            "workers": workers,
            "configured_workers": self.cfg.workers,
            **(
                {"mode": "distributed", "nodes": nodes, "storage": "mysql"}
                if self.cfg.cluster
                else {}
            ),
            "counts": counts,
            "capacity": self.cfg.capacity,
        }

    def enqueue(
        self,
        route,
        image,
        extras,
        *,
        brief=None,
        thread="",
        text="",
        style="",
        search=True,
        owner="",
        options=None,
    ):
        trace = RunTrace(self.journal)
        key = trace.id
        carrier = {}
        propagator.inject(carrier)
        payload = {
            "route": [route.id, route.image_id, route.search_mode],
            "trace": carrier,
            "style": style,
            "search": search,
            "owner": owner,
        }
        if self.cfg.cluster:
            payload["route_digest"] = route_digest(route)
        if options:
            payload["options"] = options.model_dump(mode="json", exclude_defaults=True)
        if brief:
            payload["brief"] = brief.model_dump(mode="json")
        photos = dict(extras or {})
        if image is not None:
            photos["image"] = image
        try:
            preview = make_previews(image) if image is not None and not brief else None
            frames = [(key, role, encode(photo)) for role, photo in photos.items()]
        finally:
            for photo in photos.values():
                photo.close()

        with self.store.session() as db:
            lock(db)
            now = clock(db)
            if options and options.draft and (prior := claim(db, options, thread, key)):
                return prior, thread
            if thread:
                if db.execute(
                    f"SELECT 1 FROM queue_tasks WHERE thread=? AND state IN {ACTIVE}", (thread,)
                ).fetchone():
                    raise ThreadBusy("请等待这一轮完成。")
                if not db.execute(
                    """SELECT 1 FROM turns WHERE thread=?
                            UNION ALL SELECT 1 FROM standalone_jobs WHERE id=?""",
                    (thread, thread),
                ).fetchone():
                    raise StudioError("该对话已删除，请新建对话。")
            if (
                db.execute(f"SELECT count(*) FROM queue_tasks WHERE state IN {ACTIVE}").fetchone()[
                    0
                ]
                >= self.cfg.capacity
            ):
                raise StudioError("任务队列已满，请稍后重试。")
            if brief:
                db.execute(
                    "INSERT INTO jobs(id,created,state,progress,message) VALUES(?,?,'queued',0,?)",
                    (key, int(now), "等待生成"),
                )
            else:
                thread = thread or uuid.uuid4().hex
                trace.emit("QUEUE_STATE", detail="已排队，等待执行")
                trace.seq = db.execute(
                    """INSERT INTO turns(thread,created,prompt,answer,model,attached,direction)
                            VALUES(?,?,?,'',?,?,?)""",
                    (
                        thread,
                        int(now),
                        text,
                        route.settings.chat_name if route.settings.chat_model else route.name,
                        int(bool(preview)),
                        Direction().model_dump_json(),
                    ),
                ).lastrowid
                if preview:
                    db.execute("INSERT INTO turn_previews VALUES(?,?,?)", (trace.seq, *preview))
                db.execute(
                    "INSERT INTO runs VALUES(?,?,?,?)",
                    (key, trace.seq, trace.state, json.dumps(trace.snapshot(), ensure_ascii=False)),
                )
            db.execute(
                """INSERT INTO queue_tasks(id,thread,seq,payload,state,created)
                       VALUES(?,?,?,?,'queued',?)""",
                (key, thread or None, trace.seq, json.dumps(payload), now),
            )
            db.executemany("INSERT INTO queue_inputs VALUES(?,?,?)", frames)
        try:
            self.bus.publish(key)
        except RedisError:
            log.warning("任务 %s 已持久化，等待 Worker 补投", key)
        return key, thread


def load_task(store, key, token):
    """只加载仍持有有效租约的任务。数据库连接在执行工作流前释放。"""
    with store.session() as db:
        row = db.execute(
            "SELECT * FROM queue_tasks WHERE id=? AND token=? AND lease>?",
            (key, token, clock(db)),
        ).fetchone()
        if not row:
            return None
        age_ms = max(0, int((clock(db) - row["created"]) * 1000))
        payload = json.loads(row["payload"])
        images = {}
        for role, body in db.execute("SELECT role,body FROM queue_inputs WHERE task=?", (key,)):
            with Image.open(io.BytesIO(body)) as frame:
                images[role] = frame.convert("RGBA")
    return row, age_ms, payload, images


def record_model(store, model, seq):
    with store.session() as db:
        check_lease(db)
        db.execute("UPDATE turns SET model=? WHERE seq=?", (model, seq))
