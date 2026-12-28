# HTTP & WebSocket API

JobPilot's backend is a FastAPI app (`backend/main.py`) that mounts a set of `APIRouter` modules under `/api/*` plus a single `/ws` WebSocket; this reference enumerates every route module, the WebSocket protocol, dependency injection, and the health schema.

## Local access boundary (W07)

`backend/api/access.py` wraps every request and WebSocket handshake:

- **Host** must be `localhost`, `127.0.0.1`, `::1`, a host from `JOBPILOT_ALLOWED_ORIGINS`, or one listed in `JOBPILOT_ALLOWED_HOSTS` — otherwise **403** (DNS-rebinding defence; applies to reads too).
- **Commands** (POST/PUT/PATCH/DELETE under `/api`) and every `/ws` handshake must carry the per-installation session secret — the `jobpilot_session` cookie, or an `X-JobPilot-Session` header for local scripts — else **401**; an `Origin` that is neither in `JOBPILOT_ALLOWED_ORIGINS` nor the request's own origin (same scheme + validated Host, so custom ports work) or `Sec-Fetch-Site: cross-site` is refused with **403** (WS: close code 1008).
- `GET /api/session` sets the cookie (HttpOnly, SameSite=Strict). The bundled UI calls it before its first command and before opening the WebSocket. The secret is stored in `<JOBPILOT_DATA_DIR>/.session_secret` (mode 0600); it is never put in a URL or logged. A local script can read it from that file.

This protects a single local user from hostile web pages. It is not remote-access authentication: keep the service on loopback.

## How the app is assembled

The app object is built in `backend/main.py`. Routers are imported and mounted inside a `try/except` block (`backend/main.py:301-332`) so a missing module degrades gracefully instead of crashing startup:

```python
app.include_router(jobs.router)
app.include_router(queue.router)
app.include_router(today.router)
# Export router first so /export is not shadowed by /{id} on applications router
app.include_router(applications_export.router)
app.include_router(applications.router)
...
app.include_router(ws.router)
```

Note the ordering comment at `backend/main.py:319`: `applications_export.router` (which owns `GET /api/applications/export`) is mounted **before** `applications.router`, so the literal `/export` path is not captured by the `/{application_id}` path parameter.

There is **no** `health.py` or `onboarding.py` module — the health probe is defined inline in `backend/main.py:335`, and onboarding/setup state is served by the settings router (`GET /api/settings/status`, `backend/api/settings.py:320`).

### Router modules

| Module | Prefix | Tag | File |
|---|---|---|---|
| jobs | `/api/jobs` | jobs | `backend/api/jobs.py:16` |
| queue | `/api/queue` | queue | `backend/api/queue.py:17` |
| today | `/api/today` | today | `backend/api/today.py:41` |
| applications_export | `/api/applications` | applications | `backend/api/applications_export.py:25` |
| applications | `/api/applications` | applications | `backend/api/applications.py:24` |
| documents | `/api/documents` | documents | `backend/api/documents.py:24` |
| browser | `/api/browser` | browser | `backend/api/browser.py` |
| monitor | `/api/monitor` | monitor | `backend/api/monitor.py` |
| shortlist | `/api/shortlist` | shortlist | `backend/api/shortlist.py` |
| answers | `/api/answers` | answers | `backend/api/answers.py` |
| form_model | `/api/form-model` | form-model | `backend/api/form_model.py` |
| prepare | `/api/prepare` | prepare | `backend/api/prepare.py` |
| autopilot | `/api/autopilot` | autopilot | `backend/api/autopilot.py` |
| settings | `/api/settings` | settings | `backend/api/settings.py:72` |
| analytics | `/api/analytics` | analytics | `backend/api/analytics.py:17` |
| gmail_auth | `/api/gmail` | gmail | `backend/api/gmail_auth.py:27` |
| gmail | `/api/gmail` | gmail | `backend/api/gmail.py:12` |
| correspondence | `/api/correspondence` | correspondence | `backend/api/correspondence.py:16` |
| ws | _(none)_ | — | `backend/api/ws.py:39` |

Most routers set `redirect_slashes=False`, so trailing-slash variants are not auto-redirected.

