# Configuration and database

**Audience:** anyone who adds a setting, changes the schema, or backs up and restores data.

This page describes how settings are read, how the SQLite database is opened and migrated, how backups work and what the utility helpers do. Read it before you change `backend/config.py`, `backend/database.py` or `alembic/`.

## What it is

One settings object holds the values from the environment and `.env`. One SQLite database holds the application state. Alembic, a schema migration tool, is the only thing that creates or changes tables. Some choices are not environment settings: they are rows in the database or the choice file in the data folder.

## What lives where

| File | What it holds | The rule it must keep |
|---|---|---|
| `backend/config.py` | `Settings`, validation, data folder paths, key generation | Importing it must not need any credential |
| `backend/database.py` | Engine, sessions, migrations at startup, default sources | Alembic is the only schema source |
| `alembic/` and `alembic.ini` | Migration scripts and configuration | One migration per schema change |
| `backend/models/` | Table definitions | See the generated table list |
| `scripts/backup_db.py` | Online backup | Works without importing the backend |
| `scripts/migrate_legacy_applied.py` | One-off data update of old status values | Back up first |
| `backend/utils/time.py` | UTC time helpers | Stored times are naive UTC |
| `backend/utils/browser_path.py` | Finds a bundled Chromium | Cached after the first call |

## How it works

### Reading settings

`backend/config.py#Settings` is a Pydantic settings class (typed fields filled from the environment). Names are case-insensitive, the environment wins over `.env`, and unknown keys are ignored. Secrets use a masked string type, so printing the object does not show them. `backend/config.py#_load_settings` turns a validation error into a short message and exits. `backend/config.py#Settings.is_configured` treats an empty value and the word "placeholder" as not set.

Provider checks: `backend/config.py#Settings.resolve_llm_provider` picks a writing model without contacting it. `backend/config.py#Settings.validate_runtime_config` returns problems that stop the start. `backend/config.py#Settings.validate_browser_llm_config` returns problems that only disable the browser agent.

At import, if `CREDENTIAL_KEY` is empty, `backend/config.py` generates one, writes it into the `.env` file in the project root and sets that file to mode 600. See [security.md](security.md).

`backend/config.py#DATA_DIR` is the data folder resolved against the project root.

All names and defaults: [config-vars.md](../reference/generated/config-vars.md). Choices made in the app (form model, autopilot, search settings, site switches) are stored elsewhere; see [db-tables.md](../reference/generated/db-tables.md) and [browser-profile.md](browser-profile.md).

### Database

`backend/database.py#engine` opens the file jobpilot.db in the data folder through the async SQLite driver, with a 30 s wait for the write lock. Each connection turns on the write-ahead log (WAL) and foreign keys (`backend/database.py#_set_sqlite_pragmas`).

Sessions: `backend/database.py#get_db` for request handlers, `backend/database.py#db_session` (commits or rolls back) and `backend/database.py#AsyncSessionLocal` for background work.

### Migrations at startup

1. `backend/database.py#init_db` runs `backend/database.py#_alembic_upgrade_head` in a worker thread.
2. That function points Alembic at the same database file as the engine.
3. A database that has an `applications` table but no Alembic version stamp is stamped at a fixed older revision first, so that only later migrations run.
4. It upgrades to the newest revision. A failure stops the start.
5. `backend/database.py#_seed_default_sources` fills the job source table when it is empty. A failure is logged only.

`alembic/env.py#run_async_migrations` runs the scripts. A new migration goes in `alembic/versions/`.

### Backups

`scripts/backup_db.py#backup` copies the database with the SQLite `VACUUM INTO` statement, which is safe while the app runs. The default target is the backups folder beside the database, with a UTC timestamp in the name. It does not overwrite. To restore: stop the app, replace the database file, remove its `-wal` and `-shm` files and start. `.env` is not part of the backup, and without its `CREDENTIAL_KEY` the encrypted columns cannot be read.

## Interfaces

Offers `settings`, `DATA_DIR`, `PROJECT_ROOT` and database sessions to the whole backend. Tables: [db-tables.md](../reference/generated/db-tables.md). Settings routes: [api-routes.md](../reference/generated/api-routes.md).

## Rules

- Importing the settings needs no credential. `backend/config.py#Settings`. A local model also passes the provider check without a cloud key: `tests/test_config_validation.py#test_local_openai_model_needs_no_cloud_key`.
- Unknown `.env` keys do not stop the start. `tests/test_config_validation.py#test_startup_tolerates_leftover_embedding_env`.
- The migrations and the models agree. `tests/test_migrations.py#test_upgrade_head_is_clean_and_in_sync`.
- A migration failure stops the start. `backend/database.py#_alembic_upgrade_head`; `tests/test_main_lifespan.py#test_zz_migration_failure_aborts_startup`.
- Foreign keys are on. `tests/test_db_integrity.py#test_foreign_keys_pragma_is_on`.
- Store times as naive UTC in database columns. `backend/utils/time.py#naive_utc_now`; use `backend/utils/time.py#utc_now` for aware times.

## Settings

| Name | Effect |
|---|---|
| `JOBPILOT_DATA_DIR` | Folder of the database and all runtime files |
| `JOBPILOT_LOG_LEVEL` | Log level |
| `CREDENTIAL_KEY` | Encryption key; generated if empty |

The other settings belong to their module pages; the full list is in [config-vars.md](../reference/generated/config-vars.md).

## Tests

`tests/test_config.py`, `tests/test_config_validation.py`, `tests/test_config_scraper_headless.py`, `tests/test_migrations.py`, `tests/test_db_integrity.py`, `tests/test_ops_t9.py` (backup and data update scripts). `tests/conftest.py` gives each test worker its own temporary data folder.

## Known limits

- A relative `JOBPILOT_DATA_DIR` is resolved against the project root for `DATA_DIR`, but `backend/database.py` and several other modules use the setting as written, that is, against the current folder. The launcher, the service and the container start from the project root.
- `.env` is read from the current folder, while the generated key is written to the `.env` in the project root.
- The generated key is not written when `.env` mentions `CREDENTIAL_KEY=` only inside a comment or with leading spaces; a new key is then made at each start.
- The backup script reads `JOBPILOT_DATA_DIR` from the environment only, not from `.env`.
- The backup script has no schedule and no deletion of old copies, and it copies the database only.
- Running the Alembic command line directly uses the fixed database address in `alembic.ini`, not `JOBPILOT_DATA_DIR`.
- Only SQLite is supported by the engine.

## Related

[runtime.md](runtime.md), [security.md](security.md), [data-model.md](../data-model.md), [configuration.md](../configuration.md).
