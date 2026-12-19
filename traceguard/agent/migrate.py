"""Database migrations for the agent: versioned SQL files, applied in order, each in a transaction.

A migration is a numbered SQL file (traceguard/agent/migrations/<dialect>/0002_name.sql). The
table schema_migrations(version, name, applied_at) records which ones ran, so every database
moves forward the same way and a deploy can check "is the schema at the expected version?".
On PostgreSQL the run holds pg_advisory_lock, so two pods starting together never migrate twice.

A SQLite file made before migrations existed already has the version-1 tables: it is
"baselined" (version 1 is recorded without running it) and then migrated normally.

CLI:  python -m traceguard.agent.migrate           apply pending migrations
      python -m traceguard.agent.migrate --check   exit 1 if any are pending (nothing changes)
TG_DB_AUTO_MIGRATE: migrate when the agent starts. Default on for SQLite outside staging/prod,
off otherwise (the Helm chart runs this CLI as a pre-install/pre-upgrade Job).
"""

from __future__ import annotations

import argparse
import logging
import re
import time
from dataclasses import dataclass
from pathlib import Path

from traceguard.agent.db import Database, _lock_key, connect, split_statements
from traceguard.settings import env_bool, is_production_like

log = logging.getLogger("traceguard.agent.migrate")

MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"
LOCK_NAME = "traceguard-agent-migrations"
_FILE = re.compile(r"^(\d{4})_([a-z0-9_]+)\.sql$")


@dataclass(frozen=True)
class Migration:
    version: int
    name: str
    path: Path

    def statements(self) -> list[str]:
        return split_statements(self.path.read_text(encoding="utf-8"))


def available(dialect: str) -> list[Migration]:
    out = []
    for p in sorted((MIGRATIONS_DIR / dialect).glob("*.sql")):
        m = _FILE.match(p.name)
        if m:
            out.append(Migration(int(m.group(1)), m.group(2), p))
    return out


def head_version(dialect: str) -> int:
    migrations = available(dialect)
    return migrations[-1].version if migrations else 0


def _table_exists(tx, dialect: str, table: str) -> bool:
    if dialect == "postgres":
        return tx.one("SELECT to_regclass(?) AS t", (table,))["t"] is not None
    return tx.one("SELECT name FROM sqlite_master WHERE type='table' AND name=?",
                  (table,)) is not None


def applied(db: Database) -> set[int]:
    """Versions recorded in schema_migrations (empty set when the table does not exist)."""
    with db.session() as tx:
        if not _table_exists(tx, db.dialect, "schema_migrations"):
            return set()
        return {int(r["version"]) for r in tx.query("SELECT version FROM schema_migrations")}


def pending(db: Database) -> list[Migration]:
    done = applied(db)
    return [m for m in available(db.dialect) if m.version not in done]


def _ensure_table(tx, dialect: str) -> None:
    tx.execute("CREATE TABLE IF NOT EXISTS schema_migrations (version INTEGER PRIMARY KEY, "
               "name TEXT NOT NULL, applied_at " +
               ("DOUBLE PRECISION" if dialect == "postgres" else "REAL") + " NOT NULL)")


def _baseline_legacy(tx, dialect: str) -> bool:
    """A pre-migration database (tables exist, no schema_migrations): record version 1."""
    if _table_exists(tx, dialect, "schema_migrations") or not _table_exists(tx, dialect,
                                                                             "incidents"):
        return False
    _ensure_table(tx, dialect)
    first = available(dialect)[0]
    tx.execute("INSERT INTO schema_migrations (version, name, applied_at) VALUES (?, ?, ?)",
               (first.version, f"{first.name} (baseline of an existing database)", time.time()))
    return True


def _apply(tx, m: Migration) -> None:
    for stmt in m.statements():
        tx.execute(stmt)
    tx.execute("INSERT INTO schema_migrations (version, name, applied_at) VALUES (?, ?, ?)",
               (m.version, m.name, time.time()))


def migrate(db: Database) -> list[int]:
    """Apply every pending migration in order; returns the versions applied now."""
    done: list[int] = []
    with db.session() as s:
        if db.dialect == "postgres":
            s.execute("SELECT pg_advisory_lock(?)", (_lock_key(LOCK_NAME),))
        try:
            with _tx(db, s):
                if _baseline_legacy(s, db.dialect):
                    log.info("existing database baselined at version 1")
                _ensure_table(s, db.dialect)
            have = {int(r["version"]) for r in s.query("SELECT version FROM schema_migrations")}
            for m in available(db.dialect):
                if m.version in have:
                    continue
                with _tx(db, s):  # each migration commits or rolls back as a whole
                    _apply(s, m)
                done.append(m.version)
                log.info("migration applied", extra={"version": m.version, "migration": m.name})
        finally:
            if db.dialect == "postgres":
                s.execute("SELECT pg_advisory_unlock(?)", (_lock_key(LOCK_NAME),))
    return done


class _tx:
    """BEGIN/COMMIT on the session's connection (ROLLBACK on error), for both dialects."""

    def __init__(self, db: Database, session):
        self.db, self.s = db, session

    def __enter__(self):
        self.s.execute("BEGIN IMMEDIATE" if self.db.dialect == "sqlite" else "BEGIN")
        return self.s

    def __exit__(self, exc_type, exc, tb):
        self.s.execute("ROLLBACK" if exc_type else "COMMIT")
        return False


def auto_migrate_enabled(dialect: str) -> bool:
    return env_bool("TG_DB_AUTO_MIGRATE", dialect == "sqlite" and not is_production_like())


def main(argv: list[str] | None = None) -> int:
    from traceguard import logjson
    from traceguard.agent.db import check_database_config
    from traceguard.settings import ConfigError

    ap = argparse.ArgumentParser(description="Apply or check agent database migrations.")
    ap.add_argument("--check", action="store_true",
                    help="exit 1 if migrations are pending; change nothing")
    a = ap.parse_args(argv)
    logjson.setup()
    try:
        check_database_config()
    except ConfigError as e:
        log.error("invalid configuration: %s", e, extra={"event": "config_error"})
        return 2
    db = connect()
    try:
        todo = pending(db)
        if a.check:
            log.info("migration check", extra={"pending": [m.version for m in todo],
                                               "head": head_version(db.dialect)})
            return 1 if todo else 0
        versions = migrate(db)
        log.info("migrations done", extra={"applied": versions, "head": head_version(db.dialect)})
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
