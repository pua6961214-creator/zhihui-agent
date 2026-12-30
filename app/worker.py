"""独立消费者。父进程持有租约，每轮任务在可硬超时的独立进程中运行。"""

import logging
import multiprocessing
import os
import signal
import sqlite3
import threading
import time

from redis import RedisError

from app.domain.design.models import StudioError
from app.infrastructure.config import Settings
from app.infrastructure.persistence.storage import Conversations, store_for
from app.infrastructure.queue.streams import Streams
from app.infrastructure.queue.task_ledger import Ledger

log = logging.getLogger("mopian.worker")


def _watch_parent(parent):
    while os.getppid() == parent:
        time.sleep(0.25)
    os._exit(1)


def run_attempt(cfg, key, token, parent, sender):
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    threading.Thread(target=_watch_parent, args=(parent,), daemon=True).start()
    try:
        from app.dispatch import execute

        execute(cfg, key, token)
        sender.send(("incomplete", "任务没有提交完成结果。"))
    except StudioError as exc:
        sender.send(("invalid", str(exc)[:400]))
    except Exception as exc:  # noqa: BLE001 - 只记录类型，禁止传递异常正文
        log.warning("任务 %s 异常 %s", key, type(exc).__name__)
        sender.send(("error", "本次处理出现异常。"))
    finally:
        sender.close()


def stop_child(process):
    if process.is_alive():
        process.terminate()
        process.join(1)
    if process.is_alive():
        process.kill()
    process.join()


class Worker:
    def __init__(self, cfg, target=run_attempt):
        if cfg.queue.backend != "redis":
            raise ValueError("独立 Worker 需要 STUDIO_QUEUE_BACKEND=redis")
        self.cfg = cfg
        store = store_for(cfg)
        Conversations(store)
        self.ledger = Ledger(store, cfg.queue)
        self.bus = Streams(cfg, store.store_id)
        self.target = target
        self.stopping = False
        self.repair_at = 0
        self.reap_at = 0

    def stop(self, *_):
        self.stopping = True

    def repair(self):
        self.repair_at = time.monotonic() + 1
        if self.cfg.queue.cluster and time.monotonic() >= self.reap_at:
            self.ledger.store.reap_stages()
            self.reap_at = time.monotonic() + 300
        if self.cfg.queue.cluster and not self.bus.client.set(
            self.bus.repair_key, self.bus.consumer, nx=True, px=850
        ):
            return
        for key in self.ledger.due():
            self.bus.publish(key)

    def monitor(self, mid, key, token):
        spawn = multiprocessing.get_context("spawn")
        receiver, sender = spawn.Pipe(duplex=False)
        process = spawn.Process(
            target=self.target, args=(self.cfg, key, token, os.getpid(), sender)
        )
        deadline = time.monotonic() + self.cfg.queue.timeout
        interval = min(5, self.cfg.queue.lease / 3)
        renew_at = time.monotonic() + interval
        try:
            process.start()
            sender.close()
            while process.is_alive():
                now = time.monotonic()
                if now >= deadline:
                    return "timeout", "任务执行超时。"
                if self.stopping:
                    return "interrupted", "服务正在停止。"
                if now >= renew_at:
                    if not self.ledger.renew(key, token):
                        if self.ledger.result(key)["state"] == "done":
                            process.join(min(5, max(0, deadline - time.monotonic())))
                        return "lost", "任务已被其他 Worker 接管。"
                    renew_at = now + interval
                    try:
                        self.bus.pulse()
                        self.bus.heartbeat(mid)
                    except RedisError:
                        log.warning("Redis 心跳暂不可用，继续按任务库租约执行")
                process.join(0.15)
            if process.exitcode == 0 and receiver.poll():
                try:
                    return receiver.recv()
                except EOFError:
                    pass
            return "interrupted", "执行进程中断。"
        finally:
            if process.pid is not None:
                stop_child(process)
            process.close()
            receiver.close()
            sender.close()
            self.ledger.store.discard_stage(key, token)

    def step(self, block=400):
        self.bus.pulse(False)
        if time.monotonic() >= self.repair_at:
            self.repair()
        message = self.bus.receive(block)
        if not message:
            return False
        mid, key = message
        token = self.ledger.claim(key)
        if self.ledger.expired_token:
            self.ledger.store.discard_stage(key, self.ledger.expired_token)
        if token:
            try:
                self.bus.pulse(True)
                reason, detail = self.monitor(mid, key, token)
                self.ledger.settle(key, token, reason, detail)
            finally:
                self.bus.pulse(False)
        row = self.ledger.result(key)
        if not row or row["state"] in ("done", "failed", "retry"):
            failed = row and row["state"] == "failed"
            self.bus.ack(mid, key, row["reason"] if failed else "", row["attempt"] if row else 0)
        return True

    def serve(self):
        signal.signal(signal.SIGTERM, self.stop)
        signal.signal(signal.SIGINT, self.stop)
        try:
            while not self.stopping:
                try:
                    self.bus.setup()
                    log.info("智绘 Worker 已连接队列")
                    while not self.stopping:
                        self.step()
                except (RedisError, sqlite3.Error, OSError) as exc:
                    log.warning("队列暂不可用，1 秒后重连 %s", type(exc).__name__)
                    time.sleep(1)
        finally:
            try:
                self.bus.disconnect()
            except RedisError:
                pass


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    Worker(Settings.load()).serve()