## Dependency injection

DI is intentionally minimal. `backend/api/deps.py` exposes a **single** public symbol:

```python
DBSession = Annotated[AsyncSession, Depends(get_db)]
```

`get_db` (`backend/database.py:121`) yields an `AsyncSession` from the shared `AsyncSessionLocal` pool. Route handlers take `db: DBSession` to get a request-scoped session.

The older `get_session_manager` / `get_apply_engine` / `get_cv_pipeline` / `get_scraping_orchestrator` / `get_batch_runner` helpers were removed (see the note at `backend/api/deps.py:14-19`). Long-lived singletons are **not** injected via `Depends`; they are read directly off `request.app.state` inside each endpoint.

### `app.state` singletons

Wired during the lifespan startup (`backend/main.py:179-188`, `:259`):

| Attribute | Purpose |
|---|---|
| `app.state.llm` | LLM generation client |
| `app.state.cv_pipeline` | CV tailoring pipeline |
| `app.state.letter_pipeline` | Cover-letter pipeline |
| `app.state.adzuna` | Adzuna API client |
| `app.state.adaptive_scraper` | Adaptive scraping engine |
| `app.state.session_manager` | Browser session manager |
| `app.state.scraping_orchestrator` | Scraping orchestrator |
| `app.state.matcher` | Job/profile matcher |
| `app.state.apply_engine` | Auto-apply engine |
| `app.state.batch_runner` | Batch run-loop (holds `running` + `last_status`) |
| `app.state.gmail_token_manager` | Gmail OAuth token manager |

Endpoints reach these via `request: Request` + `getattr(request.app.state, "...", None)`, returning `503` when a singleton is missing (e.g. `backend/api/gmail.py:57`).

---

## Jobs — `/api/jobs`

| Method | Path | Response model | Purpose |
|---|---|---|---|
| GET | `/api/jobs` | `JobListOut` | List/paginate scraped jobs |
| GET | `/api/jobs/{job_id}` | `JobOut` | Fetch a single job |
| POST | `/api/jobs/search` | `SearchResponse` | Trigger a scrape/search run (`search_jobs`, `backend/api/jobs.py:163`) |
| GET | `/api/jobs/{job_id}/score` | `JobScoreOut` | Fit/ATS score for a job |

## Queue — `/api/queue`

The queue holds tailored `Match` candidates awaiting review/apply.

| Method | Path | Response model | Purpose |
|---|---|---|---|
| GET | `/api/queue` | `QueueOut` | List queued matches |
| GET | `/api/queue/status` | `BatchStatusOut` | Current batch-run status |
| GET | `/api/queue/source-health` | _(dict)_ | Per-source scraper health (see `SourceHealthTracker`) |
| POST | `/api/queue/refresh` | `RefreshResponse \| PreviewResponse` | Refresh queue; preview vs. commit |
| GET | `/api/queue/{match_id}` | `QueueMatchOut` | One match |
| PATCH | `/api/queue/{match_id}/skip` | `MatchStatusUpdateOut` | Skip a match |
| PATCH | `/api/queue/{match_id}/status` | `MatchStatusUpdateOut` | Update match status |
| POST | `/api/queue/{match_id}/enrich-description` | `EnrichmentResponse` | Fetch/enrich full job description. **502** when the site refuses the page |

A queue match also carries `triage` (`apply`, `maybe`, `skip`, `title_only`, `closed` or null), `triage_reason`, `triage_quote`, `triage_missing`, `triage_model` and `owner_label`. The Today page hides `closed` jobs and groups the others by the verdict.

## Today — `/api/today`

| Method | Path | Response model | Purpose |
|---|---|---|---|
| GET | `/api/today` | `TodayOut` | Dashboard "today" summary |

## Applications — `/api/applications`

Split across two routers (`applications_export.py` mounted first).

