"""Database access. The schema is owned by the Flyway SQL files of the Java project (reused unchanged);
Python only reads/writes it through SQLAlchemy Core + parametrised SQL."""
from __future__ import annotations

import threading
from contextlib import contextmanager
from typing import Any, Iterator

from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import Connection, Engine

from .config import get_settings

_engine: Engine | None = None
_lock = threading.Lock()


def make_engine(url: str | None = None, dbo_file: str | None = None) -> Engine:
    s = get_settings()
    url = url or s.database_url
    if url.startswith("sqlite"):
        # Test stand-in: every connection attaches the same file as schema "dbo", so "dbo.table" resolves and
        # separate connections behave like separate SQL Server sessions.
        import sqlite3
        from decimal import Decimal
        import datetime as _dt
        sqlite3.register_adapter(Decimal, float)
        sqlite3.register_adapter(_dt.datetime, lambda v: v.isoformat(sep=" "))
        sqlite3.register_converter("timestamp", lambda b: _dt.datetime.fromisoformat(b.decode()))
        path = dbo_file or ":memory:"
        from sqlalchemy.pool import NullPool
        eng = create_engine(url, poolclass=NullPool, connect_args={"check_same_thread": False, "timeout": 10,
                                                              "detect_types": sqlite3.PARSE_DECLTYPES})

        @event.listens_for(eng, "connect")
        def _attach(dbapi, _rec):
            dbapi.execute(f"ATTACH DATABASE '{path}' AS dbo")
        return eng
    return create_engine(url, pool_size=s.db_pool_max, max_overflow=0, pool_pre_ping=True, pool_recycle=1800,
                         future=True)


def get_engine() -> Engine:
    global _engine
    with _lock:
        if _engine is None:
            _engine = make_engine()
        return _engine


def set_engine(engine: Engine | None) -> None:
    global _engine
    _engine = engine


@contextmanager
def transaction() -> Iterator[Connection]:
    """A transactional connection: commits on success, rolls back on error."""
    with get_engine().begin() as conn:
        yield conn


@contextmanager
def read_only() -> Iterator[Connection]:
    with get_engine().connect() as conn:
        yield conn


# ---- thin helpers over text() -------------------------------------------------------------------------------
def rows(conn: Connection, sql: str, **params: Any) -> list[dict[str, Any]]:
    return [dict(r._mapping) for r in conn.execute(text(sql), params)]


def one(conn: Connection, sql: str, **params: Any) -> dict[str, Any] | None:
    r = conn.execute(text(sql), params).first()
    return dict(r._mapping) if r else None


def scalar(conn: Connection, sql: str, **params: Any) -> Any:
    return conn.execute(text(sql), params).scalar()


def execute(conn: Connection, sql: str, **params: Any) -> int:
    return conn.execute(text(sql), params).rowcount


def insert_returning_id(conn: Connection, table: str, values: dict[str, Any], id_col: str = "id") -> int:
    """INSERT and return the identity value (SQL Server OUTPUT INSERTED.id; SQLite lastrowid in tests)."""
    cols = ", ".join(values)
    marks = ", ".join(f":{k}" for k in values)
    if conn.dialect.name == "mssql":
        r = conn.execute(text(f"INSERT INTO dbo.{table} ({cols}) OUTPUT INSERTED.{id_col} VALUES ({marks})"), values)
        return int(r.scalar_one())
    r = conn.execute(text(f"INSERT INTO dbo.{table} ({cols}) VALUES ({marks})"), values)
    return int(r.lastrowid)


def page_clause(dialect: str, order_by: str, offset: int, size: int) -> str:
    """OFFSET/FETCH on SQL Server (needs ORDER BY); LIMIT/OFFSET on SQLite."""
    if dialect == "mssql":
        return f"ORDER BY {order_by} OFFSET {int(offset)} ROWS FETCH NEXT {int(size)} ROWS ONLY"
    return f"ORDER BY {order_by} LIMIT {int(size)} OFFSET {int(offset)}"
