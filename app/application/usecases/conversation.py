"""自然语言入口与受约束的工具分派。每次出图生成一个独立版本。"""

import hashlib
import logging
import re
import uuid
from contextvars import copy_context
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock

from app.application.agents.agent import SCENE_NAMES
from app.application.agents.main_agent import run_agent
from app.application.design.copywriting import ANGLES, DEFAULT, category, feature_copy
from app.application.harness.trace import error_kind, mark_error, stage
from app.application.retrieval.search_terms import product_request
from app.application.workflows.activity import RunTrace
from app.application.workflows.turn import ProductTurn
from app.domain.design.models import Copy, Kind, StudioError, Style
from app.domain.retrieval.references import category_for
from app.domain.session.chat import Direction, ThreadBusy

logger = logging.getLogger(__name__)

STYLE_WORDS = {
    Style.COOL: r"冷调|冷色|清透|冰蓝|蓝色背景|科技风|清冷|冷一点",
    Style.WARM: r"暖调|暖色|温暖|温馨|暖光|奶油|暖一点|暖些|夕阳|橙色背景",
    Style.GARDEN: r"自然|日光|阳光|绿植|森林|清新|绿色背景",
}
SHOT_WORDS = {
    Kind.DETAIL: r"细节|特写|第[四4]张",
    Kind.FEATURE: r"卖点图|卖点展示|第[三3]张",
    Kind.WHITE: r"白底|第[二2]张",
    Kind.SCENE: r"海报|场景|第[一1]张",
}
HELP = "我可以用一张商品底图制作场景海报、白底主图、卖点图和细节特写。发来图片，也可以先告诉我商品名、卖点和喜欢的色调。"
CHANGE = "可以说“换成暖色调”“把海报标题改成「自在日常」”，或指定“第三张去掉文字”。"


