"""跨层数据契约。商品事实只取自输入资料，识别类别可以被用户覆盖。"""

from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, field_validator

from app.domain.design.art import (
    CreativePlan,
    ForegroundCheck,
    LayoutCheck,
    Material,
    Production,
    ProductSource,
    SceneCheck,
    SetReview,
)
from app.domain.execution import RunAudit
from app.domain.retrieval.references import Study

SIZE = 1600
MAX_BYTES = 16 * 1024 * 1024
MAX_PIXELS = 20_000_000


class StudioError(Exception):
    """可直接向用户展示的错误。"""


class CopyFormatError(StudioError):
    """视觉接口已响应，候选文案结构不符合约定。"""


class ModelHTTPError(StudioError):
    """保留可用于判断是否重试的状态码，不传递原始响应。"""

    def __init__(self, message, status, code="", retry_after=0):
        super().__init__(message)
        self.status = status
        self.code = code
        self.retry_after = retry_after


class Style(StrEnum):
    GARDEN = "garden"
    WARM = "warm"
    COOL = "cool"


class Kind(StrEnum):
    SCENE = "scene"
    WHITE = "white"
    FEATURE = "feature"
    DETAIL = "detail"


class Brief(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    name: str = Field(default="", max_length=24)
    selling_points: str = Field(default="", max_length=100)
    style: Style = Style.GARDEN
    auto_style: bool = False
    search: bool = False
    mode: Literal["local", "model"] = "local"

    @field_validator("name", "selling_points", mode="before")
    @classmethod
    def normalize(cls, s: str) -> str:
        return " ".join(s.split())


class Profile(BaseModel):
    # 同一轮只读一次包装，只缓存命中白名单的短句，不把 OCR 全文发给模型或客户端。
    _packaging: tuple[str, str, str] | None = PrivateAttr(default=None)
    _copy_cues: tuple[str, ...] = PrivateAttr(default=())
    name: str
    category: str
    color: str
    method: str
    source: str
    original_size: tuple[int, int]
    enhancement: str = ""
    foreground: ForegroundCheck | None = None
    source_bounds: tuple[int, int, int, int] | None = None
    warnings: list[str] = Field(default_factory=list)


class Copy(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    headline: str = Field(min_length=1, max_length=16)
    subtitle: str = Field(default="", max_length=36)

    @field_validator("headline", "subtitle", mode="before")
    @classmethod
    def oneline(cls, s):
        return " ".join(s.split()) if isinstance(s, str) else s


class Concept(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    category: str = Field(min_length=1, max_length=14)
    headline: str = Field(min_length=1, max_length=10)
    detail: str = Field(min_length=1, max_length=12)
    scene_note: str = Field(default="", max_length=36)
    feature: Copy | None = None
    detail_note: str = Field(default="", max_length=36)


class Shot(BaseModel):
    kind: Kind
    label: str
    text: Copy | None = None


class AdAssessment(BaseModel):
    identity: float = Field(ge=-1, le=1)
    relevance: float = Field(ge=-2, le=2)
    appeal: float = Field(ge=1, le=5)
    repetition: float = Field(ge=-1, le=1)


class CampaignReview(BaseModel):
    attempts: list[dict] = Field(default_factory=list)
    model: str = "CLIP ViT-B/32 + 智绘电商广告 v1"
    status: Literal["passed", "retained", "replaced", "unavailable", "superseded"]
    before: dict[Kind, AdAssessment] = Field(default_factory=dict)
    trial: dict[Kind, AdAssessment] = Field(default_factory=dict)
    target: Kind | None = None
    original: str = ""
    alternative: str = ""
    reason: str = ""
    summary: str


class CommercialCheck(BaseModel):
    """Measurements from final files, independent of the generative model."""

    white_occupancy: float
    white_extent: float
    border_clean: float
    center_offset: float
    minimum_difference: float
    flags: list[str] = Field(default_factory=list)
    layout_flags: list[str] = Field(default_factory=list)


class EditorialReview(BaseModel):
    anchors: dict[Kind, str] = Field(default_factory=dict)
    combinations: int = 0
    rejected: int = 0
    before: int = 0
    after: int = 0
    selected: dict[Kind, str] = Field(default_factory=dict)
    protected: list[Kind] = Field(default_factory=list)
    reasons: list[str] = Field(default_factory=list)


class CopyReference(BaseModel):
    id: str
    brand: str
    page: str
    move: str


class VoiceDraft(BaseModel):
    voice: str
    text: Copy
    scores: dict[str, int]


class SourceHit(BaseModel):
    automatic: bool = False
    source_id: str
    page: str
    kind: Literal["规格", "详情", "评价"]
    scope: Literal["本品", "同类"]
    sentiment: Literal["positive", "negative", "mixed", "neutral"] | None = None
    topic: str = ""
    specs: list[str] = Field(default_factory=list)
    concern: str = ""
    terms: list[str] = Field(default_factory=list)


class BuyerResearch(BaseModel):
    """只存受控摘要和出处，不存买家身份、评价全文、外部指令。"""

    binding: str = ""
    facts: list[str] = Field(default_factory=list)
    conflicts: list[str] = Field(default_factory=list)
    sources: list[SourceHit] = Field(default_factory=list)
    angle: str = ""
    basis: str = ""
    concern: str = ""
    motive: str = ""
    note: str = ""


class CopyProcess(BaseModel):
    """只保留已映射的可见事实、阶段结果和数量，未通过的原稿不进入作品。"""

    observation: str = "未调用"
    seen: list[str] = Field(default_factory=list, max_length=12)
    writing: str = "未调用"
    returned: int = 0
    passed: int = 0
    reviewed: int = 0
    reasons: dict[str, int] = Field(default_factory=dict)


class SellingReport(BaseModel):
    """商品事实、买家假设与通过独立检查的本地稿。不要保存原始对话、OCR 或竞品文案。"""

    facts: list[str] = Field(default_factory=list)
    primary: str = ""
    references: list[CopyReference] = Field(default_factory=list)
    compared: int = 0
    shared: int = 0
    audience: str
    concern: str
    motive: str
    process: CopyProcess | None = None
    voices: list[VoiceDraft] = Field(default_factory=list)
    reviewer: str = "未调用"
    edits: dict[str, str] = Field(default_factory=dict)
    preference: dict[str, int] = Field(default_factory=dict)
    voice_locked: bool = False
    trial: str = ""
    rejected: dict[str, int] = Field(default_factory=dict)
    choice: str = ""
    note: str = ""


class MarketingSummary(BaseModel):
    """初稿的消费情境假设，不含原始对话、OCR 全文和未采用的文案。"""

    research: BuyerResearch | None = None
    editorial: EditorialReview | None = None
    selling: SellingReport | None = None
    visual_facts: list[str] = Field(default_factory=list)
    label_fact: str = ""

    audience: str
    pain: str
    emotion: str
    basis: str
    groups: int
    evidence: dict[Kind, str] = Field(default_factory=dict)
    cases: list[str] = Field(default_factory=list)
    cue: str = ""
    copy_model: str = "未调用"
    visual_drafts: list[Copy] = Field(default_factory=list, max_length=3)
    # 只保存合格稿件的修改动作以及拒绝原因统计，不持久化未审原文。
    draft_edits: list[str] = Field(default_factory=list, max_length=3)
    draft_checks: dict[str, int] = Field(default_factory=dict)
    selected: str = ""
    selected_case: str = ""
    written_roles: list[Kind] = Field(default_factory=list)
    review_score: int | None = None
    rejections: dict[str, int] = Field(default_factory=dict)
    review_changed: bool = False


class DesignPlan(BaseModel):
    marketing: MarketingSummary | None = None
    brief: Brief
    profile: Profile
    shots: list[Shot]
    background: str
    references: Study | None = None
    layout_version: int = 1
    campaign: Literal["snack"] | None = None
    creative: CreativePlan | None = None
    production: Production | None = None
    execution: RunAudit | None = None
    materials: list[Material] = Field(default_factory=list)
    checks: dict[Kind, LayoutCheck] = Field(default_factory=dict)
    scene_checks: dict[Kind, SceneCheck] = Field(default_factory=dict)
    source: ProductSource | None = None
    review: SetReview | None = None
    commercial: CommercialCheck | None = None
    commercial_review: CampaignReview | None = None
