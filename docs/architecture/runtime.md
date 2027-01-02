# Runtime: start, stop and supervision

**Audience:** anyone who changes how JobPilot starts, stops or restarts, or who debugs a start that fails.

This page describes the launcher, the backend startup and shutdown, the background jobs, the data folder, the optional systemd service and the optional container. Read it before you change `jobpilot`, `scripts/launcher/` or the lifespan in `backend/main.py`.

## What it is

The runtime starts one FastAPI process (the backend) on the loopback address and shows the app in the JobPilot Chrome. The native way is the `./jobpilot` command. The optional ways are a systemd user service and a Docker container. The launcher never stops a process only because it holds the port. It does not build the frontend; it checks that the build exists. It starts the backend with `uv run`, which brings the Python environment up to date.

## What lives where

| File | What it holds | The rule it must keep |
|---|---|---|
| `jobpilot` | Bash entry point. Resolves symlinks, checks the command words, removes `PYTHONPATH`, runs the Python controller | Unknown commands do not reach Python |
| `scripts/launcher/main.py` | Commands, start options, start and stop logic, status | One launcher at a time (advisory lock) |
| `scripts/launcher/processes.py` | Process identity and signalling | Signal only a process that matches the stored record |
| `scripts/launcher/service.py` | systemd user units, install and uninstall | Touch only the unit that belongs to this folder |
| `scripts/launcher/check_alive.py` | Watchdog run by a timer | Does not import the backend |
| `backend/main.py` | App object, lifespan, scheduler, health route, error handlers, static frontend | A failed migration or object build stops the start |
| `start.py` | Second, simpler launcher (no `./jobpilot`) | See Known limits |
| `Dockerfile`, `docker-compose.yml`, `docker-compose.cli.yml`, `docker/supervisor.py`, `docker/entrypoint.sh` | Container build and supervision | Ports are published on loopback only |

## How it works

### Commands

`scripts/launcher/main.py#main` sets `umask 077`, so files that the launcher and the backend it starts create are private to the user. The commands are `setup`, `start`, `stop [--chrome]`, `status`, `logs`, `help`, `install-service` and `uninstall-service`. There is also an internal `serve`, used by the service unit; `jobpilot` refuses it from the command line.

| Start option | Commands | Remembered |
|---|---|---|
| `--chrome-profile PATH` | `start`, `setup` | Yes, for every later command (`backend/browser/choices.py#remember_profile`) |
| `--sites LIST` | `start`, `setup` | Yes; Settings has the same switches (`backend/browser/choices.py#remember_sites`) |
| `--autopilot` | `start` | No. It sets `JOBPILOT_AUTOPILOT` for this start only. After any restart, also the service's own restart after a crash, it is off; the level chosen in Settings stays |

`scripts/launcher/main.py#remember_options` checks every option before it writes the first one. It refuses a new profile while the backend or the JobPilot Chrome runs, and `--autopilot` while the backend runs. A relative `--chrome-profile` path is read from the folder you are in.

### A start, end to end

1. `jobpilot` calls `scripts/launcher/main.py#main`.
2. The controller takes an exclusive `flock` on the launcher lock file in the data folder. A second start waits.
3. If an owned backend already runs, the launcher only opens the app (`scripts/launcher/main.py#start`).
4. `scripts/launcher/main.py#check_prerequisites` needs Google Chrome, the frontend build, Tectonic and `curl`. A missing writing model only warns.
5. `scripts/launcher/main.py#check_port` binds the port on `127.0.0.1`. A busy port stops the start.
6. The launcher rotates `backend.out` at 5 MB (`scripts/launcher/main.py#rotate_log`) and runs `uv run uvicorn backend.main:app --host 127.0.0.1 --port <port>` in its own session.
7. It finds the uvicorn child and writes the PID file with its PID, start time, command, folder and port (`scripts/launcher/main.py#write_record`).
8. It polls `/api/health` for up to 60 s and requires the log line "Application startup complete", so that another server on the port is not accepted.
9. `scripts/launcher/main.py#show_app` opens or focuses the app tab (see [browser-profile.md](browser-profile.md)) and prints the URL.

On any failure or interrupt before step 9 completes, `scripts/launcher/processes.py#cancel_launch` stops the launch and the PID file is removed.

```mermaid
flowchart TD
    A[./jobpilot start] --> B{owned backend running?}
    B -- yes --> S[show app]
    B -- no --> C{service installed for this folder?}
    C -- yes --> D[check prerequisites and port, sync dependencies, systemctl start, wait for health] --> S
    C -- no --> E[check prerequisites and port] --> F[uv run uvicorn] --> G[wait for health] --> S
```

### Process identity

A backend is "owned" when the stored record matches the live process in PID, start time, full command and folder (`scripts/launcher/processes.py#owned`). Linux reads `/proc`; macOS reads `ps`. `scripts/launcher/processes.py#signal_owned` pins the process with a pidfd where the system has one, then checks the identity again.

