"""每轮只保留可展示的业务事件。工具参数、提示词和供应商响应不进入事件流。"""

import time
import uuid
from contextlib import contextmanager

from app.domain.design.models import StudioError


class RunTrace:
    def __init__(self, journal):
        self.id = uuid.uuid4().hex
        self.journal = journal
        self.seq = None
        self.state = "running"
        self.events = []
        self.report = None
        self.selection = None
        self.memory = None
        self.execution = None
        # 仅在最终事务中提交草稿，素材和配置不进入 SSE 或执行日志。
        self.publish_draft = None
        self.active = None
        self.emit("RUN_STARTED")

    def emit(self, kind, **fields):
        self.events.append({"seq": len(self.events) + 1, "type": kind, **fields})
        if self.seq is not None:
            self.journal.publish(self)

    def snapshot(self):
        return {
            "id": self.id,
            "state": self.state,
            "events": self.events,
            **({"selection": self.selection} if self.selection else {}),
            **({"memory": self.memory} if self.memory else {}),
            **({"execution": self.execution.model_dump(mode="json")} if self.execution else {}),
            "report": self.report.model_dump(mode="json") if self.report else None,
        }

    def finish(self, error=""):
        self.state = "failed" if error else "done"
        self.emit("RUN_ERROR" if error else "RUN_FINISHED", detail=error)

    @contextmanager
    def call(self, name, label, detail=""):
        start = time.monotonic()
        self.active = {"call_id": str(len(self.events)), "name": name, "label": label}
        if self.events and self.events[-1]["type"] == "QUEUE_STATE":
            prior = next((e for e in reversed(self.events) if e.get("name") == name), None)
            if prior and prior.get("status") in ("failed", "warning"):
                self.active["call_id"] = prior["call_id"]
        self.emit("TOOL_CALL_START", **self.active, detail=detail)
        outcome = {"status": "done", "detail": ""}
        try:
            yield outcome
        except Exception as exc:
            outcome.update(
                status="failed", detail=str(exc) if isinstance(exc, StudioError) else "执行失败"
            )
            raise
        finally:
            self.emit(
                "TOOL_CALL_RESULT",
                **self.active,
                **outcome,
                elapsed_ms=round(1000 * (time.monotonic() - start)),
            )
            self.active = None

    def progress(self, progress, detail):
        if self.active:
            self.emit("TOOL_CALL_PROGRESS", **self.active, progress=progress, detail=detail)
