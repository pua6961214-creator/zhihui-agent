import os
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Literal

from dotenv import dotenv_values, load_dotenv
from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.domain.design.models import StudioError
from app.domain.execution import Limits
from app.infrastructure.observability.tracing import TraceConfig

ROOT = Path(__file__).resolve().parents[2]
ASSETS = ROOT / "assets"


class QueueConfig(BaseModel):
    model_config = ConfigDict(frozen=True, hide_input_in_errors=True)
    backend: Literal["local", "redis"] = "local"
    url: str = Field(default="", repr=False)
    capacity: int = Field(default=24, ge=1, le=512)
    attempts: int = Field(default=3, ge=1, le=10)
    timeout: int = Field(default=960, ge=1, le=86400)
    lease: int = Field(default=30, ge=3, le=600)
    workers: int = Field(default=2, ge=1, le=8)
    cluster: str = Field(default="", pattern=r"^([a-zA-Z0-9_-]{1,48})?$")
    node: str = Field(default="", pattern=r"^([a-zA-Z0-9_-]{1,48})?$")
    mysql_url: str = Field(default="", repr=False)
    mysql_ca: str = Field(default="", repr=False)

    @model_validator(mode="after")
    def shared(self):
        if any((self.cluster, self.node, self.mysql_url, self.mysql_ca)) and not (
            self.backend == "redis"
            and self.cluster
            and self.node
            and self.mysql_url.startswith("mysql://")
            and self.url.startswith(("redis://", "rediss://"))
        ):
            raise ValueError("分布式模式需同时配置集群 ID、节点 ID、独立 MySQL 和共享 Redis")
        return self


class MarketSettings(BaseModel):
    model_config = ConfigDict(
        frozen=True,
        extra="forbid",
        strict=True,
        str_strip_whitespace=True,
        hide_input_in_errors=True,
    )
    taobao: bool = False
    jd: bool = False
    amazon: bool = False
    onebound_key: str = Field(default="", repr=False, max_length=2048)
    onebound_secret: str = Field(default="", repr=False, max_length=2048)
    scrapely_key: str = Field(default="", repr=False, max_length=4096)

    def enabled_platforms(self):
        return [name for name in ("taobao", "jd", "amazon") if getattr(self, name)]