def local_direction(text, attached, previous, last_answer=""):
    d = Direction()
    # 先辨认文案，避免把标题里的“暖色”“自然”等当作换景指令。
    title = re.search(
        r"(副标题|主标题|标题|文案|文字)\s*(?:改为|改成|写成|写(?!法|作)|用|换成|设为|是|为|[：:])\s*[「“‘\"']?([^」”’\"'\n]+)",
        text,
    )
    request = text[: title.start()] + text[title.end() :].lstrip("」”’\"'") if title else text
    d.target = next((k for k, p in SHOT_WORDS.items() if re.search(p, request)), Kind.SCENE)
    d.style = next((k for k, p in STYLE_WORDS.items() if re.search(p, request)), None)
    selection = re.search(r"(?:用|要|选|就)第([一二三123])(?:个|条|组|句)", text)
    if selection and "这三组标题" in last_answer:
        choices = re.findall(r"「([^」]+)」", last_answer)
        if len(choices) == 3:
            d.headline = choices["一二三123".index(selection[1]) % 3]
    if title:
        value = title[2].strip(" 。，")
        if title[1] == "副标题":
            d.subtitle = value
        else:
            d.headline = value
    d.hide_text = bool(
        re.search(
            r"(?:不要|去掉|删除|移除|去除|不加|取消|不带|无)(?:所有|全部|上面|的|任何)?(?:文案|文字|标题|字)",
            request,
        )
    )
    product = re.search(
        r"(?:商品名(?:称)?|产品名(?:称)?|商品是|这是(?:一[只个款套副双件])?)\s*(?:改成|改为|换成|叫|是|为|[：:])?\s*([^，。；;\n,]+)",
        request,
    )
    points = re.search(
        r"(?:卖点(?!图|展示)|突出|强调)\s*(?:改成|改为|换成|是|为|[：:])?\s*([^。；;\n]+)", request
    )
    if product:
        d.name = product[1].strip()
        if re.fullmatch(
            r"(?:这(?:个|件|款))?(?:商品|产品|物品)?(?:的)?(?:底图|原图|图片|照片)", d.name
        ):
            d.name = ""
    elif attached:
        # 未启用图文识别时，也能从“给这款蓝色随行杯做一套图”里拿到商品名。
        hint = re.search(
            r"(?:给|为)(?:这|那|一)?[只个款套副双件台]?\s*([^，。；,;\n]{1,24}?)(?:制作|生成|设计|做|出图)",
            product_request(request),
        )
        if hint and category_for(hint[1]):
            d.name = hint[1].strip()
    if points:
        point_text = re.split(
            r"[，,]\s*(?:直接|开始|现在|先)?(?:制作|制图|出图|做一|做套|生成|换成|使用|风格|改成|背景|请|帮我|不要|去掉|不加|不显示|人群|目标|受众|主打|针对|面向|适合|情绪|痛点|场景|想要|给|希望|担心|用户|顾虑)",
            points[1],
        )[0].strip(" ，,")
        # “突出上班族的顾虑”等策划要求不能作为产品属性印到卖点图。
        if not re.search(
            r"的(?:痛点|情绪|需求|顾虑|担心|困扰|焦虑|期待|默契)|放松感|松弛感|通勤[族党]|学生党|上班族|宝妈|打工人|"
            r"^(?:人群|受众|情绪|用户|客户|目标|场景|痛点|需求|顾虑|氛围|不要|想要|希望|需要|担心|害怕|缺少|怕|想|能否|是否|最好|不想)",
            point_text,
        ):
            d.selling_points = point_text
    if len(d.name) > 24 or len(d.selling_points) > 100:
        raise StudioError("请用逗号隔开各项要求，商品名限 24 字，卖点限 100 字。")
    if d.headline and len(d.headline) > 16 or d.subtitle and len(d.subtitle) > 36:
        raise StudioError("主标题请控制在 16 字内，副标题请控制在 36 字内。")
    if attached:
        d.action = "create"
        return d
    if re.search(
        r"怎么|如何|建议|推荐|哪种|思路|有什么|适合什么|想几个|写几|给我.*方案|先.*方案|能做什么",
        text,
    ):
        if "文案" in text or "标题" in text:
            name = previous.profile.name if previous else d.name or "商品"
            key = category(previous.profile) if previous else category_for(name)
            choices = ANGLES.get(key, DEFAULT)
            # 新提案使用当前商品的场景，避开已经展示的标题。
            current = {s.text.headline for s in previous.shots if s.text} if previous else set()
            options = [
                sub if title in current and sub and len(sub) <= 16 else title
                for title, sub in choices
            ]
            d.answer = (
                f"可以给{name}试试这三组标题。\n\n"
                + "\n".join(
                    f"「{line}」{role}"
                    for line, role in zip(
                        options,
                        ("从使用场景切入。", "给出选择理由。", "适合局部特写。"),
                        strict=True,
                    )
                )
                + (" 直接告诉我想替换的标题即可。" if previous else " 上传底图后就可以排版。")
            )
        elif re.search(r"风格|色调|方案|设计|场景", text):
            d.answer = "我建议先用自然光影做场景海报，标题留在左上角，商品放在右侧。再配一张纯白主图、一张突出真实卖点的展示图、一张局部特写。\n\n想要温馨的感觉可以换暖调影棚，偏科技感可以用清透冷调。"
        else:
            d.answer = HELP
        return d
    if not previous:
        if (
            d.style
            or d.name
            or d.selling_points
            or d.headline
            or d.subtitle is not None
            or re.search("套图|生成|出图|设计|制作|做一", text)
        ):
            d.answer = (
                "会用" + SCENE_NAMES[d.style] + "来设计。" if d.style else "收到。"
            ) + "请发一张完整、清晰的商品底图，我会按这次的要求制作套图。"
        else:
            d.answer = HELP
        return d
    if (
        d.hide_text
        or d.style
        or d.headline
        or d.subtitle is not None
        or d.selling_points
        or d.name
        or re.search("重做|重新生成|重新做|再来一[套版]|再生成|再做一[版套]|换个风格", text)
    ):
        d.action = "revise"
    elif re.search("看看|查看|打开|下载|白底|特写|海报|卖点图|第.张", text):
        d.action = "show"
        shot = next(s for s in previous.shots if s.kind == d.target)
        d.answer = f"这是{previous.profile.name}最新一版的{shot.label}。"
    elif re.search("什么商品|识别|什么颜色|商品信息", text):
        d.answer = f"当前商品为{previous.profile.name}，主色调是{previous.profile.color}，画面采用{previous.background}。"
    else:
        d.answer = "本地助手支持调整三种风格、替换标题和卖点、查看或下载图片。" + CHANGE
    return d


def apply_direction(plan, d):
    if d.name and d.name != plan.profile.name:
        for shot in plan.shots:
            if (
                (plan.campaign or plan.creative)
                and shot.text
                and shot.text.headline == plan.profile.name
                and len(d.name) <= 16
            ):
                shot.text.headline = d.name
            if shot.text and shot.text.subtitle == plan.profile.name:
                shot.text.subtitle = d.name
        plan.profile.name = d.name
        plan.profile.source = "对话输入"
        plan.profile.warnings = [w for w in plan.profile.warnings if not w.startswith("未识别")]
        plan.brief.name = d.name
    if d.selling_points and d.selling_points != plan.brief.selling_points:
        plan.brief.selling_points = d.selling_points
        feature = next(s for s in plan.shots if s.kind == Kind.FEATURE)
        feature.text = feature_copy(plan.brief, plan.profile)
    if d.headline or d.subtitle is not None or d.hide_text:
        shot = next(s for s in plan.shots if s.kind == d.target)
        if shot.kind == Kind.WHITE:
            raise StudioError("白底主图保持无字。请选择场景海报、卖点图或细节特写。")
        if d.hide_text:
            shot.text = None
        else:
            old = shot.text
            if old is None and not d.headline:
                if not d.subtitle:
                    return
                raise StudioError("这张图目前没有标题，请先指定主标题。")
            title = d.headline or old.headline
            subtitle = d.subtitle
            if subtitle is None:
                subtitle = old.subtitle if old and title != old.subtitle else ""
            shot.text = Copy(headline=title, subtitle=subtitle)


