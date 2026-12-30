"""管理智绘项目独享的 MySQL 8.4 实例，不使用系统默认实例或登录配置。"""

import argparse
import os
import secrets
import shutil
import subprocess
import time
from pathlib import Path

import pymysql

from app.infrastructure.config import ROOT

HOME = ROOT / "runtime/mysql"
DATA = HOME / "data"
SOCKET = HOME / "mysql.sock"
PID = HOME / "mysql.pid"
ADMIN = HOME / "admin.cnf"
CLIENT = HOME / "client.cnf"
PORT = 3307


def server(*options):
    binary = next(
        (
            path
            for path in (
                "/opt/homebrew/opt/mysql@8.4/bin/mysqld",
                "/usr/local/opt/mysql@8.4/bin/mysqld",
                shutil.which("mysqld"),
            )
            if path and Path(path).is_file()
        ),
        None,
    )
    if not binary:
        raise SystemExit("请先安装 MySQL 8.4。")
    subprocess.run(
        [
            binary,
            "--no-defaults",
            f"--basedir={Path(binary).parent.parent}",
            f"--datadir={DATA}",
            f"--socket={SOCKET}",
            f"--pid-file={PID}",
            f"--log-error={HOME / 'server.log'}",
            "--mysqlx=OFF",
            "--skip-log-bin",
            "--skip-name-resolve",
            "--local-infile=OFF",
            "--secure-file-priv=NULL",
            "--bind-address=127.0.0.1",
            f"--port={PORT}",
            *options,
        ],
        check=True,
    )


def account(path, user, address):
    password = secrets.token_urlsafe(32)
    with path.open("x", encoding="utf-8") as stream:
        stream.write(f"[client]\nuser={user}\npassword={password}\n{address}\n")
    return password


def admin(*, initial=False):
    db = pymysql.connect(
        unix_socket=str(SOCKET),
        user="root",
        autocommit=True,
        read_default_file=None if initial else str(ADMIN),
    )
    with db.cursor() as cur:
        cur.execute("SELECT @@datadir")
        if Path(cur.fetchone()[0]).resolve() != DATA.resolve():
            db.close()
            raise SystemExit("实例数据目录不匹配，已停止操作。")
    return db


def stop():
    with admin() as db, db.cursor() as cur:
        cur.execute("SHUTDOWN")
    for _ in range(300):
        if not PID.exists() and not SOCKET.exists():
            return
        time.sleep(0.1)
    raise SystemExit("仍在关闭实例，请检查 runtime/mysql/server.log。")


def bootstrap():
    # 仅在新建的私有目录中首次设置口令。设置完成前不开放任何 TCP 连接。
    HOME.mkdir(parents=True, mode=0o700, exist_ok=False)
    root = account(ADMIN, "root", f'socket="{SOCKET}"')
    user = account(CLIENT, "mopian", f"host=127.0.0.1\nport={PORT}\ndatabase=mopian_catalog")
    server("--initialize-insecure")
    server("--daemonize", "--skip-networking")
    with admin(initial=True) as db, db.cursor() as cur:
        cur.execute("ALTER USER 'root'@'localhost' IDENTIFIED BY %s", (root,))
        cur.execute("CREATE USER 'mopian'@'127.0.0.1' IDENTIFIED BY %s", (user,))
        cur.execute("GRANT SELECT, INSERT, UPDATE ON mopian_catalog.* TO 'mopian'@'127.0.0.1'")
    stop()
    (HOME / "initialized").touch(exist_ok=False)


def start():
    if not HOME.exists():
        bootstrap()
    if not (HOME / "initialized").is_file() or not DATA.is_dir():
        raise SystemExit("本地目录初始化未完成，已保留原文件，请检查 runtime/mysql/server.log。")
    if not SOCKET.exists():
        server("--daemonize")
    with admin() as db, db.cursor() as cur:
        for sql in (ROOT / "configs/mysql-catalog.sql").read_text("utf-8").split(";"):
            if sql.strip():
                cur.execute(sql)
    with pymysql.connect(read_default_file=str(CLIENT)) as db, db.cursor() as cur:
        cur.execute("SELECT DATABASE(), @@port, VERSION(), COUNT(*) FROM products")
        name, port, version, products = cur.fetchone()
        print(f"MySQL {version} · 127.0.0.1:{port} · {name} · {products} 件商品")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("start", "stop"))
    args = parser.parse_args()
    os.umask(0o077)
    try:
        if args.action == "start":
            start()
        elif SOCKET.exists():
            stop()
            print("已关闭智绘 MySQL。")
        else:
            print("智绘 MySQL 当前未运行。")
    except (pymysql.MySQLError, OSError, subprocess.CalledProcessError) as exc:
        code = exc.args[0] if isinstance(exc, pymysql.MySQLError) else type(exc).__name__
        raise SystemExit(f"MySQL 操作失败（{code}），请检查 runtime/mysql/server.log。") from None


if __name__ == "__main__":
    main()
