#!/bin/sh
# Project name, port, model profile and optional overlays come from Compose and .env.
set -eu
cd "$(dirname "$0")/.."
action=${1:-start}
case "$action" in
    start|--build|stop|status) ;;
    *) echo "Usage: $0 [start|--build|stop|status]" >&2; exit 2 ;;
esac

if ! docker info >/dev/null 2>&1; then
    if [ "${WSL_DISTRO_NAME:-}" != MopianAgent ]; then
        echo "Start Docker before opening the studio." >&2
        exit 1
    fi
    case "$action" in
        status|stop) echo "智绘 Agent 已停止。"; exit 0 ;;
    esac
    nohup dockerd --log-level=warn >>/var/log/mopian-engine.log 2>&1 </dev/null &
    attempts=0
    until docker info >/dev/null 2>&1; do
        attempts=$((attempts + 1))
        if [ "$attempts" -ge 60 ]; then
            echo "Docker failed to start. Check /var/log/mopian-engine.log" >&2
            exit 1
        fi
        sleep 1
    done
fi

case "$action" in
    stop) exec docker compose stop ;;
    status) exec docker compose ps -a ;;
    --build) docker compose up --build -d --wait --wait-timeout 1800 ;;
    start)
        if ! docker compose exec -T studio python -m scripts.smoke_demo --health >/dev/null 2>&1; then
            docker compose up -d --wait --wait-timeout 1800
        fi
        ;;
esac
docker compose exec -T studio python -m scripts.smoke_demo --health
url="http://$(docker compose port studio 8126)"
curl --noproxy '*' -fsS "$url/api/queue" >/dev/null
echo "智绘 Agent   $url/"
