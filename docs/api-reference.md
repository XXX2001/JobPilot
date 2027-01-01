# HTTP and WebSocket API reference

Notes on single routes: bodies, refusals and answers. Every route with its method, path and handler is
in the generated [route table](reference/generated/api-routes.md). The access boundary, the start of
the application, the errors and the WebSocket are on [API](architecture/api.md).

---

## Jobs — `/api/jobs`

| Method | Path | Response model | Purpose |
|---|---|---|---|
| GET | `/api/jobs` | `JobListOut` | List/paginate scraped jobs |
| GET | `/api/jobs/{job_id}` | `JobOut` | Fetch a single job |
| GET | `/api/jobs/{job_id}/score` | `JobScoreOut` | Fit/ATS score for a job |

## Queue — `/api/queue`

The queue holds the matched jobs that await you.

| Method | Path | Response model | Purpose |
|---|---|---|---|
| GET | `/api/queue` | `QueueOut` | List queued matches |
| GET | `/api/queue/status` | `BatchStatusOut` | Batch run state, last progress message and the board search `plan` |
| GET | `/api/queue/source-health` | _(dict)_ | Per-source scraper health (see `SourceHealthTracker`) |
| POST | `/api/queue/refresh` | `RefreshResponse \| PreviewResponse` | Refresh queue; preview vs. commit |
| GET | `/api/queue/{match_id}` | `QueueMatchOut` | One match |
| PATCH | `/api/queue/{match_id}/skip` | `MatchStatusUpdateOut` | Skip a match |
| PATCH | `/api/queue/{match_id}/status` | `MatchStatusUpdateOut` | Update match status |
| POST | `/api/queue/{match_id}/enrich-description` | `EnrichmentResponse` | Fetch/enrich full job description. **502** when the site refuses the page |

A queue match also carries `triage` (`apply`, `maybe`, `skip`, `title_only`, `closed` or null), `triage_reason`, `triage_quote`, `triage_missing`, `triage_model` and `owner_label`. The Jobs page groups the jobs by the verdict and puts closed ones behind a link.

## Today — `/api/today`

| Method | Path | Response model | Purpose |
|---|---|---|---|
| GET | `/api/today` | `TodayOut` | Dashboard "today" summary |

## Applications — `/api/applications`

Split across two routers (`applications_export.py` mounted first).

| Method | Path | Response model | Purpose |
|---|---|---|---|
| GET | `/api/applications/export` | `StreamingResponse` (CSV) | Stream all applications as CSV download; `?format=csv` required, else `400` (`backend/api/applications_export.py`) |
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
| POST | `/api/applications/{match_id}/apply` | `ApplicationResult` | Run the apply engine for a match (`method`: `manual`, `assisted`, `auto`). `auto` returns **409** unless `JOBPILOT_AUTO_SUBMIT_ENABLED=true` or the automation level is **Send**. **409** too when the job, or another listing with the same application link, has an unresolved or sent application |

**Document selection on apply (W04).** The apply body accepts `cv_document_id` (a reviewed tailored CV of this match) **or** `use_base_cv: true`, plus an optional `letter_document_id`. With an explicit selection the engine receives read-only, attempt-owned copies of exactly those PDFs (`<data>/attempts/<id>/`, verified against the stored hash) and no letter unless one is named; each is checked against the match, the document type, the file on disk and its recorded `pdf_sha256`, and any mismatch returns **409** before anything is uploaded. The base CV is compiled from its `.tex` source into `cvs/base/<source-hash>/cv.pdf` and reused while the source is unchanged. Without a selection (legacy callers), the newest *valid* tailored CV/letter is used, else the compiled base CV; a `.tex` source or an unrelated `templates/*.pdf` is never uploaded.

A `PATCH` that gives up an unresolved application also closes its tab.

## Automation level — `/api/autopilot`

| Method | Path | Returns | Notes |
|---|---|---|---|
| GET | `/api/autopilot` | `AutopilotOut` | `stage` (`off`, `find`, `prepare`, `send`), `on` (it sends without a review now), `source` (`off`, `settings`, `run`), `chosen`, `paused`, the options, the active hours, `daily_limit`, `confirmation` (the text for each part), `apply_first`, `maybe`, `opens_at` |
| PUT | `/api/autopilot` | `AutopilotOut` | `{enabled, stage, accept_terms, auto_pick, send_written, site_profile, declare_notices, verify_forms, active_from, active_until, confirm}`. `enabled` is the **Send** level; `stage` (`off`, `find`, `prepare`) applies while it is false. **422** when it allows something new without `confirm: true`, when the active hours are shorter than one hour, and for `find` or `prepare` in a run started with `--autopilot` |
| POST | `/api/autopilot/pause` | `AutopilotOut` | `{paused}`. Holds before the next send |

