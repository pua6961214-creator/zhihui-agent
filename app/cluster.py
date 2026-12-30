"""python -m app.cluster init | upgrade | check。只在显式初始化或升级时建表。"""

import argparse

from redis import RedisError

from app.domain.design.models import StudioError
from app.infrastructure.config import Settings
from app.infrastructure.persistence.cluster_db import identity, initialize, session, upgrade
from app.infrastructure.queue.streams import Streams


def check(cfg):
    if not cfg.queue.cluster:
        raise StudioError("未配置智绘分布式集群。")
    with session(cfg.queue) as db:
        scope = identity(db, cfg.queue)
        if not db.execute("SHOW TABLES LIKE 'design_drafts'").fetchone():
            raise StudioError("共享库缺少草稿表，请先运行 python -m app.cluster upgrade。")
        if db.execute("SELECT @@max_allowed_packet").fetchone()[0] < 192 * 1024**2:
            raise StudioError("请将集群 MySQL 的 max_allowed_packet 设为 256M，重新连接后再检查。")
    bus = Streams(cfg, scope)
    try:
        bus.client.ping()
        print(
            f"集群 {cfg.queue.cluster} 节点 {cfg.queue.node} 已连接 MySQL 与 Redis，在线 Worker {bus.live_workers()}",
            flush=True,
        )
    finally:
        bus.client.close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["init", "upgrade", "check"])
    cfg = Settings.load()
    try:
        command = parser.parse_args().command
        if command == "init":
            initialize(cfg.queue)
        elif command == "upgrade":
            upgrade(cfg.queue)
        check(cfg)
    except (StudioError, OSError) as exc:
        raise SystemExit(str(exc)) from None
    except RedisError:
        raise SystemExit("共享 Redis 不可用，请检查服务和连接配置。") from None


if __name__ == "__main__":
    main()
