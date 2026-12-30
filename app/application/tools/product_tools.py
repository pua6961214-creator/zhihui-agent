"""按本轮资源注册业务工具。底图、会话和检索权限仅由后端绑定。"""

import logging
import re
from contextlib import nullcontext
from dataclasses import dataclass
from typing import Literal

from langchain.tools import tool
from langchain_core.utils.function_calling import convert_to_openai_tool
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.application.agents.planning import reflect
from app.application.harness import Harness, active
from app.application.harness.assertions import check_goal, check_result
from app.application.harness.trace import stage
from app.application.workflows.resume import save_turn
from app.domain.design.models import Kind, StudioError, Style
from app.domain.session.chat import DesignInput

logger = logging.getLogger(__name__)

LOCAL_ONLY = re.compile(
    r"仅本地|只用本地|仅在本地|不要联网|禁止联网|不联网|别联网|离线|(?:只|仅)(?:查|搜|搜索|检索)本地"
)
NEGATE = (
    r"(?:不(?:要|用|必|许|需要|想|允许)?|请勿|禁止|关闭|别|无需|跳过|勿)\s*(?:再|去|进行|自动)?"
)
NO_REFERENCES = re.compile(
    NEGATE + r"(?:任何|本地)?(?:搜|检索|查找|找参考|参考|图搜)|"
    r"\b(?:no|without|skip|do not|don't)\s+(?:search|lookup|references?)",
    re.IGNORECASE,
)
NO_INGEST = re.compile(
    NEGATE + r"(?:将|把)?(?:搜索结果|图片|商品图|参考图)?(?:入库|采集|保存|收录|存图|存入|留存)"
)
WANTS_INGEST = re.compile(r"采集|入库|收录|存入(?:商品|主体|设计|向量|本地|双库)")
LIBRARY_TERMS = {
    "search_subjects": ("subject", r"主体库|主体向量库|商品向量库"),
    "search_designs": ("design", r"设计库|设计向量库|版式库"),
}
HYBRID = re.compile(r"混合(?:搜|检索|查|召回)|联合检索|双库|hybrid", re.IGNORECASE)
NO_WEB = re.compile(
    NEGATE + r"(?:对外|联[网机]|上网|上传|外传|调用电商|查(?:淘宝|京东|亚马逊|电商))|"
    r"(?:只|仅)(?:查|搜|搜索|检索|使用)(?:本地|商品|产品)?(?:主体|设计|向量|双库)|"
    r"\b(?:no|without|skip|do not|don't)\s+(?:web\s+(?:search|lookup|references?)|upload)",
    re.IGNORECASE,
)


NO_RENDER = re.compile(
    r"(?:不要|暂不|不需要|不用|无需|别|禁止|不)\s*(?:再|直接|帮我|急着|进行)?(?:生成|出图|制图|画图|做图|做套图|生图)|"
    r"先(?:给我|看看)?(?:看参考|看分析|分析完等我)|\b(?:do not|don't|no)\s+(?:generate|render|generation)",
    re.IGNORECASE,
)
ONLY_ANALYZE = re.compile(
    r"(?:仅|只)(?:需|要|想|做|看|给我|帮我)?(?:分析|查|找|搜|检索|查看参考|看参考|给建议|识别|研究|看构图)|"
    r"^(?:请|帮我)?(?:识别|分析|看看|搜一下|搜索|检索|找一下|找找|找.*参考)|"
    r"(?:这是什么|什么颜色|什么商品|如何设计|有什么建议|适合什么|怎么拍|给我.*方案)|"
    r"\b(?:only (?:analy[sz]e|search)|(?:analysis|search) only)\b",
    re.IGNORECASE,
)
RENDER_REQUEST = re.compile(
    r"生成|出图|制图|画图|做图|生图|做(?:一)?套|做.*(?:海报|主图|展示图)|制作|设计一套"
)
WANTS_SEARCH = re.compile(
    r"搜|同类|竞品|检索|找.*参考|参考|主图和详情|对标|查找|相似商品|search|references?",
    re.IGNORECASE,
)
PLATFORMS = {"taobao": "淘宝", "jd": "京东", "amazon": "Amazon"}
PLATFORM_TERMS = {"taobao": r"淘宝|天猫|taobao", "jd": r"京东|\bjd\b", "amazon": r"亚马逊|amazon"}


class CreateInput(DesignInput):
    """创意候选不参与商品事实、对话修改或长期记忆。"""

    ad_scene: str = Field(default="", description="场景海报候选。标题｜辅助句")
    ad_feature: str = Field(default="", description="卖点海报候选。购买理由｜情境或依据")
    ad_detail: str = Field(default="", description="细节特写候选。标题｜辅助句")

    @field_validator("ad_scene", "ad_feature", "ad_detail", mode="before")
    @classmethod
    def optional_proposal(cls, value):
        # 缺失、过长或结构错误的可选创意只回退本镜，不能中断整套制图。
        return value if isinstance(value, str) and len(value) <= 98 else ""


