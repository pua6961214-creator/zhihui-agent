"""只有确认请求会创建制作任务。修改和取消都要求传入卡片显示的版本。"""

from typing import Annotated

from fastapi import APIRouter, Path, Query, Response
from starlette.concurrency import run_in_threadpool

from app.application.usecases.drafts import edit_draft
from app.application.usecases.submission import submit_turn
from app.application.usecases.works import WorkConflict
from app.domain.session.chat import RunOptions
from app.domain.session.drafts import DraftEdit, DraftRef

from ..dependencies import StudioDep
from ..resources import conversation

router = APIRouter(prefix="/api/drafts")
DraftId = Annotated[str, Path(pattern=r"^[a-f0-9]{32}$")]


@router.get("/{draft_id}/preview")
def preview(
    studio: StudioDep, draft_id: DraftId, thread: Annotated[str, Query(pattern=r"^[a-f0-9]{32}$")]
):
    return Response(
        studio.drafts.preview(draft_id, thread),
        media_type="image/png",
        headers={"Cache-Control": "private, no-store"},
    )


@router.patch("/{draft_id}")
def edit(studio: StudioDep, draft_id: DraftId, change: DraftEdit):
    version = studio.drafts.edit(draft_id, change, edit_draft)
    result = conversation(studio, change.thread)
    # 保存后可能有另一窗口紧接着提交修改。禁止“保存并确认”使用未见过的版本。
    saved = next(
        (t["draft"] for t in result["turns"] if t.get("draft", {}).get("id") == draft_id), None
    )
    if not saved or saved["version"] != version:
        raise WorkConflict("方案已再次更新，请查看最新内容后确认。")
    return result


@router.delete("/{draft_id}")
def cancel(studio: StudioDep, draft_id: DraftId, ref: DraftRef):
    studio.drafts.cancel(draft_id, ref)
    return conversation(studio, ref.thread)


@router.post("/{draft_id}/confirm", status_code=202)
async def confirm(studio: StudioDep, draft_id: DraftId, ref: DraftRef):
    existing, draft = await run_in_threadpool(studio.drafts.target, draft_id, ref)
    if not existing:
        route = studio.registry.combine("local", draft.image_id, draft.review_mode)
        await submit_turn(
            studio,
            route,
            None,
            {},
            thread=ref.thread,
            text="确认方案，开始出图",
            style="",
            search=draft.review_mode != "off",
            owner="",
            background=True,
            timeout=0,
            run_sync=run_in_threadpool,
            options=RunOptions(draft=draft_id, version=ref.version),
        )
    return await run_in_threadpool(conversation, studio, ref.thread)
