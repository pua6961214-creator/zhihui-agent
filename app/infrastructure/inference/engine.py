"""One serial owner of ONNX sessions, with bounded cross-request microbatches."""

import hashlib
import json
import time
from collections import Counter, OrderedDict
from concurrent.futures import Future
from queue import Empty, Queue
from threading import Thread

import numpy as np
from PIL import Image

from .client import DIMS, DIRS, MODELS


def load(key):
    from app.infrastructure.embedding.clip_model import ClipModel
    from app.infrastructure.embedding.design_embedding import DesignEncoder
    from app.infrastructure.embedding.multichannel import SigText, VisualPair
    from app.infrastructure.vision.paddle import PaddleReader
    from app.infrastructure.vision.sam2 import Sam2

    cls = {
        "clip": ClipModel,
        "pair": VisualPair,
        "sig_text": SigText,
        "ocr": PaddleReader,
        "design": DesignEncoder,
        "sam": Sam2,
    }[key]
    return cls(MODELS / DIRS[key])


def versions():
    from app.infrastructure.embedding.clip_model import VERSION as clip
    from app.infrastructure.embedding.design_embedding import DesignEncoder
    from app.infrastructure.embedding.multichannel import VERSION as pair

    return {
        "clip": clip,
        "clip_text": clip,
        "pair": pair,
        "sig_text": pair,
        "design": DesignEncoder.version,
    }


class Features:
    """Only embeddings and opaque keys, never prompts, source pixels or masks."""

    def __init__(self, capacity, ttl=1800):
        self.data = OrderedDict()
        self.capacity, self.ttl = capacity, ttl
        self.size = 0

    def get(self, key):
        entry = self.data.get(key)
        if entry is None:
            return None
        if time.monotonic() >= entry[0]:
            self.size -= self.data.pop(key)[1].nbytes
            return None
        self.data.move_to_end(key)
        return entry[1]

    def put(self, key, value):
        if value.nbytes > self.capacity:
            return
        if key in self.data:
            self.size -= self.data.pop(key)[1].nbytes
        self.data[key] = (time.monotonic() + self.ttl, value.copy())
        self.size += value.nbytes
        while self.size > self.capacity or len(self.data) > 8192:
            self.size -= self.data.popitem(last=False)[1][1].nbytes


def check(meta, body):
    op = meta["op"]
    if op in ("clip_text", "sig_text", "design"):
        texts = meta["texts"]
        if (
            body
            or not isinstance(texts, list)
            or not 1 <= len(texts) <= 512
            or not all(isinstance(t, str) for t in texts)
        ):
            raise ValueError("无效文本批次")
    elif op in ("clip", "pair", "ocr", "sam"):
        sizes = meta["sizes"]
        limit = 1 if op in ("ocr", "sam") else 128
        if (
            not 1 <= len(sizes) <= limit
            or any(type(v) != int or v < 1 or v > 20000 for size in sizes for v in size)
            or sum(w * h for w, h in sizes) * (4 if op == "sam" else 3) != len(body)
        ):
            raise ValueError("无效图像批次")
        if op == "sam" and len(meta["points"]) > 256:
            raise ValueError("提示点过多")
    else:
        raise ValueError("未知模型")
    return op


