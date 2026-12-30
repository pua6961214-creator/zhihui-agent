"""Judge a complete set, try up to two distinct local alternatives and compare the actual exports."""

import logging
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
from PIL import Image

from app.application.harness import active
from app.domain.design.models import AdAssessment, CampaignReview, Kind, StudioError

log = logging.getLogger(__name__)
ROLES = (Kind.SCENE, Kind.FEATURE, Kind.DETAIL)
PROMPTS = (
    "a beautifully lit hero product photo in a premium advertising campaign",
    "a striking product benefits poster with a bold legible headline and clear visual hierarchy",
    "a carefully arranged macro product detail editorial showing textures and craftsmanship",
    "a cluttered flyer full of illegible text and overlapping objects",
    "a plain white catalog cutout with no art direction",
)


def read_shot(path):
    with Image.open(path) as pic:
        return pic.convert("RGB")


def structure(pic):
    gray = np.asarray(pic.convert("L").resize((144, 144)), dtype="f")
    strength = np.hypot(*np.gradient(gray)).clip(0, 44)
    grid = strength.reshape(9, 16, 9, 16).mean(axis=(1, 3)).ravel()
    grid -= grid.mean()
    return grid / max(1e-6, float(np.linalg.norm(grid)))


def assess_set(judge, upload, folder):
    images = [read_shot(folder / f"{k}.jpg") for k in ROLES]
    vectors, appeal, sims = judge.campaign([upload, *images], PROMPTS)
    grids = {k: structure(pic) for k, pic in zip(ROLES, images, strict=True)}
    scores = {
        k: signals(vectors[0], k, vectors[i], appeal[i], sims[i], grids)
        for i, k in enumerate(ROLES, 1)
    }
    return scores, grids, vectors[0]


def signals(source, k, vec, appeal, sims, grids):
    return AdAssessment(
        identity=round(float(np.clip(source @ vec, -1, 1)), 5),
        relevance=round(float(sims[ROLES.index(k)] - max(sims[3:])), 5),
        appeal=round(float(appeal), 4),
        repetition=round(
            float(np.clip(max(grids[k] @ g for other, g in grids.items() if other != k), -1, 1)), 5
        ),
    )


def choose(plan, scores, excluded=()):
    prod = plan.production
    eligible = []
    for kind in (Kind.FEATURE, Kind.DETAIL):
        rows = prod.candidates.get(kind, [])
        if len(rows) < 2 or kind in prod.repairs:
            continue
        a = scores[kind]
        for index, row in enumerate(rows[1:], 1):
            if (anchor := getattr(prod, "anchors", {}).get(kind)) and row.anchor != anchor:
                continue
            if (kind, index) in excluded:
                continue
            if not row.frame or row.ad_score is None or row.photo:
                continue
            if row.score < rows[0].score - 12 or row.metrics.get("quiet", 1) < 0.4:
                continue
            if getattr(plan.production, "edition", 0) >= 13 and row.metrics.get("reading", 1) < min(
                0.78, rows[0].metrics.get("reading", 1)
            ):
                continue
            gain = row.ad_score - a.appeal
            if a.repetition > 0.43:
                reason = "与其他画面的构图接近"
            elif gain > 0.08 or a.appeal < 3.72:
                reason = "商业视觉表现有提升空间"
            elif a.relevance < 0:
                reason = "画面与分镜意图偏离"
            else:
                continue
            movement = float(row.anchor != rows[0].anchor)
            priority = (
                gain
                + 0.58 * max(0, a.repetition - 0.32)
                + 0.10 * movement
                - 0.01 * (rows[0].score - row.score)
            )
            eligible.append((priority, kind, index, reason))
    return max(eligible)[1:] if eligible else None


def accept(a, b, check):
    if not check.source_match or (check.contrast is not None and check.contrast < 4.5):
        return False
    if not check.crop and check.long_edge < 0.62:
        return False
    if b.identity < max(0.60, a.identity - 0.025) or b.relevance < a.relevance - 0.022:
        return False
    contrast = a.repetition - b.repetition
    if contrast < -0.06 or b.appeal < a.appeal - 0.035:
        return False
    delta = b.appeal - a.appeal + 0.46 * contrast + 2 * (b.relevance - a.relevance)
    return delta > 0.045 and (
        contrast > 0.09 or b.appeal > a.appeal + 0.04 or b.relevance > a.relevance + 0.018
    )


