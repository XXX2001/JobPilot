# HTTP and WebSocket API

**Audience:** anyone who adds or changes a route, a message or an error, or who writes a client.

This page says how the backend exposes itself. Read it before you touch `backend/api/`, `backend/main.py` or the way the frontend talks to them.

## What it is

The API is a FastAPI application, built in `backend/main.py#lifespan` and the module-level code around it. It serves JSON routes under `/api`, one WebSocket at `/ws`, and the built frontend at `/`. It has no user accounts and no remote authentication. It is meant for one person on one computer.

## What lives where

| File | What it holds | Rule it must keep |
|---|---|---|
| `backend/main.py` | Application, start-up, middleware order, router registration, error handlers, `/api/health`, `/api/session`, static files | A failed migration or singleton set-up stops the start |
| `backend/api/access.py` | The access boundary and the session secret | Every command and every WebSocket handshake passes it |
| `backend/api/deps.py` | `backend/api/deps.py#DBSession`, the database session dependency | Routes get their session through it |
| `backend/api/ws.py` | `backend/api/ws.py#ConnectionManager` and the broadcast helpers | Only models are sent, never raw dictionaries |
| `backend/api/ws_models.py` | All message models, `backend/api/ws_models.py#WSMessage` and `backend/api/ws_models.py#ClientMessage` | Mirrored by hand in `frontend/src/lib/types/ws.ts` |
| Other files in `backend/api/` | One router per subject | See the groups below |

## How it works

### Start and registration

1. `backend/main.py#lifespan` sets up logging, data folders and the database, then creates the long-lived objects (engine, pipelines, scraper, batch runner) and puts them on `app.state`. Routes read them from `request.app.state`; when one is missing they answer with an error (mostly 503) or an empty result.
2. The same function registers the WebSocket client handlers and starts the scheduler.
3. `backend/main.py` adds `backend/api/access.py#AccessBoundary`, then the CORS (Cross-Origin Resource Sharing) middleware. The one added last runs first, so a refusal of the boundary also carries the CORS headers.
4. Each module has a `router` with its own `/api/...` prefix. `backend/main.py` includes them one by one. The export router comes before the applications router, so that `/export` is not read as an application identifier.
5. If the frontend build exists, it is mounted at `/` by `backend/main.py#SPAStaticFiles`, after all routes. See [frontend](frontend.md).

### One command, end to end

An approval of a filled form:

1. The browser holds the session cookie from `GET /api/session` (`backend/main.py#establish_session`).
2. It posts the decision. `backend/api/access.py#AccessBoundary` checks `Host`, `Origin`, `Sec-Fetch-Site` and the secret.
3. FastAPI validates the body against `backend/api/applications.py#ReviewDecisionRequest`.
4. `backend/api/applications.py#decide_review` renews the daily-limit reservation and calls the engine.
5. It returns `backend/api/applications.py#ReviewDecisionAck`, or 409 for a stale, unknown or already decided review, or for an approval when the daily limit is reached.

## Interfaces

### Route groups

All routes, with methods and paths, are in [api-routes.md](../reference/generated/api-routes.md).

| Module | Subject |
|---|---|
| `backend/api/jobs.py` | Scraped jobs, ad-hoc search, score detail |
| `backend/api/queue.py` | Today's matches, batch trigger and status, source health, match status |
| `backend/api/today.py` | The dashboard summary |
| `backend/api/shortlist.py` | Criteria and the owner's labels |
| `backend/api/answers.py` | Stored answers and open form questions |
| `backend/api/form_model.py` | Choice and test of the form model |
| `backend/api/prepare.py` | The queue of forms to fill |
| `backend/api/autopilot.py` | Automation level, options, active hours, pause |
| `backend/api/usage.py` | What the model calls of the last days used |
| `backend/api/handover.py` | Phone hand-over: setting, link, and the phone page with its socket |
| `backend/api/applications.py` | Application records, apply, review decision, sent or not sent |
| `backend/api/applications_export.py` | CSV (comma-separated values) export |
| `backend/api/documents.py` | CVs and letters: PDF files, differences, regeneration |
| `backend/api/settings.py` | Profile, search, sources, sites, job-site accounts, set-up status |
| `backend/api/analytics.py` | Counts and trends |
| `backend/api/gmail_auth.py`, `backend/api/gmail.py` | Gmail connection (OAuth), status, forced sync |
| `backend/api/correspondence.py` | Links between mails and applications |
| `backend/api/monitor.py` | Discovery monitor sources |
| `backend/api/browser.py` | The dedicated JobPilot Chrome, see `docs/browser.md` |

Two routes live in `backend/main.py`: `backend/main.py#health` and `backend/main.py#establish_session`. The health probe returns `backend/main.py#HealthOut`. Only a database failure turns it into 503. Its form model check (`backend/main.py#form_model_health`) contacts no model server.

### Request and response models

