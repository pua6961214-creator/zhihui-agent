import colorsys
import io
import json
import logging
import subprocess
from pathlib import Path

import numpy as np
from PIL import Image, ImageChops, ImageFilter, ImageOps, UnidentifiedImageError

from app.application.harness.trace import measured
from app.application.product.masks import SAM_METHOD, NonUniformBackground, simple_mask
from app.domain.design.art import ForegroundCheck
from app.domain.design.models import MAX_PIXELS, Profile, StudioError

logger = logging.getLogger(__name__)

# 只翻译有明确商品含义的分类，置信度低时不臆造品类。
CATEGORIES = {
    "headphones": "头戴式耳机",
    "headphone": "耳机",
    "earphones": "入耳式耳机",
    "earbuds": "入耳式耳机",
    "cup": "杯子",
    "coffee_mug": "马克杯",
    "mug": "马克杯",
    "bottle": "瓶子",
    "water_bottle": "水瓶",
    "vase": "花瓶",
    "shoe": "鞋子",
    "sneaker": "运动鞋",
    "sandal": "凉鞋",
    "boot": "靴子",
    "handbag": "手提包",
    "backpack": "背包",
    "purse": "手袋",
    "bag": "包袋",
    "sunglasses": "太阳镜",
    "eyeglasses": "眼镜",
    "watch": "手表",
    "wristwatch": "手表",
    "clock": "时钟",
    "camera": "相机",
    "laptop": "笔记本电脑",
    "computer_keyboard": "键盘",
    "keyboard": "键盘",
    "mouse": "鼠标",
    "cellular_telephone": "手机",
    "mobile_phone": "手机",
    "microphone": "麦克风",
    "speaker": "音箱",
    "chair": "椅子",
    "desk_lamp": "台灯",
    "lamp": "灯具",
    "toy": "玩具",
    "hat": "帽子",
    "baseball_cap": "棒球帽",
    "t_shirt": "T 恤",
    "shirt": "衬衣",
    "bowl": "碗",
    "kettle": "水壶",
    "teapot": "茶壶",
    "perfume": "香水",
    "cosmetics": "美妆用品",
    "lipstick": "口红",
    "book": "书籍",
}


def decode(data: bytes, *, min_side=128) -> Image.Image:
    try:
        with Image.open(io.BytesIO(data), formats=("JPEG", "PNG", "WEBP")) as src:
            w, h = src.size
            if w * h > MAX_PIXELS or max(w, h) > 10000 or min(w, h) < min_side:
                raise StudioError(
                    f"短边至少 {min_side} 像素，长边最多 10000 像素，总像素不超过 2000 万。"
                )
            if getattr(src, "n_frames", 1) != 1:
                raise StudioError("请使用单张静态图片。")
            img = ImageOps.exif_transpose(src).convert("RGBA")
            img.info.clear()
            return img
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        raise StudioError("图片无法解码，请上传有效的 JPG、PNG 或 WebP。") from None


def enclosed_strokes(mask):
    """标记两端都有深色前景的短白色笔画。贯穿背景和大孔洞不填。"""
    cols = np.arange(mask.shape[1], dtype=np.int32)
    left = np.maximum.accumulate(np.where(mask, cols, -10000), axis=1)
    right = np.minimum.accumulate(np.where(mask, cols, 10000)[:, ::-1], axis=1)[:, ::-1]
    return right - left <= max(4, round(min(mask.shape) * 0.025))


def protect_foreground(image, alpha):
    """对均匀白底做独立核对。只补透明度，保留原 RGB、细小高光和已有软边。"""
    preview = image.copy()
    preview.thumbnail((800, 800))
    pixels = np.asarray(preview)[:, :, :3]
    border = np.concatenate((pixels[0], pixels[-1], pixels[:, 0], pixels[:, -1]))
    if np.percentile(border.min(axis=1), 10) < 244:
        return alpha, None
    # 忽略白底压缩噪声和浅灰投影。除全图外也检查每块，避免漏掉较小的独立配件。
    strong = pixels.min(axis=2) < 175
    if strong.mean() < 0.008 or strong.mean() > 0.9:
        return alpha, None
    missed = strong & (np.asarray(alpha.resize(preview.size)) < 128)
    before = 1 - float(missed.sum() / strong.sum())
    report = ForegroundCheck(before=round(before, 5), after=round(before, 5))
    if before >= 0.97:
        dense = Image.fromarray(missed).convert("L").resize((16, 16), Image.Resampling.BOX)
        if dense.getextrema()[1] < 75:
            return alpha, report

    # 用局部前景密度保护盒内白色印刷字。大面积贯通空隙仍保持透明。
    near = Image.fromarray(strong).convert("L").filter(ImageFilter.BoxBlur(12))
    strokes = enclosed_strokes(strong) | enclosed_strokes(strong.T).T
    inside = Image.fromarray(strokes & (np.asarray(near) > 126)).convert("L")
    r, g, b = (image.getchannel(c) for c in "RGB")
    darkest = ImageChops.darker(ImageChops.darker(r, g), b)
    silhouette = darkest.point(lambda v: max(0, min(255, (195 - v) * 11)))
    repaired = ImageChops.lighter(alpha, ImageChops.lighter(silhouette, inside.resize(image.size)))
    report.restored = True
    kept = np.asarray(repaired.resize(preview.size)) >= 128
    report.after = round(float(kept[strong].mean()), 5)
    if report.after < 0.97:
        raise StudioError("底图中仍有明显前景缺失，请使用干净白底或完整透明图。")
    return repaired, report