| Method | Path | Response model | Purpose |
|---|---|---|---|
| GET | `/api/applications/export` | `StreamingResponse` (CSV) | Stream all applications as CSV download; `?format=csv` required, else `400` (`backend/api/applications_export.py:65`) |
| POST | `/api/applications` | `ApplicationOut` (201) | Create an application record |
| GET | `/api/applications` | `ApplicationListOut` | List applications |
| GET | `/api/applications/limit-status` | `LimitStatusOut` | Daily apply-limit status |
| GET | `/api/applications/{application_id}` | `ApplicationOut` | One application |
| PATCH | `/api/applications/{application_id}` | `ApplicationOut` | Update an application |
| POST | `/api/applications/{application_id}/events` | `ApplicationEventOut` (201) | Append a status/event to the timeline |
| POST | `/api/applications/{job_id}/review-decision` | `ReviewDecisionAck` | Approve (with `fields` corrections) or cancel the review awaiting a decision. Body: `review_id`, `revision`, `decision` (`approve`/`cancel`), `fields`, `idempotency_key`. **409** if no review is waiting, it is not the current revision, or it was already decided; an identical retry returns the original ack |
| GET | `/api/applications/{job_id}/review-state` | _(dict)_ | Review state for a job |
| POST | `/api/applications/{application_id}/confirm-submitted` | `ApplicationOut` | **Sent**: you attest that an `awaiting_submission` or `needs_verification` application, or a `pending` one that is no longer running, was submitted → `applied` with `confirmation_source=user`; 409 otherwise |
| POST | `/api/applications/{application_id}/not-sent` | `ApplicationOut` | **Not sent**: cancels the unresolved application, closes its tab and frees the job. **409** `{detail, can_confirm}` when the tab cannot be closed, seems to show a confirmation or is not known; with `can_confirm`, repeat with `?sure=true` |
| POST | `/api/applications/{match_id}/apply` | `ApplicationResult` | Run the apply engine for a match (`method`: `manual`, `assisted`, `auto`). `auto` returns **409** unless `JOBPILOT_AUTO_SUBMIT_ENABLED=true` or autopilot is on. **409** too when the job, or another listing with the same application link, has an unresolved or sent application |

**Document selection on apply (W04).** The apply body accepts `cv_document_id` (a reviewed tailored CV of this match) **or** `use_base_cv: true`, plus an optional `letter_document_id`. With an explicit selection the engine receives read-only, attempt-owned copies of exactly those PDFs (`<data>/attempts/<id>/`, verified against the stored hash) and no letter unless one is named; each is checked against the match, the document type, the file on disk and its recorded `pdf_sha256`, and any mismatch returns **409** before anything is uploaded. The base CV is compiled from its `.tex` source into `cvs/base/<source-hash>/cv.pdf` and reused while the source is unchanged. Without a selection (legacy callers), the newest *valid* tailored CV/letter is used, else the compiled base CV; a `.tex` source or an unrelated `templates/*.pdf` is never uploaded.

A `PATCH` that gives up an unresolved application also closes its tab.

## Autopilot — `/api/autopilot`

| Method | Path | Returns | Notes |
|---|---|---|---|
| GET | `/api/autopilot` | `AutopilotOut` | `on`, `source` (`off`, `settings`, `run`), `paused`, the options, the active hours, `daily_limit` and `confirmation` (the text for each part) |
| PUT | `/api/autopilot` | `AutopilotOut` | `{enabled, accept_terms, auto_pick, send_written, site_profile, active_from, active_until, confirm}`. **422** when it allows something new without `confirm: true`. Switching off also stops a run started with `JOBPILOT_AUTOPILOT` |
| POST | `/api/autopilot/pause` | `AutopilotOut` | `{paused}`. Holds before the next send |

## Prepare queue — `/api/prepare`

| Method | Path | Response model | Purpose |
|---|---|---|---|
| POST | `/api/prepare` | `QueueOut` | Queue 1 to 50 matches: `{match_ids, links}`, where `links` maps a match id to an employer's application link. All or none. **409** `{detail, match_ids, needs_link}`; 409 without a form model or decision model; 404; 422 |
| GET | `/api/prepare` | `QueueOut` | `requests` that are not closed, `pause` (why no queued form starts now) and `enabled` |
| POST | `/api/prepare/check` | `CheckOut` | Read each waiting tab once. Adds `checked`: `{id, outcome}` with `confirmed`, `open`, `closed` or `unreadable` |
| POST | `/api/prepare/{request_id}/close` | `RequestOut` | Take a request off the list and close its tab. **409** if the tab cannot be closed |