- Pydantic models are declared in the router module that uses them. There is no shared schema package.
- Request models of the answers, prepare, autopilot, form-model, shortlist, browser and handover routers reject unknown fields (`extra="forbid"`).
- Some routes return plain dictionaries with no `response_model`, for example in `backend/api/answers.py` and `backend/api/monitor.py`. Their shape is only in the code.
- The routers have `redirect_slashes=False` (the Gmail and correspondence routers do not set it; the application sets it too).

### Error conventions

The body shape depends on where the error comes from.

| Source | Status | Body |
|---|---|---|
| `HTTPException` in a route | 4xx or 5xx | `{"detail": "..."}` |
| Access boundary | 401 or 403 | `{"detail": "..."}` |
| FastAPI validation | 422 | `{"detail": [...]}` |
| Validation on routes with `backend/api/answers.py#PrivateValidationRoute` | 422 | `{"detail": "Invalid request fields"}` |
| Job-site password routes (`backend/api/settings.py#_PasswordRoute`) | 422 or 500 | `{"detail": "..."}`, fixed text |
| `backend/llm/base.py#LLMRateLimitError` | 429 | `{"error", "code": "rate_limit"}` |
| `backend/llm/base.py#LLMCallFailed` | 502 | `{"error", "code": "llm_unreachable"}` |
| `backend/llm/base.py#LLMJSONError` | 500 | `{"error", "code": "llm_json_error"}` |
| `backend/latex/compiler.py#LaTeXCompilationError` | 422 | `{"error", "code": "latex_compile_error"}` |
| Any other exception (`backend/main.py#_generic_error_handler`) | 500 | `{"error", "code": "internal_error"}` |

Some refusals carry extra fields next to `detail`: the prepare queue adds `match_ids` and `needs_link` (`backend/api/prepare.py#add_requests`), and "not sent" adds `can_confirm` (`backend/api/applications.py#not_sent`). 409 means that the current state does not allow the command.

### WebSocket

`backend/api/ws.py#websocket_endpoint` accepts the connection and keeps it in the `backend/api/ws.py#manager`. Every server message goes to all clients (`backend/api/ws.py#ConnectionManager.broadcast`). A client whose send fails is dropped. On connect, a client gets the last batch status if a batch is running.

Server to client. Each message has a `type` field, which tells the models apart (a discriminated union).

| `type` | Model | Sent by |
|---|---|---|
| `status` | `backend/api/ws_models.py#Status` | `backend/scheduler/batch_runner.py#BatchRunner`, `backend/scraping/orchestrator.py#ScrapingOrchestrator`, `backend/scraping/plan.py#PacedSearch`, `backend/browser/sessions.py#note_state`, `backend/applier/harness/account_flow.py#_tell` |
| `job_progress` | `backend/api/ws_models.py#JobAssessment` | The batch runner, through `backend/api/ws.py#broadcast_job_assessment` |
| `apply_review` | `backend/api/ws_models.py#ApplyReview` | `backend/applier/auto_apply.py`, `backend/applier/form_filler.py` |
| `login_required` | `backend/api/ws_models.py#LoginRequired` | `backend/scraping/session_manager.py#BrowserSessionManager`, `backend/applier/harness/runner.py` |
| `captcha_detected` | `backend/api/ws_models.py#CaptchaDetected` | `backend/applier/captcha_handler.py`, `backend/applier/harness/runner.py` |
| `captcha_resolved` | `backend/api/ws_models.py#CaptchaResolved` | `backend/applier/captcha_handler.py` |
| `gmail_sync_status`, `gmail_message_received` | `backend/api/ws_models.py#GmailSyncStatus`, `backend/api/ws_models.py#GmailMessageReceived` | `backend/gmail/sync.py#GmailSyncWorker` |
| `new_match` | `backend/api/ws_models.py#NewMatch` | `backend/monitor/notify.py` |
| `pong` | `backend/api/ws_models.py#Pong` | Reply to `ping` |

Client to server:

| `type` | Effect |
|---|---|
| `ping` | Server replies `pong` |
| `login_done`, `login_cancel` | Confirms or cancels a wait in the session manager |
| `cancel_apply` | Cancels the application attempt for a job |

An unknown type is logged and ignored. The handlers are a registry: `backend/api/ws.py#ConnectionManager.register_handler` maps a type to a function, and `backend/main.py#lifespan` fills it. Review approval is not a WebSocket message; it is the HTTP command above, which is acknowledged.

### Access: no accounts, a local boundary

`backend/api/access.py#AccessBoundary` applies these checks:

1. Every HTTP request and WebSocket handshake needs a `Host` that is a loopback name (the computer itself), a host of an allowed origin, or a configured extra host.
2. `POST`, `PUT`, `PATCH`, `DELETE` under `/api`, and every `/ws` handshake, also need: an `Origin` that is absent, allowed or the same as the host; no `Sec-Fetch-Site: cross-site`; and the session secret, as the `jobpilot_session` cookie or the `X-JobPilot-Session` header.

