"""主图和附图共用的纯色背景分离规则。"""

import numpy as np
from PIL import Image, ImageFilter

from app.domain.design.models import StudioError

SAM_METHOD = "SAM 2.1 主体分割"


class NonUniformBackground(StudioError):
    """边缘颜色不一致，无法按背景色分离主体。"""


def simple_mask(image: Image.Image) -> Image.Image:
    """为白底、纯色底商品保留孔洞。背景不稳定时拒绝静默输出矩形图片。"""
    small = image.convert("RGB")
    small.thumbnail((2200, 2200))
    pixels = np.asarray(small, dtype=np.int16)
    edges = np.concatenate([pixels[0], pixels[-1], pixels[:, 0], pixels[:, -1]])
    base = np.median(edges, axis=0).astype(np.int16)
    variance = np.max(np.abs(edges - base), axis=1)
    if np.percentile(variance, 80) > 32:
        raise NonUniformBackground("无法可靠区分背景，请使用纯色背景或透明 PNG。")
    distance = np.max(np.abs(pixels - base), axis=2)
    threshold = max(9, int(np.percentile(variance, 75)) + 5)
    alpha = np.clip((distance - threshold) * 18, 0, 255).astype("uint8")
    mask = Image.fromarray(alpha).filter(ImageFilter.MedianFilter(3))
    return mask.resize(image.size, Image.Resampling.LANCZOS)