def try_frame(plan, folder, out, renderer, judge, review, source, grids, index):
    k = review.target
    test = plan.model_copy(deep=True)
    rows = test.production.candidates[k]
    candidate = rows.pop(index)
    review.original = rows[0].title
    review.alternative = candidate.title
    rows.insert(0, candidate)
    test.creative.options[k] = rows[:2]
    shot = next(s for s in test.shots if s.kind == k)
    renderer.render(folder, test, shot, destination=out)
    pic = read_shot(out / f"{k}.jpg")
    try:
        vectors, appeal, sims = judge.campaign([pic], PROMPTS)
    except Exception as exc:  # noqa: BLE001 - optional model, never publish an unscored trial
        log.warning("复评分支不可用 %s", type(exc).__name__)
        review.summary = "重排后无法完成复评，保留原版"
        review.status = "unavailable"
        return
    new_grids = {**grids, k: structure(pic)}
    after = signals(source, k, vectors[0], appeal[0], sims[0], new_grids)
    review.trial[k] = after
    check = test.checks[k]
    previous = plan.checks[k]
    if (previous.take_ids and not check.take_ids) or (previous.particles and not check.particles):
        return
    if not accept(review.before[k], after, check):
        return
    if not (out / f"{k}-small.jpg").is_file():
        raise OSError("preview missing")
    # The job is not published until both exports have been written and checkpointed.
    for suffix in ("", "-small"):
        tmp = out / f"{k}{suffix}.jpg"
        tmp.replace(folder / tmp.name)
    check.attempts = plan.checks[k].attempts + 1
    plan.checks[k] = check
    # Put the set-level selection first without changing any single-frame scores.
    candidate.metrics["campaign_selected"] = 1.0
    plan.production.candidates[k] = rows
    plan.creative.options[k] = rows[:2]
    review.status = "replaced"
    review.summary = f"{shot.label}已重排并复核，采用{candidate.title}"


def review_campaign(renderer, plan, upload, folder, step):
    judge = renderer.judge
    review = plan.commercial_review = CampaignReview(
        status="unavailable", summary="本地多模态评审不可用，已保留排版校验结果"
    )
    step(96, "正在对照商品底图、分镜意图与整套构图")
    try:
        scores, grids, source = assess_set(judge, upload, folder)
    except Exception as exc:  # noqa: BLE001 - optional inference failure must not disable later safety checks
        log.warning("本地套图评审失败 %s", type(exc).__name__)
        return review.summary
    review.before = scores
    review.status = "passed"
    review.summary = "已对照底图和三张广告图，无需重排"
    if plan.production.unified:
        return review.summary
    attempted = set()
    run = active.get()
    for n in range(2):
        choice = choose(plan, scores, attempted)
        if not choice:
            break
        if run:
            run.budget.check_time()
        review.target, index, review.reason = choice
        attempted.add((review.target, index))
        review.status = "retained"
        review.summary = "候选未通过综合复核，已保留原排版"
        if n:
            if run:
                run.record("replan_frame", "首个备选未改善，改试另一版局部构图")
            step(96, "首个备选未改善，正在试排另一版局部构图")
        else:
            step(96, "正在试排并比较新旧版本 · " + review.reason)
        with TemporaryDirectory(dir=folder, prefix=".review-") as tmp:
            try:
                try_frame(plan, folder, Path(tmp), renderer, judge, review, source, grids, index)
            except StudioError:
                review.summary = "候选未通过实物或版式检查，已保留原排版"
        unavailable = review.status == "unavailable"
        if unavailable:
            review.status = "retained"
        review.attempts.append(
            {
                "role": review.target.value,
                "index": index,
                "result": "unscored" if unavailable else review.status,
            }
        )
        if review.status == "replaced" or unavailable:
            break
    if attempted and run:
        run.record(
            "accepted" if review.status == "replaced" else "retained",
            "复评通过，只更新目标分镜" if review.status == "replaced" else "备选未获通过，保留初版",
        )
    return review.summary
