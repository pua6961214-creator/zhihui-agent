"""用本轮原始底图复核导出的四张图片。视觉模型只报告问题，修复由本地执行。"""

from app.domain.design.art import DesignStep, SetReview
from app.domain.design.models import Copy, Kind, StudioError
from app.domain.session.drafts import LayoutConflict

AESTHETICS = {
    "weak_type": "标题难读",
    "crowded": "排版拥挤",
    "sparse": "留白过多",
    "echo": "分镜雷同",
}

ISSUES = {
    "missing": "包装、商品或配件缺失",
    "identity": "商品外观不一致",
    "extra": "画面多出实物",
    "copy": "文案缺少实物依据",
    "uncertain": "无法确认",
}


def invalidate_review(plan):
    plan.commercial_review = None
    if board := getattr(getattr(plan, "production", None), "director", None):
        board.revised = True
    if getattr(plan, "marketing", None):
        plan.marketing.selling = None
    if plan.review:
        plan.review = SetReview(status="edited", summary="修改后尚未重新进行视觉复核。")


def recompose(renderer, folder, plan, shot, reason):
    if plan.production and plan.creative:
        plan.creative.options.pop(shot.kind, None)
        plan.production.candidates.pop(shot.kind, None)
        plan.production.steps.append(
            DesignStep(tool="repair_export", role=shot.kind, result=reason)
        )
    renderer.render(folder, plan, shot)


def downgrade(renderer, folder, plan):
    p = plan.production
    if not p or p.background != "photo":
        return
    p.background = "light"
    if not any(r.photo for r in p.candidates.get("scene", [])):
        return
    shot = next(s for s in plan.shots if s.kind == Kind.SCENE)
    reason = "成图未确认，撤下摄影底片，仅使用低频光色"
    plan.review.changes.append(reason)
    recompose(renderer, folder, plan, shot, reason)