@dataclass(frozen=True)
class Settings:
    data: Path = ROOT / "runtime"
    vision_url: str = ""
    vision_model: str = ""
    vision_key: str = field(default="", repr=False)
    image_url: str = ""
    image_model: str = ""
    image_key: str = field(default="", repr=False)
    chat_url: str = ""
    chat_model: str = ""
    chat_key: str = field(default="", repr=False)

    shopping: bool = False  # 显式构造的离线测试配置不联网，应用启动时按环境开启。
    markets: MarketSettings = field(default_factory=MarketSettings, repr=False)

    chat_name: str = "默认对话模型"
    native_tools: bool = False
    agent_decisions: int = 0
    draft_days: int = 7
    context_window: int = 12288
    catalog: Path | None = None
    default_id: str = "auto"
    use_legacy: bool = False
    chat_thinking: bool | None = None
    model_fake_ip: bool = False
    vector_search: bool = True
    semantic_search: bool = True
    aesthetic_model: bool = True
    market_ingest: tuple[str, ...] = ()
    mysql_ingest: bool = False
    discovery: tuple[str, ...] = ()
    reference_url: str = ""
    reference_model: str = ""
    reference_key: str = field(default="", repr=False)
    edit_url: str = ""
    edit_feature: bool = False
    edit_model: str = ""
    edit_key: str = field(default="", repr=False)
    glm_watermark_free: bool = False
    limits: Limits = field(default_factory=Limits)
    tracing: TraceConfig = field(default_factory=TraceConfig, repr=False)
    queue: QueueConfig = field(default_factory=QueueConfig, repr=False)

    copy_vision: bool = False
    copy_judge: bool = False
    copy_p8: bool = False
    multichannel: bool = True

    @classmethod
    def load(cls):
        load_dotenv(ROOT / ".env")

        def value(k):
            return os.getenv("STUDIO_" + k, "").strip()

        def flag(k):
            return value(k).lower() in {"1", "true", "on", "yes"}

        shopping = value("SHOPPING").lower() not in {"off", "false", "0", "no"}
        ingest = tuple(
            dict.fromkeys(s.strip() for s in value("MARKET_INGEST").lower().split(",") if s.strip())
        )
        if set(ingest) - {"taobao", "jd", "amazon"}:
            raise StudioError("STUDIO_MARKET_INGEST 仅支持 taobao、jd、amazon。")
        direct = os.getenv("STUDIO_DISCOVERY", "taobao,jd,amazon")
        discovery = tuple(dict.fromkeys(s.strip() for s in direct.lower().split(",") if s.strip()))
        if set(discovery) - {"taobao", "jd", "amazon"}:
            raise StudioError("STUDIO_DISCOVERY 仅支持 taobao、jd、amazon。")
        markets = MarketSettings(
            taobao=flag("TAOBAO"),
            jd=flag("JD"),
            amazon=flag("AMAZON"),
            onebound_key=value("ONEBOUND_KEY"),
            onebound_secret=value("ONEBOUND_SECRET"),
            scrapely_key=value("SCRAPELY_KEY"),
        )
        try:
            window = int(value("CONTEXT_WINDOW") or "12288")
            if not 0 <= window <= 2_000_000:
                raise ValueError
        except ValueError:
            raise StudioError("STUDIO_CONTEXT_WINDOW 需为 0 至 2000000 的整数。") from None
        try:
            limits = Limits(
                **{
                    key: int(raw)
                    for key in Limits.model_fields
                    if (raw := value("BUDGET_" + key.upper()))
                }
            )
        except ValueError:
            raise StudioError(
                "请检查 STUDIO_BUDGET_REQUESTS、IMAGES、TOKENS、SECONDS 和 FAILURE_LIMIT 的整数范围。"
            ) from None
        try:
            draft_days = int(value("DRAFT_DAYS") or "7")
            if draft_days < 1:
                raise ValueError
        except ValueError:
            raise StudioError("STUDIO_DRAFT_DAYS 请填写正整数天数。") from None
        settings = cls(
            Path(value("DATA_DIR") or ROOT / "runtime").resolve(),
            value("VISION_URL"),
            value("VISION_MODEL"),
            value("VISION_KEY"),
            value("IMAGE_URL"),
            value("IMAGE_MODEL"),
            value("IMAGE_KEY"),
            value("CHAT_URL"),
            value("CHAT_MODEL"),
            value("CHAT_KEY"),
            shopping=shopping,
            limits=limits,
            queue=QueueConfig(
                backend=value("QUEUE_BACKEND") or "redis",
                url=value("REDIS_URL"),
                capacity=value("QUEUE_CAPACITY") or 24,
                attempts=value("QUEUE_ATTEMPTS") or 3,
                timeout=value("QUEUE_TIMEOUT") or 960,
                lease=value("QUEUE_LEASE") or 30,
                workers=value("QUEUE_WORKERS") or 2,
                cluster=value("CLUSTER_ID"),
                node=value("NODE_ID"),
                mysql_url=value("CLUSTER_MYSQL_URL"),
                mysql_ca=value("CLUSTER_MYSQL_CA"),
            ),
            tracing=TraceConfig(
                local=value("TRACE_LOCAL").lower() not in {"0", "false", "no", "off"},
                mode=value("TRACE_EXPORT") or "off",
                url=value("OTLP_ENDPOINT")
                if value("TRACE_EXPORT") == "otlp"
                else value("LANGFUSE_URL"),
                secret=value("LANGFUSE_SECRET_KEY"),
                project=value("LANGFUSE_PROJECT_ID"),
                public=value("LANGFUSE_PUBLIC_KEY"),
            ),
            markets=markets,
            chat_name=value("CHAT_NAME") or "默认对话模型",
            native_tools=flag("CHAT_NATIVE_TOOLS"),
            agent_decisions=max(0, min(5, int(value("AGENT_DECISIONS") or "0"))),
            draft_days=draft_days,
            context_window=window,
            catalog=ROOT / (value("MODEL_CATALOG") or "configs/models.toml"),
            default_id=value("DEFAULT_MODEL") or "auto",
            use_legacy=flag("USE_LEGACY_CONFIG"),
            model_fake_ip=flag("MODEL_FAKE_IP"),
            vector_search=value("VECTOR_SEARCH").lower() not in {"off", "false", "0", "no"},
            semantic_search=value("SEMANTIC_SEARCH").lower() not in {"off", "false", "0", "no"},
            multichannel=value("MULTICHANNEL").lower() not in {"off", "false", "0", "no"},
            aesthetic_model=value("AESTHETIC_MODEL").lower() not in {"off", "false", "0", "no"},
            market_ingest=ingest,
            mysql_ingest=flag("MYSQL_INGEST")
            if value("MYSQL_INGEST")
            else (not value("DATA_DIR") and (ROOT / "runtime/mysql/client.cnf").is_file()),
            discovery=discovery,
            reference_url=value("REFERENCE_URL"),
            copy_judge=flag("COPY_JUDGE"),
            copy_p8=flag("COPY_P8"),
            copy_vision=flag("COPY_VISION")
            if value("COPY_VISION")
            else (
                flag("REFERENCE_ZHIPU")
                and value("REFERENCE_MODEL").lower() in ("", "glm-4.6v-flash")
            ),
            reference_model=value("REFERENCE_MODEL"),
            reference_key=value("REFERENCE_KEY"),
            edit_feature=flag("EDIT_FEATURE"),
            edit_url=value("EDIT_URL"),
            edit_model=value("EDIT_MODEL"),
            edit_key=value("EDIT_KEY"),
            glm_watermark_free=flag("GLM_WATERMARK_FREE"),
        )
        if not flag("REFERENCE_ZHIPU") and not (settings.reference_url or settings.reference_key):
            settings = replace(settings, reference_model="")
        if flag("REFERENCE_ZHIPU"):
            if (
                settings.image_url != "https://open.bigmodel.cn/api/paas/v4/images/generations"
                or not settings.image_key
                or settings.reference_key
                or settings.reference_url
            ):
                raise StudioError("智谱参考分析仅可复用本项目官方智谱生图连接，请检查配置。")
            settings = replace(
                settings,
                reference_url="https://open.bigmodel.cn/api/paas/v4/chat/completions",
                reference_model=settings.reference_model or "glm-4.6v-flash",
                reference_key=settings.image_key,
            )
        return with_globex(
            settings,
            ROOT / value("GLOBEX_ENV"),
            chat=flag("GLOBEX_CHAT"),
            image=flag("GLOBEX_GLM_IMAGE"),
        )

    @property
    def enabled(self) -> bool:
        return bool(self.image_url and self.image_model)

    @property
    def with_vision(self) -> bool:
        return bool(self.vision_url and self.vision_model)


