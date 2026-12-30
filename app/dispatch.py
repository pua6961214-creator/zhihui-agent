"""Worker 子进程装配。根据已保存的路由和上下文恢复对话或作品任务。"""

from dataclasses import replace
from functools import partial

from opentelemetry import context

from app.application.harness.trace import stage
from app.application.workflows.activity import RunTrace
from app.application.workflows.turn import ProductTurn
from app.composition import Studio
from app.domain.design.models import Brief, StudioError
from app.domain.session.chat import RunOptions
from app.infrastructure.config import QueueConfig
from app.infrastructure.observability.tracing import Telemetry
from app.infrastructure.queue.dispatcher import load_task, propagator, record_model, route_digest
from app.infrastructure.queue.task_state import attempt


def execute(cfg, key, token):
    # 升级期间，仍在运行的单机父进程可能向新子进程传入上一版队列配置。
    if not hasattr(cfg.queue, "cluster"):
        cfg = replace(cfg, queue=QueueConfig.model_validate(vars(cfg.queue)))
    studio = Studio(cfg)
    task = load_task(studio.store, key, token)
    if task is None:
        return
    row, age_ms, payload, images = task
    telemetry = Telemetry(cfg)
    parent = context.attach(propagator.extract(payload["trace"]))
    try:
        with (
            attempt(studio.store, key, token),
            studio.store.staging(key, token),
            telemetry.bind(),
            stage(
                "queue.execute",
                task_id=key,
                worker_node=cfg.queue.node or "local",
                attempt=row["attempt"],
                age_ms=age_ms,
            ),
        ):
            chat, picture, mode = payload["route"]
            route = (
                studio.registry.combine(chat, picture, mode)
                if mode
                else studio.registry.resolve(chat)
            )
            if cfg.queue.cluster and payload.get("route_digest") != route_digest(route):
                raise StudioError(
                    "节点的模型、预算或检索配置与提交时不同，已停止本轮，请检查集群配置。"
                )
            image = images.get("image")
            extras = {name: photo for name, photo in images.items() if name != "image"}
            if row["seq"] is None:
                brief = Brief.model_validate(payload["brief"])
                workflow = studio.workflow_for(route.settings)
                workflow.propagate_failures = True
                folder = studio.store.workdir(key)
                folder.mkdir(exist_ok=True)
                lookup = (
                    partial(ProductTurn.lookup_for_job, studio, route, image)
                    if mode and brief.search
                    else None
                )
                workflow.run(key, folder, image, brief, reference_lookup=lookup, extras=extras)
                return
            history = studio.chat.log.read(row["thread"])
            current = next(t for t in history if t["seq"] == row["seq"])
            trace = RunTrace(studio.chat.log.journal)
            trace.id, trace.seq, trace.events = key, row["seq"], current["run"]["events"]
            turn = ProductTurn(
                studio,
                trace,
                [t for t in history if t["seq"] < row["seq"]],
                current["prompt"],
                image,
                payload["style"],
                route,
                payload["search"],
                options=RunOptions.model_validate(payload.get("options", {})),
            )
            turn.queued = True
            turn.workflow.propagate_failures = True
            turn.memory_owner = payload["owner"]
            turn.extras = extras
            record_model(studio.store, turn.model, trace.seq)
            studio.chat.process_turn(row["thread"], turn)
    finally:
        context.detach(parent)
        telemetry.close()
        for image in images.values():
            image.close()
