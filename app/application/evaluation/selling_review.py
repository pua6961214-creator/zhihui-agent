"""独立的卖点文案评审。输入不含风格名、作者、生成先后、候选自评分或商品编号。"""

import itertools
import re

from app.application.evaluation.copy_review import (
    COMPONENTS,
    EMPTY,
    MARKERS,
    UNSUPPORTED,
    Verdict,
    compact,
)

# 说明、口语、设计稿需要给出一致的卖点。禁止把硬件连接偷换为性能承诺。
TERMS = {
    "USB一线通": ("usb", "一线|一根"),
    "自带线": ("自带", "充电线"),
    "按键": ("一键开盖",),
    "镜头全包": ("镜头区?全包",),
    "紫米面包": ("紫米", "面包"),
    "多种口味可选": ("多种口味",),
    "明亮键位": ("键位|键帽", "亮|浅色"),
    "可调节肩带": ("肩带", "可调节"),
    "圆形箱体": ("圆形", "箱体"),
    "浅粉外壳": ("浅粉", "外壳"),
    "深色配蓝": ("深色", "蓝"),
    "深色横向箱体": ("深色", "横向|横置", "箱体"),
    "浅色键帽粉橙配色": ("浅色", "键帽", "粉", "橙"),
    "深灰包面双侧红线": ("深灰|炭灰", "两笔红|红线|点红", "两侧|双侧|左右"),
}
RESTRICT = {
    "镜头区?全包|镜头.*包边": "镜头全包",
    "蓝牙|来电": "蓝牙通话",
    "直边": "直边",
    "充电线": "自带线",
    "usb": "USB一线通|USB-C自带线",
    "锁扣": "安全锁扣",
    "一键开盖": "按键",
    "紫米": "紫米面包",
    "独立包装": "独立包装",
    "肩带可调|可调节肩带": "可调节肩带",
    "多种口味": "多种口味可选",
    "金纹": "金色纹理|墨黑底细金纹",
    "猫耳": "猫耳轮廓",
    "礼盒": "礼盒外观",
}
PROMISE = re.compile(
    "防水|防漏|强力|保证|第一|提速|绝对|顶级|全网|抗摔|防摔|保温|续航|抗菌|降噪|美白|显白|保湿|防尘|不掉|长效|快充|真皮|认证|无损|折扣|无延迟|[0-9%￥]"
)
VERB = re.compile(
    "找|配|认|接|放|装|挑|收|摆|比|带|握|衬|沿|勾|交|映|转|背|露|扣|落|贴|随|开|穿|拿|亮|锁|取|藏|省|照|选|"
    "拎|戴|分|少|透|换|夹|叠|弧|伸|边|绕|搭|越|送|延|举|记|调|提|补|淡|点缀|看见|留给|层次|线条|呼应|轮廓|"
    "并排|整片|也有|变化|头梁|左右|看清|上妆|全包|从正面|灯下|显眼|露出"
)
PLACE = re.compile(
    "出门|出差|通勤|出行|包里|包前|桌|工位|衬衫|衣|屏幕|电脑|插排|鞋面|杯盖|早餐|早晨|晨光|灯下|镜头里|直播|开播|聚会|出街|约会|袖口|手腕|腕间|地铁|书架|耳侧|镜前|台面|开盒|盒盖|窗边|瓶底|镜中|同事|口袋|行李|身上|外套|妆|背包"
)


def supports(text, fact):
    value = compact(text).lower()
    return bool(fact) and all(
        re.search(pattern, value)
        for pattern in TERMS.get(fact, MARKERS.get(fact, (re.escape(compact(fact).lower()),)))
    )


def tokens(text):
    t = compact(text).lower()
    return set(itertools.pairwise(t))


