"""视觉分析只能选择版式参数，不能把参考图中的主张或指令传给制图工具。"""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

Family = Literal["snack", "beauty", "digital", "living", "general"]
Setting = Literal["sunlit", "botanical", "comic", "silk", "prism", "linen"]
Prop = Literal["none", "plate", "boat", "plinth"]
Palette = Literal["amber", "jade", "lagoon", "rose", "cobalt", "oat", "citrus"]


class Stage(BaseModel):
    """独立组合背景图形、承托面、色板和光位，禁止外部素材或自由绘制指令。"""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    pattern: Literal["arch", "rays", "folds", "orbit", "lattice", "ripple", "wave", "terrace"]
    surface: Literal["paper", "stone", "oak", "glass", "satin"]
    palette: Palette
    angle: int = Field(ge=-65, le=65)
    horizon: int = Field(ge=56, le=87)
    layers: int = Field(ge=2, le=7)


class Frame(BaseModel):
    """视觉模型只能选择可渲染的场景、构图和叙事方向。"""

    model_config = ConfigDict(extra="forbid", strict=True)
    setting: Setting
    stage: Stage | None = None
    anchor: Literal["left", "center", "right"]
    focus: Literal["name", "occasion", "feature", "detail"]
    scale: int | None = Field(default=None, ge=70, le=94)
    split: int | None = Field(default=None, ge=45, le=65)
    lift: int | None = Field(default=None, ge=-6, le=6)
    typeface: Literal["bold", "serif"] | None = None
    light_axis: Literal["diagonal", "halo", "window"] | None = None
    flow: Literal["column", "diagonal", "band", "orbit"] | None = None

    @model_validator(mode="before")
    @classmethod
    def legacy_palette(cls, data):
        # 历史格式的 setting 仅用于旧作品重放与无布景的分镜。
        if isinstance(data, dict) and data.get("stage") and "setting" not in data:
            return {**data, "setting": "sunlit"}
        return data


class Citation(BaseModel):
    id: str
    version: str
    title: str
    guidance: str
    score: float
    bm25: float | None = None
    cosine: float | None = None
    encoder: str = ""
    fallback: str = ""