What each level does is on [applying](applying.md#autopilot).

## Prepare queue — `/api/prepare`

| Method | Path | Response model | Purpose |
|---|---|---|---|
| POST | `/api/prepare` | `QueueOut` | Queue 1 to 50 matches: `{match_ids, links}`, where `links` maps a match id to an employer's application link. All or none. **409** `{detail, match_ids, needs_link}`; 409 without a form model or decision model; 404; 422 |
| GET | `/api/prepare` | `QueueOut` | `requests` that are not closed, `pause` (why no queued form starts now) and `enabled` |
| POST | `/api/prepare/check` | `CheckOut` | Read each waiting tab once. Adds `checked`: `{id, outcome}` with `confirmed`, `open`, `closed` or `unreadable` |
| POST | `/api/prepare/{request_id}/close` | `RequestOut` | Take a request off the list and close its tab. **409** if the tab cannot be closed |
| GET | `/api/prepare/{request_id}/trace` | `TraceOut` | The steps of one form, without field values |

A request has `id`, `job_match_id`, `title`, `company`, `apply_url`, `host`, `status` (`queued`, `filling`, `ready`, `needs_owner`, `failed`, `closed`), `waiting_for` (`signin`, `captcha`), `reason`, `model`, `steps`, `seconds`, `requested_at`, `started_at`, `finished_at`, `job_id`, `application_id`, `application_status`, `handover`, `cv_note`, `auto_picked`, `accepted_terms`, `questions` and `answers` (`question`, `value`, `new`, `written`). `pause.reason` is `filling`, `tabs`, `daily_limit`, `pace`, `site_blocked`, `form_model`, `chrome`, `autopilot`, `hours`, `signed_out` or `attempts`.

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
| GET | `/api/form-model` | `mode`, `model`, `claude_model`, `confirmed_at`, `plain_http_ok`, `key_set`, `reachable`, `error`, `filling`, `warning`, `claude_available`, `what_is_sent`; `url` only to a caller on the same computer (else `url_hidden`), `url_plain_http` |
| PUT | `/api/form-model` | `{mode, url, model, plain_http_ok}`; records the confirmation. 422 for a bad address, a missing model name, or in `local` mode a model that fails the test |
| POST | `/api/form-model/models` | `{url?, plain_http_ok}` → `{models, error}`: the ids that the typed or saved server reports |
| POST | `/api/form-model/test` | Try the choice on an invented page: `{ok, results}` with `ok`, `error` and `seconds` for each model |

## Browser — `/api/browser`

`GET /status`, `GET /mailbox`, `POST /open`, `POST /show-app`, `GET /signed-in-sites` and `PUT /signed-in-sites` (the switches), see [browser.md](browser.md#api-and-setup-wizard). The monitor routes are in [monitor.md](monitor.md#api).

## Phone hand-over — `/api/handover`

`GET` and `PUT /api/handover` read and save the setting (`{on, address}`). `POST /api/handover/link`
gives the link of the form that waits (`{request_id}`; **404** when it does not wait). The phone page
is described on [Phone hand-over](architecture/phone-handover.md).

## Model use — `/api/usage`

`GET /api/usage?days=&recent=` returns totals of the model calls: numbers and labels only
(`backend/api/usage.py#read_usage`).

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
| PUT | `/api/settings/sources` | `SourcesUpdateResponse` | Saves nothing; answers with guidance |
| GET | `/api/settings/status` | `SetupStatus` | Onboarding/setup completeness (config presence only), plus `auto_submit_enabled` (whether the UI may offer Auto apply) |
| POST | `/api/settings/test-connection` | _(dict)_ | Live-probe the configured generation endpoint (actually calls it) |
| GET | `/api/settings/models` | _(dict)_ | List model ids advertised by the configured endpoint's `/models` route (`?role=llm`) |
| POST | `/api/settings/profile/cv-upload` | `CvUploadResponse` | Upload base CV (multipart `UploadFile`) |
| GET | `/api/settings/sites` | `list[SiteOut]` | List configured sites |
| PUT | `/api/settings/sites/{site_name}` | `SiteToggleResponse` | Enable/disable a site |
| GET | `/api/settings/credentials` | `list[CredentialOut]` | List site credentials (email masked) |
| PUT | `/api/settings/credentials/{site_name}` | `CredentialSaveResponse` | Answers 410: site passwords are not stored |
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

Without `LLM_BASE_URL` it asks the form model's server and returns `base_url: null`. Lists the model ids advertised by the configured endpoint's `/models` route — useful for prefilling the model field for a local server. The `role` query parameter accepts only `llm` (the default). Parsing is tolerant of both OpenAI-shaped (`data[].id`) and Ollama-shaped (`models[].id` / `model` / `name`) responses.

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
| GET, PUT | `/api/gmail/mailbox` | | Read and switch the reading of replies in the JobPilot Chrome ([Gmail](architecture/gmail.md#the-switch)) |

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

The answer is `backend/main.py#HealthOut`. What it checks and when it returns 503 is on
[runtime](architecture/runtime.md#interfaces).

## WebSocket — `/ws`

Messages and handlers are on [API](architecture/api.md#websocket). The message models are in
`backend/api/ws_models.py`.