A request has `id`, `job_match_id`, `title`, `company`, `apply_url`, `host`, `status` (`queued`, `filling`, `ready`, `needs_owner`, `failed`, `closed`), `waiting_for` (`signin`, `captcha`), `reason`, `model`, `steps`, `seconds`, `requested_at`, `started_at`, `finished_at`, `application_id`, `application_status`, `questions` and `answers` (`question`, `value`, `new`, `written`). `pause.reason` is `filling`, `tabs`, `daily_limit`, `pace`, `site_blocked`, `form_model`, `chrome`, `autopilot`, `hours` or `signed_out`.

## Shortlist — `/api/shortlist`

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/shortlist/criteria` | Your criteria, or null |
| PUT | `/api/shortlist/criteria` | Save `contracts`, `levels`, `regions` (up to 30 each), `technician_ok` (true, false or null) and `salary_floor`; records the time of confirmation |
| PUT | `/api/shortlist/{match_id}/label` | `{"label": "want" \| "reject" \| null}` |
| GET | `/api/shortlist/sample` | All `apply` and `maybe` jobs and the 20 highest-scored skips |
| GET | `/api/shortlist/report` | `wanted_but_skipped`, `unwanted_but_kept`, `wanted_labelled`, `skips_may_hide` (true with at least 15 wanted labels and none skipped) |

## Stored answers — `/api/answers`

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/answers` | All stored answers |
| POST | `/api/answers` | Add one (201): `meaning`, `value`, `answer_class` (`fact`, `changes`, `company`, `written`), `language`, `company` |
| PUT | `/api/answers/{answer_id}` | Replace one |
| DELETE | `/api/answers/{answer_id}` | Remove one (204) |
| GET | `/api/answers/open` | Questions that forms asked and no answer covers |
| POST | `/api/answers/open/{question_id}` | `{value, remember, meaning, answer_class}` → `{"remembered": bool}`. Consent and sensitive answers are not stored |
| GET | `/api/answers/starter` | Common questions, each with `answered` |

A conflicting value gives 409. Invalid input gives 422 with only "Invalid request fields".