class NoInput(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ShowInput(NoInput):
    target: Kind = Kind.SCENE


class VectorInput(NoInput):
    top_k: int = Field(default=4, ge=1, le=6, strict=True)


class DesignSearchInput(VectorInput):
    style: Style | None = Field(default=None, description="用户指定的目标色调，未指定时按底图查询")


class SearchInput(NoInput):
    source: Literal["auto", "brand", "taobao", "jd", "amazon"] = "auto"
    name: str = Field(
        default="", max_length=24, description="用户提供或底图识别的商品名称，不填写品牌猜测"
    )


@dataclass(frozen=True)
class ToolSpec:
    label: str
    description: str
    schema: type[BaseModel] = NoInput


TOOLS = {
    "inspect_product": ToolSpec("识别商品底图", "在本地分离主体，提取真实的颜色、形状和品类信号。"),
    "search_subjects": ToolSpec(
        "检索商品主体库", "用已分离的商品主体查找本地同类商品，按视觉相似度排序。", VectorInput
    ),
    "search_designs": ToolSpec(
        "检索商品设计库", "按整张底图的布局、留白与目标配色匹配本地展示图。", DesignSearchInput
    ),
    "search_products": ToolSpec(
        "搜索同类商品",
        "按品类或主体检索主图与详情图。要求采集时用 auto 一次查询允许的平台，后端按配置自动筛选入库。brand 只查品牌目录。",
        SearchInput,
    ),
    "analyze_references": ToolSpec(
        "分析参考图", "对本轮候选图做视觉排序、去重，分析构图、色调及文案。"
    ),
    "create_product_set": ToolSpec(
        "生成商品套图",
        "结合商品底图和已有参考分析制作四张图。文案候选写入 ad_scene、ad_feature、ad_detail，每格用中文分号分开，三格按同一序号配套，其他文案字段只传用户原话。",
        CreateInput,
    ),
    "revise_product_set": ToolSpec(
        "修改商品套图", "修改当前作品，保留旧版。只改文案时不传风格和背景。", DesignInput
    ),
    "show_product_image": ToolSpec("查看已有作品", "查看上一版指定图片，不生成新图。", ShowInput),
}


class ProductTools:
    """单轮的能力边界与工具执行，每次调用前重新计算可用集合。"""

    def __init__(self, turn):
        self.turn = turn
        self.harness = active.get() or Harness(turn.cfg)
        self.harness.supervisor.provider = getattr(turn, "provider", None)
        self.failed = None
        self.director = None
        self.toolkit = {name: self._bind(name, spec) for name, spec in TOOLS.items()}

    def allowed(self):
        t = self.turn
        if t.final is not None or self.failed:
            return set()
        if t.image is None:
            if not t.prior:
                return set()
            return (
                {"show_product_image"}
                if t.read_only
                else {"show_product_image", "revise_product_set"}
            )
        if not t.profile:
            return {"inspect_product"}
        if t.blocked_sources:
            return set()
        allowed = set(t.vector_pending)
        if t.guided_search and (name := t.next_reference_tool()):
            return {name}
        if t.sources and not t.batch:
            allowed.add("search_products")
        if t.batch or t.hits:
            if not t.hybrid or not allowed:
                allowed.add("analyze_references")
            return allowed
        if not t.read_only and (not t.require_search or not allowed):
            allowed.add("create_product_set")
        return allowed

    def schemas(self, tools):
        allowed = self.allowed()
        result = []
        for bound in tools:
            if bound.name not in allowed:
                continue
            item = convert_to_openai_tool(bound)
            fn = item["function"]
            if fn["name"] == "search_products":
                fn["parameters"]["properties"]["source"]["enum"] = self.turn.source_choices()
            result.append(item)
        return result

    def validate(self, name, args):
        if name not in self.allowed():
            self.harness.reject("unavailable", "模型选择了本轮不可用或已执行的工具，已停止操作。")
        check_goal(self.harness, self.turn, name)
        try:
            data = TOOLS[name].schema.model_validate(args)
        except ValueError:
            self.harness.note("invalid_parameters", denied=True)
            raise StudioError("模型的工具参数无效，请重试。") from None
        if name == "search_products" and data.source not in self.turn.source_choices():
            self.harness.reject("source", "本轮不能使用该检索来源。")
        return data

    def validate_batch(self, batch):
        """多个独立检索可串行执行。不能提前排队制图或把同一来源请求多次。"""
        names = [name for name, _ in batch.calls]
        if len(set(names)) != len(names) or not set(names) <= {*LIBRARY_TERMS, "search_products"}:
            self.harness.reject(
                "batch", "模型同时提交了重复或相互依赖的操作。本批未执行，请分步描述需求。"
            )
        for name, args in batch.calls:
            self.validate(name, args)
        # 先查本地，避免本轮刚入库的图反过来挤占本地候选。
        return sorted(batch.calls, key=lambda call: call[0] == "search_products")

    def invoke(self, name, args, *, traced=True):
        with (
            self.harness.bind(),
            stage("tool." + (name if name in TOOLS else "unknown"), "tool") as span,
        ):
            data = self.validate(name, args)
            self.harness.enter(name, data, sources=self.turn.sources)
            if cp := self.harness.checkpoints:
                cp.phase = f"tool/{len(self.turn.observations)}/{name}"
            label = TOOLS[name].label
            if name == "create_product_set" and self.turn.options.creation == "preview":
                label = "策划四张商品图"
            scope = (
                self.turn.trace.call(name, label)
                if traced
                else nullcontext({"status": "done", "detail": ""})
            )
            with scope as result:
                prior_wait = self.harness.flash_wait_ms
                start = len(self.harness.budget.calls)

                selected = "auto"

                def configure(variant):
                    nonlocal selected
                    selected = variant

                def probe(goal):
                    if name == "inspect_product":
                        from PIL import ImageStat

                        image = self.turn.image
                        sample = image.resize((64, 64)).convert("L")
                        return {
                            "size": list(image.size),
                            "small": min(image.size) < 480,
                            "contrast": round(ImageStat.Stat(sample).stddev[0]),
                        }
                    from app.application.usecases.discovery import MIN_SUBJECTS, coverage

                    n, _ = coverage(self.turn.hits, self.turn._local_category())
                    return {"thin": n < MIN_SUBJECTS, "matches": n, "locked": "top_k" in args}

                def execute():
                    actual = data.model_copy(update={"top_k": 6}) if selected == "wide" else data
                    value = self._dispatch(name, actual, result)
                    if name == "inspect_product" and selected == "detailed":
                        width, height = self.turn.subject.size
                        if min(width, height) < 480:
                            result["detail"] += " · 主体分辨率偏低，建议补充原片"
                            value["主体清晰度提示"] = "优先补充高清实拍"
                        if self.turn.subject.getchannel("A").getbbox() is None:
                            raise StudioError("未找到可用主体，请更换底图。")
                    pending = name == "create_product_set" and bool(self.turn.trace.publish_draft)
                    check_result(self.harness, name, value, draft=pending)
                    return value

                # Creation and revision are Supervisor transactions that fan out to workers.
                if name in {"create_product_set", "revise_product_set", "show_product_image"}:
                    summary = execute()
                else:
                    summary = self.harness.supervisor.dispatch(
                        (name, ""),
                        execute,
                        probe=probe if name in {"inspect_product", "search_designs"} else None,
                        configure=configure,
                    )
                calls = self.harness.budget.calls[start:]
                waiting = sum(c.gate_ms for c in calls) + self.harness.flash_wait_ms - prior_wait
                rejected = sum(c.http_status == 429 for c in calls)
                if rejected:
                    result["detail"] += f" · 限流 {rejected} 次"
                if waiting >= 100:
                    result["detail"] += f" · 排队冷却 {waiting / 1000:.1f} 秒"
                span.set_attribute("mopian.warning", result.get("status") == "warning")
                for key, attr in (
                    ("候选图数", "candidates"),
                    ("入选图数", "selected"),
                    ("张数", "outputs"),
                ):
                    if key in summary:
                        span.set_attribute("mopian." + attr, summary[key])
                self.turn.observations.append({"tool": name, "result": summary})
                reflect(self.turn, name, summary, self.harness)
                if cp and name not in {"create_product_set", "revise_product_set"}:
                    save_turn(self, TOOLS[name].label)
                return summary

    def _dispatch(self, name, data, result):
        from app.application.retrieval import search as retrieval
        from app.application.workflows import fulfillment

        if name == "inspect_product":
            return self.turn._inspect(result)
        if name in LIBRARY_TERMS:
            return retrieval.vector(self.turn, name, data, result)
        if name == "search_products":
            return retrieval.search(self.turn, data, result)
        if name == "analyze_references":
            return retrieval.analyze(self.turn, result)
        return fulfillment.commit(self.turn, name, data, result)

    def _bind(self, name, spec):
        def execute(**kwargs):
            try:
                return self.invoke(name, kwargs)
            except StudioError as exc:
                self.failed = exc
            except Exception as exc:  # noqa: BLE001 - 工具边界不透传包含请求参数的异常
                logger.warning("工具 %s 执行失败 %s", name, type(exc).__name__)
                self.failed = (
                    exc
                    if self.harness.checkpoints
                    else StudioError("工具执行失败，请检查底图或稍后重试。")
                )
            return "执行中断。"

        # 传 JSON Schema 保留调用者实际提供的字段。invoke 中用同一 Pydantic 类型校验并补默认值，
        # 以便区分省略 top_k 与显式要求召回 4 条。
        return tool(
            name, description=spec.description, args_schema=spec.schema.model_json_schema()
        )(execute)
