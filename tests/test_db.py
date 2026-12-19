"""Agent database layer and migrations, on SQLite always and on PostgreSQL when
TG_TEST_DATABASE_URL is set (each PostgreSQL test gets its own throwaway schema)."""

from __future__ import annotations

import os
import sqlite3
import threading
import time
import uuid

import psycopg
import pytest

from traceguard.agent import migrate as M
from traceguard.agent.db import (
    LeaderLock,
    PostgresDatabase,
    SQLiteDatabase,
    check_database_config,
    database_url,
    dialect_of,
    split_statements,
    sqlite_path,
    to_psycopg,
)
from traceguard.agent.store import Store
from traceguard.settings import ConfigError

PG_URL = os.environ.get("TG_TEST_DATABASE_URL")

# the schema the agent created before migrations existed (copied from the old store.py)
LEGACY_SCHEMA = """
CREATE TABLE IF NOT EXISTS incidents (
  id TEXT PRIMARY KEY, opened_at REAL, closed_at REAL, status TEXT,
  alert TEXT, brief TEXT, planner TEXT, updated_at REAL);
CREATE TABLE IF NOT EXISTS audit_log (
  id INTEGER PRIMARY KEY AUTOINCREMENT, incident_id TEXT, ts REAL, step INTEGER,
  kind TEXT, payload TEXT);
CREATE TABLE IF NOT EXISTS approvals (
  id INTEGER PRIMARY KEY AUTOINCREMENT, incident_id TEXT, action TEXT, args TEXT,
  reason TEXT, idempotency_key TEXT UNIQUE, status TEXT, requested_at REAL,
  decided_at REAL, decided_by TEXT, result TEXT);
CREATE TABLE IF NOT EXISTS tasks (
  id INTEGER PRIMARY KEY AUTOINCREMENT, incident_id TEXT, title TEXT, team TEXT,
  owner TEXT, due_at REAL, status TEXT, created_at REAL, reminded_at REAL,
  escalated_at REAL, idempotency_key TEXT UNIQUE, detail TEXT);
CREATE TABLE IF NOT EXISTS notifications (
  id INTEGER PRIMARY KEY AUTOINCREMENT, incident_id TEXT, channel TEXT, audience TEXT,
  body TEXT, sent_at REAL, idempotency_key TEXT UNIQUE, meta TEXT);
"""


# ------------------------------------------------------------------ fixtures (also imported)
def pg_schema_url(schema: str) -> str:
    sep = "&" if "?" in PG_URL else "?"
    return f"{PG_URL}{sep}options=-csearch_path%3D{schema}"


@pytest.fixture
def pg_url():
    """A PostgreSQL URL whose search_path is a fresh schema, dropped afterwards."""
    if not PG_URL:
        pytest.skip("TG_TEST_DATABASE_URL not set")
    import psycopg

    schema = f"tg_{uuid.uuid4().hex[:12]}"
    with psycopg.connect(PG_URL, autocommit=True) as c:
        c.execute(f"CREATE SCHEMA {schema}")
    yield pg_schema_url(schema)
    with psycopg.connect(PG_URL, autocommit=True) as c:
        c.execute(f"DROP SCHEMA {schema} CASCADE")


@pytest.fixture(params=["sqlite", "postgres"])
def db_url(request, tmp_path):
    if request.param == "sqlite":
        return f"sqlite:///{tmp_path / 'agent.db'}"
    return request.getfixturevalue("pg_url")


@pytest.fixture
def store(db_url):
    s = Store(db_url, migrate=True)
    yield s
    s.close()


# ------------------------------------------------------------------ pure helpers
def test_placeholders_are_translated_for_psycopg():
    assert to_psycopg("SELECT * FROM t WHERE a=? AND b=?") == \
        "SELECT * FROM t WHERE a=%s AND b=%s"
    assert to_psycopg("SELECT '?', 'a%b' FROM t WHERE x LIKE ? AND y % 2 = 0") == \
        "SELECT '?', 'a%%b' FROM t WHERE x LIKE %s AND y %% 2 = 0"


def test_split_statements_ignores_comments():
    sql = "-- comment; not a statement\nCREATE TABLE a (x INT);\n\nINSERT INTO a\n VALUES (1);\n"
    assert split_statements(sql) == ["CREATE TABLE a (x INT)", "INSERT INTO a\n VALUES (1)"]


