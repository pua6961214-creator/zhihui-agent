"""只测视觉文案。显式授权后使用一组固定样本，每张仅一次 POST，不生成付费背景。"""

import argparse
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from app.application.agents.agent import DesignAgent
from app.application.design.marketing import plan_copy
from app.application.harness import execution
from app.domain.design.models import Brief, Profile
from app.domain.execution import Limits
from app.infrastructure.config import Settings
from app.infrastructure.embedding.clip_model import ClipModel
from app.infrastructure.llm.provider import ModelProvider
from app.infrastructure.vision.local import LocalVision, decode

from .blind import load_blind
from .marketing import record
from .suite import PROMPT, RUNS, RUNTIME, digest, read, save
from .trial import EXPANDED

KEYS = ("B002", "B004", "B026")
URL = "https://open.bigmodel.cn/api/paas/v4/chat/completions"
MODEL = "glm-4.6v-flash"


def sample(folder, key, source, model):
    base = RUNS / "marketing-release" / key
    previous = read(base / "result.json")
    case = next(c for c in load_blind() if c["id"] == key)
    path = EXPANDED / "queries" / key
    if previous["case"] != case or digest(path) != case["sha256"]:
        raise ValueError("样本不匹配")
    image = decode(path.read_bytes())
    with TemporaryDirectory() as tmp:
        p = Path(tmp) / "input.png"
        image.save(p)
        _, cut = LocalVision(RUNTIME / "vision").analyze(p, image, "")
    profile = Profile.model_validate(read(base / "profile.json"))
    settings = Settings(
        reference_url=URL,
        reference_key=source.reference_key,
        reference_model=MODEL,
        copy_vision=True,
        model_fake_ip=source.model_fake_ip,
        limits=Limits(requests=1, images=0, tokens=6000),
    )
    receipt = folder / (key + ".json")
    if receipt.exists() or (folder / (key + ".started")).exists():
        raise FileExistsError("已尝试，不重试 " + key)
    provider = ModelProvider(settings)
    send = provider._send
    capture = {}

    def once(endpoint, secret, payload, label):
        if endpoint != URL or payload.get("model") != MODEL or label != "商品文案创作":
            raise ValueError("意外的请求")
        parts = payload["messages"][0]["content"]
        if len(parts) != 2 or not parts[1]["image_url"]["url"].startswith(
            "data:image/jpeg;base64,"
        ):
            raise ValueError("意外的载荷")
        (folder / (key + ".started")).touch(exist_ok=False)
        return send(endpoint, secret, payload, label)

    def trace(*args, **kwargs):
        result = plan_copy(*args, **kwargs)
        capture["ranked"] = record(result)
        return result

    agent = DesignAgent(provider, False, appearance_encoder=lambda: model)
    with (
        patch.object(provider, "_send", once),
        patch("app.application.agents.agent.plan_copy", trace),
        execution(settings) as run,
    ):
        plan = agent.compose(Brief(mode="model"), profile, None, subject=cut, request=PROMPT)
        audit = run.audit()
    data = dict(
        id=key,
        sha256=case["sha256"],
        model=MODEL,
        strategy=plan.marketing.model_dump(mode="json"),
        audit=audit.model_dump(mode="json"),
        **capture,
    )
    save(receipt, data)
    print(
        key,
        data["strategy"]["copy_model"],
        data["strategy"]["selected"],
        audit.confirmed_tokens,
        [(c.operation, c.http_status, c.error) for c in audit.calls],
        flush=True,
    )


def main():
    cli = argparse.ArgumentParser()
    cli.add_argument("--confirm-three-flash", action="store_true", required=True)
    cli.parse_args()
    settings = Settings.load()
    if not (
        settings.reference_key
        and settings.reference_model == MODEL
        and settings.reference_url == URL
    ):
        raise RuntimeError("需要智绘已配置的智谱视觉 Flash")
    model = ClipModel(RUNTIME / "models/clip-b32")
    folder = RUNS / "ad-flash-three"
    folder.mkdir(exist_ok=False)
    for key in KEYS:
        sample(folder, key, settings, model)


if __name__ == "__main__":
    main()
