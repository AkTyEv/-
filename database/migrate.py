from __future__ import annotations

import logging
from datetime import datetime, timezone
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine

ROOT = Path(__file__).resolve().parent.parent
log = logging.getLogger(__name__)


def alembic_config(database_url: str) -> Config:
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "database" / "migrations"))
    cfg.set_main_option("sqlalchemy.url", database_url)
    return cfg


def _sqlite_path(database_url: str) -> Path | None:
    if not database_url.startswith("sqlite"):
        return None
    path = database_url.split("///", 1)[-1]
    return None if not path or path == ":memory:" else Path(path).resolve()


def _current_and_head(database_url: str, cfg: Config) -> tuple[str | None, str | None]:
    head = ScriptDirectory.from_config(cfg).get_current_head()
    sync_url = database_url.replace("+aiosqlite", "").replace("+asyncpg", "+psycopg2")
    engine = create_engine(sync_url)
    try:
        with engine.connect() as conn:
            current = MigrationContext.configure(conn).get_current_revision()
    finally:
        engine.dispose()
    return current, head


def backup_sqlite(db_path: Path, label: str) -> Path:
    """Consistent copy via SQLite's online backup API (safe with WAL)."""
    import sqlite3
    backup_dir = db_path.parent / "backups"
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    target = backup_dir / f"{db_path.stem}-{stamp}-before-{label}{db_path.suffix}"
    src = sqlite3.connect(str(db_path))
    dst = sqlite3.connect(str(target))
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    return target


def upgrade_to_head(database_url: str) -> Path | None:
    """Apply pending migrations. For SQLite, back the database up first. Returns the backup path."""
    cfg = alembic_config(database_url)
    backup = None
    db_path = _sqlite_path(database_url)
    if db_path is not None and db_path.exists() and db_path.stat().st_size > 0:
        current, head = _current_and_head(database_url, cfg)
        if current != head:
            backup = backup_sqlite(db_path, f"{current or 'empty'}-to-{head}")
            log.info("database backup created before migration: %s", backup)
    elif db_path is None:
        log.warning("automatic backup is only implemented for SQLite; back up PostgreSQL with pg_dump "
                    "before upgrading")
    command.upgrade(cfg, "head")
    return backup
