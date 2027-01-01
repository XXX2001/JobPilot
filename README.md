# JobPilot

<!-- Repo slug detected from the git remote (github.com/XXX2001/JobPilot). Update OWNER/REPO if the repository moves. -->
[![CI](https://github.com/XXX2001/JobPilot/actions/workflows/ci.yml/badge.svg)](https://github.com/XXX2001/JobPilot/actions/workflows/ci.yml)

**A self-hostable, provider-agnostic AI assistant for the entire job-application cycle — discover, score, tailor, and apply, all on your own machine.**

JobPilot is a single-user web app that discovers job listings from the sources you enable, scores how well each one fits your profile, tailors your LaTeX CV and cover letter for every match using the AI provider *you* choose (any OpenAI-compatible endpoint, a local model, or Anthropic), and fills application forms. By default you check and send each form; at the level **Send** it sends them itself. Version 1.0.0 ([changes](CHANGELOG.md), [what is proven](docs/status.md)). It runs as one process: a FastAPI backend serves both the REST/WebSocket API and the compiled SvelteKit frontend, backed by a single SQLite database and the Tectonic LaTeX compiler. No authentication layer (so it listens on localhost only), no mandatory cloud. Data leaves your computer only for services you configure: the AI provider(s) for generation and the browser agent (which receive CV, profile and job text), the decision model if you set one (a brief of what you look for, job titles, companies and places, and pictures of a CAPTCHA it tries), the form model you confirm (form pages, stored answers, profile, your CV source when a form asks an open question, and your CV text for the shortlist), the job-search sources you enable, the career sites you apply to, and Gmail if you connect it. Third-party library telemetry (browser-use/PostHog) is forced off at startup.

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

It opens the sign-in pages of Google, LinkedIn, Indeed and Welcome to the Jungle in a plain Chrome
window on JobPilot's profile (close it when you are done), says where a session is present, and prints the profile folder. JobPilot types no password there. With Google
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

- **Form filling** — choose a form model in **Settings, Automation, Form model**: off (default), automatic (your server first, then Claude), local only or Claude only. JobPilot fills the form in its own Chrome. For a form that you started, consent, signatures, sensitive questions, CAPTCHAs and open questions are left to you in the tab. See [applying](docs/applying.md).
- **Levels** — **Off**, **Find**, **Prepare** or **Send** ([what each starts](docs/user-guide.md#3-choose-how-far-jobpilot-goes)). At Send, a form that JobPilot picked ends sent, not sent with a reason, or not confirmed (it may have been sent); nothing of it waits for you.
- **Prepare queue** — JobPilot fills one form at a time, with a pause between forms and within your daily limit. Forms that wait for you get **Sent** or **Not sent**.
- **Shortlist** — with the monitor on, new postings are sorted into apply, maybe and skip against your criteria, with a reason and a quote.
- **Stored answers** — answers you gave once are reused for the same question. A question without one may be answered from your CV, answers and the posting, with a second check ([inferred answers](docs/applying.md#inferred-answers)). Consent and sensitive answers are never stored.
- **First-run onboarding wizard** (`/onboarding`) — guides you through API keys, CV upload, keywords, and your first batch.
- **Discovery monitor** (optional, always on) — polls company boards (Greenhouse, Ashby, SmartRecruiters, Lever) and saved Indeed and LinkedIn searches on a short timer, logged out and with no AI model in the poll. A phone alert through ntfy goes out for a new job that the shortlist marks as apply. See [Getting started with the monitor](docs/getting-started-monitor.md).
- **Job discovery** — a paced search of job boards (LinkedIn, Indeed, Glassdoor, Welcome to the Jungle, Google Jobs), and of the sites you add by their address. Each site is read with a saved map; a model writes a map for a page that none reads. A site that cannot be learnt is searched by a browser agent when you press **Scan for Jobs**.
- **Match scoring** with a curated skill list and no AI model: hard filters (location, excluded keywords and companies), then how many of the posting's skills you have (required skills count more) and whether the title fits. A **"Why this score"** breakdown is on each job's detail page.
- **Fit check** — compares the posting's skills with your CV's using the same skill list, and decides whether a CV even needs tailoring (skipping unnecessary LLM calls).
- **AI CV tailoring** — surgical, safety-gated LaTeX replacements compiled to PDF via Tectonic.
- **AI cover letters** — marker-delimited paragraph editing, viewable and regenerable.
- **Scan for Jobs** starts a search now; the boards are asked a few requests an hour. **Preview today's matches** looks only at your own sites that JobPilot has not learnt, and saves nothing.
- **Apply modes** — **assisted** (fill, you send), **manual** (open the link) and **auto** (off by default; you approve before it sends), driven by an explicit application state machine.
- **CV editor** (`/cv`) and **Letters view** (`/letters`) with one-click regeneration, plus a **template compile-test** button in Settings → You → Profile.
- **Application tracker** (`/tracker`) — opens on the list of sent applications, with a "Not confirmed" group, a status board, CSV export and follow-up reminders.
- **Gmail integration** (optional) — connect a mailbox read-only to surface and classify application-related correspondence, with a phone alert for an interview invitation or offer.
- **LinkedIn and Indeed automation** is a switch of yours, off by default (`./jobpilot start --sites` or Settings, Search, Sites). Both sites prohibit automation. Their public pages are searched signed out. While a site is off, paste the employer's own application link.
- **Provider-agnostic AI** — generation and the browser agent each select a provider independently in `.env`; switch any role without touching code.

Your database stays on your machine. Data leaves your computer for the AI and job-search services you configure, the form model you confirm, the career sites you apply to, Gmail if connected, and your ntfy server if set.

---

## Architecture overview

JobPilot is one FastAPI process. The browser talks to it over REST and a single WebSocket; the backend orchestrates a set of subsystems that share one async SQLite database. Every AI-touching subsystem injects a provider-neutral client from the LLM factory rather than hard-binding to a vendor.

```text
                          ┌──────────────────────────────────────────────┐
                          │           SvelteKit SPA (frontend/)            │
                          │  Today · Jobs · Applications · Documents ·     │
                          │  Settings · Onboarding                         │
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
- **Provider factory.** `make_llm_client` and `make_browser_llm` each read a matching `*_PROVIDER` env var and return a provider-neutral client. Consumers take a Protocol, so the two AI roles — generation, browser agent — can use different providers at once. The form model is chosen in the app. Job scoring uses no model.
- **Persistence.** A single async SQLite database (WAL + enforced foreign keys), migrated by a linear Alembic chain on startup.

For the deep dive, see [Architecture](docs/architecture/README.md) and the per-subsystem docs in [Documentation](#documentation).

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

Gmail, an optional integration, has its own keys — see `.env.example` and the [Configuration reference](docs/configuration.md).

---

## Documentation

Start here for whole-system context, then dive into the subsystem you care about.

- **[Status](docs/status.md)** — what works, what is off, what is not built and what was seen on real sites.
- **[User guide](docs/user-guide.md)** — an end-to-end walkthrough of every feature, from onboarding to Gmail.
- **[Getting started with the monitor](docs/getting-started-monitor.md)** — from a fresh clone to your first job notification: settings, ntfy, the JobPilot Chrome, your skill file, adding sources, troubleshooting, risks.
- **[Optional Docker setup](docs/docker.md)** — Chrome view, writer options, private remote access, security and updates.
- **[Architecture](docs/architecture/README.md)** — system overview, one page per module, and the [encryption key](docs/architecture/security.md#the-encryption-key).
- **[Custom CV templates](docs/custom-templates.md)** — how to bring your own LaTeX CV template.
- **[Contributing](CONTRIBUTING.md)** — dev setup and quality gates.

### Subsystem & reference docs

- [Multi-provider LLM](docs/llm-providers.md) — which model writes, which one fills forms, and how to choose them.
- [Configuration reference](docs/configuration.md) — every setting with its default.
- [Deployment & install](docs/deployment.md) — install scripts and guided installers.
- [Job scraping & sources](docs/scraping.md) — the job boards, and where the details are.
- [Matching & fit scoring](docs/matching.md) — how a job is scored and shortlisted.
- [Auto / assisted / manual apply](docs/applying.md) — Apply modes, the form driver and its form models, the ready check, what is left to you, the prepare queue with its pace, Sent / Not sent, sites, the older fillers, outcomes and the daily limit.
- [CV & cover-letter generation](docs/documents.md) — how the CV and the letter for a job are made.
- [Gmail integration](docs/gmail.md) — reading employers' replies.
- [HTTP & WebSocket API](docs/api-reference.md) — every route and message.
- [Data model & migrations](docs/data-model.md) — the tables and the migrations.
- [Frontend (Svelte)](docs/frontend.md) — the five screens and how they are built.
- [Development & contributing](docs/development.md) — set-up, tests and quality checks.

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
- **Scraping:** monitor adapters over plain HTTP (httpx, no model); a paced search plan that reads pages with saved maps (Scrapling or the signed-in Chrome); a browser-use agent for custom sites that could not be learnt.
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
4. Run your first job-discovery batch (**Scan for Jobs** on the Jobs page)
5. In Settings, give your shortlist criteria and choose a form model

For a full walkthrough of every feature, see the [user guide](docs/user-guide.md).

---

## Discovery monitor (always-on mode)

JobPilot can find jobs in two ways:

- **Search plan**: from the level Find on, and when you click **Scan for Jobs**, JobPilot searches the enabled boards one request at a time, inside a budget for each site. It repeats once a day and, where JobPilot picks the jobs, only when no found job is left.
- **Monitor mode** (new, off by default): JobPilot polls its sources by itself, every minute for company boards and every few minutes for Indeed and LinkedIn searches. It uses plain web requests, logged out, with no AI model. Each new job is scored and shown live on the Today page. The shortlist then judges it, and a suitable one is announced on your phone through [ntfy](https://ntfy.sh).

To turn the monitor on, set `MONITOR_ENABLED=true` (and `NTFY_URL` for phone pushes) in `.env` and restart. Then add sources: import a list of company boards with `scripts/import_watchlist.py`, or add a LinkedIn or Indeed search through the API. You can see and pause each source in **Settings → Search → Monitor**.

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
tools/check.sh                     # Before a push: tests, docs, lint and types of a change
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
DB backup — see [Security → "The encryption key"](docs/architecture/security.md#the-encryption-key)
for how to back it up separately.

</details>

---

## License

MIT -- see [LICENSE](LICENSE)