def review_set(provider, renderer, plan, upload, folder, step):
    if plan.brief.mode != "model":
        return
    audit = SetReview(status="disabled", summary="未启用成品视觉复核，请人工核对商品和文案。")
    plan.review = audit
    if not getattr(provider, "can_analyze_art", False) or not hasattr(provider, "review_set"):
        downgrade(renderer, folder, plan)
        return
    audit.status = "manual"
    for attempt in range(2):
        step(
            97 + attempt * 2,
            "正在对照底图核验包装、配件、背景和文案" if not attempt else "正在复核调整后的四张成图",
        )
        try:
            verdict = provider.review_set(upload, folder, plan.shots)
        except (StudioError, OSError):
            downgrade(renderer, folder, plan)
            audit.summary = "视觉复核未完成，请人工核对包装、配件和文案。"
            return
        audit.rounds.append(verdict)
        findings = verdict.model_dump()
        if not any(findings.values()):
            audit.status = "passed"
            audit.summary = "已本地调整并复核四张成图。" if attempt else "四张成图已通过视觉复核。"
            return

        before = len(audit.changes)
        for shot in plan.shots:
            issues = set(findings[shot.kind])
            if not issues:
                continue
            protected = shot.kind in getattr(plan.production, "protected_copy", ())
            if protected and issues.intersection({"flat_copy", "copy"}):
                reason = "需要核对商品依据" if "copy" in issues else "表述重复或不够具体"
                raise LayoutConflict(f"{shot.label}的文案{reason}，请修改文字或选择隐藏。")
            if "uncertain" in issues:
                audit.summary = f"{shot.label}无法确认，请人工核对商品和文案。"
                issues.remove("uncertain")
                if shot.kind == Kind.SCENE and not issues.intersection(
                    {"missing", "identity", "extra"}
                ):
                    downgrade(renderer, folder, plan)
            copy_changed = False
            if "flat_copy" in issues:
                issues.remove("flat_copy")
                if (
                    not attempt
                    and shot.text
                    and shot.kind != Kind.WHITE
                    and "uncertain" not in findings[shot.kind]
                    and not issues.intersection(
                        {"missing", "extra", "identity", "copy", "uncertain"}
                    )
                ):
                    from app.application.design.editorial import edit_campaign

                    old = shot.text
                    selling = plan.marketing.selling if plan.marketing else None
                    if shot.kind == Kind.FEATURE and selling:
                        alternative = next(
                            (
                                v
                                for v in selling.voices
                                if v.text != old and not selling.voice_locked
                            ),
                            None,
                        )
                        if alternative:
                            shot.text = alternative.text
                            selling.choice = alternative.voice
                            selling.note = "成品复核后改用" + alternative.voice
                    else:
                        from app.application.evaluation.relevance import review_print

                        edit_campaign(plan, repair=shot.kind)
                        review_print(plan, shot.kind)
                    if shot.text != old:
                        audit.changes.append(shot.label + "已替换空泛或重复句")
                        copy_changed = True
                    else:
                        audit.summary = f"{shot.label}没有合适的替代文案，请人工核对。"
                else:
                    audit.summary = f"{shot.label}文案需要人工核对。"
            visual = next((key for key in AESTHETICS if key in issues), None)
            issues.difference_update(AESTHETICS)
            if visual and protected and (attempt or shot.kind in plan.production.repairs):
                raise LayoutConflict(
                    f"{shot.label}重排后仍然{AESTHETICS[visual]}，请调整文案或主体位置。"
                )
            if visual and (
                attempt
                or not plan.production
                or shot.kind == Kind.WHITE
                or shot.kind in plan.production.repairs
            ):
                audit.summary = f"{shot.label}{AESTHETICS[visual]}，请人工检查版式。"
                visual = None
            if not issues and not visual and not copy_changed:
                continue
            if attempt or issues.intersection({"missing", "identity"}):
                reasons = "、".join(ISSUES[i] for i in sorted(issues))
                error = LayoutConflict if protected else StudioError
                raise error(
                    f"{shot.label}未通过一致性检查（{reasons}），已停止交付，请核对底图与文案。"
                )
            if "extra" in issues:
                check = plan.scene_checks.get(shot.kind)
                layout = plan.checks.get(shot.kind)
                props = bool(plan.production and layout and layout.fusion and layout.fusion.props)
                has_view = (
                    plan.production
                    and plan.production.edition >= 10
                    and layout
                    and any(plan.production.takes[i].use == "view" for i in layout.take_ids)
                )
                if props or has_view:
                    plan.production.omit_props.append(shot.kind)
                    audit.changes.append(
                        shot.label + ("已撤下附加视角与道具" if has_view else "已撤下布景道具")
                    )
                if check and check.accepted:
                    check.accepted = False
                    check.reasons.append("成图复核发现疑似额外实物")
                    if shot.kind == Kind.SCENE:
                        plan.background = "本地空景"
                        if plan.production:
                            plan.production.background = "local"
                    audit.changes.append(shot.label + "已切换本地布景")
                elif not props and not has_view:
                    error = LayoutConflict if protected else StudioError
                    raise error(f"{shot.label}疑似多出实物，请核对上传底图与包装。")
            if "copy" in issues:
                if not shot.text:
                    raise StudioError(f"{shot.label}疑似带有异常文字，请核对原图。")
                # 不自动重写属性，不接受模型提议的新卖点。
                if plan.production and plan.production.edition >= 13:
                    shot.text = None
                else:
                    shot.text = Copy(
                        headline="细节近赏" if shot.kind == Kind.DETAIL else "外观展示"
                    )
                if shot.kind == Kind.FEATURE and plan.marketing:
                    plan.marketing.selling = None
                audit.changes.append(shot.label + "已撤下存疑文案")
            if visual:
                plan.production.repairs[shot.kind] = visual
                audit.changes.append(shot.label + AESTHETICS[visual] + "，已重排")
            step(98, audit.changes[-1])
            recompose(renderer, folder, plan, shot, audit.changes[-1])
        if len(audit.changes) == before or attempt:
            return
