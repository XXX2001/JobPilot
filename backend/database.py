"""The database: its engine, its sessions, and the migrations at the start."""

import asyncio
import logging
import sqlite3
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress

from sqlalchemy import event
from sqlalchemy.engine.interfaces import DBAPIConnection
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from backend.config import settings

logger = logging.getLogger(__name__)

engine = create_async_engine(
    f"sqlite+aiosqlite:///{settings.jobpilot_data_dir}/jobpilot.db",
    hide_parameters=True,  # a failed statement goes to the log, without what it was to store
    # sqlite3 waits 5 s for the write lock by default; a seeding monitor poll can
    # hold it longer, and the waiter then fails with "database is locked".
    connect_args={"timeout": 30},
)


@event.listens_for(engine.sync_engine, "connect")
def set_sqlite_pragmas(connection: DBAPIConnection, _record: object) -> None:
    connection.execute("PRAGMA foreign_keys=ON")
    with suppress(sqlite3.OperationalError):  # a file system without shared memory has no WAL
        connection.execute("PRAGMA journal_mode=WAL")


AsyncSessionLocal = async_sessionmaker(engine, expire_on_commit=False)


async def init_db() -> None:
    # Alembic is the single source of truth. Running upgrade head creates a
    # fresh schema from scratch AND brings an existing DB forward, replacing
    # the old create_all + _migrate_add_columns dual path.
    await asyncio.get_running_loop().run_in_executor(None, _alembic_upgrade_head)
    await _seed_default_sources()


def _alembic_upgrade_head() -> None:
    """Bring the database to the Alembic head, reconciling both provenances.

    Runs in a worker thread (``run_in_executor``) because Alembic's env drives
    its own ``asyncio.run`` loop. Detection uses a short-lived *sync* engine so
    no nested event loop is involved.

    Three cases:

    * **Fresh DB** (no application tables): ``upgrade head`` builds everything
      from base.
    * **Legacy create_all DB** (application tables exist but there is no
      ``alembic_version`` stamp): Alembic would otherwise replay the initial
      migration against already-existing tables and die with
      ``table ... already exists``. We ``stamp`` it at the pre-T2a head
      (``e3a1f2b8c9d7``) so ONLY the idempotent T2a catch-up migration runs.
    * **Already-managed DB**: ``upgrade head`` is a normal forward migration.

    Any genuine migration failure propagates — the app lifespan fails fast.
    """
    from alembic.config import Config
    from sqlalchemy import create_engine, inspect

    from alembic import command
    from backend.config import PROJECT_ROOT

    db_path = f"{settings.jobpilot_data_dir}/jobpilot.db"

    cfg = Config(str(PROJECT_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(PROJECT_ROOT / "alembic"))
    # Point Alembic at the same database the async engine uses. The ini ships a
    # fixed relative URL (``data/jobpilot.db``); without this override Alembic
    # would migrate the wrong file under a custom JOBPILOT_DATA_DIR (e.g. the
    # per-worker test databases).
    cfg.set_main_option("sqlalchemy.url", f"sqlite+aiosqlite:///{db_path}")

    sync_engine = create_engine(f"sqlite:///{db_path}")
    try:
        tables = set(inspect(sync_engine).get_table_names())
    finally:
        sync_engine.dispose()

    if "alembic_version" not in tables and "applications" in tables:
        logger.info(
            "Existing pre-Alembic database detected; stamping at %s before upgrade",
            "e3a1f2b8c9d7",
        )
        command.stamp(cfg, "e3a1f2b8c9d7")

    command.upgrade(cfg, "head")


@asynccontextmanager
async def db_session() -> AsyncIterator[AsyncSession]:
    """Provide an async session context manager."""
    async with AsyncSessionLocal() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


async def get_db() -> AsyncIterator[AsyncSession]:
    async with AsyncSessionLocal() as session:
        yield session


async def _seed_default_sources() -> None:
    """Populate the job_sources table from SITE_CONFIGS when empty."""
    from sqlalchemy import select

    from backend.models.job import JobSource
    from backend.scraping.site_prompts import SITE_CONFIGS

    try:
        async with AsyncSessionLocal() as session:
            if await session.scalar(select(JobSource.id).limit(1)) is not None:
                return
            session.add_all(
                JobSource(name=key, type=cfg["type"], url=cfg.get("base_url", ""),
                          config={}, enabled=True)
                for key, cfg in SITE_CONFIGS.items()
                if key != "lab_website"  # the template of a custom site, not a source
            )
            await session.commit()
    except Exception as exc:
        logger.error("Failed to seed default job sources: %s", exc, exc_info=True)
