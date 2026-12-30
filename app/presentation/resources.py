from fastapi import HTTPException
from fastapi.responses import FileResponse, Response

from app.composition import Studio
from app.domain.design.models import Kind
from app.domain.session.chat import Direction


def card(thread, row, draft):
    plan = draft.plan
    shots = []
    for shot in plan.shots:
        copy = shot.text or draft.hidden.get(shot.kind)
        shots.append(
            {
                "kind": shot.kind,
                "label": shot.label,
                "headline": copy.headline if copy else "",
                "subtitle": copy.subtitle if copy else "",
                "hidden": shot.text is None,
                "anchor": plan.production.anchors.get(shot.kind, "auto"),
                "placement": "center"
                if shot.kind == Kind.WHITE
                else getattr(plan.creative.story, shot.kind).anchor,
            }
        )
    return {
        "id": row["id"],
        "version": row["version"],
        "expires": row["expires"],
        "task": row["task"],
        "product": plan.profile.name,
        "style": plan.brief.style,
        "shots": shots,
        "preview_url": f"/api/drafts/{row['id']}/preview?thread={thread}",
        "enhanced": draft.enhanced,
        "image_name": draft.image_name,
        "online_image": draft.image_id != "local",
        "plate_ready": draft.plate_ready,
        "problem": draft.problem,
        "last_edit": draft.last_edit,
    }


def conversation(studio: Studio, thread: str):
    studio.drafts.collect()
    rows = studio.chat.log.read(thread)
    if not rows:
        raise HTTPException(404, "没有找到对话。")
    latest = None
    drafts = studio.drafts.for_thread(thread)
    for turn in rows:
        direction = Direction.model_validate_json(turn.pop("direction"))
        if entry := drafts.get(turn.get("run", {}).get("id")):
            turn["draft"] = card(thread, *entry)
        if turn.pop("has_preview", False):
            turn["preview_url"] = f"/api/threads/{thread}/turns/{turn['seq']}/preview"
        if turn["job"] and turn["job"]["state"] == "done":
            latest = turn["job"]["id"]
        if direction.action == "show" and latest:
            turn["reference"] = {"id": latest, "kind": direction.target}
    return {"id": thread, "turns": rows}


def asset(studio: Studio, scope, key, name):
    item = studio.store.asset(scope, key, name)
    if item is None:
        raise HTTPException(404, "图片已丢失，请重新生成。")
    if isinstance(item, bytes):
        return Response(
            item,
            media_type="image/png" if name.endswith(".png") else "image/jpeg",
            headers={"Cache-Control": "private, no-store"},
        )
    return FileResponse(item)