def test_database_url_resolution(monkeypatch, tmp_path):
    for name in ("TG_DATABASE_URL", "TG_DATABASE_URL_FILE", "TG_DB", "TG_ENV"):
        monkeypatch.delenv(name, raising=False)
    assert database_url() == "sqlite:///data/traceguard.db"
    monkeypatch.setenv("TG_DB", "data/other.db")  # legacy variable
    assert database_url() == "sqlite:///data/other.db"
    secret = tmp_path / "db-url"
    secret.write_text("postgresql://u:p@db.internal/tg\n", encoding="utf-8")
    monkeypatch.setenv("TG_DATABASE_URL_FILE", str(secret))  # mounted secret wins
    assert database_url() == "postgresql://u:p@db.internal/tg"
    assert dialect_of(database_url()) == "postgres"
    assert sqlite_path("sqlite:///rel/x.db") == "rel/x.db"
    assert sqlite_path("sqlite:////abs/x.db") == "/abs/x.db"
    with pytest.raises(ConfigError):
        dialect_of("mysql://x")


def test_staging_and_prod_require_postgres(monkeypatch):
    monkeypatch.delenv("TG_DATABASE_URL_FILE", raising=False)
    monkeypatch.setenv("TG_ENV", "prod")
    monkeypatch.setenv("TG_DATABASE_URL", "sqlite:///data/x.db")
    with pytest.raises(ConfigError, match="postgresql"):
        check_database_config()
    monkeypatch.setenv("TG_DATABASE_URL", "postgresql://db/tg")
    check_database_config()


def test_auto_migrate_defaults(monkeypatch):
    monkeypatch.delenv("TG_DB_AUTO_MIGRATE", raising=False)
    monkeypatch.setenv("TG_ENV", "dev")
    assert M.auto_migrate_enabled("sqlite") and not M.auto_migrate_enabled("postgres")
    monkeypatch.setenv("TG_ENV", "staging")
    assert not M.auto_migrate_enabled("sqlite")
    monkeypatch.setenv("TG_DB_AUTO_MIGRATE", "true")
    assert M.auto_migrate_enabled("postgres")


def test_migration_versions_match_across_dialects():
    sqlite_versions = [(m.version, m.name) for m in M.available("sqlite")]
    pg_versions = [(m.version, m.name) for m in M.available("postgres")]
    assert sqlite_versions == pg_versions and sqlite_versions[0] == (1, "initial")
    assert [v for v, _ in sqlite_versions] == list(range(1, len(sqlite_versions) + 1))


# ------------------------------------------------------------------ migrations
def test_migrate_from_empty(db_url):
    s = Store(db_url, migrate=False)
    try:
        head = M.head_version(s.db.dialect)
        assert s.pending_migrations() == list(range(1, head + 1))
        assert M.migrate(s.db) == list(range(1, head + 1))
        assert s.pending_migrations() == [] and M.migrate(s.db) == []
        rows = s.db.query("SELECT version, name FROM schema_migrations ORDER BY version")
        assert [r["version"] for r in rows] == list(range(1, head + 1))
        # the schema works end to end
        assert s.open_incident("inc-1", {"a": 1}) and not s.open_incident("inc-1", {})
    finally:
        s.close()


def test_legacy_sqlite_database_is_baselined_and_migrated(tmp_path, monkeypatch):
    path = tmp_path / "legacy.db"
    c = sqlite3.connect(path)
    c.executescript(LEGACY_SCHEMA)
    c.execute("INSERT INTO incidents (id, opened_at, status, alert, updated_at) "
              "VALUES ('inc-old', 1.5, 'briefed', '{}', 2.5)")
    c.execute("INSERT INTO approvals (incident_id, action, args, reason, idempotency_key, "
              "status, requested_at, decided_by, result) VALUES ('inc-old', 'scale_service', "
              "'{\"replicas\": 2, \"service\": \"cartservice\"}', 'r', "
              "'inc-old:scale_service:{\"replicas\": 2, \"service\": \"cartservice\"}', "
              "'executed', 3.0, 'alice', '{\"output\": \"ok\"}')")
    c.execute("INSERT INTO audit_log (incident_id, ts, step, kind, payload) "
              "VALUES ('inc-old', 4.0, 1, 'decision', '{}')")
    c.commit()
    c.close()

    monkeypatch.setenv("TG_DATABASE_URL", f"sqlite:///{path}")
    monkeypatch.delenv("TG_DATABASE_URL_FILE", raising=False)
    assert M.main(["--check"]) == 1  # pending: the legacy file has no schema_migrations

    s = Store(path)  # dev + SQLite: migrates automatically
    try:
        rows = s.db.query("SELECT version, name FROM schema_migrations ORDER BY version")
        assert rows[0]["version"] == 1 and "baseline" in rows[0]["name"]
        assert [r["version"] for r in rows] == [m.version for m in M.available("sqlite")]
        a = s.approvals()[0]
        assert a["status"] == "succeeded" and a["attempt"] == 1  # "executed" was renamed
        assert a["decided_by"] == "alice" and a["result"] == {"output": "ok"}
        assert s.incident("inc-old")["opened_at"] == 1.5
        assert len(s.audit_trail("inc-old")) == 1
        # the old row still blocks proposing the same action again
        again = s.request_approval("inc-old", "scale_service",
                                   {"service": "cartservice", "replicas": 2}, "r")
        assert again["id"] == a["id"]
    finally:
        s.close()
    assert M.main(["--check"]) == 0