def dominant_color(subject: Image.Image) -> str:
    thumb = subject.copy()
    thumb.thumbnail((128, 128))
    arr = np.asarray(thumb)
    r, g, b = np.median(arr[arr[:, :, 3] > 48, :3], axis=0) / 255
    h, s, v = colorsys.rgb_to_hsv(r, g, b)
    if v < 0.2:
        return "黑色"
    if s < 0.068:
        return "白色" if v > 0.87 else "灰色"
    for end, color in [
        (15, "红色"),
        (44, "暖棕色"),
        (67, "黄色"),
        (160, "绿色"),
        (191, "青色"),
        (251, "蓝色"),
        (295, "紫色"),
        (345, "粉色"),
        (361, "红色"),
    ]:
        if h * 360 < end:
            return color
    return "彩色"


class LocalVision:
    def __init__(self, executable: Path | None, segmenter=None):
        self.binary = executable
        self.segmenter = segmenter

    def _foreground(self, image):
        if not self.segmenter or not self.segmenter.installed:
            return None
        try:
            mask = self.segmenter.foreground(image)
        except Exception as exc:  # noqa: BLE001 - ONNX 各后端异常类型不同，保留原有换图提示。
            logger.warning("SAM 2 主体分割失败 (%s)", type(exc).__name__)
            return None
        if mask is None or mask.mode != "L" or mask.size != image.size:
            return None
        return mask

    @measured("local.vision")
    def analyze(self, path: Path, image: Image.Image, name: str):
        alpha = image.getchannel("A")
        transparent = (
            alpha.getextrema()[0] < 32 and alpha.histogram()[0] > image.width * image.height * 0.005
        )
        mask_path = path.with_name("mask.png")
        scores = {}
        if self.binary and self.binary.is_file():
            try:
                call = subprocess.run(
                    [str(self.binary), str(path), "-" if transparent else str(mask_path)],
                    capture_output=True,
                    check=True,
                    timeout=45,
                )
                scores = json.loads(call.stdout)
            except (ValueError, OSError, subprocess.SubprocessError):
                pass
        method = "原图透明通道"
        foreground = None
        warnings = []
        if not transparent:
            use_sam = False
            if mask_path.is_file():
                with Image.open(mask_path) as mask:
                    alpha = mask.convert("L").resize(image.size)
                method = "Apple Vision"
            else:
                try:
                    alpha = simple_mask(image)
                except NonUniformBackground:
                    alpha = self._foreground(image)
                    if alpha is None:
                        raise
                    use_sam = True
                    method = SAM_METHOD
                    warnings.append("已用 SAM 2.1 自动抠图，请检查商品边缘、孔洞和配件是否完整。")
                else:
                    method = "纯色背景分离"
                    warnings.append("使用纯色背景分离，请检查商品边缘及白色区域。")
            if not use_sam:
                alpha, foreground = protect_foreground(image, alpha)
                if foreground and foreground.restored:
                    method += " + 白底前景补全"
        bounds = alpha.point(lambda x: 255 if x > 32 else 0).getbbox()
        filled = sum(alpha.histogram()[49:]) / (image.width * image.height)
        if not bounds or filled < 0.008 or (not transparent and filled > 0.975):
            raise StudioError("未检测到清晰的商品主体，请换用居中、背景干净的底图。")
        cut = image.crop(bounds)
        cut.putalpha(alpha.crop(bounds))
        category = next(
            (
                CATEGORIES[key]
                for key in sorted(scores, key=scores.get, reverse=True)
                if key in CATEGORIES and scores[key] >= 0.25
            ),
            "",
        )
        if not category and not name:
            warnings.append("未识别出可靠品类，已使用通用文案。可填写商品名称重新生成。")
        if max(cut.size) < 900:
            warnings.append("主体分辨率较低，细节图可能不够清晰。")
        profile = Profile(
            name=name or category or "日常好物",
            category=category or "未确认",
            color=dominant_color(cut),
            method=method,
            source="手动填写" if name else "本地识别" if category else "通用文案",
            original_size=image.size,
            source_bounds=bounds,
            foreground=foreground,
            warnings=warnings,
        )
        return profile, cut