## Form model — `/api/form-model`

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/form-model` | `mode`, `model`, `claude_model`, `confirmed_at`, `plain_http_ok`, `key_set`, `reachable`, `error`, `claude_available`, `what_is_sent`; `url` only to a caller on the same computer (else `url_hidden`), `url_plain_http` |
| PUT | `/api/form-model` | `{mode, url, model, plain_http_ok}`; records the confirmation. 422 for a bad address or a missing model name |
| POST | `/api/form-model/test` | Try the choice on an invented page: `{ok, results}` with `ok`, `error` and `seconds` for each model |

## Browser — `/api/browser`

`GET /status`, `POST /open`, `POST /show-app`, `GET /signed-in-sites` and `PUT /signed-in-sites` (the switches), see [browser.md](browser.md#api-and-setup-wizard). The monitor routes are in [monitor.md](monitor.md#api).

## Documents — `/api/documents`

Generated CVs, cover letters, and template validation. PDF routes return `FileResponse`; LaTeX failures surface as `422` via the global handler (see below).

| Method | Path | Response model | Purpose |
|---|---|---|---|
| GET | `/api/documents` | `list[DocumentOut]` | List generated documents |
| POST | `/api/documents/validate-template` | `ValidateTemplateResponse` | Validate a LaTeX template |
| POST | `/api/documents/compile-test` | `CompileTestResponse` | Test-compile a template |
| GET | `/api/documents/{match_id}/cv/pdf` | `FileResponse` | Download the newest CV PDF, or `?document_id=` a specific version of this match |
| GET | `/api/documents/{match_id}/letter/pdf` | `FileResponse` | Download the newest cover-letter PDF, or `?document_id=` a specific version |
| GET | `/api/documents/{match_id}/diff` | `CVDiffResponse` | Diff of the newest CV version vs. base, with its `document_id` and the newest `letter_document_id` (the IDs the review UI sends back on apply) |
| POST | `/api/documents/{match_id}/regenerate` | `RegenerateResponse` (**202**) | Accept a CV re-tailoring as a durable operation; returns `operation_id` and `state`. Duplicate requests return the active operation; without `force` an unchanged valid result is reused. A failure keeps the previous PDF; 409 if no base CV is configured |
| GET | `/api/documents/operations/{operation_id}` | `DocumentOperationOut` | Operation state (`queued`/`running`/`succeeded`/`failed`), resulting `document_id`, `error` |
| POST | `/api/documents/{match_id}/letter/regenerate` | `LetterRegenerateResponse` | Regenerate the cover letter as a new version (earlier versions stay retrievable) |

## Settings — `/api/settings`

Profile, search config, sources, credentials, custom sites, and the onboarding/setup status probe.

| Method | Path | Response model | Purpose |
|---|---|---|---|
| GET | `/api/settings/profile` | `ProfileOut` | Read user profile |
| PUT | `/api/settings/profile` | `ProfileOut` | Update profile |
| GET | `/api/settings/search` | `SearchSettingsOut` | Read search settings |
| PUT | `/api/settings/search` | `SearchSettingsOut` | Update search settings |
| GET | `/api/settings/sources` | `SourcesOut` | Read enabled job sources |
| PUT | `/api/settings/sources` | `SourcesUpdateResponse` | Update sources |
| GET | `/api/settings/status` | `SetupStatus` | Onboarding/setup completeness (config presence only), plus `auto_submit_enabled` (whether the UI may offer Auto apply) |
| POST | `/api/settings/test-connection` | _(dict)_ | Live-probe the configured generation endpoint (actually calls it) |
| GET | `/api/settings/models` | _(dict)_ | List model ids advertised by the configured endpoint's `/models` route (`?role=llm`) |
| POST | `/api/settings/profile/cv-upload` | `CvUploadResponse` | Upload base CV (multipart `UploadFile`) |
| GET | `/api/settings/sites` | `list[SiteOut]` | List configured sites |
| PUT | `/api/settings/sites/{site_name}` | `SiteToggleResponse` | Enable/disable a site |
| GET | `/api/settings/credentials` | `list[CredentialOut]` | List site credentials (email masked) |
| PUT | `/api/settings/credentials/{site_name}` | `CredentialSaveResponse` | Save site credentials |
| DELETE | `/api/settings/credentials/{site_name}/session` | `SessionClearResponse` | Clear a saved browser session |
| GET | `/api/settings/custom-sites` | `list[CustomSiteOut]` | List custom (lab-website) sources |
| POST | `/api/settings/custom-sites` | `CustomSiteOut` | Add a custom source |
| DELETE | `/api/settings/custom-sites/{site_id}` | `CustomSiteDeleteResponse` | Delete a custom source |

### `POST /api/settings/test-connection`

Unlike `GET /api/settings/status` (which only checks that config is *present*), this route actually calls the configured generation endpoint and reports whether it responded. It takes no request body. The probe is bounded to ~45s. The response is one probe object:

```json
{
  "generation": {"ok": true, "latency_ms": 634, "detail": "model responded (2 chars)", "error": null}
}
```

The probe is `{ok: bool, latency_ms: int|null, detail: string|null, error: string|null}`. On failure `ok=false` and `error` carries an actionable message — a timeout suggests raising `LLM_TIMEOUT_SECONDS` or setting `LLM_DISABLE_THINKING`.

### `GET /api/settings/models`

Lists the model ids advertised by the configured endpoint's `/models` route — useful for prefilling the model field for a local server. The `role` query parameter accepts only `llm` (the default). Parsing is tolerant of both OpenAI-shaped (`data[].id`) and Ollama-shaped (`models[].id` / `model` / `name`) responses.

```json
{"base_url": "http://localhost:8080/v1", "models": ["Qwen3.6-27B-MTP"], "error": null}
```

If no base URL is configured for that role, `models` is `[]` and `error` explains why.

## Analytics — `/api/analytics`

| Method | Path | Response model | Purpose |
|---|---|---|---|
| GET | `/api/analytics/summary` | `AnalyticsSummary` | Aggregate counts/metrics |
| GET | `/api/analytics/trends` | `AnalyticsTrends` | Time-series trends (`DailyTrend` rows) |

## Gmail OAuth — `/api/gmail` (`gmail_auth.py`)

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/gmail/oauth/start` | Begin OAuth flow (redirect to Google) |
| GET | `/api/gmail/oauth/callback` | OAuth redirect handler; exchanges code, stores token |
| POST | `/api/gmail/disconnect` | Revoke/forget the connected account |

