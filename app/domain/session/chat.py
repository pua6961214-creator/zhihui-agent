"""会话携带的是创作意图，模型不能指定文件、任务编号或外部服务。"""

from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.domain.design.models import Kind, StudioError, Style


class MissingDecision(StudioError):
    """上游返回空消息或截断消息，未给出可执行决定。"""


class ThreadBusy(StudioError):
    """对话仍在执行任务，暂时不能删除。"""


@dataclass(frozen=True)
class ToolBatch:
    calls: tuple[tuple[str, dict], ...]


class RunOptions(BaseModel):
    """留空沿用旧入口。草稿引用只由确认接口在校验版本后绑定。"""

    model_config = ConfigDict(extra="forbid", frozen=True)
    creation: Literal["", "preview", "instant"] = ""
    planning: Literal["local", "online"] = "local"
    draft: str = ""
    version: int = 0


class DesignInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    strategy: Literal["auto", "studio", "graphic", "editorial"] = "auto"
    style: Style | None = None
    scene_prompt: str = Field(default="", max_length=360)
    name: str = Field(default="", max_length=24)
    selling_points: str = Field(default="", max_length=100)
    target: Kind = Kind.SCENE
    headline: str = Field(default="", max_length=16)
    subtitle: str | None = Field(default=None, max_length=36)
    hide_text: bool = False


class Direction(DesignInput):
    action: Literal["answer", "create", "revise", "show"] = "answer"
    answer: str = Field(default="", max_length=3000)
