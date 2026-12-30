"""主 Agent 每轮持有的商品、候选和作品。图片和检索凭据始终留在服务端。"""

import logging
import re
import shutil
from dataclasses import replace
from types import SimpleNamespace

from app.application.context import SessionContext, messages
from app.application.context.summary import RESET, scope
from app.application.harness import recovery
from app.application.memory import COMMAND
from app.application.memory.selector import Recall
from app.application.product.masks import SAM_METHOD
from app.application.product.materials import recognition_image
from app.application.retrieval.search_terms import local_terms, product_request, visual_terms
from app.application.tools.product_tools import (
    HYBRID,
    LIBRARY_TERMS,
    LOCAL_ONLY,
    NO_INGEST,
    NO_REFERENCES,
    NO_RENDER,
    NO_WEB,
    ONLY_ANALYZE,
    PLATFORM_TERMS,
    PLATFORMS,
    RENDER_REQUEST,
    WANTS_INGEST,
    WANTS_SEARCH,
    ProductTools,
)
from app.domain.catalog.discovery import QUERIES, SearchTerms
from app.domain.design.models import Brief, StudioError, Style
from app.domain.retrieval.references import category_for
from app.domain.retrieval.visual import SPACES
from app.domain.session.chat import Direction, RunOptions

logger = logging.getLogger(__name__)


