"""离线 SAM 2.1 静态图点提示推理。只产出实例轮廓，禁止生成、修补 RGB。"""

import hashlib
from dataclasses import dataclass
from threading import Lock

import numpy as np
from PIL import Image, ImageFilter

from app.application.harness.trace import measured
from app.infrastructure.inference.client import bind

REPO = "onnx-community/sam2.1-hiera-tiny-ONNX"
REVISION = "b9034919d2d898944252ac8984061e0efa48ed21"
FILES = {
    "vision_encoder.onnx": "4f30aacd3aaefbca81a0b7fe4c1fc96345570ea0a6f80ced599493d1b3be2e8c",
    "vision_encoder.onnx_data": "e83df9866a5afe68ea7f0f721f18f65137fc3acbf0da1c74e946d363e09c69cc",
    "prompt_encoder_mask_decoder.onnx": "874414704c5d686db7d206a35f6e15d26563d50c8c4468fccc6739bd7e491dcf",
    "prompt_encoder_mask_decoder.onnx_data": "e9874d900dd4134ed60eab1e97910327c2419e0b2954485d8fd6e7f1a1470f47",
}


def validate(path, checksum):
    with path.open("rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != checksum:
            raise ValueError(f"SAM 2 权重校验失败 {path.name}")


@dataclass
class Instance:
    box: tuple[int, int, int, int]
    mask: Image.Image
    iou: float
    stability: float
    point: tuple[int, int]
    origin: str


def component(binary, x, y):
    """只保留含提示点的连通分量。"""
    found = np.zeros_like(binary)
    pending = [(x, y)]
    while pending:
        x, y = pending.pop()
        if (
            0 <= x < binary.shape[1]
            and 0 <= y < binary.shape[0]
            and binary[y, x]
            and not found[y, x]
        ):
            found[y, x] = True
            pending.extend(((x + 1, y), (x - 1, y), (x, y + 1), (x, y - 1)))
    return found


def proposals(scores, logits, point, shape):
    x, y = (int(v * 256 / dim) for v, dim in zip(point, shape, strict=True))
    for score, mask in zip(scores, logits, strict=True):
        if not 0.78 <= score <= 1.05 or mask[y, x] <= 0:
            continue
        binary = mask > 0
        area = int(binary.sum())
        if not 110 <= area <= 5200:
            continue
        stability = (mask > 1).sum() / (mask > -1).sum()
        if stability < 0.84:
            continue
        part = component(binary, x, y)
        if part.sum() < area * 0.985:
            continue
        rows, cols = np.where(part)
        w = (np.ptp(cols) + 1) * shape[0] / 256
        h = (np.ptp(rows) + 1) * shape[1] / 256
        if min(w, h) < 62 or not 0.56 <= w / h <= 1.78 or max(w, h) > min(shape) * 0.4:
            continue
        yield float(score), float(stability), part, mask


def project_mask(part, logits, size):
    # 先插值再取轮廓，保留孔洞，去掉不属于该实例的区域。
    values = np.where((logits > 0) & ~part, -10.0, logits)
    sharp = Image.fromarray(values).resize(size, Image.Resampling.BILINEAR)
    return Image.fromarray((np.asarray(sharp) > 0).astype("uint8") * 255)


def project(proposal, size, point, origin):
    score, stability, part, logits = proposal
    mask = project_mask(part, logits, size)
    box = mask.getbbox()
    if not box:
        return None
    margin = max(1, min(size) // 360)
    mask = mask.crop(box)
    padded = Image.new("L", (mask.width + 2 * margin, mask.height + 2 * margin))
    padded.paste(mask, (margin, margin))
    inner = padded.filter(ImageFilter.MinFilter(margin * 2 + 1))
    return Instance(
        box,
        inner.crop((margin, margin, margin + mask.width, margin + mask.height)),
        score,
        stability,
        point,
        origin,
    )


def main_candidate(scores, masks, point):
    """主商品允许大面积和长宽比变化，但须有稳定、完整的单个轮廓。"""
    x, y = point
    for score, logits in zip(scores, masks, strict=True):
        if not 0.80 <= score <= 1.05 or not np.isfinite(logits).all() or logits[y, x] <= 0:
            continue
        binary = logits > 0
        if not 0.02 <= binary.mean() <= 0.9:
            continue
        if binary[[0, -1]].any() or binary[:, [0, -1]].any():
            continue
        stability = (logits > 1).sum() / (logits > -1).sum()
        if stability < 0.90:
            continue
        part = component(binary, x, y)
        if part.sum() >= 0.98 * binary.sum():
            yield float(score + stability), part, logits


def main_mask(candidates, size):
    """每个提示点只投一票。无共识或有两个同样可信的独立主体时拒绝抠图。"""
    ranked = []
    for quality, part, logits in candidates:
        votes = sum(
            (part & other).sum() >= 0.85 * (part | other).sum() for _, other, _ in candidates
        )
        if votes >= 2:
            ranked.append((votes, quality, part, logits))
    if not ranked:
        return None
    votes, _, best, logits = max(ranked, key=lambda row: row[:2])
    if any(n >= votes - 1 and not (best & part).any() for n, _, part, _ in ranked):
        return None
    return project_mask(best, logits, size).filter(ImageFilter.GaussianBlur(0.6))


class Sam2:
    def __init__(self, root):
        self.remote = bind("sam", root, type(self))
        self.root = root
        self.lock = Lock()
        self.sessions = None

    @property
    def installed(self):
        return all((self.root / name).is_file() for name in FILES)

    def _load(self):
        import onnxruntime as ort

        for name, digest in FILES.items():
            validate(self.root / name, digest)
        ort.disable_telemetry_events()
        options = ort.SessionOptions()
        options.log_severity_level = 3
        options.intra_op_num_threads = 4
        options.inter_op_num_threads = 1
        options.add_session_config_entry("session.intra_op.allow_spinning", "0")
        return tuple(
            ort.InferenceSession(str(self.root / name), options, providers=["CPUExecutionProvider"])
            for name in ("vision_encoder.onnx", "prompt_encoder_mask_decoder.onnx")
        )

    @measured("local.sam2")
    def segment(self, image, points=()):
        if self.remote:
            return self.remote("sam", image, points)
        with self.lock:
            return self._segment(image, points)

    @measured("local.sam2_foreground")
    def foreground(self, image):
        """用中心附近的九个独立点提示定位单件商品，只编码一次。"""
        if self.remote:
            return self.remote("sam", image, foreground=True)
        with self.lock:
            features = self._encode(image)
            candidates = []
            for y in (128, 90, 166):
                for x in (128, 90, 166):
                    scores, masks = self._predict(features, x / 256, y / 256)
                    options = main_candidate(scores, masks, (x, y))
                    best = max(options, key=lambda row: row[0], default=None)
                    if best is not None:
                        candidates.append(best)
            return main_mask(candidates, image.size)

    def _encode(self, image):
        if self.sessions is None:
            self.sessions = self._load()
        encoder, _ = self.sessions
        rgb = Image.new("RGB", image.size, "white")
        rgb.paste(image, mask=image.getchannel("A"))
        scaled = rgb.resize((1024, 1024), Image.Resampling.BILINEAR)
        pixels = np.asarray(scaled, dtype=np.float32) / 255
        pixels = ((pixels - [0.485, 0.456, 0.406]) / [0.229, 0.224, 0.225]).transpose(2, 0, 1)
        encoded = encoder.run(None, {"pixel_values": pixels[None].astype("f")})
        return {o.name: v for o, v in zip(encoder.get_outputs(), encoded, strict=True)}

    def _predict(self, features, x, y):
        _, decoder = self.sessions
        scores, masks, presence = decoder.run(
            None,
            {
                **features,
                "input_points": np.array([[[[1024 * x, 1024 * y], [0, 0]]]], np.float32),
                "input_labels": np.array([[[1, -1]]], np.int64),
                "input_boxes": np.empty((1, 0, 4), np.float32),
            },
        )
        if presence.item() < 0:
            return (), ()
        return scores[0, 0], masks[0, 0]

    def _segment(self, image, points):
        features = self._encode(image)
        # 归一化坐标来自视觉服务。均匀采样补充小目标及服务不可用时的候选。
        w, h = image.size
        seeds = {(x * w // 1000, y * h // 1000): "vision" for x, y in points}
        nx, ny = max(6, round(13 * w / max(w, h))), max(6, round(13 * h / max(w, h)))
        for j in range(ny):
            for i in range(nx):
                seeds.setdefault((int((i + 0.5) * w / nx), int((j + 0.5) * h / ny)), "grid")
        hits = []
        for (x, y), origin in seeds.items():
            if not (0 <= x < w and 0 <= y < h) or image.getpixel((x, y))[3] < 245:
                continue
            if origin == "grid" and any(
                p[2][y * 256 // h, x * 256 // w] for p, _, src in hits if src == "grid"
            ):
                continue
            scores, masks = self._predict(features, x / w, y / h)
            for p in proposals(scores, masks, (x, y), image.size):
                hits.append((p, (x, y), origin))
        unique = []
        for p, point, origin in sorted(hits, key=lambda row: row[0][0] + row[0][1], reverse=True):
            if any(
                (p[2] & seen[2]).sum() > 0.03 * min(p[2].sum(), seen[2].sum())
                for seen, *_ in unique
            ):
                continue
            unique.append((p, point, origin))
            if len(unique) >= 20:
                break
        return [
            obj for p, point, origin in unique if (obj := project(p, image.size, point, origin))
        ]
