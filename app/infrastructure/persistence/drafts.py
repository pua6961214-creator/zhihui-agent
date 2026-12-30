"""在作品库之外保存待确认方案。素材和最终事件在同一事务提交。"""

import json
from hashlib import sha256
from io import BytesIO

from PIL import Image

from app.application.usecases.works import WorkConflict, WorkNotFound
from app.domain.design.models import Kind, StudioError
from app.domain.session.chat import Direction
from app.domain.session.drafts import Draft
from app.infrastructure.queue.task_state import clock, lock

MISSING = "方案已过期或已取消，请重新上传商品图。"
STALE = "方案已更新，请刷新后确认最新版本。"
BUSY = "此版本已提交制作，请查看当前进度。"


def png(image):
    stream = BytesIO()
    image.save(stream, "PNG", compress_level=2)
    return stream.getvalue()


def remove(db, key, reason="方案已过期，临时素材已清理。"):
    # 成品对应的幂等记录也会到期，但不能删除其历史消息或缩略图。
    seq = db.execute(
        """SELECT r.turn_seq FROM runs r JOIN design_drafts d ON d.id=r.id
           WHERE d.id=? AND d.document IS NOT NULL AND d.task IS NULL""",
        (key,),
    ).fetchone()
    if seq:
        db.execute("DELETE FROM turn_previews WHERE turn_seq=?", (seq[0],))
        db.execute("UPDATE turns SET answer=? WHERE seq=?", (reason, seq[0]))
    db.execute("DELETE FROM studio_files WHERE scope='drafts' AND task=?", (key,))
    db.execute("DELETE FROM design_drafts WHERE id=?", (key,))


def settle_draft(db, task, success):
    """仅保留成功提交的版本与任务关联，让断线重发也能找到原任务。"""
    row = db.execute("SELECT id FROM design_drafts WHERE task=?", (task,)).fetchone()
    if not row:
        return
    if success:
        db.execute("DELETE FROM studio_files WHERE scope='drafts' AND task=?", (row[0],))
        db.execute("UPDATE design_drafts SET document=NULL WHERE task=?", (task,))
        db.execute(
            "UPDATE turns SET answer=? WHERE seq=(SELECT turn_seq FROM runs WHERE id=?)",
            ("方案已确认，四张成品已保存在本次对话中。", row[0]),
        )
    else:
        db.execute("UPDATE design_drafts SET task=NULL,version=version+1 WHERE task=?", (task,))


def lookup(db, key, thread, version, *, submitted=False):
    row = db.execute(
        "SELECT * FROM design_drafts WHERE id=? AND thread=?", (key, thread)
    ).fetchone()
    if not row or (not row["task"] and row["expires"] <= clock(db)):
        raise WorkNotFound(MISSING)
    if row["version"] != version:
        raise WorkConflict(STALE)
    if row["task"] and not submitted:
        raise WorkConflict(BUSY)
    return row


def claim(db, options, thread, task):
    """在登记任务的写事务中调用，返回同一版本已有的任务 ID。"""
    row = lookup(db, options.draft, thread, options.version, submitted=True)
    if row["task"]:
        return row["task"]
    changed = db.execute(
        """UPDATE design_drafts SET task=? WHERE id=? AND version=? AND task IS NULL
           AND document IS NOT NULL AND expires>?""",
        (task, options.draft, options.version, clock(db)),
    )
    if changed.rowcount != 1:
        raise WorkConflict(STALE)


