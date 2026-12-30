import json
import logging
import re
import shutil
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

from app.application.product.previews import make_previews
from app.domain.design.models import DesignPlan
from app.domain.session.chat import ThreadBusy
from app.infrastructure.persistence.journal import RunJournal
from app.infrastructure.queue.task_state import check_lease, clock, in_attempt, init_tasks, lock

logger = logging.getLogger(__name__)


def store_for(settings):
    if settings.queue.cluster:
        from app.infrastructure.persistence.shared_storage import SharedStore

        return SharedStore(settings)
    return JobStore(settings.data)


class JobStore:
    """API 与 Worker 共享本地任务账本，成品按任务隔离。"""

    shared = False
    store_id = ""

    def __init__(self, data: Path):
        self.root = data / "jobs"
        self.root.mkdir(parents=True, exist_ok=True)
        self.db = data / "studio.sqlite3"
        with self.session() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS jobs (
                id TEXT PRIMARY KEY, created INTEGER NOT NULL, state TEXT NOT NULL,
                progress INTEGER NOT NULL, message TEXT NOT NULL, plan TEXT, version INTEGER DEFAULT 1
            )""")
            init_tasks(db)
            db.execute("""CREATE TABLE IF NOT EXISTS design_drafts(
                id TEXT PRIMARY KEY, thread TEXT NOT NULL, version INTEGER NOT NULL,
                expires INTEGER NOT NULL, document TEXT, task TEXT UNIQUE)""")
            db.execute("CREATE INDEX IF NOT EXISTS drafts_thread ON design_drafts(thread)")
            db.execute("CREATE INDEX IF NOT EXISTS drafts_expiry ON design_drafts(expires)")
            db.execute("""CREATE TABLE IF NOT EXISTS studio_files(
                scope TEXT, task TEXT, name TEXT, digest TEXT NOT NULL,
                body BLOB NOT NULL, PRIMARY KEY(scope,task,name))""")
            db.execute("""UPDATE jobs SET state='failed',message='服务已重启，请重新生成。'
                          WHERE state IN ('queued','running')
                          AND NOT EXISTS (SELECT 1 FROM queue_tasks WHERE id=jobs.id)""")

    @contextmanager
    def session(self):
        db = sqlite3.connect(self.db, timeout=8)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def create(self, job_id):
        with self.session() as db:
            check_lease(db)
            self.workdir(job_id).mkdir(exist_ok=job_id == "demo" or in_attempt())
            if in_attempt() and db.execute("SELECT 1 FROM jobs WHERE id=?", (job_id,)).fetchone():
                return
            db.execute(
                "INSERT OR REPLACE INTO jobs(id,created,state,progress,message) VALUES(?,?,?,?,?)",
                (job_id, int(time.time()), "queued", 0, "等待生成"),
            )

    @contextmanager
    def staging(self, job_id, token):
        """各执行进程隔离中间文件，只在持有有效租约时发布。"""
        with TemporaryDirectory(dir=self.root, prefix=f".stage-{job_id}-{token}-") as tmp:
            self._stage = (job_id, Path(tmp))
            try:
                yield
            finally:
                self._stage = None

    def discard_stage(self, job_id, token):
        """清理被硬超时打断的这一轮临时目录，绝不按任务通配其他租约。"""
        if not all(re.fullmatch("[a-f0-9]{32}", s) for s in (job_id, token)):
            return
        for path in self.root.glob(f".stage-{job_id}-{token}-*"):
            if path.is_dir() and not path.is_symlink():
                shutil.rmtree(path, ignore_errors=True)

    def workdir(self, job_id):
        stage = getattr(self, "_stage", None)
        return stage[1] if stage and stage[0] == job_id else self.root / job_id

    def update(self, job_id, state, progress, message, plan: DesignPlan | None = None):
        with self.session() as db:
            check_lease(db)
            folder = self.workdir(job_id)
            if state == "done" and folder != self.root / job_id:
                target = self.root / job_id
                target.mkdir(exist_ok=True)
                for item in folder.iterdir():
                    if item.is_file() and item.name not in {"input.png", "mask.png"}:
                        item.replace(target / item.name)
            db.execute(
                """UPDATE jobs SET state=?,progress=?,message=?,
                          plan=COALESCE(?,plan),version=version+1 WHERE id=?""",
                (state, progress, message, plan.model_dump_json() if plan else None, job_id),
            )

    def publish_edit(self, job_id, folder, plan, version):
        self.update(job_id, "done", 100, "文案已更新", plan)

    @contextmanager
    def published(self, job_id, version):
        yield self.root / job_id

    def asset(self, scope, key, name):
        path = self.root.parent / scope / key / name
        return path if path.is_file() else None

    def has_scene(self, job):
        return self.asset("jobs", job, "scene.jpg") is not None

    def save_report(self, key, copy):
        folder = self.root.parent / "reports" / key
        folder.mkdir(parents=True, exist_ok=True)
        copy(folder)

    @staticmethod
    def deserialize(row):
        data = dict(row)
        data["plan"] = DesignPlan.model_validate_json(row["plan"]) if row["plan"] else None
        return data

    def get(self, job_id):
        with self.session() as db:
            row = db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
            return self.deserialize(row) if row else None

    def recent(self):
        with self.session() as db:
            tie = "id" if self.shared else "rowid"
            rows = db.execute(f"""SELECT * FROM jobs WHERE state='done' AND id!='demo'
                               ORDER BY created DESC, {tie} DESC LIMIT 60""").fetchall()
            return [self.deserialize(r) for r in rows]


class Conversations:
    """旧版作品可以作为对话起点，读取时合并，保留原来的 jobs 行与文件。"""

    def __init__(self, store: JobStore):
        self.store = store
        self.journal = RunJournal(store)
        if store.shared:
            return
        with store.session() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS turns(
                seq INTEGER PRIMARY KEY, thread TEXT NOT NULL, created INTEGER NOT NULL,
                prompt TEXT NOT NULL, answer TEXT NOT NULL, model TEXT NOT NULL,
                attached INTEGER NOT NULL, direction TEXT NOT NULL, job_id TEXT UNIQUE)""")
            db.execute("CREATE INDEX IF NOT EXISTS turns_thread ON turns(thread,seq)")
            db.execute("""CREATE TABLE IF NOT EXISTS turn_previews(
                turn_seq INTEGER PRIMARY KEY, preview BLOB NOT NULL, thumbnail BLOB NOT NULL)""")
            # 历史工作台的独立作品可作为对话起点。删除对话时须避免其作品被当成旧对话重新列出。
            db.execute("CREATE TABLE IF NOT EXISTS detached_jobs(job_id TEXT PRIMARY KEY)")
            db.execute("""CREATE VIEW IF NOT EXISTS standalone_jobs AS
                SELECT * FROM jobs WHERE id!='demo' AND state='done'
                AND NOT EXISTS(SELECT 1 FROM turns WHERE job_id=jobs.id)
                AND NOT EXISTS(SELECT 1 FROM detached_jobs WHERE job_id=jobs.id)""")

    def add(self, thread, prompt, answer, model, attached, direction, job_id, *, image=None):
        previews = make_previews(image) if image is not None else None
        with self.store.session() as db:
            cursor = db.execute(
                """INSERT INTO turns(thread,created,prompt,answer,model,attached,direction,job_id)
                        VALUES (?,?,?,?,?,?,?,?)""",
                (
                    thread,
                    int(time.time()),
                    prompt,
                    answer,
                    model,
                    int(attached),
                    direction.model_dump_json(),
                    job_id,
                ),
            )

            if previews:
                db.execute("INSERT INTO turn_previews VALUES(?,?,?)", (cursor.lastrowid, *previews))
            return cursor.lastrowid

    def preview(self, thread, seq, small):
        with self.store.session() as db:
            row = db.execute(
                """SELECT CASE WHEN ? THEN p.thumbnail ELSE p.preview END
                   FROM turn_previews p JOIN turns t ON t.seq=p.turn_seq
                   WHERE t.thread=? AND t.seq=? AND t.attached=1""",
                (small, thread, seq),
            ).fetchone()
        return row[0] if row else None

    def delete(self, thread):
        """只清理指定对话及其附件和事件，保留作品库的任务与文件。"""
        with self.store.session() as db:
            lock(db)
            rows = db.execute(
                """SELECT t.seq, t.job_id, j.state, r.id AS run_id, r.state AS run_state
                   FROM turns t LEFT JOIN jobs j ON j.id=t.job_id
                   LEFT JOIN runs r ON r.turn_seq=t.seq WHERE t.thread=?""",
                (thread,),
            ).fetchall()
            legacy = db.execute("SELECT id FROM standalone_jobs WHERE id=?", (thread,)).fetchone()
            if not rows and not legacy:
                return False
            if any(
                r["state"] in ("running", "queued") or r["run_state"] == "running" for r in rows
            ):
                raise ThreadBusy("对话仍在处理中，请结束后再删除。")
            jobs = [r["job_id"] for r in rows if r["job_id"]]
            if legacy:
                jobs.append(thread)
            db.executemany("REPLACE INTO detached_jobs VALUES(?)", [(j,) for j in jobs])
            db.execute(
                """DELETE FROM studio_files WHERE scope='drafts' AND task IN
                          (SELECT id FROM design_drafts WHERE thread=?)""",
                (thread,),
            )
            db.execute("DELETE FROM design_drafts WHERE thread=?", (thread,))
            if self.store.shared:
                db.executemany(
                    "DELETE FROM studio_files WHERE scope='reports' AND task=?",
                    [(r["run_id"],) for r in rows if r["run_id"]],
                )
            db.execute(
                "DELETE FROM turn_previews WHERE turn_seq IN (SELECT seq FROM turns WHERE thread=?)",
                (thread,),
            )
            db.execute(
                "DELETE FROM runs WHERE turn_seq IN (SELECT seq FROM turns WHERE thread=?)",
                (thread,),
            )
            db.execute("DELETE FROM turns WHERE thread=?", (thread,))
        if self.store.shared:
            return True
        for row in rows:
            run_id = row["run_id"]
            if not run_id or not re.fullmatch("[0-9a-f]{32}", run_id):
                continue
            folder = self.store.root.parent / "reports" / run_id
            if not folder.is_dir() or folder.is_symlink() or folder.parent.is_symlink():
                continue
            try:
                for file in folder.glob("reference-[0-9]*.jpg"):
                    file.unlink(missing_ok=True)
                folder.rmdir()
            except OSError:
                logger.warning("对话已删除，本地参考图缓存未完全清理 %s", run_id)
        return True

    def complete(self, seq, d, job_id):
        with self.store.session() as db:
            check_lease(db)
            db.execute(
                "UPDATE turns SET answer=?,direction=?,job_id=? WHERE seq=?",
                (d.answer, d.model_dump_json(), job_id, seq),
            )

    def read(self, thread):
        with self.store.session() as db:
            rows = db.execute(
                """SELECT turns.*, runs.snapshot,
                   EXISTS(SELECT 1 FROM turn_previews WHERE turn_seq=turns.seq) AS has_preview
                   FROM turns LEFT JOIN runs ON runs.turn_seq=turns.seq
                   WHERE thread=? ORDER BY seq""",
                (thread,),
            ).fetchall()
            old = db.execute(
                "SELECT * FROM standalone_jobs WHERE id=?",
                (thread,),
            ).fetchone()
            linked = db.execute(
                "SELECT jobs.* FROM jobs JOIN turns ON jobs.id=turns.job_id WHERE turns.thread=?",
                (thread,),
            ).fetchall()
        jobs = {r["id"]: self.store.deserialize(r) for r in linked}
        turns = []
        if old:
            job = self.store.deserialize(old)
            turns.append(
                {
                    "seq": 0,
                    "prompt": "",
                    "answer": "这套作品可以继续修改。",
                    "model": "历史作品",
                    "created": job["created"],
                    "attached": False,
                    "job": job,
                    "direction": "{}",
                }
            )
        for row in rows:
            item = dict(row)
            if snapshot := item.pop("snapshot"):
                item["run"] = json.loads(snapshot)
            item["attached"] = bool(item["attached"])
            item["job"] = jobs.get(item.pop("job_id"))
            turns.append(item)
        return turns

    def recent(self):
        with self.store.session() as db:
            rows = db.execute(
                """SELECT t.thread AS id, t.prompt, t.created, t.job_id,
                    j.plan,j.state,r.state AS run_state,d.id AS draft
                    FROM turns t LEFT JOIN jobs j ON j.id=t.job_id
                    LEFT JOIN runs r ON r.turn_seq=t.seq
                    LEFT JOIN design_drafts d ON d.id=r.id AND d.task IS NULL AND d.expires>?
                    ORDER BY t.seq DESC""",
                (clock(db),),
            ).fetchall()
            old = db.execute(
                "SELECT id,created,plan FROM standalone_jobs ORDER BY created DESC"
            ).fetchall()
        items = {}
        for row in rows:
            entry = items.setdefault(
                row["id"],
                {
                    "id": row["id"],
                    "created": row["created"],
                    "title": "",
                    "product": "",
                    "jobs": [],
                    "running": False,
                },
            )
            if row["prompt"]:
                entry["title"] = row["prompt"][:70]
            if row["draft"]:
                entry["has_draft"] = True
            if row["state"] == "done":
                entry["jobs"].append(row["job_id"])
                if not entry["product"]:
                    entry["product"] = DesignPlan.model_validate_json(row["plan"]).profile.name
            if row["state"] in ("running", "queued") or row["run_state"] == "running":
                entry["running"] = True
        for row in old:
            name = DesignPlan.model_validate_json(row["plan"]).profile.name
            entry = items.setdefault(
                row["id"],
                {
                    "id": row["id"],
                    "created": row["created"],
                    "title": "",
                    "product": name,
                    "jobs": [],
                    "running": False,
                },
            )
            entry["title"] = name + " · 商品套图"
            entry["jobs"].append(row["id"])
        for item in items.values():
            if not item["title"]:
                item["title"] = (
                    (item["product"] + " · 商品套图") if item["product"] else "商品图创作"
                )
        return sorted(items.values(), key=lambda item: item["created"], reverse=True)
