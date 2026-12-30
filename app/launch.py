"""本机开发启动器。每个数据目录只托管一套进程，Redis 只监听私有 Unix socket。"""

import argparse
import fcntl
import logging
import os
import shutil
import signal
import subprocess
import sys
import time

from redis import RedisError

from app.infrastructure.config import ROOT, Settings
from app.infrastructure.inference.host import Host
from app.infrastructure.queue.streams import Streams, socket_file


def redis_binary():
    cached = ROOT / ".cache/redis/bin/redis-server"
    return str(cached) if cached.is_file() else shutil.which("redis-server")


def start_redis(settings):
    socket = socket_file(settings)
    binary = redis_binary()
    if not binary:
        raise SystemExit("缺少 redis-server。请在项目根目录执行 bash scripts/install_redis.sh")
    if len(os.fsencode(socket)) > 102:
        raise SystemExit("Redis socket 路径太长，请缩短 STUDIO_DATA_DIR 或指定 STUDIO_REDIS_URL。")
    socket.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    bus = Streams(settings)
    try:
        if bus.client.ping():
            raise SystemExit("该目录的 Redis 已在运行，未覆盖现有服务。")
    except RedisError:
        pass
    finally:
        bus.client.close()
    # 不把模型、数据库等环境变量传给 Redis。
    return subprocess.Popen(
        [
            binary,
            "--port",
            "0",
            "--unixsocket",
            str(socket),
            "--unixsocketperm",
            "700",
            "--dir",
            str(socket.parent),
            "--save",
            "",
            "--appendonly",
            "yes",
            "--appendfsync",
            "everysec",
            "--daemonize",
            "no",
            "--loglevel",
            "warning",
        ],
        env={"PATH": os.environ.get("PATH", "")},
        start_new_session=True,
    )


def halt(proc):
    if proc and proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(12)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


def launch(port=8126, role="all", *, container=False):
    cfg = Settings.load()
    if role != "all" and not cfg.queue.cluster:
        raise SystemExit("独立 API 或 Worker 节点需要完整的集群配置。")
    if cfg.queue.cluster:
        from app.cluster import check

        check(cfg)
    cfg.data.mkdir(parents=True, exist_ok=True)
    lock = (cfg.data / "studio.lock").open("a")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        raise SystemExit("此数据目录的智绘已在运行。") from None
    local_bus = cfg.queue.backend == "redis" and not cfg.queue.url
    stopped = False

    def stop(*_):
        nonlocal stopped
        stopped = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    api = server = inference = collector = None
    sync = role != "workers" and os.getenv("STUDIO_PRODUCT_SYNC", "").lower() in {"on", "1", "true"}
    next_sync = 0.0
    workers = [None] * (cfg.queue.workers if cfg.queue.backend == "redis" and role != "api" else 0)
    restart_after = [0.0] * len(workers)
    try:
        if local_bus:
            server = start_redis(cfg)
        if role != "api" and os.getenv("STUDIO_INFERENCE", "1").lower() not in {
            "off",
            "false",
            "0",
            "no",
        }:
            inference = Host()
            try:
                inference.__enter__()
            except (OSError, RuntimeError):
                inference = None
                logging.getLogger(__name__).warning("无法启动常驻推理，使用任务内推理")
        if role != "workers":
            api = subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "uvicorn",
                    "app.presentation.server:app",
                    "--host",
                    "0.0.0.0" if container else "127.0.0.1",
                    "--port",
                    str(port),
                ],
                start_new_session=True,
            )
        failures = 0
        while not stopped and (api is None or api.poll() is None):
            if (
                sync
                and (collector is None or collector.poll() is not None)
                and time.monotonic() >= next_sync
            ):
                collector = subprocess.Popen(
                    [sys.executable, "-m", "scripts.collect_evidence", "--watch"],
                    cwd=ROOT,
                    env={"PATH": os.environ.get("PATH", ""), "PYTHON_DOTENV_DISABLED": "1"},
                    start_new_session=True,
                )
                next_sync = time.monotonic() + 3600
            if inference:
                inference.supervise()
            if server and server.poll() is not None:
                failures += 1
                if failures > 3:
                    raise SystemExit("Redis 连续退出，请检查磁盘和 AOF。任务仍保存在本机。")
                time.sleep(1)
                server = start_redis(cfg)
            for i, worker in enumerate(workers):
                if (not worker or worker.poll() is not None) and time.monotonic() >= restart_after[
                    i
                ]:
                    workers[i] = subprocess.Popen(
                        [sys.executable, "-m", "app.worker"], start_new_session=True
                    )
                    restart_after[i] = time.monotonic() + 3
            time.sleep(0.3)
        if not stopped:
            raise SystemExit(api.returncode)
    finally:
        halt(collector)
        halt(api)
        for worker in workers:
            if worker and worker.poll() is None:
                worker.terminate()
        for worker in workers:
            halt(worker)
        halt(server)
        if inference:
            inference.close()
        lock.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--role", choices=["all", "api", "workers"], default="all")
    parser.add_argument("--container", action="store_true", help="容器内监听全部接口，宿主机仅映射回环地址")
    parser.add_argument("--port", type=int, default=8126)
    launch(**vars(parser.parse_args()))