class DraftStore:
    def __init__(self, store, days):
        self.store = store
        self.ttl = days * 86400

    def submitted(self, thread, options):
        with self.store.session() as db:
            return lookup(db, options.draft, thread, options.version, submitted=True)["task"]

    def start(self, thread, options, trace, text, model):
        """单机模式也在同一事务登记版本与制作任务。"""
        with self.store.session() as db:
            lock(db)
            if existing := claim(db, options, thread, trace.id):
                return existing
            trace.seq = db.execute(
                """INSERT INTO turns(thread,created,prompt,answer,model,attached,direction)
                   VALUES(?,?,?,'',?,0,?)""",
                (thread, int(clock(db)), text, model, Direction().model_dump_json()),
            ).lastrowid
            db.execute(
                "INSERT INTO runs VALUES(?,?,?,?)",
                (
                    trace.id,
                    trace.seq,
                    trace.state,
                    json.dumps(trace.snapshot(), ensure_ascii=False),
                ),
            )

    def collect(self):
        with self.store.session() as db:
            condition = "expires<=? AND (task IS NULL OR document IS NULL)"
            now = clock(db)
            if not db.execute(
                f"SELECT 1 FROM design_drafts WHERE {condition} LIMIT 1", (now,)
            ).fetchone():
                return
        with self.store.session() as db:
            lock(db)
            for (key,) in db.execute(
                f"SELECT id FROM design_drafts WHERE {condition}", (clock(db),)
            ).fetchall():
                remove(db, key)

    def prepare(self, turn, draft, folder):
        """临时目录退出前读取必要素材。质检退回时保留原片，只补充已付费的底片。"""
        key = turn.options.draft or turn.trace.id
        files = {}
        if not turn.options.draft:
            files["master.png"] = png(turn.image)
            for name, image in turn.extras.items():
                files[f"extra-{name}.png"] = png(image)
            with Image.open(folder / "cutout.png") as cutout:
                preview = cutout.convert("RGBA")
                preview.thumbnail((400, 400), Image.Resampling.LANCZOS)
                files["preview.png"] = png(preview)
        for item in folder.iterdir():
            if (
                item.is_file()
                and not item.is_symlink()
                and item.suffix in {".png", ".jpg", ".webp"}
                and item.name not in {"input.png", "mask.png", *(f"{k}.jpg" for k in Kind)}
                and not item.name.endswith("-small.jpg")
                and (
                    not turn.options.draft
                    or item.name in {"background.png", "feature-background.png"}
                )
            ):
                files[item.name] = item.read_bytes()
        assets = [(key, name, sha256(body).hexdigest(), body) for name, body in files.items()]
        document = draft.model_dump_json()
        task, thread, returning = turn.trace.id, turn.thread, bool(turn.options.draft)

        def publish(db):
            expires = int(clock(db)) + self.ttl
            if returning:
                row = db.execute(
                    """UPDATE design_drafts SET document=?,expires=?,version=version+1,task=NULL
                       WHERE id=? AND task=?""",
                    (document, expires, key, task),
                )
                if row.rowcount != 1:
                    raise WorkConflict(STALE)
            else:
                db.execute(
                    "INSERT INTO design_drafts VALUES(?,?,1,?,?,NULL)",
                    (key, thread, expires, document),
                )
            if draft.problem:
                db.execute("DELETE FROM jobs WHERE id=? AND state!='done'", (task,))
            db.executemany("REPLACE INTO studio_files VALUES('drafts',?,?,?,?)", assets)

        turn.trace.publish_draft = publish

    def for_thread(self, thread):
        with self.store.session() as db:
            rows = db.execute(
                """SELECT * FROM design_drafts WHERE thread=? AND document IS NOT NULL
                   AND (task IS NOT NULL OR expires>?)""",
                (thread, clock(db)),
            ).fetchall()
        return {row["id"]: (row, Draft.model_validate_json(row["document"])) for row in rows}

    def preview(self, key, thread):
        from app.infrastructure.persistence.shared_storage import checked

        self.collect()
        with self.store.session() as db:
            row = db.execute(
                """SELECT f.digest,f.body FROM studio_files f JOIN design_drafts d ON d.id=f.task
                   WHERE f.scope='drafts' AND f.name='preview.png' AND d.id=? AND d.thread=?
                   AND (d.task IS NOT NULL OR d.expires>?)""",
                (key, thread, clock(db)),
            ).fetchone()
        if not row:
            raise WorkNotFound(MISSING)
        return checked("preview.png", *row)

    def edit(self, key, change, apply):
        self.collect()
        with self.store.session() as db:
            lock(db)
            row = lookup(db, key, change.thread, change.version)
            draft = Draft.model_validate_json(row["document"])
            cached = draft.plate_ready
            if not apply(draft, change):
                return row["version"]
            if cached and not draft.plate_ready:
                db.execute(
                    """DELETE FROM studio_files WHERE scope='drafts' AND task=?
                       AND name IN ('background.png','feature-background.png')""",
                    (key,),
                )
            db.execute(
                """UPDATE design_drafts SET document=?,version=version+1,expires=?
                   WHERE id=?""",
                (draft.model_dump_json(), int(clock(db)) + self.ttl, key),
            )
            return row["version"] + 1

    def cancel(self, key, ref):
        with self.store.session() as db:
            lock(db)
            lookup(db, key, ref.thread, ref.version)
            remove(db, key, "方案已取消，临时素材已清理。")

    def target(self, key, ref):
        self.collect()
        with self.store.session() as db:
            row = lookup(db, key, ref.thread, ref.version, submitted=True)
            if row["task"]:
                return row["task"], None
            draft = Draft.model_validate_json(row["document"])
            if draft.problem:
                raise WorkConflict("请先根据质检提示修改方案，再确认出图。")
            return None, draft

    def restore(self, turn, folder):
        from app.infrastructure.persistence.shared_storage import checked

        with self.store.session() as db:
            row = lookup(db, turn.options.draft, turn.thread, turn.options.version, submitted=True)
            if row["task"] != turn.trace.id or not row["document"]:
                raise WorkConflict(STALE)
            draft = Draft.model_validate_json(row["document"])
            for name, digest, body in db.execute(
                "SELECT name,digest,body FROM studio_files WHERE scope='drafts' AND task=?",
                (turn.options.draft,),
            ):
                if name == "preview.png" or name.startswith("extra-"):
                    continue
                data = checked(name, digest, body)
                if name == "master.png":
                    with Image.open(BytesIO(data)) as source:
                        turn.image = source.copy()
                elif name not in {"background.png", "feature-background.png"} or draft.plate_ready:
                    (folder / name).write_bytes(data)
        if turn.image is None or not (folder / "cutout.png").is_file():
            raise StudioError("草稿缺少原图或商品主体，请重新上传。")
        return draft
