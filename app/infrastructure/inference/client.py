"""Private, length-bounded IPC. No pickling, client paths or remote weight loading."""

import json
import logging
import os
import socket
import struct
from contextvars import ContextVar
from pathlib import Path

import numpy as np
from PIL import Image

from app.application.harness.trace import stage

MODELS = Path(__file__).resolve().parents[3] / "runtime/models"
ENV = "MOPIAN_INTERNAL_INFERENCE_SOCKET"
LOCAL = ContextVar("local_inference", default=False)
HEADER = struct.Struct("!II")
MAX_BYTES = 96 * 1024 * 1024
MAX_HEADER = 1024 * 1024
DIMS = {"clip": 512, "clip_text": 512, "pair": 1152, "sig_text": 768, "design": 512}
DIRS = {
    "clip": "clip-b32",
    "pair": "multichannel",
    "sig_text": "multichannel",
    "ocr": "multichannel",
    "sam": "sam2.1-tiny",
    "design": "design-bge-small-zh",
}
log = logging.getLogger(__name__)


def send(sock, meta, body=b""):
    data = json.dumps(meta, allow_nan=False, separators=(",", ":")).encode()
    if len(data) > MAX_HEADER or len(body) > MAX_BYTES:
        raise ValueError("推理数据过大")
    sock.sendall(HEADER.pack(len(data), len(body)) + data)
    if body:
        sock.sendall(body)


def receive(sock):
    def take(size):
        buf = bytearray(size)
        view = memoryview(buf)
        while view:
            n = sock.recv_into(view)
            if not n:
                raise ConnectionError("推理连接关闭")
            view = view[n:]
        return buf

    h, b = HEADER.unpack(take(HEADER.size))
    if not 0 < h <= MAX_HEADER or b > MAX_BYTES:
        raise ValueError("推理帧超出限制")
    return json.loads(take(h)), take(b)


def request(path, meta, body=b"", timeout=45):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(timeout)
        s.connect(path)
        send(s, meta, body)
        out, data = receive(s)
        if "error" in out:
            raise OSError("推理服务不可用")
        return out, data


def bind(kind, root, constructor):
    path = os.getenv(ENV)
    if path and not LOCAL.get() and Path(root).resolve() == (MODELS / DIRS[kind]).resolve():
        return Remote(path, root, constructor)
    return None


class Remote:
    def __init__(self, path, root, constructor):
        self.path, self.root, self.constructor = path, root, constructor
        self.fallback = None

    def __call__(self, op, inputs, points=(), *, foreground=False):
        with stage("inference.call", operation=op) as span:
            if not self.fallback:
                try:
                    return self.call(op, inputs, points, span, foreground=foreground)
                except (OSError, ValueError, KeyError, struct.error):
                    log.warning("常驻推理不可用，切换进程内推理 %s", op)
                    token = LOCAL.set(True)
                    try:
                        self.fallback = self.constructor(self.root)
                    finally:
                        LOCAL.reset(token)
            span.set_attribute("mopian.fallback", True)
            if op == "sam":
                if foreground:
                    return self.fallback.foreground(inputs)
                return self.fallback.segment(inputs, points)
            name = {"clip": "images", "pair": "images", "clip_text": "texts", "ocr": "read"}.get(
                op, "encode"
            )
            return getattr(self.fallback, name)(inputs)

    def call(self, op, inputs, points, span, *, foreground=False):
        meta = {"op": op}
        body = bytearray()
        if op in ("clip", "pair", "sam", "ocr"):
            from app.infrastructure.embedding.visual_encoder import rgb

            meta["sizes"] = []
            for im in [inputs] if op in ("ocr", "sam") else inputs:
                if len(body) + im.width * im.height * (4 if op == "sam" else 3) > MAX_BYTES:
                    raise ValueError("图片批次过大")
                meta["sizes"].append(im.size)
                body.extend((im.convert("RGBA") if op == "sam" else rgb(im)).tobytes())
            if op == "sam":
                meta["points"] = [(int(x), int(y)) for x, y in points]
                if foreground:
                    meta["foreground"] = True
        else:
            meta["texts"] = list(inputs)
        out, raw = request(self.path, meta, body)
        span.set_attribute("mopian.cache_hits", out.get("hits", 0))
        span.set_attribute("mopian.batch_requests", out.get("batch", 1))
        if op == "ocr":
            return out["text"]
        if op == "sam":
            if foreground:
                if not out["foreground"]:
                    return None
                if len(raw) != inputs.width * inputs.height:
                    raise ValueError("商品掩膜尺寸不匹配")
                return Image.frombytes("L", inputs.size, bytes(raw))
            from app.infrastructure.vision.sam2 import Instance

            rows = []
            start = 0
            for box, score, stable, pt, src in out["masks"]:
                size = box[2] - box[0], box[3] - box[1]
                end = start + size[0] * size[1]
                mask = Image.frombytes("L", size, bytes(raw[start:end]))
                rows.append(Instance(tuple(box), mask, score, stable, tuple(pt), src))
                start = end
            return rows
        arr = np.frombuffer(raw, dtype="<f4").reshape(len(inputs), DIMS[op])
        if not np.isfinite(arr).all():
            raise ValueError("推理向量损坏")
        return (arr[:, :768].copy(), arr[:, 768:].copy()) if op == "pair" else arr
