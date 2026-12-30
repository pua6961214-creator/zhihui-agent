"""任务状态机。先提交本地事务，再确认 Stream 消息。"""

import json
import uuid

from app.domain.session.chat import Direction
from app.infrastructure.persistence.drafts import settle_draft
from app.infrastructure.queue.task_state import clock, lock

ACTIVE = "('queued','running','retry')"


def uncertain(db, row):
    return (
        row["guarded"]
        or db.execute(
            "SELECT 1 FROM queue_calls WHERE task=? AND receipt IS NULL", (row["id"],)
        ).fetchone()
    )


def event(db, key, detail, state="running"):
    row = db.execute("SELECT snapshot FROM runs WHERE id=?", (key,)).fetchone()
    if not row:
        return
    run = json.loads(row[0])
    if run["state"] != "running":
        return
    events = run["events"]
    last = events[-1]
    if last["type"] in ("TOOL_CALL_START", "TOOL_CALL_PROGRESS"):
        events.append(
            {
                **last,
                "seq": len(events) + 1,
                "type": "TOOL_CALL_RESULT",
                "status": "failed" if state == "failed" else "warning",
                "detail": detail,
            }
        )
    kind = {"done": "RUN_FINISHED", "failed": "RUN_ERROR", "running": "QUEUE_STATE"}[state]
    events.append({"type": kind, "seq": len(events) + 1, "detail": detail})
    run["state"] = state
    db.execute(
        "UPDATE runs SET snapshot=?,state=? WHERE id=?",
        (json.dumps(run, ensure_ascii=False), state, key),
    )


class Ledger:
    def __init__(self, store, config):
        self.store = store
        self.cfg = config
        self.expired_token = None

    def due(self):
        with self.store.session() as db:
            now = clock(db)
            return [
                r[0]
                for r in db.execute(
                    """SELECT id FROM queue_tasks WHERE
                (state IN ('queued','retry') AND ready<=?) OR (state='running' AND lease<=?)
                ORDER BY created""",
                    (now, now),
                )
            ]

    def claim(self, key):
        """返回令牌，或 None 表示仍在执行、未到期或已经结束。"""
        self.expired_token = None
        with self.store.session() as db:
            lock(db, key)
            now = clock(db)
            row = db.execute("SELECT * FROM queue_tasks WHERE id=?", (key,)).fetchone()
            if not row or row["state"] in ("done", "failed") or row["ready"] > now:
                return None
            if row["state"] == "running":
                if row["lease"] > now:
                    return None
                self.expired_token = row["token"]
                # Worker 异常终止时，可能已落盘成品，甚至已经完成对话。
                if self._completed(db, row):
                    return None
                if uncertain(db, row) or row["attempt"] >= self.cfg.attempts:
                    self._fail(db, row, "interrupted", "任务意外中断。")
                    return None
            token = uuid.uuid4().hex
            n = row["attempt"] + 1
            db.execute(
                """UPDATE queue_tasks SET token=?,state='running',lease=?,attempt=?,
                          reason=NULL WHERE id=?""",
                (token, now + self.cfg.lease, n, key),
            )
            latest = db.execute(
                "SELECT step FROM queue_checkpoints WHERE task=? ORDER BY created DESC LIMIT 1",
                (key,),
            ).fetchone()
            detail = f"正在恢复任务（第 {n} 次执行）"
            if latest:
                detail = f"已恢复「{latest[0]}」，继续后续步骤"
            event(db, key, "正在理解需求" if n == 1 else detail)
            return token

    def renew(self, key, token):
        with self.store.session() as db:
            lock(db, key)
            now = clock(db)
            return (
                db.execute(
                    """UPDATE queue_tasks SET lease=? WHERE id=? AND token=?
                AND state='running' AND lease>?""",
                    (now + self.cfg.lease, key, token, now),
                ).rowcount
                == 1
            )

    def result(self, key):
        with self.store.session() as db:
            return db.execute(
                "SELECT state,reason,attempt FROM queue_tasks WHERE id=?", (key,)
            ).fetchone()

    def settle(self, key, token, reason="interrupted", message="任务意外中断。"):
        with self.store.session() as db:
            lock(db, key)
            row = db.execute(
                """SELECT * FROM queue_tasks WHERE id=? AND token=?
                              AND state='running' AND lease>?""",
                (key, token, clock(db)),
            ).fetchone()
            if not row or self._completed(db, row):
                return
            if uncertain(db, row) or reason == "invalid" or row["attempt"] >= self.cfg.attempts:
                self._fail(db, row, reason, message)
                return
            delay = min(60, 2 ** row["attempt"])
            detail = f"{message}{delay} 秒后重试（已执行 {row['attempt']}/{self.cfg.attempts} 次）"
            db.execute(
                """UPDATE queue_tasks SET state='retry',token=NULL,lease=0,
                       ready=?,reason=? WHERE id=?""",
                (clock(db) + delay, reason, key),
            )
            db.execute(
                "UPDATE jobs SET state='queued',message=?,progress=0 WHERE id=?", (detail, key)
            )
            event(db, key, detail)

    def _completed(self, db, row):
        key = row["id"]
        job = db.execute("SELECT 1 FROM jobs WHERE id=? AND state='done'", (key,)).fetchone()
        run = db.execute("SELECT 1 FROM runs WHERE id=? AND state='done'", (key,)).fetchone()
        if not job and not run:
            return False
        if not run and row["seq"]:
            answer = "已恢复完成的商品套图，请检查画面和文案。"
            db.execute(
                """UPDATE turns SET answer=?,direction=?,job_id=?
                WHERE seq=? AND answer=''""",
                (
                    answer,
                    Direction(action="create", answer=answer).model_dump_json(),
                    key,
                    row["seq"],
                ),
            )
            event(db, key, answer, "done")
        self.finish(db, key, "done", None)
        return True

    def _fail(self, db, row, reason, message):
        key = row["id"]
        if uncertain(db, row):
            reason = "guarded_" + reason
            message += "本轮已进入外部调用或写入阶段，为防重复扣费或写入，已停止自动重试。请核实结果后再提交。"
        elif reason != "invalid":
            message += "已达到最大执行次数，请检查后重新提交。"
        job = db.execute(
            "UPDATE jobs SET state='failed',message=?,progress=0 WHERE id=?", (message, key)
        ).rowcount
        if row["seq"]:
            db.execute(
                "UPDATE turns SET answer=?,direction=?,job_id=? WHERE seq=?",
                (
                    message,
                    Direction(answer=message).model_dump_json(),
                    key if job else None,
                    row["seq"],
                ),
            )
            event(db, key, message, "failed")
        self.finish(db, key, "failed", reason)

    @staticmethod
    def finish(db, key, state, reason):
        settle_draft(db, key, state == "done")
        db.execute(
            """UPDATE queue_tasks SET state=?,reason=?,settled=?,token=NULL,lease=0,
                    thread=NULL,payload='{}' WHERE id=?""",
            (state, reason, clock(db), key),
        )
        db.execute("DELETE FROM queue_inputs WHERE task=?", (key,))
        db.execute("DELETE FROM queue_checkpoints WHERE task=?", (key,))
        db.execute("DELETE FROM queue_calls WHERE task=?", (key,))
        db.execute("DELETE FROM queue_artifacts WHERE task=?", (key,))