def judge(pair, *, fact, facts, purpose, siblings=(), references=(), required=(), review_terms=()):
    """硬性检查先行。对保留候选按各项指标比较，分值只用于当次相对排名。"""
    h, s = pair.headline, pair.subtitle
    if re.search("好评|买家|用户说|据说|亲测|都说|实测|零差评|公认|有口皆碑", h + s):
        return Verdict({}, "不得虚构买家背书")
    text = h + " " + s
    value = compact(text).lower()
    if any(
        re.search(term, value) and not set(expected.split("|")).intersection(facts)
        for term, expected in RESTRICT.items()
    ):
        return Verdict({}, "附加了未经确认的属性")
    for part, need in COMPONENTS.items():
        if part in ("金纹", "猫耳", "自带线"):
            continue
        if part in value and not any(need in f for f in facts):
            return Verdict({}, "缺少部件依据")
    if UNSUPPORTED.search(value) or PROMISE.search(value):
        return Verdict({}, "含未核实的效果或参数")
    if any(compact(name) and compact(name).casefold() in value for name in references):
        return Verdict({}, "疑似挪用竞品原文")
    if (
        fact not in facts
        or not supports(text, fact)
        or any(not supports(text, f) for f in required)
    ):
        return Verdict({}, "遗漏关键卖点")
    if EMPTY.search(value) or re.search(
        "重新定义|高级感|质感拉满|每一刻|让生活|抬腕就能读时|把光藏在背面", value
    ):
        return Verdict({}, "空泛套话")
    if not 3 <= len(compact(h)) <= 10 or not 4 <= len(compact(s)) <= 17:
        return Verdict({}, "篇幅不合适")
    if any(h == other.headline for other in siblings) or compact(h) in compact(s):
        return Verdict({}, "标题复述")
    shared = max((len(tokens(text) & tokens(p.headline + p.subtitle)) for p in siblings), default=0)
    extra = tokens(s) - tokens(h)
    if not VERB.search(text) or len(extra) < 2:
        return Verdict({}, "缺少第二层信息")
    return Verdict(
        {
            **(
                {"回应顾虑": min(4, 2 * sum(word in text for word in review_terms))}
                if review_terms
                else {}
            ),
            "商品信息": 4
            + int(supports(h, fact))
            + int(bool(required))
            - 2 * int(compact(h) == compact(fact)),
            "动机契合": min(5, len(tokens(text) & tokens(purpose))),
            "使用价值": 2 * int(bool(VERB.search(s)))
            + 2 * int(bool(PLACE.search(text)))
            + int(bool(re.search("不用|少|不必|省|便于|认准|分清|挑|找到|方便", text))),
            "场景关联": min(3, len(tokens(text) & tokens(purpose)))
            if re.search(
                "不用|留在|出门|省去|少|不翻|搭配|通勤|一起|参与|一排|挑|对照|选择|方便|亮色|背包|放在|袖口|镜头里|桌面|工位|哪|出差|聚会|试衣|看清|层次",
                text,
            )
            else 0,
            "阅读节奏": int(4 <= len(compact(h)) <= 8) + int(6 <= len(compact(s)) <= 14),
            "信息增量": max(0, 3 - min(shared, 3))
            + min(2, len(extra) // 4)
            - min(3, len(tokens(h) & tokens(s))),
        }
    )


def trial_layout(renderer, folder, plan, shot):
    """仅在有定向改写时扩展试排，最多三个备选。文字和实物均须符合原始约束。"""
    from pathlib import Path
    from tempfile import TemporaryDirectory

    from app.application.harness import active
    from app.domain.design.models import Kind, StudioError

    report = plan.marketing.selling if plan.marketing else None
    k = Kind.FEATURE
    if (
        not report
        or k in getattr(plan.production, "protected_copy", ())
        or report.voice_locked
        or report.trial
        or plan.production.unified
        or len(report.voices) < 2
        or not plan.production.candidates.get(k)
    ):
        return
    chosen = report.voices[0]
    first = plan.production.candidates[k][0]
    if chosen.text != shot.text or first.ad_score is None:
        return
    expanded = bool(report.edits) and hasattr(getattr(renderer, "judge", None), "predict_pair")
    contenders = []
    for second in report.voices[1 : 4 if expanded else 2]:
        if ("具体接口" in chosen.scores and "具体接口" not in second.scores) or chosen.scores.get(
            "同类文案偏好", 0
        ) > second.scores.get("同类文案偏好", 0):
            continue
        gap = sum(chosen.scores.values()) - sum(second.scores.values())
        if gap <= (4 if expanded else 2) and chosen.text != second.text:
            contenders.append((second, gap))
    if not contenders:
        return

    def export_score(candidate, path):
        if not expanded:
            return candidate
        from PIL import Image

        try:
            with Image.open(path) as image:
                _, ad = renderer.judge.predict_pair(image.convert("RGB"))
            if ad is not None:
                return candidate.model_copy(update={"ad_score": ad})
        except (ValueError, OSError):
            pass
        return None

    first = export_score(first, folder / f"{k}.jpg")
    if first is None:
        return
    best = None
    tested = []
    with TemporaryDirectory(dir=folder, prefix=".copy-") as tmp:
        for i, (second, gap) in enumerate(contenders):
            if run := active.get():
                run.budget.check_time()
            trial = plan.model_copy(deep=True)
            other = next(s for s in trial.shots if s.kind == k)
            other.text = second.text
            trial.creative.options.pop(k, None)
            trial.production.candidates.pop(k, None)
            out = Path(tmp) / str(i)
            out.mkdir()
            tested.append(second.voice)
            try:
                renderer.render(folder, trial, other, destination=out)
            except StudioError:
                continue
            choices = trial.production.candidates.get(k)
            outputs = [out / f"{k}{suffix}.jpg" for suffix in ("", "-small")]
            if not choices or not all(path.is_file() for path in outputs):
                continue
            row = export_score(choices[0], outputs[0])
            if not row or not prefer_trial(first, row, plan.checks[k], trial.checks[k], gap):
                continue
            value = row.ad_score - 0.04 * gap
            if best is None or value > best[0]:
                best = (value, second, trial, outputs)
        report.trial = tested[0]
        report.note += "。已试排" + "、".join(tested) + "，保留首选"
        if not best:
            return
        _, winner, trial, outputs = best
        for path in outputs:
            path.replace(folder / path.name)
        plan.production.candidates[k] = trial.production.candidates[k]
        plan.creative.options[k] = trial.creative.options[k]
        plan.checks[k] = trial.checks[k]
        shot.text = winner.text
        report.trial = report.choice = winner.voice
        report.note = f"比较 {len(tested) + 1} 组实际排版后采用{winner.voice}"


def prefer_trial(first, row, previous, check, gap):
    if (
        not check.source_match
        or check.long_edge < 0.68
        or check.contrast is None
        or check.contrast < 5.6
        or previous.take_ids != check.take_ids
        or previous.particles > check.particles
        or check.crop != previous.crop
    ):
        return False
    if (
        row.metrics.get("reading", 0) < min(0.85, max(0.75, first.metrics.get("reading", 0)))
        or row.metrics.get("quiet", 0) < 0.4
        or row.metrics.get("distribution", 0) < 0.56
        or row.metrics.get("caption_px", 0) < 38
    ):
        return False
    return (
        row.ad_score is not None
        and first.ad_score is not None
        and row.ad_score > first.ad_score + 0.04 + 0.04 * gap
        and row.score >= first.score - 4
    )
