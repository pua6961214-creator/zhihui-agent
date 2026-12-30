"""智绘 Agent 只读工具入口。MCP 子进程不启动工作台、队列或任务恢复。"""

import io
import os
import sqlite3
from base64 import b64decode, b64encode
from contextlib import closing, contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Annotated

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import CallToolResult, ImageContent, TextContent, ToolAnnotations
from pydantic import BaseModel, Field, ValidationError

from app.application.evaluation.commercial import review_exports
from app.application.retrieval.library import VisualLibrary
from app.domain.design.models import (
    MAX_BYTES,
    CommercialCheck,
    DesignPlan,
    Kind,
    Profile,
    StudioError,
    Style,
)
from app.domain.retrieval.references import category_for
from app.infrastructure.config import ROOT
from app.infrastructure.embedding.visual_encoder import VisualEncoder
from app.infrastructure.vector.vector_index import SQLiteVectorIndex
from app.infrastructure.vision.local import LocalVision, decode
from app.infrastructure.vision.sam2 import Sam2

server = MCPServer(
    "mopian",
    title="智绘 Agent",
    instructions="本地商品图分析、参考检索和成品质检。只读，不出图、不修改方案。",
    log_level="WARNING",
)
READ_ONLY = ToolAnnotations(read_only_hint=True, destructive_hint=False, open_world_hint=False)
DATA = Path(os.getenv("STUDIO_DATA_DIR") or ROOT / "runtime").resolve()
vision = LocalVision(None, segmenter=Sam2(ROOT / "runtime/models/sam2.1-tiny"))
library = VisualLibrary(SQLiteVectorIndex(DATA), VisualEncoder())

ImageData = Annotated[
    str,
    Field(
        min_length=1,
        max_length=4 * ((MAX_BYTES + 2) // 3),
        description="单张静态 JPG、PNG 或 WebP 的纯 Base64，原文件最多 16 MiB。",
    ),
]
Name = Annotated[str, Field(max_length=24, description="商家提供的商品名称，可留空。")]
JobId = Annotated[
    str, Field(pattern=r"^(?:[0-9a-f]{32}|demo)$", description="本地已完成套图的任务 ID。")
]


class Reference(BaseModel):
    asset_id: str
    title: str
    category: str
    score: float
    demo: bool


class Matches(BaseModel):
    category: str
    subject: list[Reference]
    design: list[Reference]


@contextmanager
def _product(image_base64: str, name: str):
    try:
        data = b64decode(image_base64, validate=True)
    except ValueError:
        raise ToolError("请传图片的纯 Base64，不接受路径、网址或 data URI。") from None
    if len(data) > MAX_BYTES:
        raise ToolError("图片不能超过 16 MiB。")
    try:
        # 分离算法会检查输入旁的 mask.png，使用独立空目录避免读取其他任务的蒙版。
        with decode(data) as image, TemporaryDirectory(prefix="mopian-mcp-") as work:
            profile, subject = vision.analyze(Path(work) / "input.png", image, name.strip())
            profile.category = category_for(profile.name, profile.category) or profile.category
            with subject:
                yield image, profile, subject
    except StudioError as exc:
        raise ToolError(str(exc)) from None


@server.tool(annotations=READ_ONLY)
def inspect_product(
    image_base64: ImageData, name: Name = "", include_cutout: bool = False
) -> Annotated[CallToolResult, Profile]:
    """返回主色、主体边界、抠图方式和风险提示。include_cutout 可附带最长边 512 像素的透明 PNG 预览。"""
    with _product(image_base64, name) as (_, profile, subject):
        content = [TextContent(text=profile.model_dump_json())]
        if include_cutout:
            subject.thumbnail((512, 512))
            preview = io.BytesIO()
            subject.save(preview, "PNG")
            content.append(
                ImageContent(
                    data=b64encode(preview.getvalue()).decode("ascii"), mime_type="image/png"
                )
            )
        return CallToolResult(content=content, structured_content=profile.model_dump(mode="json"))


@server.tool(annotations=READ_ONLY)
def search_references(
    image_base64: ImageData,
    name: Name = "",
    top_k: Annotated[int, Field(strict=True, ge=1, le=6)] = 3,
    style: Style | None = None,
) -> Matches:
    """以抠图查商品主体库、原图查设计库。每库最多 top_k 条，未建库或无匹配时返回空列表。"""
    with _product(image_base64, name) as (image, profile, subject):
        category = "" if profile.category == "未确认" else profile.category

        def search(space, source):
            hits = library.search(space, source, category, top_k, style)
            return [
                Reference(
                    asset_id=h.asset.asset_id,
                    title=h.asset.title,
                    category=h.asset.category,
                    score=h.score,
                    demo=h.asset.demo,
                )
                for h in hits
            ]

        try:
            if library.index.path.resolve() != library.index.path:
                raise ToolError("仅支持本地参考库。")
            return Matches(
                category=category,
                subject=search("subject", subject),
                design=search("design", image),
            )
        except (sqlite3.Error, OSError):
            raise ToolError("无法读取本地参考库，请检查索引是否就绪。") from None


@server.tool(annotations=READ_ONLY)
def evaluate_design(job_id: JobId) -> CommercialCheck:
    """复检已完成的四张成品图，返回白底、居中、重复度及排版、文案风险，不改写任务。"""
    folder = DATA / "jobs" / job_id
    db_path = DATA / "studio.sqlite3"
    try:
        # JobStore 构造时会恢复历史任务。这里只用只读连接获取已发布的方案。
        if db_path.resolve() != db_path or folder.resolve() != folder:
            raise ToolError("仅支持本地已发布的套图。")
        with closing(sqlite3.connect(db_path.as_uri() + "?mode=ro", uri=True)) as db:
            row = db.execute(
                "SELECT plan FROM jobs WHERE id=? AND state='done'", (job_id,)
            ).fetchone()
        if not row or not row[0]:
            raise ToolError("任务不存在或尚未完成。")
        if any(path.resolve() != path for path in (folder / f"{k}.jpg" for k in Kind)):
            raise ToolError("成品图不在任务目录内。")
        plan = DesignPlan.model_validate_json(row[0])
        review_exports(folder, plan)
        if plan.commercial is None:
            raise ToolError("四张成品图尚不完整。")
        return plan.commercial
    except (sqlite3.Error, OSError, ValidationError):
        raise ToolError("无法读取本地任务，请检查工作台数据目录和成品文件。") from None


if __name__ == "__main__":
    server.run(transport="stdio")
