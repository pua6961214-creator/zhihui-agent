"""可选同款实拍。原始图片只留在本轮内存，存档仅保留核验过的渲染素材。"""

import logging
import re

import numpy as np
from PIL import Image, ImageChops

from app.application.evaluation.scene_quality import expected_food
from app.application.product.masks import SAM_METHOD, simple_mask
from app.application.product.product_source import digest, islands
from app.domain.design.art import Material
from app.domain.design.models import StudioError

logger = logging.getLogger(__name__)


def flat(image):
    out = Image.new("RGB", image.size, "white")
    out.paste(image, mask=image.getchannel("A"))
    return out


def recognition_image(profile, photo, subject):
    """复杂背景中的屏幕和其他物品不参与商品识别与包装文字提取。"""
    return flat(subject) if profile.method.startswith(SAM_METHOD) else photo


def samples(photo, classifier, reader, shape):
    """仅从彼此分离的实拍物中取样，每块最多用一次，绝不扩展可见轮廓。"""
    tile = photo.copy()
    if tile.getchannel("A").getextrema()[0] > 32:
        tile.putalpha(simple_mask(photo))
    if ImageChops.difference(tile.convert("RGB"), photo.convert("RGB")).getbbox():
        raise StudioError("散装实拍像素发生变化。")
    regions = []
    alpha = tile.getchannel("A")
    for area, box in islands(alpha)[:8]:
        x, y, r, b = box
        w, h = r - x, b - y
        if min(w, h) < 64 or min(x, y, tile.width - r, tile.height - b) < 2:
            continue
        if not (0.32 <= area / (w * h) <= 0.94 and 0.35 <= w / h <= 2.85):
            continue
        patch = tile.crop(box)
        mask = np.asarray(patch.getchannel("A")) > 200
        if mask.mean() < 0.30 or np.asarray(patch.convert("L"))[mask].std() < 8:
            continue
        shot = flat(patch)
        if reader and reader(shot).strip():
            continue
        if classifier.matches_particle(shot, shape):
            regions.append(box)
        if len(regions) >= 4:
            break
    if not regions:
        raise StudioError("未找到轮廓完整且与商品相符的散装实物。请用纯色背景或透明 PNG。")
    # 清除未选区域的隐藏像素，供后续复核与改版。
    approved = Image.new("RGBA", tile.size)
    for box in regions:
        approved.paste(tile.crop(box), box)
    return approved, regions


def packaging_only(request):
    return re.search(
        "极简|简约|无道具|[只仅][要展示保留原]*包装|不要散落|不要食物|空无一物|不[要需添加画展示]*(?:颗粒|摆盘|餐盘|纸船|纸托|陶碗|碗|盘子)|no food|no props|package only",
        request,
        re.IGNORECASE,
    )


def view_signature(photo):
    return np.asarray(flat(photo).resize((48, 48)), dtype="f")


def validate_view(photo, main, seen, checker, item):
    """视角图仅作整幅插图。纯色背景分离仅用于找边界，不会抹掉白色标签。"""
    alpha = photo.getchannel("A")
    if alpha.getextrema()[0] > 32:
        alpha = simple_mask(photo)
    visible = alpha.point(lambda v: 255 if v > 80 else 0)
    box = visible.getbbox()
    if not box:
        raise StudioError("未找到可用的商品视角。")
    l, t, r, b = box
    if min(r - l, b - t) < 140 or max(r - l, b - t) < 320:
        raise StudioError("视角图中的商品过小，请上传清晰实拍。")
    if min(l, t, photo.width - r, photo.height - b) < 2:
        raise StudioError("商品可能被裁切，请保留完整外轮廓。")
    # 同款参数海报也可能得到高相似度。只接受单一主轮廓，允许少量孤立噪点。
    try:
        regions = islands(visible)
    except StudioError:
        regions = []
    if not regions or regions[0][0] < 0.90 * sum(area for area, _ in regions):
        raise StudioError("视角图包含多处独立图案，请上传单件商品实拍，避开拼图和参数海报。")
    tile = photo.crop(box)
    if np.asarray(flat(tile).convert("L").resize((96, 96))).std() < 10:
        raise StudioError("视角图缺少清晰细节。")
    signature = view_signature(tile)
    if any(np.abs(signature - other).mean() < 6 for other in seen):
        raise StudioError("该视角与已收录的商品图重复。")
    if not hasattr(checker, "view_similarity"):
        raise StudioError("无法进行本机视角核对，已跳过。")
    similarity = checker.view_similarity(flat(main), flat(tile))
    if not -1 <= similarity <= 1:
        raise StudioError("视角核对未完成，已跳过。")
    item.similarity = round(similarity, 4)
    if similarity < 0.78:
        raise StudioError("该视角与商品主体相似度不足，已跳过。")
    seen.append(signature)
    item.boxes = [box]
    item.note = "已通过整图相似度筛选，请核对是否同款。"
    return photo.copy()


