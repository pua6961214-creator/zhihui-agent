"""PyCharm 通过 Docker Compose 启动智绘 Agent 工作台。"""

import argparse
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def debug_local():
    import uvicorn

    if not (ROOT / "frontend/dist/index.html").is_file():
        raise SystemExit(
            "请先在项目根目录执行 npm --prefix frontend ci 和 npm --prefix frontend run build"
        )

    # 使用进程内队列，方便直接在 Agent 和工作流中打断点。
    sys.path.insert(0, str(ROOT))
    os.environ["STUDIO_QUEUE_BACKEND"] = "local"
    os.environ.setdefault("STUDIO_DEFAULT_MODEL", "local")
    os.environ.setdefault("STUDIO_SHOPPING", "0")
    os.environ.setdefault("STUDIO_DISCOVERY", "")
    uvicorn.run("app.presentation.server:app", host="127.0.0.1", port=8126)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--debug-local", action="store_true", help="直接运行 Python 后端")
    args = parser.parse_args()
    if args.debug_local:
        debug_local()
        return

    command = ["sh", "scripts/start-docker.sh", "--build"]
    if os.name == "nt":
        command = ["wsl.exe", "-d", "MopianAgent", "--exec", *command]
    raise SystemExit(subprocess.call(command, cwd=ROOT))


if __name__ == "__main__":
    main()
