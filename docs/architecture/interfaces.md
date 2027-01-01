# Interfaces

**Audience:** anyone who connects something to JobPilot, or who changes what crosses its edge.

This page lists every boundary and the page that owns it. The details are on the owner page.

## HTTP API and WebSocket

The backend serves JSON routes under `/api`, one WebSocket at `/ws` and the built frontend (`backend/api/ws.py#websocket_endpoint`). It also serves the [phone page](phone-handover.md) at `/handover`, with its own access rules. Commands and the WebSocket need a session secret (`backend/api/access.py#AccessBoundary`). Owner: [API](api.md). Access rules: [security](security.md#access-boundary). All routes: [API routes](../reference/generated/api-routes.md). The client side: [frontend](frontend.md).

## Chrome DevTools Protocol

The backend and the launcher talk to the JobPilot Chrome over its loopback debug port (`backend/browser/chrome.py#attach`). The port has no authentication. Owner: [browser profile](browser-profile.md). In the container, the owner sees Chrome through a password-protected view ([runtime](runtime.md#container-optional)).

## Model endpoints

The backend calls up to four model roles: the writing model, the browser-agent model, the form model and the image decision model. Each has its own setting and is reached through the `claude` or `codex` program, an OpenAI-compatible server, the Anthropic API or a decision endpoint, depending on the role (`backend/llm/factory.py#make_llm_client`, `backend/applier/harness/form_config.py#form_models`, `backend/applier/recaptcha_inpage/decisions.py#decide`). Which setting chooses which: [language models](llm.md#which-task-uses-which-model).

Owner: [language models](llm.md). What each receives: [security](security.md#which-service-receives-which-data).

## ntfy

JobPilot posts short texts to the address in `NTFY_URL` (`backend/monitor/notify.py#_send_ntfy`). It reads nothing back through it. Owner: [security](security.md#which-service-receives-which-data). The senders include [job discovery](job-discovery.md#alerts), [Gmail](gmail.md#alerts), the [runtime](runtime.md#systemd-user-service-optional-linux) watchdog, the [prepare queue](prepare-queue-and-autopilot.md), the [form driver](form-driver.md), the [shortlist](matching-and-shortlist.md#the-shortlist) and the [browser sessions](browser-profile.md#sessions).

## Gmail

Two separate paths:

- The Gmail API with the read-only scope. Owner: [Gmail](gmail.md).
- The mailbox in the signed-in JobPilot Chrome, read for account codes and links. Owner: [accounts and mailbox](accounts-and-mailbox.md#the-mailed-code-or-link).

## Job sources and employer sites

The discovery monitor calls public feeds and pages logged out. The page scraper of the batch search may load a sign-in that it saved for another site ([security](security.md#which-service-receives-which-data)). The optional LinkedIn reader and the [signed-in reader of the board search](job-discovery.md#reading-postings-in-the-signed-in-chrome) use the owner's session. Owner: [job discovery](job-discovery.md). Forms are filled on employer and job sites: [form driver](form-driver.md).

## Files

Names only. Other programs, or the owner, may read or write these.

| File or folder | Use | Owner page |
|---|---|---|
| `.env` | settings and secrets; the app writes a generated `CREDENTIAL_KEY` into it | [configuration and database](configuration-and-database.md) |
| the data folder (database, logs, backups, records) | state of the app | [runtime](runtime.md#data-folder) |
| `templates/`, `cvs/`, `letters/`, `attempts/` in the data folder | base documents and generated files | [documents](documents.md#where-files-are-stored) |
| `skills.txt`, `my_skills.txt` in the data folder | skill lists that the owner writes | [matching and shortlist](matching-and-shortlist.md#the-score) |
| the Chrome profile folder | sign-ins and cookies | [browser profile](browser-profile.md) |
| `~/Downloads` | copies of documents in manual mode | [apply engine](apply-engine.md#the-three-modes) |
| CSV export | a download from the API | [API](api.md#route-groups) |

## Command line

| Command | Use |
|---|---|
| `./jobpilot` | start, stop, status, logs, sign-in set-up, service; see [runtime](runtime.md#commands) |
| `start.py` | second, simpler launcher; see [runtime](runtime.md#known-limits) |
| `scripts/backup_db.py` | database backup; see [configuration and database](configuration-and-database.md#backups) |
| `scripts/import_watchlist.py` | add company boards as monitor sources |
| `scripts/download_tectonic.py` | fetch the LaTeX compiler |
| `scripts/migrate_legacy_applied.py` | one-off correction of old application records |
| `scripts/install.sh`, `scripts/setup.sh`, `scripts/install.ps1`, `scripts/setup.ps1` | installation |
| `tools/gen_reference.py`, `tools/check_docs.py` | documentation tools; see [maintenance rules](../CLAUDE.md) |
| `tools/check.sh`, `tools/pick_tests.py`, `tools/pyright_gate.sh` | checks of a change; see [CONTRIBUTING.md](../../CONTRIBUTING.md#quality-gates) |

The `claude`, `codex` and Tectonic programs are called by the backend: [language models](llm.md#the-adapters), [documents](documents.md).