## Gmail sync — `/api/gmail` (`gmail.py`)

| Method | Path | Response model | Purpose |
|---|---|---|---|
| GET | `/api/gmail/status` | `GmailStatusOut` | Connection state, account, last sync, message count |
| POST | `/api/gmail/sync` | `SyncOut` | Force a sync pass (uses `app.state.gmail_token_manager`; `404` if no account, `503` if integration uninitialised) |

## Correspondence — `/api/correspondence`

Links inbound Gmail threads to applications.

| Method | Path | Response model | Purpose |
|---|---|---|---|
| GET | `/api/correspondence/unlinked` | `UnlinkedListOut` | Messages not yet linked to an application |
| GET | `/api/correspondence/{application_id}` | `CorrespondenceThreadOut` | Thread for one application |
| POST | `/api/correspondence/link` | `CorrespondenceLinkOut` (201) | Link a message/thread to an application |
| DELETE | `/api/correspondence/{link_id}` | _(204, no body)_ | Remove a link |

---

## Health — `GET /api/health`

Defined inline at `backend/main.py:335`. It actively pings the DB (`SELECT 1` through `AsyncSessionLocal`), checks for a `tectonic` binary, and checks whether the LLM API key is configured. On DB failure it returns **HTTP 503** with `status="degraded"` so k8s/Docker probes can react; exception text is never leaked — only a short `db_error_code` is surfaced and the traceback is logged.

`HealthOut` schema (`backend/main.py:30`):

| Field | Type | Notes |
|---|---|---|
| `status` | `"ok" \| "degraded"` | `degraded` only when the DB ping fails |
| `version` | `str` | currently `"0.1.0"` |
| `timestamp` | `datetime` | UTC |
| `db` | `"ok" \| "error"` | DB ping result |
| `tectonic` | `bool` | LaTeX engine present |
| `llm_key_set` | `bool` | LLM API key configured |
| `tectonic_hint` | `str \| null` | install hint when tectonic missing |
| `db_error_code` | `str \| null` | e.g. `"db_unreachable"` |
| `monitor_enabled` | `bool` | `MONITOR_ENABLED` |
| `last_poll_ok_at` | `datetime \| null` | Latest successful source poll |
| `form_model_ok` | `bool \| null` | Null when the form model is off. Checks only that an address and model are set, or that `claude` is on PATH; it does not contact the server |
| `form_model_error` | `str \| null` | `claude_not_found`, `local_model_not_set` or `settings_unreadable` |

`tectonic` and `llm_key_set` are advisory only — their absence does **not** flip overall status.

## Global error handlers

Registered in `backend/main.py:400-464`. They normalize internal exceptions into JSON `{"error", "code"}` bodies:

| Exception | Status | `code` |
|---|---|---|
| `LaTeXCompilationError` | 422 | `latex_compile_error` |
| `LLMJSONError` (LLM JSON validation) | 500 | `llm_json_error` |
| `LLMRateLimitError` | 429 | `rate_limit` |
| any unhandled `Exception` | 500 | `internal_error` |

The exception aliases map to provider-neutral `LLM*` exceptions (`backend/llm/base.py`), so the handlers cover any LLM provider. Non-API paths fall through to the SPA fallback (`SPAStaticFiles`, `backend/main.py:468`) which serves `index.html`.

---

## WebSocket — `/ws`

Endpoint `websocket_endpoint` (`backend/api/ws.py:105`) plus the `ConnectionManager` (`backend/api/ws.py:43`) implement a JSON push channel for live batch-run narration. Message schemas live in `backend/api/ws_models.py`.

### Connection lifecycle

