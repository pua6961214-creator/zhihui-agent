"""Bootstrap the isolated demonstration catalog, never the developer's client.cnf."""

import json
import os
from contextlib import contextmanager
from pathlib import Path

import pymysql

from app.application.retrieval.library import VisualLibrary
from app.infrastructure.config import ROOT
from app.infrastructure.embedding import visual_encoder
from app.infrastructure.persistence.mysql_catalog import save
from app.infrastructure.vector.vector_index import SQLiteVectorIndex
from scripts import bootstrap_models, build_multichannel, semantic_index
from scripts.demo_catalog import KINDS, SOURCE, N, catalog, fixture
from scripts.sync_mysql import run_sync


def open_catalog():
    host = os.environ.get("MOPIAN_MYSQL_HOST")
    if host != "mysql":
        raise SystemExit("This installer requires the isolated Compose mysql service.")
    return pymysql.connect(
        host=host,
        user="mopian",
        database="mopian_catalog",
        password=Path(os.environ["MOPIAN_PASSWORD_FILE"]).read_text().strip(),
        cursorclass=pymysql.cursors.DictCursor,
        charset="utf8mb4",
        binary_prefix=True,
        autocommit=True,
        connect_timeout=8,
    )


def seed(db):
    added = 0
    with db.cursor() as cursor:
        # The entrypoint creates the database. Only issue idempotent table DDL as the app user.
        sql = (ROOT / "configs/mysql-catalog.sql").read_text()
        for statement in sql.split(";"):
            if statement.strip().startswith("CREATE TABLE IF NOT EXISTS"):
                cursor.execute(statement)
        cursor.execute("SELECT COUNT(*) n FROM products WHERE platform <> %s", (SOURCE,))
        if cursor.fetchone()["n"]:
            raise RuntimeError("Refusing to mix example and non-example catalogs")
        for offer, photos in catalog():
            product = offer.product
            cursor.execute(
                """SELECT pi.image_role, pi.image_sha256 FROM products p
                   LEFT JOIN product_images pi ON pi.product_pk=p.id
                   WHERE p.platform=%s AND p.product_id=%s AND p.sku_id=''""",
                (SOURCE, product.product_id),
            )
            rows = cursor.fetchall()
            if not rows:
                save(db, offer, photos)
                added += 1
            elif sorted((r["image_role"], r["image_sha256"]) for r in rows) != sorted(
                (p.role, p.digest) for p in photos
            ):
                raise RuntimeError(f"Unexpected fixture version: {product.product_id}")
    return added


class _DemoProbeIndex(SQLiteVectorIndex):
    """Scope the startup probes to fixtures even when real products outrank them."""

    @contextmanager
    def connect(self, write=False):
        if write:
            raise ValueError("Demo probes are read-only")
        with super().connect() as conn:
            # The connection-local table shadows main.media for the original search SQL.
            conn.execute(
                """CREATE TEMP TABLE media AS SELECT * FROM main.media
                   WHERE substr(product_id, 1, ?) = ?""",
                (len(SOURCE) + 1, SOURCE + ":"),
            )
            yield conn


def check_index(data):
    index = _DemoProbeIndex(data)
    totals = {}
    with index.connect() as conn:
        for space, version in (
            ("subject", visual_encoder.SUBJECT),
            ("design", visual_encoder.DESIGN),
        ):
            total = conn.execute(
                """SELECT COUNT(DISTINCT product_id) FROM media JOIN embeddings USING(space,id)
                   WHERE space=? AND encoder=?""",
                (space, version),
            ).fetchone()[0]
            if total != N * len(KINDS):
                raise ValueError(
                    f"{space}: expected {N * len(KINDS)} indexed examples, got {total}"
                )
            totals[space] = total
    library = VisualLibrary(index, visual_encoder.VisualEncoder())
    probes = {}
    for kind, category in KINDS.items():
        probes[kind] = {}
        for space in totals:
            query = fixture(kind, N, space == "design")
            hits = library.search(space, query, category, 5, same_category=True)
            if not hits or not any(h.asset.product_id.startswith(SOURCE + ":") for h in hits):
                raise ValueError(f"No fresh-query hits in {space} for {kind}")
            probes[kind][space] = len(hits)
    return {"vectors": totals, "probes": probes}


def bootstrap(db, data, profile):
    added = seed(db)
    if run_sync(db, data_dir=data):
        raise RuntimeError("Sample synchronization failed")
    result = check_index(data)
    if profile != "lite":
        semantic_index.build(data, semantic_index.ClipModel(bootstrap_models.MODELS / "clip-b32"))
    if profile == "full":
        build_multichannel.build([(data, data / "multichannel-v1.npz")])
    return {"profile": profile, "added": added, **result}


def prepare_models(requested, *, offline):
    profile = "standard" if requested == "auto" else requested
    try:
        bootstrap_models.install(profile, offline=offline)
    except bootstrap_models.ModelNetworkError as exc:
        if requested != "auto" or offline:
            raise
        print(
            f"WARNING: {exc}. Starting with lite indexes. Retry startup for standard.", flush=True
        )
        return "lite"
    return profile


def main():
    if os.environ.get("MOPIAN_MYSQL_HOST") != "mysql":
        raise SystemExit("Run via docker compose up --build")
    profile = prepare_models(
        os.environ.get("MOPIAN_MODELS", "auto"), offline=os.environ.get("MOPIAN_OFFLINE") == "1"
    )
    with open_catalog() as db:
        result = bootstrap(db, ROOT / "runtime", profile)
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
