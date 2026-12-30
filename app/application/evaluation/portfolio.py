"""对真实输出整图重新编码。以套为单位盲评，锁定白底、实拍素材和已经核实的文案。"""

import logging
from itertools import combinations, product
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np

from app.application.design.cover import alternate
from app.application.evaluation.campaign import PROMPTS, ROLES, read_shot, structure
from app.application.harness import active
from app.application.harness.budget import BudgetExceeded
from app.domain.design.art import CampaignOption
from app.domain.design.models import StudioError

log = logging.getLogger(__name__)
STYLE = {
    "克制精致": "a refined minimalist product editorial with subtle tones and precise typography",
    "清透自然": "airy organic styling, soft daylight and clean fresh colours",
    "鲜明活力": "bold energetic product campaign with dynamic shapes and rich colors",
    "冷静科技": "precision industrial product photography with crisp light and cool colors",
    "柔和细腻": "soft romantic beauty campaign in delicate colors and diffused light",
}


def review_metrics(group, unified=False):
    # 所有品牌问题统一编码，测目标语气相对其他语气的优势。
    distances = [float(a["grid"] @ b["grid"]) for a, b in combinations(group, 2)]
    diversity = 1 - np.clip(max(distances), 0, 1)
    colors = [v["border"] for v in group]
    spread = max(float(np.linalg.norm(a - b)) for a, b in combinations(colors, 2))
    continuity = 1 - min(1, spread / 270)
    metrics = {
        k: float(np.mean([g[k] for g in group]))
        for k in ("appeal", "general", "identity", "intent", "style", "reading")
    }
    metrics.update(variety=float(diversity), harmony=continuity)
    total = (
        12 * metrics["appeal"]
        + 4 * metrics["general"]
        + 8 * metrics["identity"]
        + 35 * metrics["intent"]
        + 52 * metrics["style"]
        + 6 * metrics["reading"]
        + (1 if unified else 5) * diversity
        + (8 if unified else 4) * continuity
    )
    if not np.isfinite(total):
        raise ValueError("成图评分无效")
    return round(float(total), 4), {k: round(v, 5) for k, v in metrics.items()}


def disqualify(before, after):
    why = []
    if after["identity"] < max(0.60, before["identity"] - 0.025):
        why.append("实物偏差")
    if after["appeal"] < before["appeal"] - 0.065 or after["intent"] < before["intent"] - 0.025:
        why.append("偏离画面用途")
    if after["reading"] < min(0.78, before["reading"]):
        why.append("可读性")
    check = after["check"]
    if (
        not check.source_match
        or (check.contrast is not None and check.contrast < 4.5)
        or check.long_edge < 0.61
    ):
        why.append("版式核验")
    if (before["check"].particles and not check.particles) or not set(before["views"]) <= set(
        after["views"]
    ):
        why.append("实拍缺失")
    return why


def ballot(images, checks, judge, board, upload):
    keys = list(images)
    pictures = [read_shot(images[key]) for key in keys]
    try:
        prompts = (*PROMPTS, *STYLE.values())
        vectors, appeals, sims, general = judge.portfolio([upload, *pictures], prompts)
        style = list(STYLE).index(board.tone)
        rows = {}
        for i, ((role, arm), pic) in enumerate(zip(keys, pictures, strict=True), 1):
            check, layout, views = checks[(role, arm)]
            border = np.asarray(pic.resize((48, 48)), dtype="f")
            border = np.concatenate([border[0], border[-1], border[:, 0], border[:, -1]])
            tone = sims[i, len(PROMPTS) :]
            rows[(role, arm)] = {
                "appeal": float(appeals[i]),
                "general": float(general[i]),
                "identity": float(vectors[0] @ vectors[i]),
                "intent": float(sims[i, ROLES.index(role)] - max(sims[i, 3:5])),
                "style": float(tone[style] - tone.mean()),
                "grid": structure(pic),
                "border": np.median(border, axis=0),
                "reading": layout.metrics.get("reading", 1),
                "check": check,
                "views": views,
                "title": layout.title,
            }
        return rows
    finally:
        for pic in pictures:
            pic.close()


