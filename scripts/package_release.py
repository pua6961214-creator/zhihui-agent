"""Prepare a deterministic source snapshot of the Git index. Never writes to a remote."""

import argparse
import hashlib
import io
import json
import os
import re
import subprocess
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOP = {
    ".dockerignore",
    ".env.example",
    ".gitattributes",
    ".gitignore",
    "Dockerfile",
    "GUIDE.md",
    "LICENSE",
    "Makefile",
    "README.md",
    "compose.yaml",
    "compose.cloud.yaml",
    "pyproject.toml",
    "resources.json",
    "uv.lock",
    "启动商品图工作台.command",
    "启动商品图工作台.cmd",
}
DIRS = {
    "app",
    "assets",
    "configs",
    "docs",
    "eval",
    "examples",
    "frontend",
    "knowledge",
    "scripts",
    "tests",
}
EXTENSIONS = {
    ".py",
    ".swift",
    ".command",
    ".sh",
    ".sql",
    ".svg",
    ".png",
    ".jpg",
    ".ttf",
    ".f32",
    ".txt",
    ".csv",
    ".js",
    ".ts",
    ".tsx",
    ".css",
    ".html",
    ".json",
    ".jsonl",
    ".toml",
    ".md",
}
BLOCK = {
    ".git",
    ".env",
    ".venv",
    "runtime",
    "node_modules",
    ".secrets",
    ".idea",
    ".cache",
    "dist",
    "tmp",
    "output",
    "__pycache__",
    "runs",
}
SENSITIVE = re.compile(
    rb"(?i)(?:-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----|(?:gh[pousr]_|github_pat_|sk-[a-z]*-?)"
    rb"[a-z0-9_-]{22,}|(?-i:\bAKIA[A-Z0-9]{16}\b)|[0-9a-f]{32}\.[a-z0-9]{16}\b|"
    rb"/(?:Users|home)/[\w.-]+/|wxid_[a-z0-9]{6,}|://[^\s/:@]{1,60}:[^@\s/]{5,}@)"
)


def check(name, data):
    path = Path(name)
    if name not in TOP and (
        path.parts[0] not in DIRS
        or (path.suffix not in EXTENSIONS and name != "assets/aesthetic/LICENSE")
        or any(k.startswith(".") or k in BLOCK for k in path.parts)
        or name.startswith(("docs/mopian-interview", "knowledge/product_live.json"))
    ):
        raise ValueError(f"Unexpected release path: {name}")
    if len(data) > 350_000 and not (name.startswith("assets/") and path.suffix in (".ttf", ".png")):
        raise ValueError(f"Review large file: {name}")
    if name == ".env.example" and re.search(
        rb"(?m)^[A-Z0-9_]*(KEY|TOKEN|SECRET|PASSWORD|DSN)[ \t]*=[ \t]*\S", data
    ):
        raise ValueError("Non-empty example credential")
    if name in (".env.example", "docs/distributed-queue.md", "tests/test_distributed_queue.py"):
        # Reviewed fake credentials at the fixture endpoints only.
        data = re.sub(
            rb"://[^/\s:]+:[^/\s@]+@(?=(?:host:3306|redis.internal:6379|"
            rb"mysql.internal:3306|127.0.0.1:\{mysql\}))",
            b"://",
            data,
        )
    if path.suffix not in (".ttf", ".f32", ".png", ".jpg") and SENSITIVE.search(data):
        raise ValueError(f"Review potential private information in {name}")


def snapshot():
    # Read the staged bytes only. Untracked files and unstaged edits cannot enter the package.
    tree = subprocess.check_output(["git", "write-tree"], cwd=ROOT).strip().decode()
    content = subprocess.check_output(["git", "archive", "--format=tar", tree], cwd=ROOT)
    files = {}
    with tarfile.open(fileobj=io.BytesIO(content)) as src:
        for entry in src:
            if entry.isdir():
                continue
            if not entry.isfile():
                raise ValueError(f"Unsupported entry: {entry.name}")
            data = src.extractfile(entry).read()
            check(entry.name, data)
            files[entry.name] = (data, 0o755 if entry.mode & 0o111 else 0o644)
    if missing := TOP - files.keys():
        raise ValueError(f"Missing files: {sorted(missing)}")
    for name, spec in json.loads(files["resources.json"][0]).items():
        if hashlib.sha256(files[name][0]).hexdigest() != spec["sha256"]:
            raise ValueError(f"Changed asset: {name}")
    print(f"Staged tree {tree}, {len(files)} files")
    return files


def pack(files, folder):
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "mopian-agent.tar.xz"
    summary = folder / "SHA256SUMS"
    if path.exists() or summary.exists():
        raise FileExistsError("Select a new output directory")
    with tarfile.open(path, "x:xz", preset=6) as out:
        for name, (data, mode) in sorted(files.items()):
            entry = tarfile.TarInfo("mopian-agent/" + name)
            entry.mode = mode
            entry.size = len(data)
            out.addfile(entry, io.BytesIO(data))
    with path.open("rb") as f:
        digest = hashlib.file_digest(f, "sha256").hexdigest()
    with summary.open("x", encoding="ascii") as f:
        f.write(f"{digest}  {path.name}\n")
    print(os.fspath(path), path.stat().st_size, digest)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--out", type=Path, help="Write tar.xz + SHA256SUMS. Default: checks only.")
    args = cli.parse_args()
    records = snapshot()
    if args.out:
        pack(records, args.out)
