"""管理手动导入的素材、商品清单与平台采集记录。所有命令仅操作本地文件。"""

import argparse
import json
import os
from collections import Counter
from pathlib import Path

from dotenv import load_dotenv
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

from app.application.retrieval.library import VisualLibrary
from app.application.usecases.ingestion import ImageIngestion
from app.domain.design.models import MAX_BYTES, StudioError
from app.domain.retrieval.references import category_for
from app.domain.retrieval.visual import SPACES, Asset, Space
from app.infrastructure.commerce.market_queue import MarketQueue
from app.infrastructure.config import ROOT
from app.infrastructure.embedding.visual_encoder import VisualEncoder
from app.infrastructure.vector.vector_index import SQLiteVectorIndex
from app.infrastructure.vision.local import LocalVision, decode


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    space: Space
    id: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,80}$")
    product_id: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,80}$")
    category: str = Field(min_length=1, max_length=32)
    title: str = Field(min_length=1, max_length=100)
    file: str = Field(min_length=1, max_length=512)
    approved: bool


def import_records(library, vision, base, records, *, demo=False):
    prepared = []
    seen = set()
    base = base.resolve()
    for row in records:
        path = (base / row.file).resolve()
        if not row.approved or row.id.startswith("demo-") != demo:
            raise StudioError("请确认授权并避免占用 demo- 前缀。")
        if Path(row.file).is_absolute() or not path.is_relative_to(base) or not path.is_file():
            raise StudioError("素材必须是清单目录下的本地文件。")
        if path.stat().st_size > MAX_BYTES or (row.space, row.id) in seen:
            raise StudioError("素材超过 16 MB 或同库 ID 重复。")
        asset = Asset(
            row.space,
            row.id,
            row.product_id,
            category_for(row.category) or row.category,
            row.title,
            demo,
        )
        seen.add((row.space, row.id))
        prepared.append((asset, path))
    for asset, path in prepared:
        keys = library.add(asset, decode(path.read_bytes()), vision)
        print(asset.space, asset.asset_id, ", ".join(keys))


def seed(library, vision):
    rows = [
        ("subject", "headphones", "鼠尾草绿头戴式耳机", "assets/headphones.png"),
        ("design", "scene", "自然光影场景海报", "examples/verified-local/scene.jpg"),
        ("design", "feature", "柔和配色卖点图", "examples/verified-local/feature.jpg"),
        ("design", "detail", "头梁质感细节图", "examples/verified-local/detail.jpg"),
    ]
    import_records(
        library,
        vision,
        ROOT,
        [
            Record(
                space=space,
                id="demo-" + key,
                product_id="demo-headphones",
                category="头戴式耳机",
                title=title,
                file=file,
                approved=True,
            )
            for space, key, title, file in rows
        ],
        demo=True,
    )


def main():
    parser = argparse.ArgumentParser(description="管理智绘本地商品参考图库")
    parser.add_argument("--data-dir", type=Path)
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("status")
    commands.add_parser("collection", help="本地采集任务状态和最近 30 条来源")
    commands.add_parser("retry", help="重试最多 30 个中断或失败的本地向量化任务")
    commands.add_parser("seed")
    commands.add_parser("import").add_argument("manifest", type=Path)
    remove = commands.add_parser("remove")
    remove.add_argument("space", choices=SPACES)
    remove.add_argument("id")
    args = parser.parse_args()
    load_dotenv(ROOT / ".env")
    data = args.data_dir or Path(os.getenv("STUDIO_DATA_DIR") or ROOT / "runtime")
    index = SQLiteVectorIndex(data.resolve())
    binary = ROOT / "runtime/vision"
    library = VisualLibrary(index, VisualEncoder(binary))
    vision = LocalVision(binary)
    if args.action in {"collection", "retry"}:
        queue = MarketQueue(index)
        result = {}
        if args.action == "retry":
            pipeline = ImageIngestion(queue, library, vision)
            result["retry"] = Counter(pipeline.process(ident) for ident in queue.recover())
        result.update(queue.status(), vectors=index.counts(), recent=queue.recent())
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return
    if args.action == "seed":
        seed(library, vision)
    elif args.action == "import":
        manifest = args.manifest.resolve()
        records = TypeAdapter(list[Record]).validate_json(manifest.read_bytes())
        import_records(library, vision, manifest.parent, records)
    elif args.action == "remove":
        index.remove(args.space, args.id)
    print(json.dumps(index.counts()))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, ValidationError, StudioError, OSError) as exc:
        raise SystemExit(
            str(exc) if isinstance(exc, StudioError) else "无法导入，请检查清单格式及素材文件。"
        ) from None
