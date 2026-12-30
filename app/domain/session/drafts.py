"""待确认方案只存业务数据和公开选项，连接信息在执行制作时重新绑定。"""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.domain.design.models import Copy, DesignPlan, Kind, StudioError, Style
from app.domain.session.chat import Direction


class Draft(BaseModel):
    plan: DesignPlan
    direction: Direction
    request: str
    image_id: str
    image_name: str
    review_mode: Literal["off", "local", "auto", "web"] = "off"
    enhanced: bool = False
    hidden: dict[Kind, Copy] = Field(default_factory=dict)
    problem: str = ""
    last_edit: str = ""
    plate_ready: bool = False


class ShotEdit(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    headline: str | None = Field(default=None, max_length=16)
    subtitle: str | None = Field(default=None, max_length=36)
    hidden: bool | None = Field(default=None, strict=True)
    anchor: Literal["auto", "left", "center", "right"] | None = None


class DraftRef(BaseModel):
    model_config = ConfigDict(extra="forbid")
    thread: str = Field(pattern=r"^[a-f0-9]{32}$")
    version: int = Field(ge=1, strict=True)


class DraftEdit(DraftRef):
    style: Style | None = None
    shots: dict[Kind, ShotEdit] = Field(default_factory=dict)
    message: str = Field(default="", max_length=500)


class LayoutConflict(StudioError):
    """需要商家调整已确认内容才能继续制作。"""
