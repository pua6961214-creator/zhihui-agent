"""商品主图分离的路由与像素回归，无需下载模型。"""

from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest
from PIL import Image, ImageDraw

from app.application.product.materials import recognition_image
from app.domain.design.models import StudioError
from app.infrastructure.inference import client, engine
from app.infrastructure.vision.local import LocalVision
from app.infrastructure.vision.sam2 import Sam2


def product_photo(*, clutter=True):
    photo = Image.new("RGBA", (384, 320), "#f4eee3")
    if clutter:
        # 模拟显示器和桌面，四边的颜色不再近似同一背景。
        ImageDraw.Draw(photo).rectangle((0, 0, 383, 145), fill="#233142")
    mask = Image.new("L", photo.size)
    draw = ImageDraw.Draw(mask)
    draw.rounded_rectangle((96, 56, 279, 279), radius=24, fill=255)
    draw.ellipse((162, 80, 212, 108), fill=0)
    photo.paste("#36548c", (0, 0, *photo.size), mask)
    ImageDraw.Draw(photo).rectangle((150, 148, 224, 179), fill="#edaa5e")
    return photo, mask


def test_sam_preserves_source_pixels_and_mask_holes(tmp_path):
    photo, mask = product_photo()
    original = photo.copy()
    sam = SimpleNamespace(installed=True, foreground=Mock(return_value=mask.copy()))
    profile, cut = LocalVision(None, segmenter=sam).analyze(tmp_path / "input.png", photo, "笔筒")

    sam.foreground.assert_called_once_with(original)
    assert "SAM" in profile.method
    assert profile.original_size == original.size
    assert profile.source_bounds == mask.getbbox()
    expected = original.crop(mask.getbbox())
    expected.putalpha(mask.crop(mask.getbbox()))
    assert cut == expected
    assert photo == original
    # 检索和包装识别不应看到孔洞背后的屏幕。
    product = recognition_image(profile, photo, cut)
    assert product.size == cut.size and product.getpixel((90, 40)) == (255, 255, 255)


@pytest.mark.parametrize("transparent", [False, True])
def test_clear_background_skips_sam(tmp_path, transparent):
    photo, mask = product_photo(clutter=transparent)
    if transparent:
        photo.putalpha(mask)
    sam = SimpleNamespace(installed=True, foreground=Mock(return_value=None))
    profile, cut = LocalVision(None, segmenter=sam).analyze(tmp_path / "input.png", photo, "笔筒")

    sam.foreground.assert_not_called()
    assert profile.method == ("原图透明通道" if transparent else "纯色背景分离")
    assert cut.getpixel((90, 40))[3] == 0
    assert recognition_image(profile, photo, cut) is photo


@pytest.mark.parametrize("case", ["absent", "not_installed", "rejected", "inference_failed"])
def test_unavailable_sam_keeps_original_background_error(tmp_path, case):
    photo, _ = product_photo()
    infer = Mock(return_value=None)
    if case == "inference_failed":
        infer.side_effect = RuntimeError("inference failed")
    sam = SimpleNamespace(installed=case != "not_installed", foreground=infer)
    vision = LocalVision(None) if case == "absent" else LocalVision(None, segmenter=sam)

    with pytest.raises(StudioError, match="无法可靠区分背景，请使用纯色背景或透明 PNG。"):
        vision.analyze(tmp_path / "input.png", photo, "笔筒")
    if case in ("absent", "not_installed"):
        infer.assert_not_called()
    else:
        infer.assert_called_once_with(photo)


def test_main_product_consensus_and_projection(tmp_path, monkeypatch):
    sam = Sam2(tmp_path)
    encode = Mock(return_value={})
    monkeypatch.setattr(sam, "_encode", encode)
    photo, _ = product_photo()
    logits = np.full((256, 256), -8, dtype=np.float32)
    logits[32:224, 64:192] = 8
    logits[55:73, 108:148] = -8
    logits[12:15, 10:14] = 8  # 与主体分离的噪声
    predict = Mock(return_value=([0.97], [logits]))
    monkeypatch.setattr(sam, "_predict", predict)
    mask = sam.foreground(photo)
    encode.assert_called_once_with(photo)
    assert mask.mode == "L" and mask.size == photo.size
    assert mask.getpixel((192, 160)) == 255
    assert mask.getpixel((192, 80)) == 0
    assert mask.getpixel((18, 16)) == 0
    assert np.allclose(mask.getbbox(), (96, 40, 288, 280), atol=2)


@pytest.mark.parametrize("case", ["weak", "unstable", "edge", "single", "ambiguous"])
def test_reject_unreliable_or_ambiguous_masks(tmp_path, monkeypatch, case):
    sam = Sam2(tmp_path)
    monkeypatch.setattr(sam, "_encode", lambda image: {})
    logits = np.full((256, 256), -8, dtype=np.float32)
    logits[32:224, 64:192] = 0.5 if case == "unstable" else 8
    if case == "edge":
        logits[:32, 64:192] = 8
    if case == "single":
        logits[:, :100] = logits[:, 156:] = -8
        logits[:100, :] = logits[156:, :] = -8
    if case == "ambiguous":
        right = logits.copy()
        right[:, :138] = logits[:, 118:] = -8
        predict = Mock(return_value=([0.99, 0.99], [logits, right]))
    else:
        predict = Mock(return_value=([0.4 if case == "weak" else 0.99], [logits]))
    monkeypatch.setattr(sam, "_predict", predict)
    assert sam.foreground(product_photo()[0]) is None


def test_resident_sam_shares_model_and_falls_back_locally(tmp_path, monkeypatch):
    photo, mask = product_photo()
    model = SimpleNamespace(
        foreground=Mock(side_effect=[mask, None]), segment=Mock(return_value=[])
    )
    host = engine.Engine(loader=lambda key: model)

    def request(path, meta, body):
        task = host.submit(meta, body)
        host.tick()
        return task.result(timeout=1)

    monkeypatch.setattr(client, "request", request)
    local = SimpleNamespace(foreground=Mock(return_value=mask))
    remote = client.Remote("test", tmp_path, lambda _: local)
    sam = Sam2(tmp_path)
    sam.remote = remote
    assert sam.foreground(photo) == mask
    assert sam.foreground(photo) is None
    assert sam.segment(photo) == []
    assert host.counts["loads_sam"] == 1 and not host.cache.data
    model.segment.assert_called_once_with(photo, [])
    local.foreground.assert_not_called()
    monkeypatch.setattr(client, "request", Mock(return_value=({"foreground": True}, b"short")))
    assert sam.foreground(photo) == mask
    local.foreground.assert_called_once_with(photo)
