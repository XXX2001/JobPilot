# Development & contributing

> Developer workflow for JobPilot: repo layout, local setup, the test suite, and quality tooling. For the full contributor guide see [CONTRIBUTING.md](../CONTRIBUTING.md).

JobPilot is a single-user, self-hosted app: a **FastAPI** backend (Python 3.12) that also serves a compiled **SvelteKit** frontend (Node 20), backed by **SQLite** and the **Tectonic** LaTeX compiler. One backend process serves both.

---

## Repository layout

| Path | What lives there |
| --- | --- |
| `backend/` | FastAPI app. Every file is in the generated [module map](reference/generated/module-map.md). Entry point `backend/main.py`, settings `backend/config.py`, database engine `backend/database.py`. |
| `frontend/` | SvelteKit app. Source under `src/`; the compiled site lands in `frontend/build/` (served by the backend in production). `npm run dev` runs Vite with hot reload. |
| `tests/` | Pytest suite. `conftest.py` handles DB isolation; `factories.py` builds fixtures; `integration/` holds real-network tests. |
| `alembic/` + `alembic.ini` | Database migrations. The test bootstrap runs `init_db()` which exercises the migration path. |
| `scripts/` | Operational scripts: `download_tectonic.py`, `backup_db.py`, `migrate_legacy_applied.py`, plus `install.sh`/`install.ps1` and `setup.sh`/`setup.ps1`. |
| `bin/` | Downloaded native binaries (the downloaded `tectonic` engine). |
| `data/` | Runtime data — `jobpilot.db`, generated CVs/letters, browser sessions, logs. Created on first run. |
| `docs/` | Architecture, subsystem, and reference documentation. |
| `jobpilot`, `scripts/launcher/` | The native launcher ([runtime](architecture/runtime.md)). |
| `start.py` | Second, simpler launcher. |
| `pyproject.toml` | Python deps, dev tools, pytest/coverage/ruff config. |
| `Dockerfile`, `docker-compose.yml` | Container build (pins the same Tectonic version as `download_tectonic.py`). |

---

## Local setup

