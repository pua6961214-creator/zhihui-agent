"""Check or restore the data files of a local project checkout, without network access."""

import argparse
import hashlib
import json
import shutil
import tarfile
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INDEX = ROOT / "resources.json"


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", nargs="?", type=Path, help="mopian-agent.tar.xz")
    args = parser.parse_args()
    index = json.loads(INDEX.read_text(encoding="utf-8"))
    missing = set()
    for name, record in index.items():
        path = ROOT / name
        if path.resolve() != path or not path.is_relative_to(ROOT) or ".." in path.parts:
            raise SystemExit(f"素材路径异常 {name}")
        if path.exists():
            if not path.is_file() or digest(path) != record["sha256"]:
                raise SystemExit(f"保留本地已修改的文件，未覆盖 {name}")
        else:
            missing.add(name)
    if missing:
        if not args.archive:
            raise SystemExit(
                f"还需还原 {len(missing)} 个文件。请核对下载完整性，或执行 "
                "python3 scripts/restore_resources.py ../mopian-agent.tar.xz"
            )
        with tempfile.TemporaryDirectory(dir=ROOT) as scratch:
            pending = {}
            with tarfile.open(args.archive, mode="r|xz") as tar:
                for item in tar:
                    name = item.name.removeprefix("mopian-agent/")
                    if name not in missing:
                        continue
                    if not item.isfile() or item.size != index[name]["bytes"] or name in pending:
                        raise SystemExit(f"资源条目异常 {name}")
                    tmp = Path(scratch) / str(len(pending))
                    with tar.extractfile(item) as src, tmp.open("xb") as dst:
                        shutil.copyfileobj(src, dst)
                    if digest(tmp) != index[name]["sha256"]:
                        raise SystemExit(f"资源校验失败 {name}")
                    pending[name] = tmp
            if missing != set(pending):
                raise SystemExit("档案与资源清单不匹配，未写入。")
            for name, tmp in pending.items():
                dst = ROOT / name
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.hardlink_to(tmp)
    print(f"{len(index)} 个资源文件校验通过，本次还原 {len(missing)} 个。")


if __name__ == "__main__":
    main()