class Engine:
    def __init__(self, window_ms=7, batch_size=8, cache_mb=32, loader=load):
        self.window = window_ms / 1000
        self.width = batch_size
        self.cache = Features(cache_mb * 1024 * 1024)
        self.versions = versions()
        self.models = {}
        self.loader = loader
        self.counts = Counter()
        self.jobs = Queue(maxsize=16)

    def start(self):
        Thread(target=self.run, daemon=True, name="inference").start()
        return self

    def submit(self, meta, body):
        f = Future()
        if meta["op"] != "stats":
            check(meta, body)
        self.jobs.put_nowait((meta, body, f))
        return f

    def model(self, op):
        key = "clip" if op == "clip_text" else op
        if key not in self.models:
            start = time.perf_counter()
            self.models[key] = self.loader(key)
            self.counts["load_ms_" + key] += round((time.perf_counter() - start) * 1000)
            self.counts["loads_" + key] += 1
        return self.models[key]

    def run(self):
        while True:
            self.tick()

    def tick(self):
        jobs = [self.jobs.get()]
        op = jobs[0][0]["op"]
        # Only compatible encoders share a forward pass. Cache hits skip the timer.
        if op in ("clip", "pair"):
            initial = self.keys(*jobs[0][:2])
            if not all(self.cache.get(k) is not None for k in initial):
                until = time.monotonic() + self.window
                n = len(initial)
                while n < self.width and len(jobs) < 16:
                    try:
                        job = self.jobs.get(timeout=max(0, until - time.monotonic()))
                    except Empty:
                        break
                    jobs.append(job)
                    if job[0]["op"] == op:
                        n += len(job[0]["sizes"])
        sets = {}
        for meta, body, f in jobs:
            if f.set_running_or_notify_cancel():
                sets.setdefault(meta["op"], []).append((meta, body, f))
        for op, group in sets.items():
            if op in ("clip", "pair"):
                try:
                    self.images(op, group)
                except Exception as exc:  # noqa: BLE001 - forward model errors to the requesting future
                    for _, _, f in group:
                        if not f.done():
                            f.set_exception(exc)
                    self.counts["errors"] += 1
            else:
                for meta, body, f in group:
                    try:
                        f.set_result(self.single(op, meta, body))
                    except Exception as exc:  # noqa: BLE001 - forward model errors to the requesting future
                        f.set_exception(exc)
                        self.counts["errors"] += 1

    def single(self, op, meta, body):
        if op == "stats":
            return {
                "counters": dict(self.counts),
                "entries": len(self.cache.data),
                "bytes": self.cache.size,
            }, b""
        self.counts["requests_" + op] += 1
        if op in ("sam", "ocr"):
            pic = Image.frombytes(
                "RGBA" if op == "sam" else "RGB", tuple(meta["sizes"][0]), bytes(body)
            )
            if op == "ocr":
                return {"text": self.model(op).read(pic)}, b""
            if meta.get("foreground"):
                mask = self.model(op).foreground(pic)
                return {"foreground": mask is not None}, mask.tobytes() if mask is not None else b""
            objs = self.model(op).segment(pic, meta["points"])
            return {
                "masks": [(o.box, o.iou, o.stability, o.point, o.origin) for o in objs]
            }, b"".join(o.mask.tobytes() for o in objs)
        # Text padding and quantization can depend on peers, so key the complete list.
        texts = meta["texts"]
        key = (op, self.versions[op], hashlib.sha256(json.dumps(texts).encode()).digest())
        v = self.cache.get(key)
        if v is not None:
            self.counts["text_hits"] += len(texts)
            return {"hits": len(texts)}, v.tobytes()
        model = self.model(op)
        v = (model.texts(texts) if op == "clip_text" else model.encode(texts)).astype("<f4")
        self.cache.put(key, v)
        return {}, v.tobytes()

    def keys(self, meta, body):
        op = meta["op"]
        offset = 0
        out = []
        for w, h in meta["sizes"]:
            end = offset + w * h * 3
            out.append(
                (op, self.versions[op], w, h, hashlib.sha256(memoryview(body)[offset:end]).digest())
            )
            offset = end
        return out

    def images(self, op, group):
        needed = {}
        results = {}
        orders = []
        self.counts["requests_" + op] += len(group)
        for meta, body, f in group:
            keys = self.keys(meta, body)
            hits = 0
            offset = 0
            for key in keys:
                w, h = key[2:4]
                end = offset + w * h * 3
                cached = self.cache.get(key)
                if cached is not None:
                    hits += 1
                    results[key] = cached
                elif key not in needed:
                    needed[key] = (memoryview(body)[offset:end], f)
                else:
                    self.counts["coalesced"] += 1
                offset = end
            orders.append((keys, hits, f))
            self.counts["image_hits"] += hits
            self.counts["image_items"] += len(keys)
        pending = list(needed)
        for start in range(0, len(pending), self.width):
            batch = pending[start : start + self.width]
            pics = [Image.frombytes("RGB", k[2:4], bytes(needed[k][0])) for k in batch]
            vectors = self.model(op).images(pics)
            if op == "pair":
                vectors = np.concatenate(vectors, axis=1)
            if vectors.shape != (len(batch), DIMS[op]) or not np.isfinite(vectors).all():
                raise ValueError("模型输出不匹配")
            self.counts["image_forwards"] += 1
            self.counts["encoded_images"] += len(batch)
            self.counts["max_batch"] = max(self.counts["max_batch"], len(batch))
            if len({needed[k][1] for k in batch}) > 1:
                self.counts["cross_request_forwards"] += 1
            for key, vec in zip(batch, vectors.astype("<f4"), strict=True):
                self.cache.put(key, vec)
                results[key] = vec
        for keys, hits, f in orders:
            f.set_result(
                (
                    {"hits": hits, "batch": len(group)},
                    b"".join(results[key].tobytes() for key in keys),
                )
            )