You need **Python 3.12**, **Node.js 20**, and [`uv`](https://docs.astral.sh/uv/).

```bash
# 1. Backend dependencies (creates the venv from pyproject.toml + uv.lock)
uv sync

# 2. Tectonic LaTeX compiler (CV/letter PDF generation)
uv run python scripts/download_tectonic.py

# 3. Frontend dependencies + production build
cd frontend && npm ci && npm run build && cd ..

# 4. Environment
cp .env.example .env   # then set your writer, see llm-providers.md
```

`download_tectonic.py` fetches the platform-correct Tectonic binary into `bin/tectonic` (or `bin/tectonic.exe` on Windows) and skips if a working binary already exists. Its version pin must stay aligned with the `TECTONIC_VERSION` ARG in `Dockerfile` so local dev and the container install the same engine.

### Running the app

```bash
./jobpilot start                  # the usual way, see runtime
uv run python start.py            # or the simple launcher
```

For frontend work, run the Vite server. It has no proxy, so set `VITE_API_BASE_URL` to the address of
the backend ([frontend](architecture/frontend.md#build-and-serving)).

```bash
cd frontend && npm run dev
```

---

## Running the test suite

```bash
tools/check.sh                     # before a push: what the change touches, a few minutes
uv run pytest tests/test_health.py # a single file
uv run pytest                      # full suite, close to an hour: leave it to CI
```

Pytest config lives in `pyproject.toml` (`[tool.pytest.ini_options]`):

- **`asyncio_mode = "auto"`** — `async def` tests run without an explicit `@pytest.mark.asyncio` decorator. The suite leans heavily on async because the backend is async end-to-end.
- **`testpaths = ["tests"]`**, with `frontend`, `.venv`, `node_modules` etc. excluded via `norecursedirs`.
- A long `addopts` string disables several auto-loaded ROS/launch pytest plugins that would otherwise interfere.

### Per-worker DB isolation

`tests/conftest.py` implements the test-DB strategy. The key invariant: **`JOBPILOT_DATA_DIR` is set before any backend import**, because `backend.database` builds its engine at import time from `settings.jobpilot_data_dir`.

- **One SQLite file per pytest worker.** Under `pytest-xdist -n auto`, each worker (`gw0`, `gw1`, …) gets its own `tempfile.mkdtemp` data dir, keyed off `PYTEST_XDIST_WORKER`; single-process runs fall back to `main`. Workers never share a file.
- **Schema bootstrap once per worker.** A session-scoped autouse fixture (`_bootstrap_test_db`) runs `init_db()` — deliberately using the Alembic `upgrade head` path rather than `Base.metadata.create_all`, so migrations are exercised against every test DB.
- **Per-test wipe.** A function-scoped autouse fixture (`_reset_db_between_tests`) `DELETE`s every table *before* each test (failed rows survive for post-mortem inspection via `sqlite3`). It uses `PRAGMA defer_foreign_keys = ON` so the wipe order isn't load-bearing.
- A dummy `LLM_API_KEY` value is seeded so `Settings()` loads on a fresh checkout or CI machine with no real `.env`.

Shared fixtures: `test_app` (a Starlette `TestClient` over `backend.main:app`) and `test_settings` (a deterministic `Settings` instance).

### Integration / smoke tests

Two custom markers are registered. **`serial`** is for tests that depend on short delays in a page: `tools/check.sh` runs them alone, after the others. **`integration`** is for "real-network integration tests; auto-skip when the endpoint is unreachable."

- `tests/test_local_provider_smoke.py` is marked `integration` **and** `skipif` on a reachability probe (`_endpoint_reachable`, `tests/test_local_provider_smoke.py:35`): it hits a local OpenAI-compatible LLM endpoint and skips cleanly when nothing is listening, so the default suite stays green offline.
- The plain unit-level smoke file `test_gmail_smoke.py` is unmarked and always runs.

### Coverage

`pytest-cov` is configured (`[tool.coverage.run]`) with `source = ["backend"]`, branch coverage on, and `__init__.py` / test files omitted:

```bash
uv run pytest --cov
```

---

## Quality gates

[CONTRIBUTING.md](../CONTRIBUTING.md#quality-gates) lists the gates and the one command to run before a push, `tools/check.sh`.

CI (`.github/workflows/ci.yml`) runs once per change, on the pull request and on `main` after a merge, and cancels a superseded run. Its jobs:

- **Backend tests**: the full suite in shards. `JOBPILOT_TEST_SHARD=i/n` keeps the tests whose id falls in part `i` of `n`, so each test is in exactly one shard. A runner runs one test at a time, because many tests race against short limits. The job builds the frontend, because `tests/test_queue_hotkeys.py` drives the built pages; without `frontend/build` that file is skipped locally.
- **Backend rules and types**: `uv run ruff check .`, `tools/check_tests.py` and `tools/pyright_gate.sh`.
- **Frontend**: `npm run check -- --fail-on-warnings` and `npm run test`.

### Baselines

- **pyright** carries pre-existing type debt. The ceiling is **67 errors / 0 warnings**: 16 in `backend/applier`, and 51 where the strict files call its functions that have no types yet; typing those functions removes both. The strict folders are named in `pyrightconfig.json` (pyright ignores a `[tool.pyright]` block as soon as that file exists). The ceiling is enforced by `tools/pyright_gate.sh` (which parses the pyright summary line and fails only if the counts regress above it). Keep this in sync with [CONTRIBUTING.md](../CONTRIBUTING.md). New errors must be fixed; reducing the count is welcome.
- **svelte-check** is held at **0 errors / 0 warnings** — CI adds `--fail-on-warnings` since `svelte-check` does not fail on warnings by default.

### Linting and tooling

Most of this code is written by a model. Such code drifts towards long functions, loose types, swallowed errors and tests that cannot fail, and a rule that a machine checks holds where a guideline does not ([Simplo](https://masimplo.com/guardrails-beat-guidelines-for-ai-code/), a practitioner's view, not a measurement). The rules below use the tools that were here already; no dependency was added.

| What | Rule | Why, at the source |
|---|---|---|
| Small functions: at most 10 branches, 10 paths, 40 statements | ruff `PLR0912`, `C901`, `PLR0915` | [branches](https://docs.astral.sh/ruff/rules/too-many-branches/), [paths](https://docs.astral.sh/ruff/rules/complex-structure/), [statements](https://docs.astral.sh/ruff/rules/too-many-statements/); ruff's own limits are 12, 10 and 50 |
| No failure that disappears | `BLE001`, `S110`, `S112`, `RUF006` | [blind except](https://docs.astral.sh/ruff/rules/blind-except/), [except-pass](https://docs.astral.sh/ruff/rules/try-except-pass/), [lost task](https://docs.astral.sh/ruff/rules/asyncio-dangling-task/). A catch-all that is right says why: `# noqa: BLE001 - reason` |
| Types, and no `Any` | `ANN`; pyright `strict` | [`Any`](https://docs.astral.sh/ruff/rules/any-type/), [strict](https://github.com/microsoft/pyright/blob/main/docs/configuration.md) |
| No blanket or stale exception to a rule | `PGH003`, `RUF100` | [blanket](https://docs.astral.sh/ruff/rules/blanket-type-ignore/), [stale](https://docs.astral.sh/ruff/rules/unused-noqa/) |
| No dead code in comments, no `print` in the app | `ERA001`, `T20` | [ruff's list](https://docs.astral.sh/ruff/rules/) |
| `pytest.raises` names the error and holds one statement | `PT011`, `PT012`, `PT015`, `PT017` | [too broad](https://docs.astral.sh/ruff/rules/pytest-raises-too-broad/) |
| A test checks something, and replaces at most 10 things | `tools/check_tests.py` | In 86,156 test patches by coding agents, 80 % held a weak check or none ([arXiv 2606.18168](https://arxiv.org/abs/2606.18168)). Ruff has no such rule; the idea is [PBR010](https://boa-restrictor.readthedocs.io/en/latest/features/rules/python/010_mandatory_test_assertion.html), which cannot follow a helper. [falsegreen](https://github.com/vinicq/falsegreen) finds more; it stays out until this one misses something |

Left out: `PLR0911` (returns), because a row of guards that each return is the simple form here.

**The exceptions only get fewer.** Everything is strict except what these lists name: `per-file-ignores` in `pyproject.toml` (all of `backend/applier`, and older scripts and tests), `NOT_YET` in `tools/check_tests.py`, and the files of `backend/` whose first line is `# pyright: basic` (most read `lxml` or an SDK that has no types). Take a file off when you clean it; never add one.

- **Vulture** is used ad hoc for dead-code sweeps (unused functions, unreachable code) at `--min-confidence 80`, paired with ruff `--fix` for unused imports/bindings. It is not wired into CI; run it manually when doing a cleanup pass.

### Commit style

Conventional-Commits — `type(scope): summary`, e.g. `feat(scraping): add batch dry-run preview` or `fix(config): name the setting that is missing`. Run `git log --oneline -20` for the live convention.

---

## Related

- [CONTRIBUTING.md](../CONTRIBUTING.md) — the canonical contributor guide.
- [README.md](../README.md) — project overview, install, and quick start.
- [docs/architecture/](architecture/README.md) — system internals and request lifecycles.
- [docs/api-reference.md](api-reference.md) — REST + WebSocket reference.
- [Module map](reference/generated/module-map.md): every Python file.
- [docs/index.md](index.md) — full documentation index.