def prepare_materials(plan, folder, photos, checker, reader, request):
    with Image.open(folder / "cutout.png") as src:
        main = src.convert("RGBA").crop(plan.source.package)
    minimal = packaging_only(request)
    seen = {plan.source.upload_sha256, plan.source.cutout_sha256}
    views = [view_signature(main)]
    for role, photo in photos.items():
        item = Material(role=role, original_digest=digest(photo), note="")
        plan.materials.append(item)
        try:
            if minimal:
                raise StudioError("已按要求只使用商品主体。")
            if item.original_digest in seen:
                raise StudioError("重复素材已跳过。")
            seen.add(item.original_digest)
            if role in ("side", "back"):
                source = validate_view(photo, main, views, checker, item)
            elif role == "loose":
                shape = expected_food(plan)
                if not plan.source.food or not shape or not hasattr(checker, "matches_particle"):
                    raise StudioError("无法确认本品的散装形态，保留原包装。")
                source, item.boxes = samples(photo, checker, reader, shape)
                item.note = f"采用 {len(item.boxes)} 处散装实拍。"
                plan.source.note = item.note + " 未补画食品。"
            else:
                source = photo.copy()
                region = source.getchannel("A").getbbox()
                if (
                    not region
                    or min(source.size) < 180
                    or np.std(np.asarray(flat(source).convert("L").resize((96, 96)))) < 9
                ):
                    raise StudioError("细节图过小或内容不清晰。")
                if (
                    not hasattr(checker, "detail_similarity")
                    or not checker.detail_similarity(flat(main), flat(source)) >= 0.68
                ):
                    raise StudioError("细节图与本品相似度不足，已改用主图局部。")
                item.note = "采用用户细节图，请核对是否同款。"
                plan.profile.warnings.append(item.note)
            item.digest = digest(source)
            source.save(folder / f"material-{role}.png", compress_level=2)
            item.accepted = True
        except StudioError as exc:
            item.note = str(exc)
        except Exception as exc:  # noqa: BLE001 - 附图验证器异常时只舍弃该附图
            logger.warning("附图核对失败 %s", type(exc).__name__)
            item.note = "附图核验未完成，已跳过。"
        if not item.accepted:
            plan.profile.warnings.append(item.note)


def material(plan, role):
    return next((i for i in plan.materials if i.accepted and i.role == role), None)


def archived_views(plan, folder, extras):
    """复用透明主体时补透明安全边，避免再次分割误把紧贴边缘的包装当成背景。"""
    from app.domain.design.models import MAX_PIXELS

    try:
        with Image.open(folder / "cutout.png") as src:
            if src.width * src.height > MAX_PIXELS or max(src.size) > 10000:
                raise StudioError("原作品主体超出尺寸限制。")
            image = src.convert("RGBA")
    except OSError:
        raise StudioError("原作品主体已丢失。") from None
    reuse_views(plan, folder, image, extras)
    w, h = image.size
    pad = max(3, round(min(w, h) * 0.008))
    if (w + 2 * pad) * (h + 2 * pad) > MAX_PIXELS or max(w, h) + 2 * pad > 10000:
        return image
    out = Image.new("RGBA", (w + 2 * pad, h + 2 * pad))
    out.paste(image, (pad, pad))
    return out


def reuse_views(plan, folder, image, extras):
    """只允许原作品的同一主体复用登记视角。新上传的同位置照片优先。"""
    from app.application.product.product_source import verify_cutout
    from app.application.product.takes import checked_crop, fingerprint

    if not image or not plan.source or not plan.production:
        raise StudioError("需要同时复用原作品的商品主体。")
    verify_cutout(plan, image)
    if not any(t.use == "view" for t in plan.production.takes):
        raise StudioError("原作品没有可复用的视角。")
    for take in plan.production.takes:
        if take.use != "view" or take.source not in ("side", "back") or take.source in extras:
            continue
        row = material(plan, take.source)
        if not row or row.boxes != [take.box]:
            raise StudioError("原作品缺少对应的视角记录。")
        photo = load_material(folder, row)
        if fingerprint(checked_crop(photo, take.box)) != take.digest:
            raise StudioError("原作品的视角已变化。")
        extras[take.source] = photo


def load_material(folder, item):
    try:
        with Image.open(folder / f"material-{item.role}.png") as src:
            photo = src.convert("RGBA")
    except OSError:
        raise StudioError("已核验的附图丢失，请重新上传。") from None
    if digest(photo) != item.digest:
        raise StudioError("附图已变化，停止使用。")
    return photo