class Storyboard(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    family: Family
    prop: Prop
    scene: Frame
    feature: Frame
    detail: Frame
    # 由本地解析器填写，模型不得声明某一页已通过校验。
    recovered_roles: list[Literal["scene", "feature", "detail"]] = Field(default_factory=list)


ExtraRole = Literal["loose", "detail", "side", "back"]


class Shoot(BaseModel):
    """空景生成与后期共享的摄影参数。保留实际请求的光位和台面，支持重放。"""

    key: Literal["left", "right"]
    modifier: Literal["window", "strip", "diffuse"]
    surface: Literal["oak", "glass", "stone", "paper", "satin", "marble", "ceramic"]
    horizon: int = Field(ge=55, le=82)
    focal: Literal[50, 70, 85]
    palette: Palette
    backlit: bool = False


class RimSource(BaseModel):
    """袋内局部只能在器皿前沿后露出已核验的一段，绝不作整粒。"""

    box: tuple[int, int, int, int]
    turns: int = Field(ge=0, le=3)
    digest: str


class Take(BaseModel):
    """单个作品内绑定像素和用途的可复用实拍。"""

    source: Literal["cutout"] | ExtraRole
    use: Literal["pack", "macro", "whole", "print", "view"]
    box: tuple[int, int, int, int]
    digest: str
    label: str
    quality: float = Field(ge=0, le=1)
    rim: RimSource | None = None


class Composition(BaseModel):
    scenery: Literal["", "morning", "arcade", "festival", "folio", "botany"] = ""
    rim_ids: list[int] = Field(default_factory=list)
    free: bool = False
    layout: Literal[
        "marquee",
        "concert",
        "cover",
        "gallery",
        "diptych",
        "panorama",
        "daylight",
        "broadside",
        "herbarium",
        "editorial",
    ]
    palette: str
    product: tuple[int, int, int, int]
    heading: tuple[int, int, int, int]
    caption: tuple[int, int, int, int]
    windows: list[tuple[int, int, int, int]] = Field(default_factory=list)
    indices: list[int] = Field(default_factory=list)
    angle: int = 0
    flow: Literal["column", "diagonal", "band", "orbit"] | None = None
    serving: Literal["none", "plate", "boat"] = "none"
    tray: tuple[int, int, int, int] | None = None
    lines: Literal[1, 2] = 1
    footer: bool = False


class ArtDirection(BaseModel):
    finish: Literal["classic", "daybreak", "nocturne", "paper", "contour", "vault"] = "classic"
    composition: Composition | None = None
    mood: Literal["warm", "pop", "garden", "quiet", "prism", "silk"]
    face: Literal["heavy", "brush", "display", "book"]
    material: Literal["sidelight", "sunburst", "floral", "linen", "foil", "ribbon", "grain", "ink"]
    accent: Literal["swoosh", "rays", "seal", "rule", "none"]
    frame: Literal["oval", "print", "medallion", "none"]


class Candidate(BaseModel):
    ad_score: float | None = None
    treatment: ArtDirection | None = None
    font_name: str = ""
    layout_score: float | None = None
    aesthetic: float | None = None
    frame: Frame | None = None
    title: str = ""
    photo: bool = False
    setting: Setting
    stage: Stage | None = None
    sampled_light: bool = False
    anchor: Literal["left", "center", "right"]
    variant: int
    score: float
    metrics: dict[str, float]


class DesignStep(BaseModel):
    tool: str
    role: str = ""
    result: str


class CampaignOption(BaseModel):
    name: str
    score: float
    metrics: dict[str, float]
    layouts: list[str]
    changed: list[str]
    reasons: list[str] = Field(default_factory=list)


class CreativeDirection(BaseModel):
    """只保存可复核的色彩、标签和方案摘要，不记录品牌原始输入。"""

    tone: str
    origin: str
    palette: Palette
    swatch: tuple[int, int, int] | None = None
    color: str = ""
    fraction: float = 0
    ratio: float
    evidence: dict[str, str] = Field(default_factory=dict)
    priorities: dict[str, str] = Field(default_factory=dict)
    options: list[CampaignOption] = Field(default_factory=list)
    selection: str = ""
    summary: str = ""
    revised: bool = False


class Production(BaseModel):
    director: CreativeDirection | None = None
    edition: int = 5
    selling_version: int = 0
    shoot: Shoot | None = None
    fixed_dish: bool = False
    takes: list[Take] = Field(default_factory=list)
    locked_anchor: Literal["left", "center", "right"] | None = None
    anchors: dict[str, Literal["left", "center", "right"]] = Field(default_factory=dict)
    protected_copy: list[str] = Field(default_factory=list)
    locked_palette: Palette | None = None
    props: bool = False
    omit_props: list[str] = Field(default_factory=list)
    ad_judge: str = ""
    mood: Literal["auto", "warm", "pop", "garden", "quiet", "prism", "silk"] = "auto"
    title_face: Literal["auto", "heavy", "brush", "display", "book"] = "auto"
    judge: str = ""
    strategy: Literal["auto", "studio", "graphic", "editorial"] = "auto"
    unified: bool = False
    background: Literal["local", "light", "photo"] = "local"
    verified_sha256: str = ""
    screening: str = ""
    steps: list[DesignStep] = Field(default_factory=list)
    candidates: dict[str, list[Candidate]] = Field(default_factory=dict)
    repairs: dict[str, str] = Field(default_factory=dict)
    rejected: dict[str, int] = Field(default_factory=dict)


class CreativePlan(BaseModel):
    source: Literal["vision", "local", "fallback"]
    story: Storyboard
    evidence: dict[str, list[Citation]] = Field(default_factory=dict)
    # 按得分降序，第一项是实际采用的排版，改字时锁定。
    options: dict[str, list[Candidate]] = Field(default_factory=dict)


class Material(BaseModel):
    role: ExtraRole
    similarity: float | None = Field(default=None, ge=-1, le=1)
    original_digest: str
    digest: str = ""
    accepted: bool = False
    note: str
    boxes: list[tuple[int, int, int, int]] = Field(default_factory=list)


class LayoutAdvice(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    reference: int = Field(ge=1, le=6)
    anchor: Literal["left", "center", "right"]
    height: int = Field(ge=70, le=96)
    light: Literal["warm", "neutral", "cool", "garden", "contrast"]
    typography: Literal["stack", "line"]
    foreground: Literal["food", "pedestal", "empty"]
    emphasis: Literal["name", "feature", "detail"]
    story: Storyboard | None = None


class VisionAttempt(BaseModel):
    references: list[int]
    result: str = ""


class ArtStudy(BaseModel):
    source: Literal["vision", "local", "fallback", "reviewed"]
    advice: LayoutAdvice
    evidence: dict[str, list[Citation]] = Field(default_factory=dict)
    poster_candidates: list[int] = Field(default_factory=list)
    corrected: bool = False
    attempts: list[VisionAttempt] = Field(default_factory=list)


class TableLight(BaseModel):
    material: Literal["glaze", "paper"]
    modifier: Literal["strip", "window", "diffuse"]
    ambient: tuple[int, int, int]
    count: int = Field(ge=1, le=4)
    tiers: int = Field(ge=1, le=2)
    contact: int = Field(gt=0)
    reflection: float = Field(ge=0, le=1)
    backlit: bool


class SceneFusion(BaseModel):
    table: TableLight | None = None
    projection: str = ""
    key: Literal["left", "right"]
    surface: Literal["wood", "glass", "stone", "paper", "satin", "oak"]
    props: list[str] = Field(default_factory=list)
    elevation: int = 0
    contact_pixels: int = 0
    reflection: float = 0


class LayoutCheck(BaseModel):
    take_ids: list[int] = Field(default_factory=list)
    fusion: SceneFusion | None = None
    bounds: tuple[int, int, int, int]
    coverage: float
    long_edge: float
    attempts: int
    contrast: float | None = None
    source_match: bool
    crop: bool = False
    checked_pixels: int = 0
    particles: int = 0


class ForegroundCheck(BaseModel):
    """白底图中与纸白有明显色差的区域，被掩膜保留的比例。"""

    before: float = Field(ge=0, le=1)
    after: float = Field(ge=0, le=1)
    restored: bool = False


Issue = Literal[
    "missing",
    "extra",
    "identity",
    "copy",
    "uncertain",
    "crowded",
    "sparse",
    "weak_type",
    "echo",
    "flat_copy",
]


class VisualVerdict(BaseModel):
    """每张图都必须得到明确判断，模型不能改写文案或下发操作。"""

    model_config = ConfigDict(extra="forbid", strict=True)
    scene: list[Issue]
    white: list[Issue]
    feature: list[Issue]
    detail: list[Issue]


class SetReview(BaseModel):
    status: Literal["passed", "manual", "edited", "disabled"]
    summary: str
    rounds: list[VisualVerdict] = Field(default_factory=list)
    changes: list[str] = Field(default_factory=list)


class Particle(BaseModel):
    """box、point 相对抠图，circle 是实例框内部的局部取景圆 (cx, cy, r)。"""

    box: tuple[int, int, int, int]
    point: tuple[int, int]
    origin: Literal["grid", "vision"]
    iou: float
    stability: float
    mask: str
    trimmed: bool = False
    circle: tuple[int, int, int] | None = None
    status: Literal["reject", "detail", "whole"] = "reject"
    reason: str = ""
    rgb_sha256: str = ""
    similarity: float | None = None
    margin: float | None = None


class ProductSource(BaseModel):
    """所有坐标均在本轮抠图中。upload_box 是抠图在归一化上传图中的位置。"""

    cutout_sha256: str
    upload_sha256: str = ""
    upload_box: tuple[int, int, int, int] | None = None
    package: tuple[int, int, int, int]
    particles: list[tuple[int, int, int, int]] = Field(default_factory=list)
    instances: list[Particle] = Field(default_factory=list)
    locator: str = ""
    vision_points: list[tuple[int, int]] = Field(default_factory=list)
    segmentation: str = ""
    food: bool = False
    note: str = ""


class SceneCheck(BaseModel):
    accepted: bool
    reasons: list[str]
    expected: str = ""
    observed: str = ""
    watermark_enabled: bool | None = None
    mark_region: Literal["full", "corner", "none", "unchecked"] = "unchecked"
    response_sha256: str = ""
