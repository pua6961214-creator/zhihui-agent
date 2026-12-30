#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
export PATH="$PWD/.cache/node/bin:$HOME/.local/bin:$PATH"
export UV_CACHE_DIR="$PWD/.cache/uv"
mkdir -p .cache runtime
if ! command -v uv >/dev/null; then
  echo "请先安装 uv，然后重新启动。" >&2
  exit 1
fi
uv sync --frozen --python 3.12
.venv/bin/python -B scripts/restore_resources.py
if [[ "$(uname)" == Darwin ]] && command -v swiftc >/dev/null; then
  if [[ ! -x runtime/vision || app/infrastructure/vision/vision.swift -nt runtime/vision ]]; then
    echo "正在准备本机 Vision 识别工具，首次编译可能需要一分钟…"
    swiftc -module-cache-path "$PWD/.cache/clang" app/infrastructure/vision/vision.swift -o runtime/vision || echo "Vision 未编译成功，启用透明或纯色背景处理。"
  fi
fi
if [[ ! -f frontend/dist/index.html ]] || [[ -n "$(find frontend/src frontend/public frontend/index.html frontend/package-lock.json -newer frontend/dist/index.html -print -quit)" ]]; then
  if ! command -v npm >/dev/null; then
    echo "前端构建需要 Node.js 22 和 npm。" >&2; exit 1
  fi
  if [[ ! -x frontend/node_modules/.bin/vite || frontend/package-lock.json -nt frontend/node_modules/.package-lock.json ]]; then
    npm --prefix frontend --cache "$PWD/.cache/npm" ci --no-audit --no-fund
  fi
  npm --prefix frontend run build
fi
if [[ "${STUDIO_AUTO_CLEAN:-1}" == 1 ]]; then
  # Keep archive compression off the API startup path.
  ( .venv/bin/python -B scripts/storage_cleanup.py --auto || echo "磁盘维护未完成，智绘照常运行。" >&2 ) &
fi
echo "启动智绘 Agent，服务就绪后访问 http://127.0.0.1:8126 ，按 Ctrl+C 退出。"
exec .venv/bin/python -m app.launch
