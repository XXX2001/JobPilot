# Data model & migrations

JobPilot stores its data in one SQLite database. SQLAlchemy declares the tables in [`backend/models/`](../backend/models/) and Alembic builds them.

| Subject | Where it is described |
|---|---|
| Entities, relations, statuses, delete rules, migration rules | [Data model](architecture/data-model.md) |
| Engine, sessions, the upgrade at startup, default sources, backups | [Configuration and database](architecture/configuration-and-database.md) |
| Tables, columns, constraints and indexes | [db-tables](reference/generated/db-tables.md) |
| The migrations, in the order of their `down_revision` | [`alembic/versions/`](../alembic/versions/) |

## Migration notes

- A database that has tables but no `alembic_version` stamp is stamped at `e3a1f2b8c9d7`, so that only the later migrations run (`backend/database.py#_alembic_upgrade_head`).
- `alembic/env.py` does not enable `render_as_batch`. A migration that alters a SQLite table writes its batch operations itself.

## Postgres path

There is no Postgres code path: the engine in `backend/database.py` and the URL in `alembic.ini` are SQLite (`sqlite+aiosqlite`). A move to Postgres needs a new engine URL and Alembic URL, and a review of the SQLite-specific behaviour: the WAL setting, unique keys with NULL values, the write lock of the daily limit and the JSON columns.

## Related

- [Configuration reference](configuration.md)
- [Architecture](architecture/README.md)
- Job pipeline: [scraping](scraping.md), [matching](matching.md), [applying](applying.md)
- [Gmail integration](gmail.md)
