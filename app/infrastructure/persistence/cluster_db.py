"""分布式模式使用专用 InnoDB 事务库。应用进程不执行 DDL。"""

import re
import ssl
import uuid
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import unquote, urlsplit

import pymysql

from app.domain.design.models import StudioError
from app.domain.execution import SharedUnavailable

VERSION = 1


class Row(tuple):
    """让两种驱动的行都能按列名、序号和解包形式读取。"""

    def keys(self):
        return self.columns.keys()

    def __getitem__(self, column):
        if isinstance(column, str):
            column = self.columns[column]
        return super().__getitem__(column)


class Cursor(pymysql.cursors.Cursor):
    def _do_get_result(self):
        super()._do_get_result()
        if self.description and self._rows:
            columns = {col[0]: i for i, col in enumerate(self.description)}
            rows = []
            for data in self._rows:
                row = Row(data)
                row.columns = columns
                rows.append(row)
            self._rows = rows


class Session:
    def __init__(self, connection):
        self.connection = connection

    def execute(self, sql, args=()):
        cursor = self.connection.cursor()
        cursor.execute(sql.replace("?", "%s"), args)
        return cursor

    def executemany(self, sql, rows):
        # 防止驱动将多个大图拼成一个超出服务端包上限的请求。
        for row in rows:
            self.execute(sql, row)

    def now(self):
        return float(self.execute("SELECT UNIX_TIMESTAMP(NOW(6))").fetchone()[0])

    def lock(self, key=None):
        # 全局行只用于提交容量检查、删对话等短事务。长任务互不阻塞。
        if key is None:
            self.execute("SELECT singleton FROM studio_cluster WHERE singleton=1 FOR UPDATE")
        else:
            self.execute("SELECT id FROM queue_tasks WHERE id=? FOR UPDATE", (key,))


def options(queue):
    try:
        address = urlsplit(queue.mysql_url)
        schema = address.path[1:]
        if not (
            address.hostname
            and address.username
            and address.password
            and re.fullmatch(r"[A-Za-z0-9_]{1,64}", schema)
            and not address.query
            and not address.fragment
        ):
            raise ValueError
        return {
            "host": address.hostname,
            "port": address.port or 3306,
            "database": schema,
            "user": unquote(address.username),
            "password": unquote(address.password),
            "charset": "utf8mb4",
            "binary_prefix": True,
            "autocommit": False,
            "cursorclass": Cursor,
            "connect_timeout": 4,
            "read_timeout": 30,
            "write_timeout": 30,
            "ssl": ssl.create_default_context(cafile=queue.mysql_ca) if queue.mysql_ca else None,
        }
    except (ValueError, OSError):
        raise StudioError("请检查集群专用 MySQL 连接和 CA 文件。") from None


@contextmanager
def session(queue):
    try:
        with pymysql.connect(**options(queue)) as connection:
            db = Session(connection)
            db.execute("SET SESSION TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            db.execute("SET SESSION innodb_lock_wait_timeout=8")
            yield db
            connection.commit()
    except pymysql.MySQLError as exc:
        code = exc.args[0] if exc.args and type(exc.args[0]) is int else 0
        raise SharedUnavailable(f"集群数据库不可用，请检查连接与表结构（{code}）。") from None


def identity(db, queue):
    row = db.execute("SELECT * FROM studio_cluster WHERE singleton=1").fetchone()
    if not row or row["cluster_id"] != queue.cluster or row["schema_version"] != VERSION:
        raise StudioError("集群标识或共享库版本不匹配，已拒绝接入。")
    return row["store_id"]


def initialize(queue):
    if not queue.cluster:
        raise StudioError("请先配置分布式环境。")
    with session(queue) as db:
        if db.execute("SHOW TABLES").fetchall():
            raise StudioError("共享库必须为空。已有集群请使用 check，不会覆盖现有数据。")
        for command in Path(__file__).with_name("cluster.sql").read_text().split(";"):
            if command.strip():
                db.execute(command)
        db.execute(
            "INSERT INTO studio_cluster VALUES(1,?,?,?)", (queue.cluster, uuid.uuid4().hex, VERSION)
        )


def upgrade(queue):
    """旧集群保留原有任务表。只在管理员显式升级时补建独立的草稿表。"""
    with session(queue) as db:
        identity(db, queue)
        for command in Path(__file__).with_name("cluster.sql").read_text().split(";"):
            if command.strip().startswith("CREATE TABLE IF NOT EXISTS design_drafts "):
                db.execute(command)