def rank_sets(rows, board, unified=False):
    arms = [(0, 1) if (k, 1) in rows else (0,) for k in ROLES]
    chosen = None
    board.options = []
    for flags in product(*arms):
        changed = [k for k, a in zip(ROLES, flags, strict=True) if a]
        group = [rows[k, a] for k, a in zip(ROLES, flags, strict=True)]
        score, metrics = review_metrics(group, unified)
        reasons = [why for k in changed for why in disqualify(rows[k, 0], rows[k, 1])]
        if changed:
            ref = board.options[0].metrics
            if (
                metrics["appeal"] < ref["appeal"] - 0.01
                or metrics["identity"] < ref["identity"] - 0.012
            ):
                reasons.append("整套审美或一致性回退")
            if not unified and metrics["variety"] < ref["variety"] - 0.055:
                reasons.append("构图重复")
        label = "".join("B" if a else "A" for a in flags)
        option = CampaignOption(
            name=label,
            score=score,
            metrics=metrics,
            changed=changed,
            reasons=list(dict.fromkeys(reasons)),
            layouts=[v["title"] for v in group],
        )
        board.options.append(option)
        if not reasons and (chosen is None or score > chosen.score):
            chosen = option
    return chosen if chosen.score > board.options[0].score + 0.25 else board.options[0]


def pair_files(folder, k):
    return [folder / f"{k}{suffix}.jpg" for suffix in ("", "-small")]


def publish(folder, scratch, roles):
    """同一工作区内替换。若有文件写入失败，恢复这一轮已替换的全部文件。"""
    import shutil

    paths = [
        (a, b)
        for k in roles
        for a, b in zip(pair_files(folder, k), pair_files(scratch, k), strict=True)
    ]
    for a, b in paths:
        if not b.is_file():
            raise FileNotFoundError(b)
        shutil.copyfile(a, scratch / ("prior-" + a.name))
    written = []
    try:
        for a, b in paths:
            b.replace(a)
            written.append(a)
    except OSError:
        for a in written:
            (scratch / ("prior-" + a.name)).replace(a)
        raise


def select_campaign(renderer, plan, upload, folder, step):
    board = plan.production.director
    board.summary = "保留初版，未进行整套择优"
    if (
        not hasattr(renderer.judge, "portfolio")
        or plan.production.unified
        or not all(plan.production.candidates.get(k) and k in plan.checks for k in ROLES)
    ):
        return board.summary
    step(96, "正在比较整套方案的品牌风格、实物一致性与构图节奏")
    with TemporaryDirectory(dir=folder, prefix=".portfolio-") as tmp:
        scratch = Path(tmp)
        images = {}
        checks = {}

        def record(k, arm, path, source, candidate):
            check = source.checks[k]
            takes = source.production.takes
            views = [
                takes[i].source
                for i in check.take_ids
                if takes[i].source in ("side", "back", "loose", "detail")
            ]
            checks[k, arm] = (check, candidate, views)
            images[k, arm] = path / f"{k}.jpg"

        for k in ROLES:
            if run := active.get():
                run.budget.check_time()
            first = plan.production.candidates[k][0]
            record(k, 0, folder, plan, first)
            trial = plan.model_copy(deep=True)
            shot = next(s for s in trial.shots if s.kind == k)
            alt = alternate(trial, shot)
            anchor = getattr(plan.production, "anchors", {}).get(k)
            if not alt or (anchor and alt.anchor != anchor):
                continue
            trial.creative.options[k] = [alt]
            try:
                renderer.render(folder, trial, shot, destination=scratch)
            except BudgetExceeded:
                raise
            except StudioError as exc:
                if not getattr(exc, "layout_rejected", False):
                    raise
                continue
            if (scratch / f"{k}.jpg").read_bytes() != (folder / f"{k}.jpg").read_bytes():
                record(k, 1, scratch, trial, alt)
        if len(images) == 3:
            return board.summary
        try:
            rows = ballot(images, checks, renderer.judge, board, upload)
            choice = rank_sets(rows, board)
        except BudgetExceeded:
            raise
        except Exception as exc:  # noqa: BLE001 - 评审不可用时不允许发布未评分的试排
            log.warning("整套复核未完成 %s", type(exc).__name__)
            board.options = []
            return board.summary
        publish(folder, scratch, choice.changed)
        for k in choice.changed:
            check, candidate, _ = checks[k, 1]
            check.attempts = plan.checks[k].attempts + 1
            plan.checks[k] = check
            group = plan.production.candidates[k]
            # 试排使用独立副本，评分更新前先去掉原队列里的同一版。
            remaining = [r for r in group if r != candidate]
            candidate.ad_score = round(rows[k, 1]["appeal"], 4)
            candidate.aesthetic = round(rows[k, 1]["general"], 4)
            group[:] = [candidate, *remaining]
            plan.creative.options[k] = group[:2]
        if choice.changed and plan.commercial_review:
            plan.commercial_review.status = "superseded"
            plan.commercial_review.summary = "单张评审后已采用整套优选结果"
        board.selection = choice.name
        board.summary = f"{board.tone} · 比较 {len(board.options)} 套整图方案，选择 {choice.name}"
        step(96, board.summary)
        return board.summary