def with_globex(settings: Settings, path: Path, *, chat: bool, image: bool) -> Settings:
    """显式选择的连接才读取 Globex，不执行 shell、不修改环境、不跨服务拼接密钥。"""
    chat = chat and not (settings.chat_url or settings.chat_key or settings.chat_model)
    image = image and not (settings.image_url or settings.image_key or settings.image_model)
    if not (chat or image):
        return settings
    try:
        if not path.is_file():
            raise OSError
        values = dotenv_values(path, interpolate=False)
    except (OSError, UnicodeError):
        raise StudioError("无法读取指定的 Globex 配置，请检查 STUDIO_GLOBEX_ENV。") from None

    def get(name):
        return (values.get(name) or "").strip()

    if chat:
        base = get("LLM_BASE_URL").rstrip("/")
        model = get("LLM_MODEL")
        thinking = get("LLM_ENABLE_THINKING").lower()
        if (
            base not in {"https://api.deepseek.com", "https://api.deepseek.com/v1"}
            or not model.startswith("deepseek-")
            or not get("LLM_API_KEY")
        ):
            raise StudioError("Globex 对话连接需要 DeepSeek 官方地址、模型和密钥。")
        if thinking not in {"", "true", "false", "1", "0"}:
            raise StudioError("请检查 Globex 的 LLM_ENABLE_THINKING 配置。")
        settings = replace(
            settings,
            chat_name="DeepSeek Flash" if model == "deepseek-flash" else "DeepSeek",
            chat_model=model,
            chat_url=base + "/chat/completions",
            chat_key=get("LLM_API_KEY"),
            chat_thinking=thinking in {"true", "1"} if thinking else None,
            native_tools=True,
        )
    if image:
        if get("EMBEDDING_BASE_URL").rstrip(
            "/"
        ) != "https://open.bigmodel.cn/api/paas/v4" or not get("EMBEDDING_API_KEY"):
            raise StudioError("复用智谱凭据需要 Globex 配置智谱官方接口与密钥。")
        settings = replace(
            settings,
            image_url="https://open.bigmodel.cn/api/paas/v4/images/generations",
            image_model="glm-image",
            image_key=get("EMBEDDING_API_KEY"),
        )
    return settings
