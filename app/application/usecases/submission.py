"""统一两种任务后端的入口。调用方提供异步读图和阻塞调用的执行方式。"""

import asyncio
import uuid

from app.domain.design.models import StudioError


class CapacityExceeded(Exception):
    pass


async def submit_job(studio, route, brief, load_photos, run_sync) -> str:
    if studio.tasks:
        image, extras = await load_photos()
        job_id, _ = await run_sync(studio.tasks.enqueue, route, image, extras, brief=brief)
        return job_id

    # 本机模式先占名额再解码。提交后的释放由任务完成回调负责。
    if not studio.slots.acquire(blocking=False):
        raise CapacityExceeded("还有多套图片正在生成，请稍后重试。")
    try:
        image, extras = await load_photos()
        job_id = uuid.uuid4().hex
        studio.submit(job_id, image, brief, route, extras=extras)
    except BaseException:
        studio.slots.release()
        raise
    return job_id


async def submit_turn(
    studio,
    route,
    image,
    extras,
    *,
    thread,
    text,
    style,
    search,
    owner,
    background,
    timeout,
    run_sync,
    options=None,
) -> tuple[str, bool]:
    """返回对话 ID 和同步等待是否超时。超时只结束等待，任务继续执行。"""
    if not studio.tasks:
        key, task = await run_sync(
            studio.chat.start,
            thread,
            text,
            image,
            style,
            route,
            search,
            background,
            extras,
            owner,
            options=options,
        )
        if not background:
            await run_sync(task.result)
        return key, False

    task_id, key = await run_sync(
        studio.tasks.enqueue,
        route,
        image,
        extras,
        thread=thread,
        text=text,
        style=style,
        search=search,
        owner=owner,
        options=options,
    )
    if background:
        return key, False
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while True:
        run = await run_sync(studio.chat.log.journal.read, task_id)
        if not run or run["state"] == "done":
            return key, False
        if run["state"] == "failed":
            raise StudioError(run["events"][-1]["detail"])
        if loop.time() >= deadline:
            return key, True
        await asyncio.sleep(0.25)