def test_migrate_cli(db_url, monkeypatch):
    monkeypatch.setenv("TG_DATABASE_URL", db_url)
    monkeypatch.delenv("TG_DATABASE_URL_FILE", raising=False)
    assert M.main(["--check"]) == 1
    assert M.main([]) == 0
    assert M.main(["--check"]) == 0


def test_migrate_cli_refuses_sqlite_in_prod(monkeypatch):
    monkeypatch.setenv("TG_ENV", "prod")
    monkeypatch.setenv("TG_DATABASE_URL", "sqlite:///x.db")
    monkeypatch.delenv("TG_DATABASE_URL_FILE", raising=False)
    assert M.main(["--check"]) == 2


def test_a_failing_migration_rolls_back(db_url, monkeypatch, tmp_path):
    s = Store(db_url, migrate=True)
    try:
        dialect = s.db.dialect
        bad = tmp_path / "migs" / dialect
        bad.mkdir(parents=True)
        for m in M.available(dialect):
            (bad / m.path.name).write_text(m.path.read_text(encoding="utf-8"), encoding="utf-8")
        nxt = M.head_version(dialect) + 1
        (bad / f"{nxt:04d}_broken.sql").write_text(
            "CREATE TABLE half_done (x INTEGER);\nTHIS IS NOT SQL;\n", encoding="utf-8")
        monkeypatch.setattr(M, "MIGRATIONS_DIR", tmp_path / "migs")
        with pytest.raises((sqlite3.Error, psycopg.Error)):
            M.migrate(s.db)
        assert s.pending_migrations() == [nxt]
        with s.db.session() as tx:
            assert not M._table_exists(tx, dialect, "half_done")
    finally:
        s.close()


# ------------------------------------------------------------------ database layer
def test_transaction_commits_or_rolls_back(store):
    with pytest.raises(RuntimeError):
        with store.db.transaction() as tx:
            tx.execute("INSERT INTO incidents (id, status) VALUES (?, 'investigating')", ("x",))
            raise RuntimeError("boom")
    assert store.incident("x") is None
    with store.db.transaction() as tx:
        tx.execute("INSERT INTO incidents (id, status) VALUES (?, 'investigating')", ("y",))
        with store.db.transaction() as inner:  # nested: joins the outer transaction
            inner.execute("UPDATE incidents SET status='briefed' WHERE id=?", ("y",))
    assert store.incident("y")["status"] == "briefed"


def test_store_roundtrip_and_idempotent_inserts(store):
    t = 1_800_000_123.456789
    assert store.open_incident("inc-r", {"window_start": 1})
    assert not store.open_incident("inc-r", {})
    store.db.execute("UPDATE incidents SET opened_at=? WHERE id=?", (t, "inc-r"))
    assert store.incident("inc-r")["opened_at"] == pytest.approx(t, abs=1e-6)  # no float4
    a = store.request_approval("inc-r", "scale_service", {"service": "cartservice",
                                                          "replicas": 2}, "r", "default")
    b = store.request_approval("inc-r", "scale_service", {"replicas": 2,
                                                          "service": "cartservice"}, "r")
    assert a["id"] == b["id"] and a["namespace"] == "default" and len(store.approvals()) == 1
    t1 = store.add_task("inc-r", "Investigate", "catalog", "oncall", t + 60)
    assert store.add_task("inc-r", "Investigate", "catalog", "oncall", t + 60)["id"] == t1["id"]
    assert store.add_notification("inc-r", "ui", "on-call", "hi")
    assert not store.add_notification("inc-r", "ui", "on-call", "hi again")
    store.audit("inc-r", 0, "decision", {"x": 1}, actor="alice")
    row = store.audit_trail("inc-r")[0]
    assert row["actor_subject"] == "alice" and row["payload"] == {"x": 1}
    assert store.incidents(limit=-5) and store.incidents(limit=10**9)  # bounded, no error
    assert store.ping()


