"""依赖注入。"""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

from fastapi import Header, HTTPException

from mllpbench.security.auth import AuthService
from mllpbench.settings import DEFAULT_DB, DEFAULT_FIXTURES
from mllpbench.store.bootstrap import bootstrap_store
from mllpbench.store.sqlite_store import SqliteStore


def _db_path() -> Path:
    # 运行期读取环境变量，便于测试与多库实例隔离（模块导入期绑定会漏掉 monkeypatch）。
    return Path(os.environ.get("MLLPBENCH_DB", str(DEFAULT_DB)))


def _fixtures_path() -> Path:
    return Path(os.environ.get("MLLPBENCH_FIXTURES", str(DEFAULT_FIXTURES)))


@lru_cache(maxsize=1)
def get_store() -> SqliteStore:
    store = SqliteStore(_db_path())
    bootstrap_store(store, _fixtures_path())
    return store


def get_auth() -> AuthService:
    return AuthService(get_store())


def require_user(authorization: str | None = Header(default=None)) -> dict:
    token = None
    if authorization and authorization.lower().startswith("bearer "):
        token = authorization.split(" ", 1)[1].strip()
    user = get_auth().resolve(token)
    if user is None:
        raise HTTPException(status_code=401, detail="未登录或会话失效")
    return user