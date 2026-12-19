"""A small database layer for the agent: SQLite for local use, PostgreSQL for production.

SQL is written once with `?` placeholders; for PostgreSQL they are translated to psycopg's
`%s`. Both backends offer the same few calls:

  db.transaction()        context manager; every statement inside commits or rolls back
                          together (nested calls join the outer transaction)
  db.execute(sql, args)   one statement in its own transaction -> Result(rowcount, rows)
  db.query(sql, args)     rows as dicts;  db.one(...) the first row or None
  db.ping()               True when the database answers

SQLite: one shared connection guarded by a lock, WAL journal (readers do not block the writer),
foreign keys on, `BEGIN IMMEDIATE` so a transaction takes the write lock up front.
PostgreSQL: psycopg 3 with a connection pool (TG_DB_POOL_MIN 1, TG_DB_POOL_MAX 10, connect
timeout TG_DB_CONNECT_TIMEOUT_S 5 s).

Retries: only *getting* a connection (or SQLite's write lock) is retried, with bounded
exponential backoff and jitter. A statement that already ran is never re-run blindly; callers
make writes safe with idempotency keys and conditional UPDATEs instead.

Where the database is (TG_DATABASE_URL, or a mounted file via TG_DATABASE_URL_FILE):
  sqlite:///relative/path.db   sqlite:////absolute/path.db   postgresql://user@host/db
The legacy TG_DB (a file path) still selects SQLite. Default: sqlite at data/traceguard.db.
Staging and prod must use PostgreSQL.
"""

from __future__ import annotations

import functools
import logging
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

from traceguard.agent.metrics import DB_ERRORS
from traceguard.resilience import retry
from traceguard.settings import (
    ConfigError,
    env_float,
    env_int,
    env_secret,
    env_str,
    is_production_like,
    tg_env,
)

log = logging.getLogger("traceguard.agent.db")

DEFAULT_SQLITE_PATH = "data/traceguard.db"
CONNECT_ATTEMPTS = 3


# ---------------------------------------------------------------- configuration
def database_url() -> str:
    """TG_DATABASE_URL (or _FILE), else legacy TG_DB as SQLite, else the local default."""
    url = env_secret("TG_DATABASE_URL")
    if not url:
        legacy = env_str("TG_DB")
        url = f"sqlite:///{legacy}" if legacy else f"sqlite:///{DEFAULT_SQLITE_PATH}"
    return url


def dialect_of(url: str) -> str:
    if url.startswith(("postgresql://", "postgres://")):
        return "postgres"
    if url.startswith("sqlite:") or url == ":memory:" or "://" not in url:
        return "sqlite"
    raise ConfigError("TG_DATABASE_URL must start with sqlite:/// or postgresql://")


def sqlite_path(url: str) -> str:
    """sqlite:///rel.db -> rel.db, sqlite:////abs.db -> /abs.db; a bare path stays as it is."""
    if url.startswith("sqlite:///"):
        return url[len("sqlite:///"):] or ":memory:"
    if url.startswith("sqlite://"):
        return url[len("sqlite://"):] or ":memory:"
    return url


def check_database_config() -> None:
    """Startup check: staging/prod must use PostgreSQL (SQLite is one file on one pod)."""
    dialect = dialect_of(database_url())
    if is_production_like() and dialect != "postgres":
        raise ConfigError(f"TG_DATABASE_URL must be a postgresql:// URL when TG_ENV={tg_env()}")


# ---------------------------------------------------------------- SQL helpers
@functools.lru_cache(maxsize=512)
def to_psycopg(sql: str) -> str:
    """`?` placeholders -> `%s`, and a literal `%` -> `%%`; text inside quotes is untouched."""
    out, quote = [], None
    for ch in sql:
        if quote:
            if ch == quote:
                quote = None
            out.append("%%" if ch == "%" else ch)
        elif ch in ("'", '"'):
            quote = ch
            out.append(ch)
        elif ch == "?":
            out.append("%s")
        elif ch == "%":
            out.append("%%")
        else:
            out.append(ch)
    return "".join(out)


def split_statements(script: str) -> list[str]:
    """Split a migration file on `;` at the end of a line. Our SQL keeps `;` out of strings."""
    lines = [ln for ln in script.splitlines() if not ln.strip().startswith("--")]
    parts, current = [], []
    for ln in lines:
        current.append(ln)
        if ln.rstrip().endswith(";"):
            stmt = "\n".join(current).strip().rstrip(";").strip()
            if stmt:
                parts.append(stmt)
            current = []
    tail = "\n".join(current).strip()
    if tail:
        parts.append(tail)
    return parts