def test_work_queue_leases(store):
    opened = {"type": "incident_opened", "incident_id": "inc-q", "window_start": 1}
    closed = {"type": "incident_closed", "incident_id": "inc-q"}
    assert store.enqueue_event(opened) and not store.enqueue_event(opened)  # idempotent
    assert store.enqueue_event(closed)
    assert store.work_queue_depth() == 2
    t = 1000.0
    first = store.lease_event("A", 60, now=t)
    assert first["payload"] == opened and first["attempts"] == 1
    # the close waits for the open of the same incident; the open is leased
    assert store.lease_event("B", 60, now=t + 1) is None
    # A dies: after the lease runs out B takes the open over
    again = store.lease_event("B", 60, now=t + 61)
    assert again["id"] == first["id"] and again["attempts"] == 2
    assert not store.finish_event(first["id"], "A", "done", "x")  # A lost its lease
    assert store.finish_event(first["id"], "B", "done", "investigated")
    nxt = store.lease_event("B", 60, now=t + 62)
    assert nxt["payload"] == closed
    assert store.release_event(nxt["id"], "B")  # shutdown: back to queued, attempt refunded
    nxt = store.lease_event("A", 60, now=t + 63)
    assert nxt["attempts"] == 1
    assert store.fail_event(nxt["id"], "A", "boom", max_attempts=2) == "queued"
    nxt = store.lease_event("A", 60, max_attempts=2, now=t + 64)
    assert store.fail_event(nxt["id"], "A", "boom", max_attempts=2) == "failed"
    assert store.lease_event("A", 60, max_attempts=2, now=t + 65) is None
    assert store.event(nxt["id"])["last_error"] == "boom" and store.work_queue_depth() == 0


def test_concurrent_leases_never_share_an_event(db_url):
    stores = [Store(db_url, migrate=True), Store(db_url, migrate=False)]  # two "replicas"
    try:
        for i in range(12):
            stores[0].enqueue_event({"type": "incident_opened", "incident_id": f"inc-{i}"})
        got: list[int] = []
        lock = threading.Lock()

        def run(s, owner):
            while True:
                row = s.lease_event(owner, 60)
                if row is None:
                    return
                with lock:
                    got.append(row["id"])
                s.finish_event(row["id"], owner, "done", "ok")

        threads = [threading.Thread(target=run, args=(stores[i % 2], f"w{i}")) for i in range(4)]
        for th in threads:
            th.start()
        for th in threads:
            th.join(30)
        assert sorted(got) == sorted(set(got)) and len(got) == 12
    finally:
        for s in stores:
            s.close()


def test_leader_lock_has_one_holder(db_url):
    a, b = Store(db_url, migrate=True), Store(db_url, migrate=False)
    try:
        la, lb = LeaderLock(a.db, "test-ticker"), LeaderLock(b.db, "test-ticker")
        if a.db.dialect == "sqlite":
            assert la.held() and lb.held()  # single process: always the leader
            return
        assert la.held() and not lb.held()
        assert la.held()  # still held on the next check
        la.release()
        assert lb.held()
        lb.release()
    finally:
        a.close()
        b.close()


def test_sqlite_write_lock_retry_is_bounded(tmp_path):
    path = str(tmp_path / "locked.db")
    db = SQLiteDatabase(path, busy_timeout_s=0.05)
    db.execute("CREATE TABLE t (x INTEGER)")
    other = sqlite3.connect(path, isolation_level=None)
    other.execute("BEGIN IMMEDIATE")  # another process holds the write lock
    t0 = time.monotonic()
    with pytest.raises(sqlite3.OperationalError):
        db.execute("INSERT INTO t VALUES (1)")
    assert time.monotonic() - t0 < 5
    other.execute("COMMIT")
    other.close()
    db.execute("INSERT INTO t VALUES (1)")  # works once the lock is free
    assert db.one("SELECT COUNT(*) AS n FROM t")["n"] == 1
    db.close()


def test_postgres_unreachable_fails_fast_and_is_counted():
    pytest.importorskip("psycopg_pool")
    from prometheus_client import REGISTRY

    before = REGISTRY.get_sample_value("traceguard_db_errors_total", {"op": "connect"}) or 0
    db = PostgresDatabase("postgresql://nobody@127.0.0.1:1/none", min_size=0, max_size=1,
                          connect_timeout_s=0.3)
    try:
        t0 = time.monotonic()
        assert db.ping() is False
        assert time.monotonic() - t0 < 10  # bounded: 3 attempts with short backoff
    finally:
        db.close()
    after = REGISTRY.get_sample_value("traceguard_db_errors_total", {"op": "connect"})
    assert after == before + 1
