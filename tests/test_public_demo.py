import hashlib
from pathlib import Path

import pytest

from scripts import bootstrap_demo as demo
from scripts import bootstrap_models as models
from scripts.demo_catalog import KINDS, N, catalog, encoded, fixture


def test_profiles_and_sources():
    assert not models.manifest("lite")
    default = models.manifest("standard")
    complete = models.manifest("full")
    assert default.items() < complete.items()
    assert len(default) == 6 and len(complete) == 17
    for path, (url, digest) in complete.items():
        assert not path.is_absolute() and ".." not in path.parts
        assert url.startswith("https://") and len(bytes.fromhex(digest)) == 32
        if path.suffix == ".onnx_data":
            assert "/onnx/" in url
    with pytest.raises(ValueError):
        models.manifest("typo")


def test_offline_integrity_and_atomic_replacement(tmp_path, monkeypatch):
    path = Path("test/weights.onnx")
    digest = hashlib.sha256(b"correct").hexdigest()
    monkeypatch.setattr(models, "manifest", lambda _: {path: ("https://example.invalid/", digest)})
    cache = tmp_path / "cache"
    source = tmp_path / "source"
    for folder in (cache, source):
        (folder / path).parent.mkdir(parents=True)
        (folder / path).write_bytes(b"invalid")
    with pytest.raises(ValueError, match="Missing or corrupt"):
        models.install("full", cache, offline=True)
    with pytest.raises(ValueError, match="SHA-256"):
        models.install("full", cache, source=source)
    assert (cache / path).read_bytes() == b"invalid"
    (source / path).write_bytes(b"correct")
    models.install("full", cache, source=source, offline=True)
    monkeypatch.setattr(models, "fetch", lambda *_: pytest.fail("unexpected download"))
    models.install("full", cache)
    models.install("full", cache, offline=True)


def test_auto_recovers_from_network_interruption_only(tmp_path, monkeypatch):
    import httpx

    entry = Path("clip-b32/test.onnx")
    url = "https://example.invalid/model"
    spec = (url, hashlib.sha256(b"complete").hexdigest())
    monkeypatch.setattr(models, "manifest", lambda _: {entry: spec})
    monkeypatch.setattr(models.time, "sleep", lambda _: None)
    attempts = []

    def interrupted(url, path):
        attempts.append(url)
        path.write_bytes(b"partial")
        raise httpx.ConnectError("offline")

    install = models.install
    monkeypatch.setattr(models, "install", lambda p, **kw: install(p, root=tmp_path, **kw))
    monkeypatch.setattr(models, "fetch", interrupted)
    assert demo.prepare_models("auto", offline=False) == "lite"
    assert attempts == [url] * 3 and not (tmp_path / entry).exists()
    for profile in ("standard", "full"):
        with pytest.raises(models.ModelNetworkError):
            demo.prepare_models(profile, offline=False)
    with pytest.raises(ValueError, match="Missing"):
        demo.prepare_models("auto", offline=True)
    monkeypatch.setattr(models, "fetch", lambda _, path: path.write_bytes(b"corrupt"))
    with pytest.raises(ValueError, match="SHA-256"):
        demo.prepare_models("auto", offline=False)
    monkeypatch.setattr(models, "fetch", lambda _, path: path.write_bytes(b"complete"))
    assert demo.prepare_models("auto", offline=False) == "standard"
    assert demo.prepare_models("auto", offline=True) == "standard"


def test_seed_has_distinct_queries():
    items = list(catalog())
    assert len({o.product.key for o, _ in items}) == N * len(KINDS)
    digests = {p.digest for _, images in items for p in images}
    assert len(digests) == len(items) * 2
    for kind in KINDS:
        for detail in (False, True):
            assert hashlib.sha256(encoded(fixture(kind, N, detail))).digest() not in digests


def test_bootstrap_cannot_fall_back_to_user_config(monkeypatch):
    for host in ("", "localhost", "127.0.0.1", "prod.example.com"):
        monkeypatch.setenv("MOPIAN_MYSQL_HOST", host)
        with pytest.raises(SystemExit, match="isolated"):
            demo.open_catalog()


def test_missing_index_fails(tmp_path):
    from app.infrastructure.vector.vector_index import SQLiteVectorIndex

    with SQLiteVectorIndex(tmp_path).connect(write=True):
        pass
    with pytest.raises(ValueError, match="subject"):
        demo.check_index(tmp_path)


def test_startup_probes_remain_scoped_to_examples(tmp_path):
    from app.domain.retrieval.visual import Asset
    from app.infrastructure.vector.vector_index import SQLiteVectorIndex

    index = SQLiteVectorIndex(tmp_path)
    encoder = demo.visual_encoder.VisualEncoder()
    with index.connect(write=True) as conn:
        for kind, category in KINDS.items():
            for space in ("subject", "design"):
                for i in range(N + 6):
                    # Six real catalog entries exactly match the probe and take all top slots.
                    source = demo.SOURCE if i < N else "abo"
                    pid = f"{source}:{kind}-{i}"
                    image = fixture(kind, min(i, N), space == "design").convert("RGBA")
                    asset = Asset(space, pid, pid, category, category)
                    index.write_asset(conn, asset, encoder.embed(space, image), encoded(image))
    original = index.path.read_bytes()
    expected = dict.fromkeys(("subject", "design"), N * len(KINDS))
    assert demo.check_index(tmp_path)["vectors"] == expected
    assert index.path.read_bytes() == original
    assert index.counts()["subject"] == (N + 6) * len(KINDS)


def test_public_queries_are_the_same_as_smoke_uploads():
    from io import BytesIO

    from PIL import Image

    from app.infrastructure.config import ROOT

    for kind in KINDS:
        with (
            Image.open(ROOT / "examples/queries" / f"{kind}.png") as public,
            Image.open(BytesIO(encoded(fixture(kind, N)))) as actual,
        ):
            assert public.mode == actual.mode and public.size == actual.size
            assert public.tobytes() == actual.tobytes()


def test_release_rejects_local_state_and_credentials():
    from scripts.package_release import check

    for name in ("runtime/inputs/raw.jpg", "docs/.env", "app/cache.sqlite3", "assets/model.onnx"):
        with pytest.raises(ValueError, match="Unexpected"):
            check(name, b"fixture")
    with pytest.raises(ValueError, match="credential"):
        check(".env.example", b"STUDIO_DEEPSEEK_KEY=not-empty")
    check(".env.example", b"STUDIO_DEEPSEEK_KEY=\nSTUDIO_IMAGE_KEY=\n")