### Stop

`scripts/launcher/main.py#stop` goes through systemd when the service is installed for this folder. Otherwise it sends `SIGTERM`, waits 10 s, then sends `SIGKILL` (`scripts/launcher/processes.py#stop_owned`). The JobPilot Chrome keeps running. `--chrome` also closes it through the Chrome DevTools Protocol (CDP) and waits until it is gone.

### Backend startup

`backend/main.py#lifespan` runs these steps in order.

| Step | On failure |
|---|---|
| JSON logging (`backend/logging_config.py#configure_logging`) | A log file that cannot be opened gives a warning |
| Create the data sub-folders | Startup fails |
| Database migrations and default job sources (`backend/database.py#init_db`) | A migration failure stops the start |
| Rescore stale matches (`backend/monitor/poller.py#rescore_stale`) | Logged, start goes on |
| Settle reservations and preparations left by a crash (`backend/applier/recorder.py#sweep_stale_pending`, `backend/applier/prepare.py#mark_interrupted`) | Startup fails |
| Check the writing model settings (`backend/config.py#Settings.validate_runtime_config`) | Startup fails |
| Build the long-lived objects, store them on `app.state`, resume document operations (`backend/latex/regeneration.py#resume_pending`) | Startup fails |
| Scan for overdue follow-ups (`backend/applier/follow_up.py#scan_overdue`) | Warning |
| Add the periodic jobs and start the scheduler (`backend/main.py#_start_scheduler`) | Startup fails |

Without a writing model the app starts with a stand-in client that fails each generation (`backend/llm/factory.py#NoWriter`). The session secret is created earlier, when the module is imported (see [security.md](security.md)).

### Background jobs

