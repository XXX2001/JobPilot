# Reference

**Audience:** anyone who needs a complete list: every route, setting, table, file or screen.

`docs/reference/` holds reference material: tables to look things up in, not explanations. How a
module behaves is described on its page under `docs/architecture/`.

## Generated pages

Everything in `docs/reference/generated/` is written by `tools/gen_reference.py` from the source.
Do not edit these files: the next run overwrites them and the test run fails until it does.

| Page | What it lists | Read from |
|---|---|---|
| [API routes](generated/api-routes.md) | method, path, handler and module of every route | the FastAPI decorators and `include_router` calls under `backend/` |
| [Settings](generated/config-vars.md) | every setting with its type, default and source comment; secrets show no default | `backend/config.py#Settings` |
| [Database tables](generated/db-tables.md) | tables, columns, keys, constraints and the Alembic revisions in order | `backend/models/`, `alembic/versions/` |
| [Module map](generated/module-map.md) | every Python file with its line count and first docstring line | `backend/`, `scripts/` |
| [Frontend routes](generated/frontend-routes.md) | every screen and the API paths it can call | `frontend/src/routes/` and the local files it imports |

## Regenerating

From the repository root:

```sh
python tools/gen_reference.py           # write the pages
python tools/gen_reference.py --check   # exit 1 if a page is stale
```

The generator needs only the Python standard library. It parses the source and never imports the
application, so it reads no `.env` file and starts nothing.

A wrong entry is fixed in the source (for example a missing docstring or comment) or in the
generator, never in the page.

## Limits of the generator

- Routes added without a decorator, and static file mounts, are not listed.
- A database column is shown as its model declares it. The migrations are listed, not replayed.
- Frontend calls are found as `/api/` string literals. A path built from parts that do not start
  with `/api/` is missed. Calls through imports are an upper bound.
