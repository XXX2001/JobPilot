# Contributing to JobPilot

Thanks for working on JobPilot. This guide covers the development setup, the quality gates every change must pass, the baselines to respect, and the conventions we follow.

JobPilot is a single-user, self-hosted app: a FastAPI backend (Python 3.12) that also serves a compiled SvelteKit frontend (Node 20), backed by SQLite and the Tectonic LaTeX compiler. Read [docs/direction.md](docs/direction.md) first, then the [system overview](docs/architecture/README.md).

---

## Development setup

You need **Python 3.12**, **Node.js 20**, and [`uv`](https://docs.astral.sh/uv/).

```bash
# Backend dependencies (creates the virtualenv from pyproject.toml + uv.lock)
uv sync

# Tectonic LaTeX compiler (CV/letter PDF generation)
uv run python scripts/download_tectonic.py

# Frontend dependencies + build
cd frontend && npm ci && npm run build && cd ..

# Environment
cp .env.example .env   # then fill in your LLM key, if you use one
```

Run the app locally with `uv run python start.py` (serves the built frontend at http://localhost:8000), or develop the frontend with hot reload via `cd frontend && npm run dev` (set `VITE_API_BASE_URL=http://localhost:8000`; the dev server has no proxy).

---

## Quality gates

**Before a push, run one command:**

```bash
tools/check.sh
```

It takes about three minutes. It compares your files with `origin/main` and runs the changed test files, then the test files that name the changed modules. It starts no more tests after a minute and a half and prints how many it leaves to CI. It also runs the documentation checks, the pyright gate, `ruff` and `tools/check_tests.py`, which must find nothing in the whole repository. Set `JOBPILOT_CHECK_HOST` to an ssh host that has `uv` to run it there with 8 workers instead of 2 here; the options are at the top of the script. Do not run the full suite by hand: CI does it.

CI (`.github/workflows/ci.yml`) runs once per change: on the pull request, and on `main` after a merge. A new push cancels the run before it. Every gate below must be green before a merge.

| Gate | Command | Requirement |
| --- | --- | --- |
| Backend tests | `uv run pytest` | Green; CI splits it in shards |
| Backend rules | `uv run ruff check . && uv run python tools/check_tests.py` | **0 findings** ([the rules](docs/development.md#linting-and-tooling)) |
| Backend types | `bash tools/pyright_gate.sh` | At or below the baseline ceiling (see below) |
| Frontend types/lint | `cd frontend && npm run check -- --fail-on-warnings` | **0 errors / 0 warnings** |
| Frontend tests | `cd frontend && npm run test` | Green (vitest) |

`tools/check.sh` does not check the frontend: when you change it, run the last two commands.

Mark a test `@pytest.mark.serial` only when it depends on a delay of a fraction of a second in a page and fails beside other tests. `tools/check.sh` then runs it alone, after the others. CI runs one test at a time on each runner.

### Baselines to respect

- **`pyright backend/`** carries pre-existing type debt. The documented ceiling is **28 errors / 0 warnings**, mostly where strict files call functions of `backend/applier` that have no types yet (enforced by `tools/pyright_gate.sh`, in CI and in `tools/check.sh` — keep the numbers in sync). Pre-existing debt does not block you, but do **not** push the counts above this ceiling — new type errors must be fixed before merge. If you reduce the count, that's welcome; lowering the ceiling is its own change.
- **`svelte-check` (`npm run check`)** is held at **0 errors / 0 warnings**. The frontend has no slack here: any new error or warning fails the gate.

---

## Commit message style

Look at the recent history for the exact convention:

```bash
git log --oneline -20
```

Commits use **Conventional-Commits-style prefixes**, for example:

- `feat(onboarding): add /onboarding first-run stepper with redirect gate`
- `fix(scraping): add missing SERPAPI_KEY to .env.example`
- `refactor(settings): split the Settings page into per-tab components`
- `docs(api): document the WebSocket protocol`

Format: `type(scope): short imperative summary`. Common types are `feat`, `fix`, `refactor`, `docs`, `ci`. The scope is a feature area (e.g. `onboarding`, `applier`, `scraping`). Keep the summary concise and in the imperative mood.

---

## Documentation

- End-user docs: [docs/user-guide.md](docs/user-guide.md).
- System internals: [docs/architecture/](docs/architecture/README.md).
- Keep docs accurate — only document features that actually exist (verify against routes/endpoints).