`/handover` and its socket `/handover/ws` skip both checks and have their own: see [Phone hand-over](phone-handover.md#who-is-served).

The secret is created once by `backend/api/access.py#load_or_create_secret` and stored in the data folder with mode 0600. `GET` routes need no session. Any local program can ask `/api/session` for the cookie, so the boundary stops hostile web pages, not hostile local programs.

Loopback rules:

- The launcher starts the server on 127.0.0.1 (`scripts/launcher/main.py#serve`). In Docker it listens on all interfaces inside the container, and `docker-compose.yml` publishes the port on loopback only.
- `GET /api/form-model` shows the model server address only to a direct loopback caller (`backend/api/form_model.py#_local_caller`); a forwarding header counts as not local.

### How a long action reports progress

| Action | Mechanism |
|---|---|
| Batch search | `backend/api/queue.py#refresh_queue` starts a task and returns `started`; progress arrives as `status` messages; `progress` 1.0 is the end and a negative value an error; `backend/api/queue.py#get_batch_status` gives the state |
| CV regeneration | `backend/api/documents.py#regenerate_documents` returns 202 with an operation identifier; the client polls `backend/api/documents.py#get_operation` |
| Prepare queue | The client polls `backend/api/prepare.py#list_requests`; each request has a status, and `pause` says why nothing starts |
| Apply with review | `backend/api/applications.py#apply_to_job` stays open; `apply_review` arrives on the WebSocket; the decision is a second HTTP call; `backend/api/applications.py#get_review_state` recovers a lost message |
| Dry run of a search | Runs inside the request and returns the preview |

## Rules

- A command must be a `POST`, `PUT`, `PATCH` or `DELETE` under `/api`, so that the boundary guards it. `tests/test_access_boundary.py#test_state_change_without_session_is_rejected`
- An untrusted origin cannot change state, even with the session. `tests/test_access_boundary.py#test_untrusted_origin_cannot_change_state_even_with_session`
- An unknown `Host` is refused for reads too. `tests/test_access_boundary.py#test_unknown_host_header_is_rejected_for_reads_too`
- The WebSocket needs the session and a trusted origin. `tests/test_access_boundary.py#test_websocket_requires_session_and_trusted_origin`
- WebSocket payloads are models (`backend/api/ws.py#ConnectionManager._encode`). `tests/test_ws_broadcaster.py#test_broadcast_encodes_pydantic_model_as_json`
- A change in `backend/api/ws_models.py` needs the same change in `frontend/src/lib/types/ws.ts`, including `frontend/src/lib/types/ws.ts#asWSMessage`. No code generation exists and no test compares the two.
- Validation errors of the answers, prepare, autopilot, form-model, handover and job-site password routes do not repeat the submitted values. Other routes keep FastAPI's default 422 body, which can echo the input. `tests/test_answers.py#test_error_text_does_not_echo_submitted_value`, `tests/test_job_site_accounts.py#test_malformed_json_never_echoes_password`
- A review approval names a review and a revision, and a retry with the same key returns the same answer. `tests/test_review_decision.py#test_stale_revision_is_rejected`, `tests/test_review_decision.py#test_duplicate_command_returns_the_saved_ack_once`
- Exception text does not leave the health probe (`backend/main.py#health`).

## Settings

Values and defaults are in [config-vars.md](../reference/generated/config-vars.md).

| Name | Effect |
|---|---|
| `JOBPILOT_ALLOWED_ORIGINS` | Origins that CORS and the boundary accept |
| `JOBPILOT_ALLOWED_HOSTS` | Extra accepted `Host` names |
| `JOBPILOT_HOST`, `JOBPILOT_PORT` | Where the server listens when started by `start.py` or in Docker. The launcher reads the port and always uses 127.0.0.1 |
| `JOBPILOT_DATA_DIR` | Folder that holds the session secret and the logs |

## Tests

- `tests/test_access_boundary.py`: the boundary.
- `tests/test_websocket.py`, `tests/test_ws_broadcaster.py`, `tests/test_gmail_ws.py`: the WebSocket and its models.
- `tests/test_health.py`, `tests/test_error_handling.py`: health and error handlers.
- `tests/test_api_routes.py`, `tests/test_api_jobs.py`, `tests/test_api_monitor.py`, `tests/test_api_form_model.py`, `tests/test_api_browser.py`, `tests/test_review_decision.py`: route behaviour.

They run against the application in process. The shared fixtures are in `tests/conftest.py`.

## Known limits

- Remote access is not supported. It needs real authentication.
- `GET` routes are not guarded. `GET /api/today` writes the "last seen" time, except for a request that the browser marks cross-site (`backend/api/today.py#get_today`). CORS stops another site from reading an answer, not from sending the request.
- Two error body shapes exist (`detail` and `error`). The frontend's `frontend/src/lib/utils/formModel.ts#errorText` reads `detail` only.
- `login_done` reaches only the session manager (`backend/scraping/session_manager.py#BrowserSessionManager.confirm_login`). Its effect on a sign-in hand-off raised by the form driver is not established.

## Related

- [frontend](frontend.md)
- [Generated route table](../reference/generated/api-routes.md)