@dataclass
class Result:
    rowcount: int
    rows: list[dict] = field(default_factory=list)


class Tx:
    """Statements inside one transaction (do not keep it after the `with` block)."""

    def __init__(self, conn, dialect: str):
        self.conn, self.dialect = conn, dialect

    def execute(self, sql: str, args: tuple | list = ()) -> Result:
        if self.dialect == "postgres":
            cur = self.conn.execute(to_psycopg(sql), tuple(args))
            rows = [dict(r) for r in cur.fetchall()] if cur.description else []
            return Result(cur.rowcount, rows)
        cur = self.conn.execute(sql, tuple(args))
        rows = [dict(r) for r in cur.fetchall()] if cur.description else []
        return Result(cur.rowcount, rows)

    def query(self, sql: str, args: tuple | list = ()) -> list[dict]:
        return self.execute(sql, args).rows

    def one(self, sql: str, args: tuple | list = ()) -> dict | None:
        rows = self.query(sql, args)
        return rows[0] if rows else None


class Database:
    """Common interface; use connect() to get the right backend."""

    dialect = "?"

    def transaction(self):  # pragma: no cover - implemented by the backends
        raise NotImplementedError

    def execute(self, sql: str, args: tuple | list = ()) -> Result:
        with self.transaction() as tx:
            return tx.execute(sql, args)

    def query(self, sql: str, args: tuple | list = ()) -> list[dict]:
        with self.transaction() as tx:
            return tx.query(sql, args)

    def one(self, sql: str, args: tuple | list = ()) -> dict | None:
        rows = self.query(sql, args)
        return rows[0] if rows else None

    def ping(self) -> bool:
        try:
            return self.one("SELECT 1 AS ok") is not None
        except Exception as e:
            DB_ERRORS.labels("ping").inc()
            log.warning("database ping failed", extra={"error": type(e).__name__})
            return False

    def close(self) -> None:  # pragma: no cover - implemented by the backends
        raise NotImplementedError


# ---------------------------------------------------------------- SQLite
class SQLiteDatabase(Database):
    dialect = "sqlite"

    def __init__(self, path: str = ":memory:", busy_timeout_s: float = 5.0):
        self.path = path
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        # isolation_level=None: we issue BEGIN/COMMIT ourselves
        self.conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None,
                                    timeout=busy_timeout_s)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        if path != ":memory:":
            self.conn.execute("PRAGMA journal_mode = WAL")
        self.lock = threading.RLock()
        self._local = threading.local()

    def _begin(self) -> None:
        def begin():
            self.conn.execute("BEGIN IMMEDIATE")

        try:  # "database is locked": another process holds the write lock; nothing ran yet
            retry(begin, attempts=CONNECT_ATTEMPTS, base_s=0.1, max_s=1.0,
                  retry_on=(sqlite3.OperationalError,))
        except sqlite3.OperationalError:
            DB_ERRORS.labels("connect").inc()
            raise

    @contextmanager
    def transaction(self) -> Iterator[Tx]:
        if getattr(self._local, "depth", 0):  # nested: join the outer transaction
            self._local.depth += 1
            try:
                yield Tx(self.conn, self.dialect)
            finally:
                self._local.depth -= 1
            return
        with self.lock:
            self._begin()
            self._local.depth = 1
            try:
                yield Tx(self.conn, self.dialect)
            except BaseException as e:
                self.conn.execute("ROLLBACK")
                if isinstance(e, sqlite3.Error):
                    DB_ERRORS.labels("statement").inc()
                raise
            else:
                self.conn.execute("COMMIT")
            finally:
                self._local.depth = 0

    def query(self, sql: str, args: tuple | list = ()) -> list[dict]:
        if getattr(self._local, "depth", 0):
            return Tx(self.conn, self.dialect).query(sql, args)
        with self.lock:  # plain reads need no write lock (autocommit SELECT)
            try:
                return Tx(self.conn, self.dialect).query(sql, args)
            except sqlite3.Error:
                DB_ERRORS.labels("statement").inc()
                raise

    @contextmanager
    def session(self) -> Iterator[Tx]:
        """The raw connection outside a transaction (migrations manage their own)."""
        with self.lock:
            yield Tx(self.conn, self.dialect)

    def close(self) -> None:
        with self.lock:
            self.conn.close()


