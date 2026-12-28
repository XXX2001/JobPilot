# JobPilot

<!-- Repo slug detected from the git remote (github.com/XXX2001/JobPilot). Update OWNER/REPO if the repository moves. -->
[![CI](https://github.com/XXX2001/JobPilot/actions/workflows/ci.yml/badge.svg)](https://github.com/XXX2001/JobPilot/actions/workflows/ci.yml)

**A self-hostable, provider-agnostic AI assistant for the entire job-application cycle — discover, score, tailor, and apply, all on your own machine.**

JobPilot is a single-user web app that discovers job listings from the sources you enable, scores how well each one fits your profile, tailors your LaTeX CV and cover letter for every match using the AI provider *you* choose (any OpenAI-compatible endpoint, a local model, or Anthropic), and fills application forms that you check and send yourself. Automatic sending exists and is off by default. It runs as one process: a FastAPI backend serves both the REST/WebSocket API and the compiled SvelteKit frontend, backed by a single SQLite database and the Tectonic LaTeX compiler. No authentication layer (so it listens on localhost only), no mandatory cloud. Data leaves your computer only for services you configure: the AI provider(s) for generation and the browser agent (which receive CV, profile and job text), the form model you confirm (form pages, stored answers, profile, your CV source when a form asks an open question, and your CV text for the shortlist), the job-search sources you enable, the career sites you apply to, and Gmail if you connect it. Third-party library telemetry (browser-use/PostHog) is forced off at startup.

---

## Run it

### Native (default)

On Linux or macOS, complete the [native setup](#native-setup) once, then run from
the repository:

```bash
./jobpilot start
./jobpilot status
./jobpilot logs    # Ctrl-C stops following the log
./jobpilot stop
```

`start` checks for `uv`, Google Chrome, the built frontend, Tectonic and `curl`,
checks the configured port is free, and warns if no writer is configured. It starts
the backend on `127.0.0.1:8000` (or `JOBPILOT_PORT`), waits up to 60 seconds for
`/api/health`, then opens the app in JobPilot's Chrome. Running it again reuses the
backend and Chrome. A port conflict prints a fix; it does not stop another server.

`status` reports backend health, Chrome and login state for each site, and the folder of the Chrome profile. For a
configured decision model at an IP address or `localhost`, it checks TCP
reachability only, not authentication or inference; other hostnames are skipped.
`logs` follows `data/logs/backend.out`. `stop` stops the launcher-owned backend and
leaves Chrome open; use `./jobpilot stop --chrome` to close it too, keeping its
profile and logins.

On the welcome page (`/onboarding`), complete **You**, including your name and
email. Then sign in by hand, once, in JobPilot's own Chrome:

```bash
./jobpilot setup
```

It opens the sign-in pages of Google, LinkedIn, Indeed and Welcome to the Jungle, says where a
session is present, and prints the profile folder. JobPilot types no password there. With Google
signed in, it can use "Sign in with Google" on employers' sites and read the codes they e-mail you.
Keep Chrome Sync off.

Then choose the sites and start. JobPilot remembers both options:

```bash
./jobpilot start --sites linkedin,indeed,wttj            # or: all, none
./jobpilot start --chrome-profile ~/jobpilot-profile     # default: data/jobpilot-chrome
```

**LinkedIn and Indeed prohibit automation and may restrict or close your account.** Settings,
Sites has the same switches. Your everyday Chrome profile is refused.
`./jobpilot start --autopilot` sets `JOBPILOT_AUTOPILOT=true` for that one start. It is off
again after any restart, also the service's own restart after a crash or a new login. Autopilot
switched on in Settings stays on.

On Linux, `./jobpilot install-service` runs JobPilot with your session and checks
every 15 minutes that it works; `./jobpilot uninstall-service` removes it. See
[Service](docs/configuration.md#service).

To run `jobpilot` from any directory, create this symlink from the repository
(ensure `~/.local/bin` exists and is on your `PATH`):

```bash
ln -s "$PWD/jobpilot" ~/.local/bin/jobpilot
```

### Docker (optional)

Use **Docker Engine 28.0.0 or newer**, the **Compose v2 plugin**, and an **amd64
host**. Native arm64 images are unsupported. Older Engines can expose loopback
ports to neighbours on the same network; see [Docker's port-publishing warning](https://docs.docker.com/engine/network/port-publishing/).
Prepare `.env` from `.env.example` and a `data/` directory writable by uid/gid 1000
as described in the [Docker guide](docs/docker.md), then:

```bash
docker compose up -d
```

The app is at **http://127.0.0.1:8000**. The Chrome view is at
**http://127.0.0.1:6080** — open [noVNC](http://127.0.0.1:6080/vnc.html?autoconnect=true)
or choose **Open the Chrome view** in the app. Its password is in
**`data/chrome-view.password` on the Docker host**. Complete **You** and sign in to
Google inside that Chrome view. Data and browser logins persist in
`./data` across container restarts.

Choose a writer:

- **API:** set `LLM_API_KEY` in `.env`, plus the provider/model settings for your
  endpoint. The default image supports API writers.
- **Your Claude Code / Codex logins:** select `LLM_PROVIDER=claude` or
  `LLM_PROVIDER=codex` in `.env`. Remove mounts for unused providers and absent
  optional files from `docker-compose.cli.yml`, then build and start the CLI image:

  ```bash
  docker compose -f docker-compose.yml -f docker-compose.cli.yml build --pull
  docker compose -f docker-compose.yml -f docker-compose.cli.yml up -d
  ```

  This mounts only the selected login files (and optional Codex config) read-only
  and copies them into temporary storage. It **grants the container the powers of
  those accounts**, including making authenticated model requests and using their
  quota. Token refreshes in the container do not update the host files and are lost
  on stop. See [CLI login setup](docs/docker.md#writer-options) before enabling it.

Run `docker compose build --pull` **at least monthly**, and promptly for Chrome
security fixes. Add `--no-cache` to refresh cached Chrome packages, then run
`docker compose up -d --force-recreate`. For the CLI image, use both `-f` arguments
on every build/up command. Chrome does not update inside the read-only image.

Access remote servers **only through an SSH tunnel or private Tailscale access**;
keep the Compose ports on loopback. For SSH, run locally and keep the session open:

```bash
ssh -L 8000:127.0.0.1:8000 -L 6080:127.0.0.1:6080 server
```

Then use the same local app and Chrome URLs. See [remote access](docs/docker.md#remote-access)
for Tailscale and the settings needed when using a private proxy.

### Security

- The app has no authentication. Native listening and Docker's published ports
  use **127.0.0.1 only**; do not expose them publicly.
- Chrome's CDP debug port is **never published** by Compose; CDP (9222) and VNC
  (5900) stay on container loopback.
- noVNC requires the password in `data/chrome-view.password` (mode 600). Classic
  VNC has an **8-character limit** for ASCII passwords (eight bytes); the generated
  password uses eight random ASCII characters. Keep it behind loopback or a tunnel.
- Docker runs **non-root** (uid 1000), with `cap_drop: [ALL]`,
  `no-new-privileges:true`, and a **read-only root filesystem** with writable tmpfs.
- Chrome's sandbox stays **on** with `docker/chrome-seccomp.json`. Startup
  **fails closed if the sandbox cannot start**; it never retries with the sandbox
  disabled. See [Docker security and troubleshooting](docs/docker.md#security).

---

## What it does

- **Form filling** — choose a form model in **Settings, Form model**: off (default), automatic (your server first, then Claude), local only or Claude only. JobPilot fills the form in its own Chrome and leaves the tab open. Consent, signatures, sensitive questions, CAPTCHAs and unanswered questions are left to you. See [applying](docs/applying.md).
- **Prepare queue** — pick several jobs; JobPilot fills them one at a time, with a pause between forms, at most 3 waiting tabs and your daily limit. You send each one and say **Sent** or **Not sent**.
- **Shortlist** — with the monitor on, new postings are sorted into apply, maybe and skip against your criteria, with a reason and a quote.
- **Stored answers** — answers you gave once are reused for the same question. Consent and sensitive answers are never stored.
- **First-run onboarding wizard** (`/onboarding`) — guides you through API keys, CV upload, keywords, and your first batch.
- **Discovery monitor** (optional, always on) — polls company boards (Greenhouse, Ashby, SmartRecruiters, Lever) and saved Indeed and LinkedIn searches on a short timer, logged out and with no AI model in the poll. A phone alert through ntfy goes out for a new job that the shortlist marks as apply. See [Getting started with the monitor](docs/getting-started-monitor.md).
- **Batch job discovery** from API sources (Adzuna) and browser-scraped boards (LinkedIn, Indeed, Glassdoor, Welcome to the Jungle, Google Jobs) plus custom "lab" URLs, via a cheap-first tiered scraper.
- **Match scoring** with a curated skill list and no AI model: hard filters (location, excluded keywords and companies), then how many of the posting's skills you have (required skills count more) and whether the title fits. A **"Why this score"** breakdown is on each job's detail page.
- **Fit check** — compares the posting's skills with your CV's using the same skill list, and decides whether a CV even needs tailoring (skipping unnecessary LLM calls).
- **AI CV tailoring** — surgical, safety-gated LaTeX replacements compiled to PDF via Tectonic.
- **AI cover letters** — marker-delimited paragraph editing, viewable and regenerable.
- **On-demand batch runs** with a **dry-run preview** (scrape + match only, nothing written to the database).
- **Apply modes** — **assisted** (fill, you send), **manual** (open the link) and **auto** (off by default; you approve before it sends), driven by an explicit application state machine.
- **CV editor** (`/cv`) and **Letters view** (`/letters`) with one-click regeneration, plus a **template compile-test** button in Settings → Profile.
- **Application tracker** (`/tracker`) for following each application's status, with CSV export and follow-up reminders.
- **Gmail integration** (optional) — connect a mailbox read-only to surface and classify application-related correspondence, with a phone alert for an interview invitation or offer.
- **LinkedIn and Indeed automation** is a switch of yours, off by default (`./jobpilot start --sites` or Settings, Sites). Both sites prohibit automation. While a site is off, paste the employer's own application link.
- **Provider-agnostic AI** — generation and the browser agent each select a provider independently in `.env`; switch any role without touching code.

Your database stays on your machine. Data leaves your computer for the AI and job-search services you configure, the form model you confirm, the career sites you apply to, Gmail if connected, and your ntfy server if set.

---

## Architecture overview

JobPilot is one FastAPI process. The browser talks to it over REST and a single WebSocket; the backend orchestrates a set of subsystems that share one async SQLite database. Every AI-touching subsystem injects a provider-neutral client from the LLM factory rather than hard-binding to a vendor.

```text
                          ┌──────────────────────────────────────────────┐
                          │           SvelteKit SPA (frontend/)            │
                          │  Today · Queue · Tracker · Inbox · CV ·        │
                          │  Letters · Settings · Analytics · Onboarding   │
                          └───────────────┬───────────────┬──────────────┘
                                REST (apiFetch)        /ws (WebSocket)
                          ┌───────────────┴───────────────┴──────────────┐
                          │        FastAPI app  (backend/main.py)         │
                          │  api/ routers (jobs, queue, today, apps,      │
                          │  documents, settings, analytics, gmail, …)    │
                          │  ConnectionManager · global exception handlers│
                          └───┬───────┬───────┬───────┬───────┬───────┬───┘
                              │       │       │       │       │       │
        ┌──────────┐  ┌───────┴──┐ ┌──┴────┐ ┌┴──────┐ ┌┴─────────┐ ┌┴──────┐ ┌──────────┐
        │ scraping │  │ matching │ │applier│ │ latex │ │scheduler │ │ gmail │ │ analytics│
        │ (sources │  │ (rank +  │ │ (FSM, │ │ (CV / │ │  (Batch  │ │(OAuth,│ │          │
        │  + fit)  │  │  fit)    │ │ apply)│ │letter)│ │ Runner)  │ │ sync) │ │          │
        └────┬─────┘  └────┬─────┘ └───┬───┘ └───┬───┘ └────┬─────┘ └───┬───┘ └────┬─────┘
             │             │           │         │          │           │          │
             └─────────────┴───────────┴────┬────┴──────────┴───────────┴──────────┘
                                            │
                          ┌─────────────────┴──────────────────┐
                          │   LLM provider factory  (backend/llm/factory.py)   │
                          │   make_llm_client · make_browser_llm               │
                          │     → LLMClient / browser-use Chat*                │
                          │   Protocols (base.py) · OpenAI-compat /            │
                          │   Anthropic adapters, chosen per *_PROVIDER env    │
                          └─────────────────┬──────────────────┘
                                            │
                          ┌─────────────────┴──────────────────┐
                          │  SQLite (async aiosqlite, WAL)      │
                          │  backend/database.py + Alembic      │
                          │  jobs · matches · documents · apps  │
                          │  · events · profile · gmail tables  │
                          └────────────────────────────────────┘
```

- **Frontend → API/WS.** The SvelteKit SPA is built to static assets and served by FastAPI itself; it calls REST endpoints through one `apiFetch` helper and subscribes to a typed, discriminated-union WebSocket protocol for live updates (apply progress, sync status, new matches).
- **Subsystems.** `scraping` discovers and dedupes jobs; `monitor` polls the always-on sources and sends notifications; `matching` ranks jobs and computes skill fit; `scheduler`'s `BatchRunner` orchestrates an end-to-end run; `latex` turns a base template plus a posting into a tailored PDF; `applier` drives a Reserved→…→Recording state machine across auto/assisted/manual strategies; `gmail` ingests and classifies correspondence read-only.
- **Provider factory.** `make_llm_client` and `make_browser_llm` each read a matching `*_PROVIDER` env var and return a provider-neutral client. Every consumer (CV editor/modifier, job analyzer, form filler, both appliers, scrapling fetcher, adaptive scraper) injects a Protocol, so the two AI roles — generation, browser agent — can use different providers at once. Job scoring uses no model.
- **Persistence.** A single async SQLite database (WAL + enforced foreign keys), migrated by a linear Alembic chain on startup.

For the deep dive, see [Architecture](docs/architecture.md) and the per-subsystem docs in [Documentation](#documentation).

---

## Native setup

**Prerequisites:** Linux or macOS with Google Chrome, `uv`, Python 3.12, Node.js
20+ and `curl`. Run these once from the repository root; keep your existing `.env`
if you already configured JobPilot.

```bash
uv sync                                         # install Python dependencies
uv run python scripts/download_tectonic.py      # download the Tectonic LaTeX compiler
cd frontend && npm ci && npm run build && cd ..  # build the web interface
cp .env.example .env                            # first install only; configure as below
./jobpilot start                                # opens http://127.0.0.1:8000
```

Keep `JOBPILOT_CHROME_VIEW_URL` empty for native use. The launcher prints the fix
for a missing prerequisite; it does not install dependencies or build the frontend.
For Docker, follow [Docker (optional)](#docker-optional).

### Choosing an AI provider

Generation and the browser agent each pick a provider in `.env`. The default
`LLM_PROVIDER=auto` uses Claude Code on `PATH`, then Codex, then configured API
credentials. Log into your chosen CLI first, or explicitly select a provider below.
With `auto` and no writer available, the app starts with a warning and generation is
unavailable. An explicitly selected writer must have its executable or configuration.

| Provider | What you need | Notes |
| --- | --- | --- |
| **Local / self-hosted** (Ollama, llama.cpp, LM Studio, vLLM) | just an `LLM_BASE_URL` | No cloud key. |
| **Claude Code / Codex** | An installed, logged-in CLI | Set `LLM_PROVIDER=claude` or `codex`; Docker needs the optional CLI image and login mounts. |
| **OpenAI-compatible API** | `OPENAI_API_KEY` (or `LLM_API_KEY`) | Set `LLM_PROVIDER=openai`. Covers both roles — generation and the browser agent. Any OpenAI-compatible endpoint works too: set `LLM_BASE_URL` (e.g. DeepSeek, or any other vendor exposing an OpenAI-compatible endpoint). |
| **Anthropic** | `ANTHROPIC_API_KEY` | Generation only — browser-use ships no Anthropic client, so the browser agent uses an OpenAI-compatible endpoint. |

The **Adzuna** job-search source is optional but recommended (`ADZUNA_APP_ID` / `ADZUNA_APP_KEY`, free at the [Adzuna developer portal](https://developer.adzuna.com/)). Without it, other sources and manual entry still work. Other optional integrations (SerpAPI fallback, Gmail) have their own keys — see `.env.example` and the [Configuration reference](docs/configuration.md).

---

## Documentation

Start here for whole-system context, then dive into the subsystem you care about.

- **[User guide](docs/user-guide.md)** — an end-to-end walkthrough of every feature, from onboarding to Gmail.
- **[Getting started with the monitor](docs/getting-started-monitor.md)** — from a fresh clone to your first job notification: settings, ntfy, the JobPilot Chrome, your skill file, adding sources, troubleshooting, risks.
- **[Optional Docker setup](docs/docker.md)** — Chrome view, writer options, private remote access, security and updates.
- **[Architecture](docs/architecture.md)** — system overview, component diagram, request lifecycles, database schema, and the [credentials & encryption](docs/architecture.md#credentials--encryption) reference.
- **[Custom CV templates](docs/custom-templates.md)** — how to bring your own LaTeX CV template.
- **[Contributing](CONTRIBUTING.md)** — dev setup and quality gates.

### Subsystem & reference docs

- [Multi-provider LLM](docs/llm-providers.md) — Documents JobPilot's provider-agnostic LLM layer: the LLMClient Protocol and neutral exceptions in backend/llm/base.py, the two factory functions (make_llm_client / make_browser_llm) in backend/llm/factory.py, the CLI, OpenAI-compatible and Anthropic adapters, and the separate form model. It explains how each of the two roles (generation, browser agent) selects a provider via its *_PROVIDER env var, shows that all consumers (cv_editor, cv_modifier, job_analyzer, form_filler, both appliers, scrapling_fetcher, adaptive_scraper) inject a Protocol rather than hard-binding to a vendor, and covers provider-aware startup validation (Settings.validate_runtime_config). Includes a provider×role support matrix noting browser-use ships no ChatAnthropic.
- [Configuration reference](docs/configuration.md) — Provider, browser, server and integration settings. For Docker's generated credential-key persistence and current writer setup, see [Optional Docker setup](docs/docker.md).
- [Deployment & install](docs/deployment.md) — Interactive setup scripts and guided installers. Use [Run it](#run-it) and [Optional Docker setup](docs/docker.md) for the current launcher, Compose requirements and security settings.
- [Job scraping & sources](docs/scraping.md) — Documents JobPilot's scraping subsystem in backend/scraping/. The ScrapingOrchestrator runs a 3-phase batch pipeline (Phase 1 Adzuna API parallel, Phase 2 browser sources sequential with human-like delay, Phase 3 lab URLs parallel) then date-filters and dedupes. Phase 2 uses a cheap-first tiered strategy: Tier 1 ScraplingFetcher does an HTTP fetch (one plain request; a refusal stops the source) plus a single LLM extraction call over cleaned-and-truncated HTML, falling back to Tier 2 AdaptiveScraper (a browser-use Agent, max_steps capped, 2 retries) for the five TIER1_SITES or any site Tier 1 can't handle. Both tiers are now provider-agnostic via backend/llm/factory.py (make_llm_client for Tier 1, make_browser_llm for Tier 2), and Tier 1 is gated by the SCRAPLING_ENABLED flag wired in main.py. Supporting pieces cover BrowserSessionManager (persistent per-site login state + manual/auto login), JobDeduplicator (md5 of normalized company|title|location), in-memory SourceHealthTracker (ok/empty/error → healthy/degraded/down pills), shared json_utils parsing/sanitization, and site_prompts (prompts, selectors, domain maps, SITE_CONFIGS).
- [Matching & fit scoring](docs/matching.md) — Documents backend/matching/: two scoring layers in JobPilot. JobMatcher (matcher.py) produces a 0-100 heuristic relevance score from JobDetails + JobFilters (keyword/location/experience/salary/recency weights, exclusion knockouts) to rank scraped jobs. The fit layer reads the CV's skills from a curated gazetteer (cv_parser.py, context-tagged SkillEntry) and the posting's skills with a criticality each (job_skills.py), then FitEngine.assess (fit_engine.py) turns their criticality-weighted coverage into a FitAssessment (severity, simulated ATS score, should_modify, gaps) with no model call. Covers the end-to-end scheduler orchestration in batch_runner.py.
- [Auto / assisted / manual apply](docs/applying.md) — Apply modes, the form driver and its form models, the ready check, what is left to you, the prepare queue with its pace, Sent / Not sent, sites, the older fillers, outcomes and the daily limit.
- [CV & cover-letter generation](docs/documents.md) — Documents JobPilot's LLM document pipeline that turns a base LaTeX CV or cover-letter template plus a job posting into a tailored, Tectonic-compiled PDF. Covers the two pipelines in backend/latex/pipeline.py — CVPipeline (JobAnalyzer to CVModifier to CVApplicator, with an assessment-driven fast path and JobContext caching) and LetterPipeline (CVEditor to LaTeXInjector via JOBPILOT markers) — the structured-output validators, prompt design (prefix caching and injection defense), graceful degradation to the base document on LLM failure, Tectonic compilation with TECTONIC_TIMEOUT_SECONDS, and template resolution for bringing your own custom templates.
- [Gmail integration](docs/gmail.md) — Documents JobPilot's Phase 1 Gmail integration: the read-only OAuth flow (start/callback/disconnect with an HMAC-signed CSRF state keyed on CREDENTIAL_KEY), Fernet-encrypted refresh-token storage in the GmailCredential model, the in-memory GmailTokenManager access-token cache, the GmailSyncWorker (history_id-driven backfill vs delta sync with per-account locking and unique-constraint dedup), the deterministic heuristic classifier (noise/rejection/offer/interview_invite/ats_ack/unknown with domain-only ATS vendor matching), and the APScheduler poll cron (_run_gmail_poll) wired in main.py's lifespan. Covers all GMAIL_* settings and the HTTP API surface with real file:line citations.
- [HTTP & WebSocket API](docs/api-reference.md) — Reference for JobPilot's FastAPI HTTP surface and WebSocket protocol, derived from backend/api/ and backend/main.py. Enumerates all 11 router modules (jobs, queue, today, applications + applications_export, documents, settings, analytics, gmail_auth, gmail, correspondence) with per-module endpoint tables (method, path, response model, purpose), documents the minimal DI model (deps.py DBSession + app.state singletons read off request.app.state), the inline /api/health HealthOut schema with its 503-on-DB-failure behavior, the global exception handlers, and the /ws protocol (ConnectionManager dispatch, resume replay, and the full WSMessage server→client and ClientMessage client→server discriminated-union message types from ws_models.py).
- [Data model & migrations](docs/data-model.md) — Documents JobPilot's persistence layer: the SQLAlchemy 2.0 entities under backend/models/ (jobs, job_matches, tailored_documents, applications, application_events, user_profile/search_settings, gmail_credentials/messages/correspondence, site_credentials, browser_sessions, stored answers, the prepare queue and the form model setting), their foreign keys and CASCADE/SET-NULL semantics, plus CHECK enums, unique natural keys, and covering indexes. Covers backend/database.py (async aiosqlite engine, WAL + foreign_keys PRAGMAs, AsyncSessionLocal, and init_db running alembic upgrade head with a three-case legacy-stamp reconciliation) and the linear Alembic chain ending at n01_form_model_shortlist. Notes SQLite is the only runtime database and that Postgres exists solely as a commented-out future path in docker-compose.yml.
- [Frontend (Svelte)](docs/frontend.md) — Documents JobPilot's frontend/ SvelteKit 2 + Svelte 5 SPA: how it's built (npm ci && npm run build with adapter-static into frontend/build/) and served by FastAPI via the SPAStaticFiles mount in backend/main.py, the file-based routes (Today, Queue, Tracker, Inbox, CV, Letters, Settings, Analytics, Onboarding, jobs/[id]), the layout shell and key components, how it talks to the backend over REST (the single apiFetch helper) and the /ws WebSocket (singleton store with jittered reconnect and a typed discriminated-union protocol mirrored from backend/api/ws_models.py), and the four-step first-run onboarding wizard with its sessionStorage-guarded redirect gate.
- [Development & contributing](docs/development.md) — Developer workflow guide for JobPilot: top-level repo layout (backend/, frontend/, tests/, alembic/, scripts/, docs/), local setup via uv sync + download_tectonic + npm build, and running the app through start.py. Documents the pytest suite (asyncio_mode=auto, conftest.py per-worker SQLite isolation keyed off PYTEST_XDIST_WORKER, the integration marker with auto-skip smoke tests), the quality gates and baselines (pytest, pyright 19/8 ceiling, ruff, svelte-check 0/0, vitest) enforced by .github/workflows/ci.yml, and quality tooling (ruff E/F/I, ad-hoc vulture, the .codegraph index, the local pre-commit credential guard). Links CONTRIBUTING.md and the other docs.

---

## Project layout

```text
backend/
  api/         FastAPI routers, dependency injection, WebSocket (ConnectionManager + ws_models)
  applier/     Application engine: apply strategies, form driver (harness/), prepare queue, stored answers, daily-limit guard, recorder
  browser/     The JobPilot Chrome: one dedicated Chrome profile, attached to over CDP
  gmail/       Read-only Gmail OAuth, sync worker, heuristic classifier
  latex/       CV & cover-letter pipelines → Tectonic-compiled PDFs
  llm/         Provider-agnostic LLM layer: base Protocols, factory, OpenAI-compat/Anthropic adapters
  matching/    Gazetteer scoring + fit assessment (skills.txt, scorer, CVParser, FitEngine)
  models/      SQLAlchemy 2.0 entities
  monitor/     Discovery monitor: poller, job store, shortlist, ntfy/WebSocket notifications, LinkedIn page reader
  scheduler/   BatchRunner — on-demand end-to-end batch pipeline
  scraping/    Job sources: monitor adapters (sources/), batch orchestrator, tiered scraper, session manager, dedup
  config.py    Settings + provider-aware startup validation
  database.py  Async aiosqlite engine, WAL/FK PRAGMAs, init_db → alembic upgrade head
  main.py      App factory, lifespan singletons, static SPA mount, health, exception handlers
frontend/      SvelteKit 2 + Svelte 5 SPA (built to static assets, served by FastAPI)
alembic/       Migration chain
scripts/       setup.{sh,ps1}, install.{sh,ps1}, download_tectonic.py, backup_db.py, utilities
tests/         pytest suite (per-worker SQLite isolation)
docs/          Architecture, subsystem, and reference docs
data/          Your data — SQLite DB, logs, templates, sessions (ignored by Git)
bin/           Downloaded tools, e.g. Tectonic (ignored by Git)
jobpilot       Native start / stop / status / logs launcher
start.py       Legacy foreground launcher
```

---

## Tech stack

- **Backend:** Python 3.12, FastAPI, SQLAlchemy 2.0 (async) + aiosqlite, Alembic, APScheduler, Pydantic v2.
- **Frontend:** SvelteKit 2 + Svelte 5, `adapter-static`, TypeScript, Vite.
- **AI:** provider-agnostic via `backend/llm/` — any OpenAI-compatible endpoint (incl. DeepSeek, Ollama, LM Studio, vLLM) and Anthropic; browser automation via `browser-use` + Playwright/Chromium.
- **Documents:** LaTeX compiled to PDF by Tectonic.
- **Scraping:** monitor adapters over plain HTTP (httpx, no model); batch mode uses Scrapling (Tier 1 HTTP fetch) + browser-use agent (Tier 2), Adzuna API, optional SerpAPI.
- **Notifications:** ntfy (optional) and the app's WebSocket.
- **Runtime:** FastAPI, SQLite (WAL), native launcher; optional multi-stage Docker image with supervised Chrome and Compose v2.

---

## Alternative install (guided installer scripts)

The repository also ships convenience installer scripts that bundle dependency setup (install `uv` + Python, build the frontend, download Tectonic, create `.env`, and add a desktop shortcut). They are optional; [Run it](#run-it) describes the current launch paths. See [Deployment & install](docs/deployment.md) for the installer breakdown.

<details>
<summary><strong>Linux / macOS</strong></summary>

```bash
bash scripts/install.sh
```

On macOS, if a security warning about Tectonic appears, run once: `xattr -d com.apple.quarantine ./bin/tectonic`.

</details>

<details>
<summary><strong>Windows</strong></summary>

```powershell
.\scripts\install.ps1
```

If PowerShell blocks the script, run `Set-ExecutionPolicy -Scope Process Bypass` first.

</details>

---

## First-time setup (inside the app)

1. Open the welcome page (`/onboarding`), complete **You**, and sign in to Google in JobPilot's Chrome (through the Chrome view in Docker).
2. Upload your CV template (a `.tex` file)
3. Set your job search preferences (location, keywords, etc.)
4. Run your first job-discovery batch (**Scan for Jobs** on the Queue page)
5. In Settings, give your shortlist criteria and choose a form model

For a full walkthrough of every feature, see the [user guide](docs/user-guide.md).

---

## Discovery monitor (always-on mode)

JobPilot can find jobs in two ways:

- **Batch mode** (the original way): you click **Scan for Jobs**, JobPilot scrapes the enabled boards once, partly with an AI model, and fills the queue.
- **Monitor mode** (new, off by default): JobPilot polls its sources by itself, every minute for company boards and every few minutes for Indeed and LinkedIn searches. It uses plain web requests, logged out, with no AI model. Each new job is scored and shown live on the Today page. The shortlist then judges it, and a suitable one is announced on your phone through [ntfy](https://ntfy.sh).

To turn the monitor on, set `MONITOR_ENABLED=true` (and `NTFY_URL` for phone pushes) in `.env` and restart. Then add sources: import a list of company boards with `scripts/import_watchlist.py`, or add a LinkedIn or Indeed search through the API. You can see and pause each source in **Settings → Monitor**.

LinkedIn searches are polled logged out and give job titles only. Reading the full LinkedIn job page in your own session is off by default: it needs `LINKEDIN_READER_ENABLED=true` and LinkedIn switched on.

The step-by-step guide, including the risks of automated access to LinkedIn, is **[Getting started with the monitor](docs/getting-started-monitor.md)**.

---

## Troubleshooting

### "Invalid LLM provider configuration" on startup

The app validates that your chosen provider has the credentials it needs and refuses to boot otherwise — the log lists exactly what's missing. Re-run `scripts/setup.sh` / `scripts/setup.ps1`, or fix the named keys in `.env` (see `.env.example` and the [Configuration reference](docs/configuration.md)).

### "docker: 'compose' is not a docker command"

Install the Docker Compose v2 plugin and use Docker Engine 28.0.0 or newer, as
required by [Docker (optional)](#docker-optional). The CLI credential mounts use
Compose v2 features; the legacy `docker-compose` v1 binary is unsupported.

### Docker can't reach my local model (Ollama / llama.cpp / LM Studio)

Inside a container, `localhost` is the container itself. Point `LLM_BASE_URL` (and `BROWSER_LLM_BASE_URL`) at `http://host.docker.internal:<port>/v1`. `docker-compose.yml` already maps `host.docker.internal`. If the model runs on another machine, use that machine's name or address, e.g. `http://<your-server>:8080/v1`.

### Stored credentials stop working after a Docker restart

Keep the same `CREDENTIAL_KEY` in `.env`, or, when it is empty, preserve the
generated `data/credential.key` alongside the database. Docker startup saves this
key with mode 600 and stops if an existing key is invalid or unreadable. After a
restore, check that `data/` is writable by uid 1000. See [Docker storage](docs/docker.md#storage-and-backups).

### "Node not found"

Make sure Node.js 20+ is installed and that its installer added it to your system PATH. Close and reopen your terminal after installing, then run the installer again. (Python is installed automatically by the installer -- you do not need to install it yourself.)

### The installer finished but something seems wrong

The installer is safe to run again -- it will skip anything already set up and only fix what is missing.

### macOS blocks Tectonic (security warning)

Run this command once from the project folder:

```bash
xattr -d com.apple.quarantine ./bin/tectonic
```

### Windows blocks the PowerShell script

Run this before the installer:

```powershell
Set-ExecutionPolicy -Scope Process Bypass
```

### PDF generation is not working

The PDF engine (Tectonic) may not have downloaded correctly. Re-run the installer, or visit [tectonic-typesetting.github.io](https://tectonic-typesetting.github.io/) to install it manually.

### The web interface does not load

Make sure the frontend was built. Run these two commands from the project folder:

```bash
npm install --prefix frontend
npm run build --prefix frontend
```

Then restart JobPilot.

### The app starts but nothing works properly

- Check that your `.env` file has valid API keys (no extra spaces around the `=` sign)
- Check that your CV template file exists and is accessible
- Try stopping and restarting the app

---

## Advanced configuration

The settings below are the most common; the [Configuration reference](docs/configuration.md) documents every key (env-var name, default, required-vs-optional) including both LLM roles and the monitor settings.

<details>
<summary><strong>Common .env settings</strong></summary>

```dotenv
# Required API keys
# Your LLM provider key. Use OPENAI_API_KEY / ANTHROPIC_API_KEY for those
# providers, or LLM_API_KEY generically. For a local/self-hosted model set
# LLM_BASE_URL instead (e.g. http://localhost:11434/v1) and no key is needed.
LLM_API_KEY=your_llm_api_key
ADZUNA_APP_ID=your_adzuna_app_id
ADZUNA_APP_KEY=your_adzuna_app_key

# Credential encryption (the installer generates this for you)
CREDENTIAL_KEY=

# App settings (defaults work for most users)
JOBPILOT_HOST=127.0.0.1
JOBPILOT_PORT=8000
JOBPILOT_LOG_LEVEL=info
JOBPILOT_DATA_DIR=./data
JOBPILOT_SCRAPER_HEADLESS=true
# Comma-separated CORS allow-list. Set this if you serve the UI from a host
# other than the local dev defaults (e.g. behind a reverse proxy).
JOBPILOT_ALLOWED_ORIGINS=http://localhost:5173,http://127.0.0.1:5173,http://localhost:8000,http://127.0.0.1:8000

# AI model settings (optional — sensible defaults per provider)
LLM_MODEL=
LLM_TIMEOUT_SECONDS=180

# Feature flags
SCRAPLING_ENABLED=true
APPLY_TIER1_ENABLED=true

# Discovery monitor (off by default; see docs/getting-started-monitor.md)
MONITOR_ENABLED=false
NTFY_URL=
```

</details>

<details>
<summary><strong>Platform support</strong></summary>

| Platform | Status | Notes |
| --- | --- | --- |
| Linux | Fully supported | Primary development platform |
| macOS | Supported | Tectonic may need a one-time security approval |
| Windows | Supported | PowerShell execution policy may need adjustment |

</details>

<details>
<summary><strong>Development commands</strong></summary>

```bash
uv run pytest tests/ -q            # Run tests
uv run pyright backend/            # Type-check the backend
uv run ruff check backend/ tests/  # Lint the backend
npm run check --prefix frontend    # Check the frontend
npm run build --prefix frontend    # Rebuild the frontend
```

See [Development & contributing](docs/development.md) for the full workflow and quality gates.

</details>

<details>
<summary><strong>Backup & restore</strong></summary>

JobPilot keeps everything in a single SQLite database at
`data/jobpilot.db`. To take a hot, online snapshot while the app is
running:

```bash
uv run python scripts/backup_db.py
# → /…/data/backups/jobpilot-20260524T143000Z.db
```

The script uses SQLite's `VACUUM INTO` so it is safe to run while the
server is live (no shutdown required). By default the snapshot lands in
`data/backups/`; override with `--out /elsewhere` if you prefer.

To restore: stop the app, replace `data/jobpilot.db` with the snapshot
(and delete any `jobpilot.db-wal` / `jobpilot.db-shm` siblings), then
restart.

Your encryption key (`CREDENTIAL_KEY` in `.env`) is **not** part of the
DB backup — see [`docs/architecture.md` → "Credentials & encryption"](docs/architecture.md#credentials--encryption)
for how to back it up separately.

</details>

---

## License

MIT -- see [LICENSE](LICENSE)