class Chat:
    def __init__(self, studio, conversations):
        self.studio = studio
        self.log = conversations
        self.guard = Lock()
        self.inflight = set()

    def start(
        self,
        thread,
        text,
        image,
        style,
        route,
        search,
        background,
        extras=None,
        memory_owner="",
        *,
        options=None,
    ):
        continuing = bool(thread)
        thread = thread or uuid.uuid4().hex
        confirming = options and options.draft
        with self.guard:
            # 短暂持锁到确认版本与任务一起写入，避免并发重发看到“忙”却查不到任务。
            if confirming and self.studio.drafts.submitted(thread, options):
                return thread, None
            if thread in self.inflight:
                raise StudioError("请等待这一轮完成。")
            turns = self.log.read(thread)
            if continuing and not turns:
                raise StudioError("该对话已删除，请新建对话。")
            trace = RunTrace(self.log.journal)
            turn = ProductTurn(
                self.studio, trace, turns, text, image, style, route, search, options=options
            )
            turn.memory_owner = memory_owner
            turn.extras = extras or {}
            if not self.studio.slots.acquire(False):
                raise StudioError("任务队列已满，请稍后重试。")
            try:
                if confirming and self.studio.drafts.start(
                    thread, options, trace, text, turn.model
                ):
                    self.studio.slots.release()
                    return thread, None
                self.inflight.add(thread)
            except BaseException:
                self.studio.slots.release()
                raise
        try:
            if background and not confirming:
                trace.seq = self.log.add(
                    thread, text, "", turn.model, image is not None, Direction(), None, image=image
                )
                trace.journal.publish(trace)
            task = self.studio.chat_pool.submit(copy_context().run, self.process_turn, thread, turn)
            return thread, task
        except BaseException:
            self._release(thread)
            raise

    def delete(self, thread):
        with self.guard:
            if thread in self.inflight:
                raise ThreadBusy("对话仍在处理中，请结束后再删除。")
            return self.log.delete(thread)

    def _release(self, thread):
        with self.guard:
            self.inflight.discard(thread)
            self.studio.slots.release()

    def process_turn(self, thread, turn):
        with stage("conversation.run", run_id=turn.trace.id) as span:
            span.set_attribute(
                "langfuse.session.id",
                hashlib.sha256(("mopian/" + thread).encode()).hexdigest()[:32],
            )
            return self._execute(thread, turn, span)

    def _execute(self, thread, turn, span):
        trace = turn.trace
        turn.thread = thread
        try:
            parent = self.studio.store.workdir(trace.id) if turn.queued else None
            with TemporaryDirectory(prefix="mopian-", dir=parent) as temp:
                turn.folder = Path(temp)
                d = run_agent(turn)
                if d.action == "answer" and turn.image is not None and not trace.publish_draft:
                    if turn.study:
                        trace.report = turn.analysis_report()
                        if turn.study.samples:
                            trace.journal.store.save_report(trace.id, turn.copy_references)
                    d.answer = d.answer[:2900] + "\n如需制作，请再次附上商品底图。"
                d.answer = d.answer or HELP
                if trace.seq is None:
                    trace.seq = self.log.add(
                        thread,
                        turn.text,
                        d.answer,
                        turn.model,
                        turn.image is not None,
                        d,
                        turn.job_id,
                        image=turn.image,
                    )
                else:
                    self.log.complete(trace.seq, d, turn.job_id)
            trace.finish()
        except Exception as exc:
            mark_error(span, error_kind(exc))
            logger.warning("对话 %s 中断 %s", trace.id, type(exc).__name__)
            if turn.queued:
                raise
            message = str(exc) if isinstance(exc, StudioError) else "本轮处理失败，请稍后重试。"
            if trace.seq is not None:
                self.log.complete(trace.seq, Direction(answer=message), turn.job_id)
                trace.finish(message)
            else:
                raise StudioError(message) from None
        finally:
            if turn.subject is not None:
                turn.subject.close()
            if turn.image is not None:
                turn.image.close()
            for photo in turn.extras.values():
                photo.close()
            if not turn.queued:
                self._release(thread)