class ProductTurn:
    def __init__(self, studio, trace, turns, text, image, style, route, search, *, options=None):
        self.studio = studio
        self.options = options or RunOptions()
        self.thread = ""
        self.queued = False
        self.trace = trace
        self.text = text
        self.image = image
        self.extras = {}
        self.memory_owner = ""
        self.recall = Recall()
        self.style = style
        window = getattr(route.settings, "context_window", 0)
        context = None
        if window:
            turns = [] if RESET.fullmatch(text) else scope(turns, image is not None)
            context = SessionContext(
                turns, text, getattr(studio, "history_index", None), window, studio.chat.log.preview
            )
        self.prior = next(
            (t["job"] for t in reversed(turns) if t["job"] and t["job"]["state"] == "done"), None
        )
        self.plan = self.prior["plan"] if self.prior else None
        self.product = self.plan.profile.name if self.plan else ""
        self.recent = [
            t
            for t in turns[-6:]
            if t.get("run", {}).get("state") != "failed"
            and (t["attached"] or not COMMAND.fullmatch(t["prompt"]))
        ]
        self.history = context or messages(self.recent)
        constraints = text
        if image is not None and not self.prior:
            # 只继承本张图片前的文字要求，不让上一次独立分析的限制影响下一张图。
            last_photo = max((i for i, t in enumerate(self.recent) if t["attached"]), default=-1)
            constraints = "\n".join([t["prompt"] for t in self.recent[last_photo + 1 :]] + [text])
        if context:
            # 只从原始用户消息延续明确的限制，不从建议、摘要或召回内容授予权限。
            for record in context.rows:
                old = record["prompt"]
                if not (
                    (image is not None and not context.job)
                    or re.search("始终|一直|禁止|以后|后续|全程|整个对话", old)
                ):
                    continue
                if LOCAL_ONLY.search(old) and not re.search("允许联网|恢复联网", text):
                    constraints += "\n禁止联网"
                if NO_REFERENCES.search(old):
                    constraints += "\n禁止检索"
                if NO_INGEST.search(old):
                    constraints += "\n禁止入库"
        if route.search_mode:
            # 限定参考来源和要求整轮离线是两种不同指令。文字要求只能收紧外部访问。
            libraries = (
                r"(?:只|仅)(?:用|在|查|搜|搜索|检索|使用)?本地(?:商品|图|参考|向量|主体|设计|双)?库"
            )
            offline = LOCAL_ONLY.search(re.sub(libraries, "", constraints))
            mode = route.search_mode
            if not search or NO_REFERENCES.search(constraints):
                mode = "off"
            elif offline or NO_WEB.search(constraints) or re.search(libraries, constraints):
                mode = (
                    "local" if mode != "off" and "local" in studio.registry.search_names else "off"
                )
            if offline:
                route = studio.registry.combine("local", "local", mode)
            elif mode != route.search_mode:
                route = studio.registry.combine(route.id, route.image_id, mode)
            trace.selection = {
                "chat": route.name,
                "image": route.image_name,
                "search": route.search_name,
            }
            search = mode != "off"
        elif LOCAL_ONLY.search(constraints):
            route = studio.registry.resolve("local")
        # 先执行用户的离线和检索限制，再拆分策划与成图。仅选择云端生图不授权上传策划素材。
        self.render_route = route
        self.enhanced = False
        if self.options.creation and image is not None:
            image_id = route.image_id or ("image" if route.settings.enabled else "local")
            # 只在原配置允许时保留在线成品质检。制作阶段不再执行检索。
            review = route.search_mode if route.settings.reference_model else "off"
            self.render_route = studio.registry.combine("local", image_id, review or "off")
            if self.options.planning == "local":
                local = search and "local" in studio.registry.search_names
                route = studio.registry.combine("local", "local", "local" if local else "off")
                search = bool(local)
            else:
                cfg = route.settings
                self.enhanced = bool(
                    cfg.chat_model
                    or cfg.with_vision
                    or cfg.reference_model
                    or (search and cfg.shopping)
                )
            trace.selection = {
                "chat": route.name,
                "image": self.render_route.image_name,
                "search": route.search_name,
            }
        self.search_mode = route.search_mode
        self.cfg = route.settings
        if NO_INGEST.search(constraints):
            self.cfg = replace(self.cfg, market_ingest=())
        self.collect_requested = bool(
            WANTS_INGEST.search(constraints) and not NO_INGEST.search(constraints)
        )
        self.ingestion = None
        self.mode = route.mode
        self.model = self.cfg.chat_name if self.cfg.chat_model else route.name
        self.workflow = studio.workflow_for(self.cfg)
        self.provider = studio.provider_for(self.cfg)
        intent = (text or constraints).strip()
        self.read_only = bool(
            NO_RENDER.search(intent)
            or (ONLY_ANALYZE.search(intent) and not RENDER_REQUEST.search(intent))
        )
        requested = [
            k
            for k, pattern in PLATFORM_TERMS.items()
            if re.search(pattern, constraints, re.IGNORECASE)
        ]
        supplement = bool(re.search("不足|不够|再补|补充参考|没有再", constraints))
        self.restricted = bool(requested or self.collect_requested)
        brand = bool(re.search(r"品牌(?:店铺|目录|网店)", constraints))
        wanted = {
            name for name, (_, pattern) in LIBRARY_TERMS.items() if re.search(pattern, constraints)
        }
        local_library = bool(
            wanted or re.search(r"本地(?:图|商品|参考|向量)?库|向量库|双库", constraints)
        )
        self.hybrid = bool(
            HYBRID.search(constraints)
            or len(wanted) > 1
            or (local_library and (requested or brand))
        )
        self.require_search = bool(
            (
                WANTS_SEARCH.search(constraints)
                or local_library
                or self.hybrid
                or self.collect_requested
            )
            and not NO_REFERENCES.search(constraints)
        )
        if (local_library or self.hybrid or self.collect_requested) and not RENDER_REQUEST.search(
            intent
        ):
            self.read_only = True
        self.vector_pending = {}
        self.discovery = False
        self.hits = []
        self.sources = []
        self.unavailable = []
        if (
            image is not None
            and search
            and not NO_REFERENCES.search(constraints)
            and (not self.read_only or self.require_search)
        ):
            web = (
                self.cfg.shopping
                and not NO_WEB.search(constraints)
                and (
                    self.collect_requested
                    or self.search_mode == "web"
                    or not local_library
                    or requested
                    or brand
                    or supplement
                    or re.search("电商平台|联网检索|跨平台|搜索电商|店铺检索", constraints)
                )
            )
            self.discovery = bool(web and self.cfg.discovery and not (brand and not requested))
            if self.discovery and supplement:
                self.restricted = False
            enabled = (
                list(self.cfg.discovery)
                if self.discovery
                else (self.cfg.markets.enabled_platforms() if web else [])
            )
            if self.collect_requested:
                # 明确要求采集时，目的库名称不是另一次检索指令。只查允许持久化的平台。
                target = requested or enabled
                self.sources = [
                    k
                    for k in target
                    if k in enabled and k in self.cfg.market_ingest and studio.library
                ]
                self.unavailable = [PLATFORMS[k] for k in target if k not in self.sources]
                if not target:
                    self.unavailable = ["平台"]
            elif web:
                if requested:
                    self.sources = [k for k in enabled if k in requested]
                elif brand:
                    self.sources = ["brand"]
                else:
                    self.sources = enabled if self.discovery else [*enabled, "brand"]
            if self.require_search and not self.collect_requested:
                self.unavailable = [PLATFORMS[k] for k in requested if k not in enabled]
            if self.cfg.vector_search and (
                (self.discovery and supplement)
                or (
                    not self.collect_requested
                    and (
                        self.search_mode == "local"
                        or self.hybrid
                        or local_library
                        or not (requested or brand)
                    )
                )
            ):
                counts = {}
                guided = studio.library and (self.discovery or self.search_mode)
                if studio.library and not guided:
                    try:
                        counts = studio.library.index.counts()
                    except Exception as exc:  # noqa: BLE001 - 向量库不可用时保留其余工具
                        logger.warning("本地向量库不可用 %s", type(exc).__name__)
                for name, (space, _) in LIBRARY_TERMS.items():
                    if wanted and name not in wanted:
                        continue
                    if guided or counts.get(space):
                        self.vector_pending[name] = space
                    elif local_library:
                        self.unavailable.append(SPACES[space])
        if self.collect_requested and self.search_mode == "off":
            self.unavailable = ["平台"]
        self.guided_search = bool(self.search_mode) or self.discovery
        self.blocked_sources = bool(
            self.unavailable and not self.sources and not self.vector_pending
        )
        self.observations = []
        self.final = None
        self.job_id = None
        self.folder = None
        self.profile = None
        self.subject = None
        self.semantic_query = None
        self.search_terms = None
        self.vision_checked = False
        self.idea = None
        self.batch = None
        self.study = None
        self.previous = None
        self.research = None
        self.hint = Direction()
        self.recovery_note = ""

    def recover_locally(self, reason, *, budget=False):
        """空回复只能沿用明确的本轮制图指令。禁止追加外部调用或重做已执行的操作。"""
        if (
            self.image is None
            or self.read_only
            or self.job_id
            or self.hint.action != "create"
            or (not RENDER_REQUEST.search(self.text) and not (not self.text and budget))
            or re.search(
                r"如何|怎么|能否|建议|不要制作|不用制作|不制作|别制作|先不做|[？?]", self.text
            )
            or self.collect_requested
            or (self.require_search and self.sources and not self.batch)
            or (self.batch and self.batch.gallery and self.batch.pictures is None)
        ):
            return False
        self.sources = []
        self.mode = "local"
        recovery("budget_fallback" if budget else "decision_fallback")
        self.recovery_note = reason.split("，")[0] + "，已用本地背景完成合成。"
        self.profile.warnings.append(self.recovery_note)
        return True

    def source_choices(self):
        if self.discovery or (self.collect_requested and len(self.sources) > 1):
            return ["auto"]
        return ["auto", *self.sources]

    def merge(self, d):
        if self.style:
            d.style = Style(self.style)
        if self.image is not None and not self.prior:
            previous = [
                Direction.model_validate_json(t["direction"]) for t in reversed(self.recent)
            ]
            if isinstance(self.history, SessionContext):
                from app.application.usecases.conversation import local_direction

                roll = self.history.roll
                if roll.superseded:
                    previous = []
                # 首次上传时恢复较早的明确字段，不能把历史提案作为商品事实。
                for s in reversed(roll.pins.values()):
                    if not re.search(
                        r"商品名|产品名|卖点是|标题|色调|冷调|暖调|无字|去掉文字|不要文字", s
                    ):
                        continue
                    if re.search(r"不(?:要|用|许|得|能)|别|禁止|避免", s) and "不要文字" not in s:
                        continue
                    try:
                        intent = local_direction(s.replace("必须用", "用"), True, None)
                    except StudioError:
                        continue
                    intent.action = "answer"
                    previous.append(intent)
            for older in previous:
                if older.action != "answer":
                    continue
                d.style = d.style or older.style
                d.scene_prompt = d.scene_prompt or older.scene_prompt
                d.name = d.name or older.name
                d.selling_points = d.selling_points or older.selling_points
                if older.headline or older.subtitle is not None or older.hide_text:
                    if not (d.headline or d.subtitle is not None or d.hide_text):
                        d.target = older.target
                        d.hide_text = older.hide_text
                    if d.target == older.target and not d.hide_text:
                        d.headline = d.headline or older.headline
                        if d.subtitle is None:
                            d.subtitle = older.subtitle
        if self.mode == "local" and self.render_route.mode == "local":
            d.scene_prompt = ""
        return d

    def direction(self):
        from app.application.usecases.conversation import local_direction

        if self.cfg.chat_model:
            d = self.provider.direct(
                self.text,
                self.history,
                self.product,
                self.image is not None,
                observations=self.observations,
            )
            if self.image is not None and not self.text:
                d.action = "create"
        elif self.image is not None:
            d = self.hint
        else:
            d = local_direction(
                self.text, False, self.plan, self.recent[-1]["answer"] if self.recent else ""
            )
            if (
                self.style
                and self.prior
                and d.action == "answer"
                and (not self.text or re.search("生成|出图|制作|做一", self.text))
            ):
                d.action = "revise"
        return self.merge(d)

    def _inspect(self, result):
        from app.application.usecases.conversation import local_direction

        request = self.text
        if self.options.creation:
            from app.application.usecases.drafts import COPY

            # 多图标题在分镜后逐张应用，不能被旧的单图意图解析器合并。
            request = COPY.sub("", request)
        try:
            self.hint = self.merge(local_direction(request, True, self.plan))
        except StudioError:
            if not self.cfg.chat_model:
                raise
        path = self.folder / "input.png"
        self.image.save(path, compress_level=2)
        self.profile, self.subject = self.workflow.vision.analyze(path, self.image, self.hint.name)
        product = recognition_image(self.profile, self.image, self.subject)
        self.idea = self.workflow.agent.recognize(self.brief(self.hint), self.profile, product)
        category = self._prepare_query()
        if category == "唇妆":
            from app.application.evaluation.relevance import red_accent

            if red_accent(self.subject):
                self.profile.color = "画面偏红"
        self.recall = self.studio.memory.recall(self)
        profile = self.profile
        result["detail"] = (
            f"{category if category != '未确认' else '已分离主体'} · {profile.color} · {self.subject.width} × {self.subject.height} px"
        )
        if profile.method.startswith(SAM_METHOD):
            result["detail"] += " · SAM 2.1 自动抠图"
        if profile.foreground and profile.foreground.restored:
            result["detail"] += " · 已从白底原图恢复遗漏前景"
        info = {
            "品类": category,
            "主体颜色": profile.color,
            "主体尺寸": list(self.subject.size),
            "底图尺寸": list(profile.original_size),
            "识别方式": profile.method,
        }
        if self.recall.sources:
            info["设计偏好（仅为默认值，本轮要求优先）"] = self.recall.labels()
            result["detail"] += " · 已匹配" + "、".join(self.recall.sources)
        elif self.recall.unavailable:
            result["detail"] += " · 记忆暂不可用，按本轮要求设计"
        if support := getattr(self.semantic_query, "support", ()):
            info["本地佐证"] = list(support)
            if len(support) >= 2:
                result["detail"] += f" · {len(support)} 路一致"
        if self.semantic_query and self.semantic_query.basis:
            info["细分依据"] = self.semantic_query.basis
            if self.semantic_query.kind:
                info["细分品类"] = self.semantic_query.kind
                result["detail"] += f" · {self.semantic_query.kind}"
                if form := getattr(self.semantic_query, "form", ""):
                    info["检索品名"] = form
        if self.unavailable:
            info["不可用来源"] = self.unavailable
            result["detail"] += (
                " · "
                + "、".join(self.unavailable)
                + ("采集未启用" if self.collect_requested else "检索未启用")
            )
            result["status"] = "warning"
        return info

    def _recognize_terms(self, percent):
        if (
            self.vision_checked
            or not self.discovery
            or not self.sources
            or not self.cfg.reference_model
            or not self.cfg.reference_url
        ):
            return
        self.vision_checked = True
        self.trace.progress(percent, "正在识别开放品类与中英文检索词")
        self.search_terms, note = visual_terms(self.provider, self.subject, self.search_terms)
        self.trace.progress(percent, note)

    def _prepare_query(self):
        profile = self.profile
        tentative = None
        query_text = product_request(self.text)
        observed = profile.name if profile.source == "本品包装识别" else ""
        prepare = (
            getattr(self.studio.library.index, "prepare_query", None)
            if self.vector_pending
            else None
        )
        check_remote = False
        if self.discovery or self.search_mode in ("auto", "local"):
            self.search_terms = local_terms(self.hint.name or observed, self.text)
            if not self.search_terms:
                check_remote = bool(
                    prepare
                    and self.discovery
                    and self.sources
                    and self.cfg.reference_model
                    and self.cfg.reference_url
                )
                if not check_remote:
                    self._recognize_terms(19)
            # 离线或远端识别失败时，保留本机已经识别出的具体新品类。
            # “瓶子”等粗标签仍交给既有的近邻和细分类识别。
            if (
                not self.search_terms
                and profile.category not in {"未确认", "瓶子", "灯具", "包袋", "玩具", "美妆用品"}
                and not category_for(profile.category)
            ):
                # Only defer ambiguous device classes with known accessories in the index.
                if profile.category in {"笔记本电脑", "手机", "麦克风"}:
                    tentative = local_terms(profile.category, "")
                else:
                    self.search_terms = local_terms(profile.category, "")
        explicit = (
            self.search_terms.category
            if self.search_terms
            else category_for(self.hint.name or observed, query_text)
        )
        if prepare:
            try:
                self.semantic_query = prepare(
                    recognition_image(profile, self.image, self.subject),
                    self.subject,
                    explicit,
                    category_for(profile.name, profile.category),
                    f"{observed} {query_text}".strip(),
                )
            except Exception as exc:  # noqa: BLE001 - 允许图文编码不可用时降级
                logger.warning("图文编码不可用 %s", type(exc).__name__)
        q = self.semantic_query
        support = getattr(q, "support", ())
        if check_remote and not self.hint.name and not observed:
            if q and q.category and (len(support) >= 2 or q.basis in ("包装用途词", "用户描述")):
                # 模型猜测不能与用户明确指定的商品享有相同优先级。
                self.search_terms = local_terms(q.category, "")
                tentative = None
                self.trace.progress(19, "本地品类交叉验证通过，跳过远程分类")
            else:
                fallback = self.search_terms
                self.search_terms = None
                self._recognize_terms(19)
                if self.search_terms:
                    tentative = None
                    if q and self.search_terms.category != q.category:
                        remote = self.search_terms.category
                        if remote == "彩妆" and q.category == "唇妆" and support:
                            self.search_terms = local_terms(q.category, "")
                        else:
                            self.semantic_query = replace(
                                q,
                                category=remote,
                                kind="",
                                form="",
                                basis="视觉模型补充",
                                support=(),
                            )
                else:
                    self.search_terms = fallback
        # A device classifier guess is weaker than a user-specified or verified open name.
        # Use it for unsupported classes only after consulting the eligible gallery.
        if tentative and (
            not self.semantic_query
            or self.semantic_query.category
            not in {
                "键盘",
                "鼠标",
                "音箱",
                "头戴式耳机",
                "游戏耳机",
                "入耳式耳机",
                "手机壳",
                "充电宝",
            }
        ):
            self.search_terms = tentative
            if self.semantic_query:
                self.semantic_query = replace(
                    self.semantic_query, category=tentative.category, kind="", basis="", form=""
                )
        if self.semantic_query:
            category = self.semantic_query.category or "未确认"
            profile.method += " + CLIP"
            if getattr(self.semantic_query, "multi", None):
                profile.method += " + SigLIP 2 + DINOv2 + PP-OCRv5"
        else:
            category = self._local_category() or profile.category
        if category != "未确认" and (self.discovery or self.search_terms or self.semantic_query):
            if profile.name == profile.category and not self.hint.name:
                profile.name = category
            self._set_category(category)
            if self.discovery and (not self.search_terms or self.search_terms.category != category):
                try:
                    self.search_terms = SearchTerms(category=category)
                except ValueError:
                    pass
        return category

    def next_reference_tool(self):
        from app.application.agents.planning import references

        return next(iter(references(self).ready(set())), None)

    @classmethod
    def lookup_for_job(cls, studio, route, image, plan, subject, folder, step):
        """直接制图接口复用对话的检索工具和回退条件，不额外请求对话模型。"""
        turn = cls(studio, SimpleNamespace(progress=step), [], "", image, "", route, True)
        turn.folder, turn.profile, turn.subject = folder, plan.profile, subject
        turn.hint = Direction(
            name=plan.brief.name, style=None if plan.brief.auto_style else plan.brief.style
        )
        tools = ProductTools(turn)
        from app.application.workflows.resume import restore_turn

        restore_turn(tools)
        if not turn.observations:
            turn._prepare_query()
        while name := turn.next_reference_tool():
            tools.invoke(name, {}, traced=False)
        plan.profile = turn.profile
        return turn.study

    def _set_category(self, category):
        self.profile.category = category
        if self.profile.name == "日常好物":
            self.profile.name = category
            self.profile.warnings = [w for w in self.profile.warnings if not w.startswith("未识别")]

    def _local_category(self):
        if self.search_terms and (
            self.search_terms.category not in QUERIES or not self.semantic_query
        ):
            return self.search_terms.category
        if self.semantic_query is not None:
            return self.semantic_query.category
        query_text = product_request(self.text)
        category = (
            category_for(self.hint.name, query_text, self.profile.name, self.profile.category)
            if self.discovery
            else category_for(self.profile.name, self.profile.category, query_text)
        )
        if not category and self.profile.category != "未确认":
            category = self.profile.category
        if not category and not self.discovery:
            category = next(
                (
                    h.asset.category
                    for h in self.hits
                    if h.asset.demo and h.asset.space == "subject" and h.score >= 0.95
                ),
                "",
            )
        return category

    def analysis_report(self):
        # 这些文案也用于出图后的报告，单独查看参考时不能暗示已经制图。
        return self.study.model_copy(
            update={
                "message": self.study.message.replace(
                    "已按底图独立设计。", "本轮没有生成套图。"
                ).replace("已按商品底图设计。", "本轮没有生成套图。"),
                "composition": self.study.composition.replace("本套", "建议"),
            }
        )

    def summary(self):
        if self.collect_requested and self.ingestion:
            return "本轮采集结果为" + self.ingestion.summary() + "。"
        if self.study and self.study.status == "ready":
            return f"选出了 {len(self.study.samples)} 张参考图。{self.study.composition}{self.study.visual}{self.study.writing}".replace(
                "本套", "建议"
            )
        if self.study:
            return self.analysis_report().message
        category = category_for(self.profile.name, self.profile.category) or self.profile.category
        note = "本轮无法检索指定来源。" if self.require_search else ""
        return f"{note}底图主体为{self.profile.color}，品类{category}，尺寸 {self.subject.width} × {self.subject.height} px。本轮未生成套图。"

    def brief(self, d):
        return Brief(
            name=d.name,
            selling_points=d.selling_points,
            style=d.style or Style.GARDEN,
            auto_style=d.style is None,
            search=self.study is not None,
            mode=self.mode,
        )

    def copy_references(self, dest):
        for i in range(len(self.study.samples)):
            name = f"reference-{i}.jpg"
            shutil.copyfile(self.folder / name, dest / name)