One `AsyncIOScheduler` (from the APScheduler library) runs interval jobs inside the backend process (`backend/main.py#lifespan`). The list of jobs, their intervals and when each is registered is in [batch search and scheduler](batch-scheduler.md#scheduled-jobs).

### Shutdown

After the `yield` in the lifespan, the backend cancels running document operations (`backend/latex/regeneration.py#cancel_all`). They stay marked running and resume at the next start. Then it shuts the scheduler down without waiting. The lifespan does not close the JobPilot Chrome.

### Data folder

The folder is `JOBPILOT_DATA_DIR` (default: the data folder in the project root). The launcher and watchdog files (`backend.out`, `jobpilot.pid`, `.launcher.lock`, `.autopilot-once`, `alive.json`) are always in the data folder in the project root (`scripts/launcher/main.py#DATA`, `scripts/launcher/check_alive.py#main`). Names only:

```text
jobpilot.db (and -wal, -shm)   database
backups/                       written by the backup script
logs/jobpilot.log              JSON log, rotated
logs/backend.out, .out.1       launcher log of the backend output
jobpilot.pid                   launcher process record
.launcher.lock, .autopilot-once
alive.json                     watchdog "already alerted" state
.session_secret                local session secret
choices.json, choices.old.json remembered profile, sites, paused sites, phone page
jobpilot-chrome/               Chrome profile
jobpilot-chrome.chrome.log, .jobpilot-chrome.start
cvs/  letters/  templates/     documents
attempts/                      frozen copies of documents used in applications
my_skills.txt, skills.txt      optional, you write them
title_brief.json               the title gate's brief of your search
site_maps.json                 how to read the results pages of a job board
usage/                         one line per model call: numbers and labels only
browser_profiles/  browser_sessions/   per-site browser profiles and saved sessions
chrome-view.password, credential.key, desktop.lock   container only
```

### systemd user service (optional, Linux)

`scripts/launcher/service.py#install` writes three units to your user unit folder, prints them, enables them and restarts the timer. It restores the old files if a step fails.

| Unit | Job |
|---|---|
| `jobpilot.service` | Runs `scripts/launcher/main.py` with `serve`, which replaces itself with uvicorn (`scripts/launcher/main.py#serve`). Restarts on failure. `KillMode=process` leaves Chrome alive; `OOMPolicy=continue` |
| `jobpilot-check.service` | Runs `scripts/launcher/check_alive.py` once |
| `jobpilot-check.timer` | Runs the check 5 min after activation, then every 15 min |

The service starts with the graphical session, so it runs while you are logged in. The port is written into the unit; after a port change, install again (`scripts/launcher/service.py#installed_port`). `scripts/launcher/service.py#uninstall` stops and removes the units. `./jobpilot start --autopilot` reaches the service through a short-lived file that expires after 30 s (`scripts/launcher/main.py#autopilot_asked`).

The watchdog (`scripts/launcher/check_alive.py#run`) alerts through `NTFY_URL` when the app does not answer, cannot read its database, or, with the monitor on, has had no successful poll yet or none for 3 hours. It waits 10 minutes and looks again before the alert. It sends one alert, no further one while a problem lasts, and one message when the app is well again.

### Container (optional)

`Dockerfile` builds the Python environment, the frontend, Tectonic and Google Chrome (amd64 only), and runs as a non-root user. `docker/entrypoint.sh` warns about an old Chrome build. `docker/supervisor.py#main` then starts, in order, a virtual display, Chrome, a password-protected VNC server, noVNC and uvicorn. If one child exits, the supervisor stops all of them.

`docker-compose.yml` sets a read-only root file system, drops all capabilities, uses a seccomp profile, publishes ports 8000 and 6080 on `127.0.0.1`, mounts the data folder and restarts unless stopped. `docker-compose.cli.yml` adds the Claude and Codex command line tools and mounts their login files read-only. Details: [docker.md](../docker.md).

## Interfaces

Offers `/api/health` (`backend/main.py#health`): database state, Tectonic, writing model, monitor state, last successful poll and form model settings. It returns 503 only when the database check fails. The form model check reads settings and does not contact a model server (`backend/main.py#form_model_health`). `/api/session` gives the browser its session cookie. All routes: [api-routes.md](../reference/generated/api-routes.md). The backend serves the built frontend (the build folder of `frontend/`) with a fallback to the index page (`backend/main.py#SPAStaticFiles`).

## Rules

- The launcher never signals a process that only holds the port. `scripts/launcher/processes.py#owned`; `tests/test_launcher.py#test_foreign_listener_is_never_killed`, `tests/test_launcher.py#test_stop_refuses_unowned_or_reused_process`.
- Two starts give one backend. `scripts/launcher/main.py#main`; `tests/test_launcher.py#test_concurrent_starts_create_one_backend`.
- A failed or interrupted start leaves no PID file and no backend. `scripts/launcher/processes.py#cancel_launch`; `tests/test_launcher.py#test_interrupted_start_cancels_owned_launch_process`.
- A migration or object-building failure stops the start. `backend/main.py#lifespan`; `tests/test_main_lifespan.py#test_a_failed_migration_stops_the_start`, `tests/test_main_lifespan.py#test_a_client_that_cannot_be_made_stops_the_start`.
- The monitor jobs exist only when the monitor is on. `tests/test_main_lifespan.py#test_lifespan_registers_monitor_tick_only_when_enabled`.
- Work that holds the event loop for 30 seconds is ended with an exception where it stands, and the log names the place without any text of the page. The time limits of a form cannot do that: they run on the same loop. Linux and macOS only. `backend/utils/loop_guard.py#loop_guard`; `tests/test_loop_guard.py#test_endless_work_is_ended_and_the_others_go_on`.
- `--autopilot` counts for one start. `tests/test_launcher.py#test_autopilot_is_for_one_start_only`.
- Unit files hold no secret and no alert address. `scripts/launcher/service.py#unit_files`; `tests/test_launcher_service.py#test_units_contain_no_secret_or_address`.

## Settings

Values and defaults: [config-vars.md](../reference/generated/config-vars.md).

| Name | Effect |
|---|---|
| `JOBPILOT_PORT` | Port of the backend |
| `JOBPILOT_HOST` | Bind address; the launcher and service always set loopback |
| `JOBPILOT_DATA_DIR` | Data folder |
| `JOBPILOT_LOG_LEVEL` | Log level |
| `JOBPILOT_AUTOPILOT` | Autopilot for this run |
| `MONITOR_ENABLED`, `MONITOR_TICK_SECONDS`, `SHORTLIST_TICK_SECONDS`, `PREPARE_TICK_SECONDS`, `GMAIL_POLL_INTERVAL_MINUTES` | Background jobs |
| `NTFY_URL` | Watchdog and app alerts |

## Tests

| File | Covers | Needs |
|---|---|---|
| `tests/test_launcher.py` | Launcher with real child processes | Fake programs on a private `PATH`; loopback ports |
| `tests/test_launcher_service.py` | Units, watchdog, health fields | Fake commands and a local HTTP server |
| `tests/test_main_lifespan.py`, `tests/test_health.py` | Startup and health | Test app |
| `tests/test_docker_config.py` | Compose, Dockerfile, supervisor | Files and fakes, no Docker |
| `tests/test_ops_t9.py` | `start.py` settings, backup script | Temporary files |

## Known limits

- `start.py` differs from the launcher: it takes host and port from the environment only (not `.env`). Both refuse a port that is in use (`start.py#check_port`).
- The service is Linux with systemd only. macOS behaviour of the whole launcher on a real machine: not established.
- Windows is not supported by `./jobpilot`: the controller imports `fcntl`.

## Related

[browser-profile.md](browser-profile.md), [configuration-and-database.md](configuration-and-database.md), [security.md](security.md), [docker.md](../docker.md), [deployment.md](../deployment.md).
