"""SQLite 访问（线程安全，单连接 + 可重入锁 + 原子事务）。"""

from __future__ import annotations

import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator


class SqliteStore:
    """接口机共享库。

    并发约束：HTTP 工作线程与压测线程共用一个连接，所有语句先在可重入锁内串行，
    再按事务深度决定是否提交。`atomic()` 供多语句写入（如混列帧拆解落册）保持
    读数同源，避免中途被并发读看到半写状态。
    """

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn: sqlite3.Connection | None = None
        self._lock = threading.RLock()
        self._tx_depth = 0

    def connect(self) -> sqlite3.Connection:
        with self._lock:
            if self._conn is None:
                conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
                conn.row_factory = sqlite3.Row
                conn.execute("PRAGMA busy_timeout=5000")
                conn.execute("PRAGMA journal_mode=WAL")
                conn.execute("PRAGMA synchronous=NORMAL")
                self._conn = conn
            return self._conn

    def execute(self, sql: str, params: tuple[Any, ...] = ()) -> sqlite3.Cursor:
        with self._lock:
            conn = self.connect()
            cur = conn.execute(sql, params)
            if self._tx_depth == 0:
                conn.commit()
            return cur

    def fetchone(self, sql: str, params: tuple[Any, ...] = ()) -> dict | None:
        with self._lock:
            row = self.connect().execute(sql, params).fetchone()
            return dict(row) if row else None

    def fetchall(self, sql: str, params: tuple[Any, ...] = ()) -> list[dict]:
        with self._lock:
            rows = self.connect().execute(sql, params).fetchall()
            return [dict(r) for r in rows]

    @contextmanager
    def atomic(self) -> Iterator[None]:
        """把多条写语句收进一个事务；期间并发读不会看到半写中间态。"""
        with self._lock:
            conn = self.connect()
            outermost = self._tx_depth == 0
            if outermost:
                conn.execute("BEGIN IMMEDIATE")
            self._tx_depth += 1
            try:
                yield
            except Exception:
                self._tx_depth -= 1
                if self._tx_depth == 0:
                    conn.rollback()
                raise
            else:
                self._tx_depth -= 1
                if self._tx_depth == 0:
                    conn.commit()

    @contextmanager
    def read_snapshot(self) -> Iterator[None]:
        """只读一致快照：仅持锁串行，不开写事务，供分列三灯同源读数使用。"""
        with self._lock:
            yield

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None
                self._tx_depth = 0