# ---------------------------------------------------------------- PostgreSQL
class PostgresDatabase(Database):
    dialect = "postgres"

    def __init__(self, url: str, min_size: int | None = None, max_size: int | None = None,
                 connect_timeout_s: float | None = None):
        from psycopg.rows import dict_row
        from psycopg_pool import ConnectionPool

        self.url = url
        self.connect_timeout_s = connect_timeout_s or env_float("TG_DB_CONNECT_TIMEOUT_S", 5.0)
        min_size = min_size if min_size is not None else env_int("TG_DB_POOL_MIN", 1)
        max_size = max_size if max_size is not None else env_int("TG_DB_POOL_MAX", 10)
        self.pool = ConnectionPool(
            url, min_size=min_size, max_size=max(max_size, min_size), open=False,
            kwargs={"autocommit": True, "row_factory": dict_row,
                    "connect_timeout": max(1, int(self.connect_timeout_s))},
            check=ConnectionPool.check_connection, name="traceguard-agent",
            timeout=self.connect_timeout_s)
        self.pool.open(wait=False)
        self._local = threading.local()

    def _getconn(self):
        import psycopg
        from psycopg_pool import PoolTimeout

        try:
            return retry(lambda: self.pool.getconn(timeout=self.connect_timeout_s),
                         attempts=CONNECT_ATTEMPTS, base_s=0.2, max_s=2.0,
                         retry_on=(PoolTimeout, psycopg.OperationalError))
        except Exception:
            DB_ERRORS.labels("connect").inc()
            log.error("cannot get a database connection")
            raise

    @contextmanager
    def connection(self):
        """A pooled connection in autocommit mode (bounded retry while acquiring it)."""
        conn = self._getconn()
        try:
            yield conn
        finally:
            self.pool.putconn(conn)

    @contextmanager
    def transaction(self) -> Iterator[Tx]:
        import psycopg

        conn = getattr(self._local, "conn", None)
        if conn is not None:  # nested: join the outer transaction
            yield Tx(conn, self.dialect)
            return
        with self.connection() as conn:
            self._local.conn = conn
            try:
                with conn.transaction():
                    yield Tx(conn, self.dialect)
            except psycopg.Error:
                DB_ERRORS.labels("statement").inc()
                raise
            finally:
                self._local.conn = None

    @contextmanager
    def session(self) -> Iterator[Tx]:
        with self.connection() as conn:
            yield Tx(conn, self.dialect)

    def close(self) -> None:
        self.pool.close()


# ---------------------------------------------------------------- leader lock
def _lock_key(name: str) -> int:
    """A stable signed 64-bit key for pg_advisory_lock from a name."""
    import hashlib

    return int.from_bytes(hashlib.sha256(name.encode()).digest()[:8], "big", signed=True)


class LeaderLock:
    """Only one replica holds it (PostgreSQL session advisory lock); SQLite: always held.

    Call held() before each periodic job; it (re)tries to take the lock and checks that the
    connection holding it is still alive."""

    def __init__(self, db: Database, name: str):
        self.db, self.name, self.key = db, name, _lock_key(name)
        self.conn = None

    def held(self) -> bool:
        if self.db.dialect != "postgres":
            return True
        import psycopg

        try:
            if self.conn is not None and not self.conn.closed:
                self.conn.execute("SELECT 1")  # still alive => still ours
                return True
            self.conn = psycopg.connect(self.db.url, autocommit=True,
                                        connect_timeout=max(1, int(self.db.connect_timeout_s)))
            got = self.conn.execute("SELECT pg_try_advisory_lock(%s)", (self.key,)).fetchone()[0]
            if not got:
                self.release()
            return bool(got)
        except psycopg.Error as e:
            DB_ERRORS.labels("leader_lock").inc()
            log.warning("leader lock check failed", extra={"lock": self.name,
                                                           "error": type(e).__name__})
            self.release()
            return False

    def release(self) -> None:
        if self.conn is not None:
            try:
                self.conn.close()  # closing the session releases the advisory lock
            except Exception:
                pass
            self.conn = None


def connect(url: str | None = None) -> Database:
    """Open the database named by `url` (default: from env, see database_url())."""
    url = url or database_url()
    if dialect_of(url) == "postgres":
        return PostgresDatabase(url)
    return SQLiteDatabase(sqlite_path(url))