1. Client connects to `/ws`; `manager.connect()` assigns a `client_id`.
2. **Resume replay**: if `app.state.batch_runner` is `running` and has a `last_status`, the server immediately sends it so reconnecting clients catch up (`backend/api/ws.py:113-119`).
3. Server loops on `receive_text()`; each frame is JSON-decoded and dispatched by its `type` field.
4. On `WebSocketDisconnect` the loop breaks and `manager.disconnect(client_id)` runs in `finally`.

### Dispatch & encoding

`ConnectionManager` (`backend/api/ws.py:43`) holds the connection set and a `_message_handlers: Dict[str, handler]` registry populated via `register_handler(msg_type, handler)`. Outgoing messages are serialized by the static `_encode()` and pushed to all peers via `broadcast()`. Module-level helpers wrap broadcasts: `broadcast_status`, `broadcast_job_assessment`, `broadcast_gmail_sync_status`, `broadcast_gmail_message_received` (`backend/api/ws.py:149+`).

`type` is the discriminator on every message. Unknown inbound types are logged and ignored; `{"type":"ping"}` is answered with `Pong` directly in the loop (`backend/api/ws.py:134`).

### Server → client messages (`WSMessage`, `ws_models.py:154`)

Discriminated union (Pydantic `Field(discriminator="type")`):

| Class | `type` wire value | Key fields |
|---|---|---|
| `Status` | `status` | `message`, `progress` |
| `JobAssessment` | `job_progress` (legacy discriminator kept) | `match_id`, `ats_score`, `gap_severity`, `decision`, `covered: list[str]`, `gaps: list[SkillGap]` |
| `ScrapingStatus` | `scraping_status` | `message`, `source`, `progress` |
| `MatchingStatus` | `matching_status` | `count` |
| `TailoringStatus` | `tailoring_status` | `job_id`, `progress` |
| `ApplyReview` | `apply_review` | `job_id`, `filled_fields: dict[str,str]`, `screenshot_base64?` |
| `ApplyResult` | `apply_result` | `job_id`, `status`, `method` |
| `LoginRequired` | `login_required` | `site`, `browser_window_title` |
| `LoginConfirmed` | `login_confirmed` | `site` |
| `CaptchaDetected` | `captcha_detected` | `site`, `job_id?`, `message` |
| `CaptchaResolved` | `captcha_resolved` | `job_id?` |
| `GmailSyncStatus` | `gmail_sync_status` | `last_history_id?`, `messages_synced`, `progress` |
| `GmailMessageReceived` | `gmail_message_received` | `gmail_message_id`, `from_address`, `subject?`, `category?`, `category_confidence?`, `linked_application_id?`, `link_confidence?` |
| `Pong` | `pong` | _(reply to `ping`)_ |
| `ErrorMessage` | `error` | `message`, `code` |

`SkillGap` (`ws_models.py:36`) is a nested payload inside `JobAssessment`: `{ skill: str, criticality: float }` — `criticality` is a float weight on the wire.

### Client → server messages (`ClientMessage`, `ws_models.py`)

Review approval and field corrections are **not** WebSocket messages: they are the acknowledged `POST /api/applications/{job_id}/review-decision` command (W07). The old `confirm_submit` / `patch_fields` messages are ignored.

| Class | `type` | Key fields |
|---|---|---|
| `CancelApply` | `cancel_apply` | `job_id` |
| `LoginDone` | `login_done` | `site` |
| `LoginCancel` | `login_cancel` | `site` |

Plus the bare `{"type":"ping"}` handled inline. Inbound types other than `ping` must have a handler registered via `register_handler`, or they are logged as unknown.

> Compatibility note: `ws_models.py` defines a fallback `BaseModel`/`Field`/`confloat` shim (`ws_models.py:7-25`) so the module imports even if Pydantic is unavailable.

---

## Related

- [Architecture](architecture.md) — how the routers, `app.state` singletons, and pipelines fit together
- [File Map](file-map.md) — backend file-by-file index
- [Frontend File Map](frontend-file-map.md) — Svelte client that consumes this API + `/ws`
- [User Guide](user-guide.md) — running the app end to end
- [Custom Templates](custom-templates.md) — LaTeX templates used by the documents routes
- [Docs index](index.md) · [README](../README.md)
