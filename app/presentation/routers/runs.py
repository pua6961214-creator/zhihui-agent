from typing import Annotated, Literal

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Request,
    UploadFile,
)
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse, Response, StreamingResponse
from starlette.concurrency import run_in_threadpool

from app.application.usecases.submission import submit_turn
from app.domain.design.models import StudioError
from app.domain.session.chat import RunOptions

from ..dependencies import StudioDep, route_for
from ..resources import asset, conversation
from ..uploads import photos

router = APIRouter()


@router.get("/api/runs/{run_id}/events")
async def events(studio: StudioDep, run_id: str, request: Request, after: int = 0):
    journal = studio.chat.log.journal
    snapshot = await run_in_threadpool(journal.read, run_id)
    if not snapshot:
        raise HTTPException(404, "找不到本轮记录。")
    cursor = request.headers.get("last-event-id")
    if cursor:
        owner, _, index = cursor.partition(":")
        if owner != run_id or not index.isascii() or not index.isdigit() or len(index) > 9:
            raise HTTPException(409, "事件游标与本轮记录不匹配。")
        after = int(index)
    if not 0 <= after <= len(snapshot["events"]):
        raise HTTPException(409, "事件游标超出范围。")
    if after == len(snapshot["events"]) and snapshot["state"] != "running":
        return Response(status_code=204)
    return StreamingResponse(
        journal.stream(run_id, after),
        media_type="text/event-stream",
        headers={"X-Accel-Buffering": "no"},
    )


@router.get("/api/runs/{run_id}/references/{index}")
def reference_image(studio: StudioDep, run_id: str, index: int):
    run = studio.chat.log.journal.read(run_id)
    if not run or not run["report"] or not 0 <= index < len(run["report"]["samples"]):
        raise HTTPException(404, "找不到参考图。")
    return asset(studio, "reports", run_id, f"reference-{index}.jpg")


@router.post("/api/runs", status_code=202)
@router.post("/api/chat")
async def send(
    studio: StudioDep,
    request: Request,
    routing: Annotated[
        tuple,
        Depends(
            route_for(
                "thread",
                "message",
                "image",
                "master",
                "style",
                "loose",
                "detail",
                "side",
                "back",
                "view_job",
                "creation_mode",
                "planning_mode",
            )
        ),
    ],
    thread: Annotated[str, Form(pattern=r"^([0-9a-f]{32})?$")] = "",
    message: Annotated[str, Form(max_length=2000)] = "",
    style: Annotated[Literal["", "garden", "warm", "cool"], Form()] = "",
    image: Annotated[UploadFile | None, File()] = None,
    master: Annotated[UploadFile | None, File()] = None,
    loose: Annotated[UploadFile | None, File()] = None,
    detail: Annotated[UploadFile | None, File()] = None,
    side: Annotated[UploadFile | None, File()] = None,
    back: Annotated[UploadFile | None, File()] = None,
    view_job: Annotated[str, Form(pattern=r"^([0-9a-f]{32})?$")] = "",
    creation_mode: Annotated[Literal["", "preview", "instant"], Form()] = "",
    planning_mode: Annotated[Literal["local", "online"], Form()] = "local",
):
    if not (message.strip() or image or view_job or (style and thread)):
        raise StudioError("请描述需求或附上一张商品底图。")
    if thread and not await run_in_threadpool(studio.chat.log.read, thread):
        raise HTTPException(404, "没有找到该对话，请新建对话。")
    route, search = routing
    img, extras = await photos(studio, image, loose, detail, side, back, view_job, master=master)
    key, timed_out = await submit_turn(
        studio,
        route,
        img,
        extras,
        thread=thread,
        text=message.strip(),
        style=style,
        search=search,
        owner=request.state.memory_owner,
        background=request.url.path.endswith("/runs"),
        timeout=request.app.state.settings.queue.timeout,
        run_sync=run_in_threadpool,
        options=RunOptions(creation=creation_mode, planning=planning_mode)
        if img and creation_mode
        else None,
    )
    result = await run_in_threadpool(conversation, studio, key)
    if timed_out:
        return JSONResponse(jsonable_encoder(result), status_code=202)
    return result
