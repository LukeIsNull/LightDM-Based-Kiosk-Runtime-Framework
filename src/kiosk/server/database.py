"""数据库连接插槽。

默认提供 SQLite 实现；业务方可以通过 Server 扩展注册自己的
DatabaseProvider（MySQL/PostgreSQL/ORM 均可），框架只依赖下面四个方法：

    query_one(sql, *params) -> dict | None
    query_all(sql, *params) -> list[dict]
    execute(sql, *params) -> int（影响行数）
"""

from __future__ import annotations

import logging
import os
import sqlite3
import threading
from typing import Any, Dict, List, Optional

from ..shared.slots import SlotRegistry

LOG = logging.getLogger("kiosk.server.database")


class DatabaseProvider:
    """数据库抽象。实现方需保证线程安全（HTTP 服务是多线程的）。"""

    name = "base"

    def query_one(self, sql: str, *params: Any) -> Optional[Dict[str, Any]]:
        raise NotImplementedError

    def query_all(self, sql: str, *params: Any) -> List[Dict[str, Any]]:
        raise NotImplementedError

    def execute(self, sql: str, *params: Any) -> int:
        raise NotImplementedError

    def close(self) -> None:
        pass


class DatabaseRegistry(SlotRegistry):
    """name -> DatabaseProvider。"""

    def __init__(self) -> None:
        super().__init__("database_providers")


class SQLiteProvider(DatabaseProvider):
    """单文件 SQLite，WAL 模式，单连接 + 互斥锁。

    终端规模不大时足够稳定；高并发业务请改用连接池或外部数据库实现。
    """

    name = "sqlite"

    def __init__(self, database_url: str) -> None:
        self._path = _sqlite_path(database_url)
        self._lock = threading.RLock()
        self._conn: Optional[sqlite3.Connection] = None
        directory = os.path.dirname(self._path)
        if directory:
            os.makedirs(directory, exist_ok=True)
        self._connect()

    def _connect(self) -> sqlite3.Connection:
        if self._conn is None:
            conn = sqlite3.connect(self._path, check_same_thread=False, timeout=10)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            self._conn = conn
            LOG.info("SQLite 已连接: %s", self._path)
        return self._conn

    def query_one(self, sql: str, *params: Any) -> Optional[Dict[str, Any]]:
        with self._lock:
            cur = self._connect().execute(sql, params)
            row = cur.fetchone()
            return dict(row) if row is not None else None

    def query_all(self, sql: str, *params: Any) -> List[Dict[str, Any]]:
        with self._lock:
            cur = self._connect().execute(sql, params)
            return [dict(row) for row in cur.fetchall()]

    def execute(self, sql: str, *params: Any) -> int:
        with self._lock:
            conn = self._connect()
            cur = conn.execute(sql, params)
            conn.commit()
            return cur.rowcount

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None


class MemoryProvider(DatabaseProvider):
    """内存库：仅用于 `--demo` 与单元测试，进程退出即丢失。"""

    name = "memory"

    def __init__(self) -> None:
        self._provider = SQLiteProvider("sqlite:///:memory:")

    def query_one(self, sql: str, *params: Any) -> Optional[Dict[str, Any]]:
        return self._provider.query_one(sql, *params)

    def query_all(self, sql: str, *params: Any) -> List[Dict[str, Any]]:
        return self._provider.query_all(sql, *params)

    def execute(self, sql: str, *params: Any) -> int:
        return self._provider.execute(sql, *params)

    def close(self) -> None:
        self._provider.close()


def _sqlite_path(database_url: str) -> str:
    """`sqlite:///var/lib/x.db` → `/var/lib/x.db`；`:memory:` 原样保留。"""
    text = (database_url or "").strip()
    if not text:
        return "/var/lib/kiosk/kiosk.db"
    if text in (":memory:", "sqlite://:memory:", "sqlite:///:memory:"):
        return ":memory:"
    prefix = "sqlite://"
    if text.startswith(prefix):
        path = text[len(prefix):]
    elif text.startswith("sqlite:"):
        path = text[len("sqlite:"):]
    else:
        path = text
    if not os.path.isabs(path):
        path = "/" + path.lstrip("/")
    return os.path.normpath(path)


def build_database(cfg, registry: Optional[DatabaseRegistry] = None) -> DatabaseProvider:
    """扩展注册优先，否则按 database_url 使用 SQLite。"""
    if registry is not None:
        provider = registry.get("default") or (
            list(registry.all().values())[-1] if len(registry) else None)
        if provider is not None:
            LOG.info("使用扩展注册的数据库实现: %s", getattr(provider, "name", "custom"))
            return provider
    return SQLiteProvider(cfg.database_url)
