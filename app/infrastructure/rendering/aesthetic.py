"""独立成图审美预测。只读取经过校验的浮点数，没有 pickle 或联网下载。"""

import hashlib
import logging
from functools import lru_cache
from threading import Lock

import numpy as np

from app.application.harness.trace import measured
from app.infrastructure.config import ASSETS, ROOT
from app.infrastructure.embedding.clip_model import ClipModel

MODEL = "LAION Aesthetics v0.4 · ViT-B/32"
AD_MODEL = "智绘电商广告 v1"
AD_DIGEST = "2e895c663193627a230e2714780052d5bc252a1b980d2797b080d0f336e7bfc7"
DIGEST = "dba6421aa35c4489c02b02d8d2a3ad9a495d50f85d35eef521fd551619bbb2ac"
_lock = Lock()
log = logging.getLogger(__name__)


def read_head(path, digest=DIGEST):
    raw = path.read_bytes()
    if len(raw) != 513 * 4 or hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError("审美预测权重校验失败")
    return np.frombuffer(raw, dtype="<f4")


@lru_cache(maxsize=1)
def local_encoder():
    return ClipModel(ROOT / "runtime/models/clip-b32")


@lru_cache(maxsize=2)
def campaign_text(model, prompts):
    return model.texts(prompts)


class AestheticJudge:
    def __init__(self, source=None):
        self.source = source
        self.head = None
        self.ad_head = None
        self.ad_disabled = False
        self.disabled = False

    def encoder(self):
        model = getattr(self.source, "model", None) or getattr(
            getattr(self.source, "index", None), "model", None
        )
        if isinstance(model, ClipModel):
            return model
        with _lock:
            return local_encoder()

    @measured("local.campaign_review")
    def campaign(self, images, prompts):
        """Return normalized image embeddings, ad predictions and image/text contrasts."""
        model = self.encoder()
        vectors = model.images(images)
        words = campaign_text(model, tuple(prompts))
        head = read_head(ASSETS / "aesthetic/ad-v1.f32", AD_DIGEST)
        appeal = (vectors @ head[:-1] + head[-1]).clip(1, 5)
        similarities = vectors @ words.T
        if not np.isfinite(similarities).all() or not np.isfinite(appeal).all():
            raise ValueError("审美评审返回无效值")
        return vectors, appeal, similarities

    @measured("local.portfolio")
    def portfolio(self, images, prompts):
        """重新编码最终 JPEG。只接收位图和盲评问题，不读取生成器的分数。"""
        vectors, appeal, sims = self.campaign(images, prompts)
        head = read_head(ASSETS / "aesthetic/sa_0_4_vit_b_32_linear.f32")
        general = vectors @ head[:-1] + head[-1]
        if not np.isfinite(general).all():
            raise ValueError("整套审美评分无效")
        return vectors, appeal, sims, general

    def predict(self, image):
        return self.predict_pair(image, ad=False)[0]

    @measured("local.aesthetic")
    def predict_pair(self, image, *, ad=True):
        """两套独立权重共用一次图像编码。单个电商权重损坏时保留通用预测。"""
        if self.disabled:
            return None, None
        try:
            if self.head is None:
                self.head = read_head(ASSETS / "aesthetic/sa_0_4_vit_b_32_linear.f32")
            x = self.encoder().images([image])[0]
            score = float(x @ self.head[:-1] + self.head[-1])
            if np.isfinite(score):
                ad_score = None
                if ad and not self.ad_disabled:
                    try:
                        if self.ad_head is None:
                            self.ad_head = read_head(ASSETS / "aesthetic/ad-v1.f32", AD_DIGEST)
                        value = float(x @ self.ad_head[:-1] + self.ad_head[-1])
                        if np.isfinite(value):
                            ad_score = round(min(5, max(1, value)), 4)
                    except (ValueError, OSError) as exc:
                        self.ad_disabled = True
                        log.warning("本地电商权重不可用 %s", type(exc).__name__)
                return round(score, 4), ad_score
        except Exception as exc:  # noqa: BLE001 - 可选本地模型损坏时整组退回排版评分
            log.warning("本地审美预测不可用 %s", type(exc).__name__)
        self.disabled = True
        return None, None


def grade(row, prediction, ad_score=None):
    # 保存独立模型的原始预测。映射只用于本系统选图，不代表主观好评率。
    if row.layout_score is None:
        row.layout_score = row.score
    row.score = row.layout_score
    row.aesthetic = prediction
    row.ad_score = ad_score if prediction is not None else None
    if prediction is not None:
        perceptual = max(0, min(100, 50 + 25 * (prediction - 5)))
        row.score = round(0.78 * row.layout_score + 0.22 * perceptual, 2)
        if row.ad_score is not None:
            row.score = round(
                0.64 * row.layout_score + 0.12 * perceptual + 0.24 * 25 * (ad_score - 1), 2
            )
