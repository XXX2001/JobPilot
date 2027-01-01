# Configuration reference

Every JobPilot setting, where it lives, whether it is required, and the startup validation rules that decide which credentials you actually need.

All settings are defined as fields of `backend/config.py#Settings` and loaded from environment variables or a `.env` file (`env_file=".env"`, `case_sensitive=False`). A template lives at `.env.example`.

A setting that you give only in the environment of one launch holds for that run. The next start, the installed service or a start from another shell does not have it, and the default applies again. The service passes only `JOBPILOT_PORT`. Put a setting that must stay into `.env`. Because matching is case-insensitive, the lowercase field `jobpilot_host` reads the env var `JOBPILOT_HOST`, and so on.

Almost nothing is *required at the type level* — every credential field defaults to an empty string. The app can boot with a logged-in CLI, a local model, or no writing model. Explicit generation-provider requirements are enforced at startup by `Settings.validate_runtime_config()`, called from the FastAPI lifespan. Browser-model problems only produce warnings and disable Tier 2.

---

## How settings load

```
.env file  ─┐
env vars   ─┼─►  Settings()  ─►  _load_settings()  ─►  validate_runtime_config() at startup
defaults   ─┘    (config.py)     (friendly errors)     (provider-aware, fail-fast)
```

- `_load_settings()` (`backend/config.py#_load_settings`) instantiates `Settings`. On a pydantic `ValidationError` it prints a concise "missing X" banner pointing at `.env.example` and exits non-zero (so the launcher / Docker healthcheck detects it).
- After load, a `CREDENTIAL_KEY` is auto-generated if empty (`backend/config.py#_stored_or_new_credential_key`; see below).
- `DATA_DIR` is resolved from `JOBPILOT_DATA_DIR` relative to the project root if not absolute (`backend/config.py`).

---

## AI provider selection

The form filler has its own [form model](#form-model-and-prepare-queue), chosen in the app. Besides it, JobPilot has two independent LLM roles — generation and the browser agent — each with its own provider/model/base-URL/key, so you can mix providers. Job scoring and fit assessment use no model at all (see [Matching](matching.md)); `EMBEDDING_*` keys left in an older `.env` are ignored. `openai` here means **any** OpenAI-compatible endpoint — hosted OpenAI, a local server (Ollama, LM Studio, vLLM, llama.cpp), or another vendor's OpenAI-compatible endpoint — selected with `*_BASE_URL`.

### Generation (`LLM_*`)

| Env var | Field | Default | Required? |
|---|---|---|---|
| `LLM_PROVIDER` | `LLM_PROVIDER` | `auto` | One of `auto` \| `claude` \| `codex` \| `openai` \| `anthropic` |
| `LLM_MODEL` | `LLM_MODEL` | `""` (API provider default) | Optional; used by `openai` and `anthropic` |
| `LLM_CLI_MODEL` | `LLM_CLI_MODEL` | `""` | Optional; Claude uses `sonnet`, Codex uses its configured default |
| `LLM_BASE_URL` | `LLM_BASE_URL` | `""` | For OpenAI-compatible / local servers, e.g. `http://localhost:11434/v1` |
| `LLM_API_KEY` | `LLM_API_KEY` (secret) | `""` | See validation rules |
| `LLM_DISABLE_THINKING` | `LLM_DISABLE_THINKING` | `false` | For local reasoning models (Qwen3, DeepSeek-R1): when true, asks the server to skip chain-of-thought via `chat_template_kwargs.enable_thinking=false` — typically a large latency win (measured ~124s → ~16s on a CV-tailoring call). Ignored by servers that don't support the flag |

Fields of `backend/config.py#Settings`. Provider-default and base-URL details are wired through `backend/llm/factory.py` (`make_llm_client`, used in `backend/main.py#lifespan`).

With `LLM_PROVIDER=auto`, JobPilot chooses `claude` on PATH, then `codex`, then OpenAI
when `LLM_BASE_URL`, `LLM_API_KEY`, or `OPENAI_API_KEY` is configured, then Anthropic
when `ANTHROPIC_API_KEY` is configured. Log in to the chosen CLI beforehand; executable
detection does not check authentication. Set an explicit provider to override this order.
If none is available, startup logs "no writing model", health reports `llm_key_set=false`,
and generation calls fail with that message while other services remain available.

CLI calls send prompts on stdin, remove `PYTHONPATH` from the child environment, and
use `LLM_TIMEOUT_SECONDS`. Claude runs without tools, settings sources, MCP servers,
or session persistence; schema responses come from `structured_output`. Codex runs
in a fresh temporary directory with the read-only sandbox and ephemeral sessions,
and returns its last-message file. `LLM_CLI_MODEL` is separate from API model names.

### Form model and prepare queue

The mode (off, automatic, local only, Claude only), your server's address and the model name are set in **Settings, Automation, Form model** and stored in the database. See [applying.md](applying.md#form-model-modes) for what each mode sends.

| Env var | Default | Effect |
|---|---|---|
| `FORM_MODEL_API_KEY` | empty | Optional key of your own model server. Read from the environment only, never from the database |
| `FORM_WORK_SECONDS` | `900` | Longest work on one form. Your waiting time does not count |
| `INPUT_PACE` | `1` | Pace of typing, mouse and scrolling: `0` has no pauses, `3` is slowest. The pauses of one form use at most 40 % of `FORM_WORK_SECONDS` |
| `FORM_MODEL_CALLS` | `90` | Model calls for one form; 10 are kept for the end |
| `HARNESS_MAX_ACTIONS` | `60` | Actions on one form |
| `WAITING_TABS_MAX` | `3` | Filled forms that may wait for you |
| `AUTOPILOT_TABS_MAX` | `6` | The same while autopilot is on; the larger of the two counts then |
| `ATTEMPTS_PER_DAY_MAX` | `30` | Forms started in one day, sent or not, after which autopilot starts no more of its own picks. Forms you queue yourself still start |
| `SAME_HOST_GAP_SECONDS` | `480,720` | Shortest and longest pause between two forms on one site |
| `OTHER_HOST_GAP_SECONDS` | `90` | Pause between two forms on different sites |
| `PREPARE_TICK_SECONDS` | `15` | How often the prepare queue looks for its next form |

`APPLY_MIN_GAP_SECONDS` was removed; the two gap settings replace it.

Stored in the database, set in Settings, not in the environment:

| Where in Settings | Stored as | Default | Effect |
|---|---|---|---|
| Search, "Adapt the CV to each job" | `search_settings.cv_tailoring_enabled` | on | Before a form is filled, JobPilot adapts the CV to the job and attaches it when every check passed; otherwise it attaches the base CV and the request says why. Off: always the base CV. See [Documents](architecture/documents.md#the-cv-of-a-prepared-form) |
| You, Profile, "How written texts refer to you" | `user_profile.text_voice` | avoid gendered forms | `feminine`, `masculine` or `neutral`, for every text JobPilot writes into a form |
| You, Profile, "Write in the posting's language even below B2" | `user_profile.write_below_b2` | off | Off: below B2 in the posting's language, a text is written in English when your level there is B2 or higher, else in the language of your CV, and kept simple. Your levels are read from the stored answer "Languages and levels" and from your CV. See [Written texts](architecture/form-driver.md#written-texts) |

A local form model writes texts and CV edits with a token limit and low reasoning effort (`chat_template_kwargs.reasoning_effort=low`). These are sent only to the server of the form model, never to a hosted provider. `LLM_DISABLE_THINKING` stays a separate switch for the generation model.

### Small decision model (`CAPTCHA_MODEL_*`)

| Env var | Default | Effect |
|---|---|---|
| `CAPTCHA_MODEL_URL` | empty | A System One endpoint. The [CAPTCHA solver](architecture/captcha.md) uses it, on a form that autopilot may send and on the older paths, and the [title gate](architecture/matching-and-shortlist.md#the-title-gate) rejects clear misfits with it. Empty: neither uses it |
| `CAPTCHA_MODEL_NAME` | `d1-2B` | Model name sent with each request |
| `CAPTCHA_MODEL_API_KEY` | empty | Optional bearer key |

`CAPTCHA_SOLVER_ENABLED` switches the solver only, not the title gate. The other `captcha_*` settings tune the solver; they are listed in [config-vars](reference/generated/config-vars.md). A hosted endpoint receives what the gate sends: what you are looking for, and job titles, companies and places.

### Sites in your own session

| Env var | Default | Effect |
|---|---|---|
| `SIGNED_IN_SITES` | empty | `linkedin`, `indeed`, `wttj`, comma separated: JobPilot may open these sites with your sign-in. Any other value stops startup. A choice made with `--sites` or in Settings, Search, Sites replaces it. LinkedIn and Indeed prohibit automation and may restrict your account |
| `LINKEDIN_READER_ENABLED` | `false` | Read matched LinkedIn job pages in the JobPilot Chrome. Also needs `linkedin` in `SIGNED_IN_SITES` |

### Decision model (older setup)

While the form model is off, `DECISION_MODEL_URL` turns on the form driver with a decision model.

| Env var | Default | Effect |
|---|---|---|
| `DECISION_MODEL_URL` | empty | System One endpoint |
| `DECISION_MODEL_API_KEY` | empty | Optional bearer key for that endpoint |
| `DECISION_MODEL_NAME` | `jev-latest` | Model name sent with each request |

For OpenJev on your own computer:

```env
DECISION_MODEL_URL=http://127.0.0.1:8009/v1/systemone
DECISION_MODEL_NAME=jev-latest
```

For hosted Jev, use `DECISION_MODEL_URL=https://api.typesafe.ai/v1/systemone` and set `DECISION_MODEL_API_KEY`. Decision requests include your profile values, job title and company, page text and recent actions. A local endpoint keeps them on your computer or server; the hosted endpoint sends them to TypeSafe. Free-text answers then come from the writing provider (`LLM_PROVIDER`), which receives your CV source, profile, the question, nearby page text and job context. No writer is required for profile filling.

### Browser agent (`BROWSER_LLM_*`)

| Env var | Field | Default | Required? |
|---|---|---|---|
| `BROWSER_LLM_PROVIDER` | `BROWSER_LLM_PROVIDER` | `openai` | `openai`, or `anthropic` with an OpenAI-compatible `BROWSER_LLM_BASE_URL` |
| `BROWSER_LLM_MODEL` | `BROWSER_LLM_MODEL` | `""` | Optional |
| `BROWSER_LLM_BASE_URL` | `BROWSER_LLM_BASE_URL` | `""` | OpenAI-compatible endpoint |
| `BROWSER_LLM_API_KEY` | `BROWSER_LLM_API_KEY` (secret) | `""` | See validation rules |

CLI providers supply text generation only. Tier 2 still needs a configured browser
endpoint or API key; otherwise it logs a warning and returns the application URL
for manual completion without starting the browser agent.

> Changes to any `LLM_*` / `BROWSER_LLM_*` value are **applied on restart** — clients are constructed once in the lifespan, not per-request.

### Using a local / self-hosted OpenAI-compatible server

Set the provider to `openai` and point `*_BASE_URL` at the server. Local endpoints usually need no key; any non-empty value works if one is required. Example (`.env.example:58-64`):

```env
LLM_PROVIDER=openai
LLM_BASE_URL=http://localhost:11434/v1     # Ollama
# LLM_BASE_URL=http://<your-server>:8080/v1 # llama.cpp server on your network
LLM_MODEL=Qwen3.6-27B-MTP                  # must match the served model id
```

---

## Credentials

| Env var | Field | Default | Required? |
|---|---|---|---|
| `OPENAI_API_KEY` | `OPENAI_API_KEY` (secret) | `""` | Fallback key for `openai`-provider roles when the generic `*_API_KEY` is empty |
| `ANTHROPIC_API_KEY` | `ANTHROPIC_API_KEY` (secret) | `""` | Required if generation provider is `anthropic` (or set `LLM_API_KEY`) |
| `SERPAPI_KEY` | `SERPAPI_KEY` (secret) | `""` | Declared in the settings; no code reads it |
| `CREDENTIAL_KEY` | `CREDENTIAL_KEY` (secret) | `""` → auto-generated | See below |

`OPENAI_API_KEY` and `ANTHROPIC_API_KEY` are per-provider keys used when the generic role key (`LLM_API_KEY` etc.) is empty.

### `CREDENTIAL_KEY` — generation, persistence, and the Docker caveat

`CREDENTIAL_KEY` is a Fernet key that **encrypts every stored credential** — `SiteCredential` rows, Gmail OAuth tokens, and OAuth-state HMACs in `jobpilot.db`.

- **Auto-generation**: if empty after load, `backend/config.py#_stored_or_new_credential_key` generates a new Fernet key (`Fernet.generate_key()`) and **writes it back into `.env`** at the project root (replacing an existing `CREDENTIAL_KEY=` line, or appending one, or creating the file). This runs once on first launch — no installer needed.
- **Docker**: the container keeps the key in the data folder (`credential.key`, mode 0600) and reuses it at each start (`docker/supervisor.py`). A `CREDENTIAL_KEY` in the environment wins.
- **No recovery**: losing the key means re-entering every site credential and re-running the Gmail OAuth flow. Back the generated value up to a password manager before editing `.env` again (`.env.example:13-21`). See [the encryption key](architecture/security.md#the-encryption-key).

---

## Job-site accounts

The shared job-site password saved in the app is encrypted with `CREDENTIAL_KEY`
on the profile row. `JOB_SITE_PASSWORD` is an optional environment fallback;
the app value takes precedence. Clearing the app value restores the environment
fallback. If both are empty, email/password sign-up is disabled; Google sign-in
remains available. The password endpoint accepts 8–128 characters, or an empty
string to clear it, and returns only whether a password is set and its source.

Settings → Search → Sites → **Job-site accounts** lists accounts recorded by the harness,
including their sign-in method, email, status, creation time, last use, and login
link. The registry stores encrypted email, with the shared password kept only on
the profile. Existing legacy credentials stay unchanged and are excluded from
the registry. Deleting a registry entry removes JobPilot's record, not the
account on the external site or its browser session.

The daily limit counts registry entries created during the computer's current
local calendar day, including failed and signed-in entries as a conservative
quota measure. Updating an older entry does not count it again. Local midnight
boundaries account for daylight-saving changes; stored timestamps remain UTC.

---

## App & server settings (`JOBPILOT_*`)

| Env var | Field | Default | Notes |
|---|---|---|---|
| `JOBPILOT_HOST` | `jobpilot_host` | `127.0.0.1` | Bind host. Keep it on a loopback address: there is no authentication for remote access |
| `JOBPILOT_PORT` | `jobpilot_port` | `8000` | Bind port |
| `JOBPILOT_LOG_LEVEL` | `jobpilot_log_level` | `info` | Log level |
| `JOBPILOT_SCRAPER_HEADLESS` | `jobpilot_scraper_headless` | `true` | Run the browser scraper headless |
| `JOBPILOT_APPLY_HEADLESS` | `jobpilot_apply_headless` | `false` | Tier-2 apply uses a *visible* browser by default so you can watch and intervene on logins and captchas. Set true for headless/server/Docker runs with no display. The apply browser always launches with container-safe Chromium flags (`--no-sandbox` / `--disable-dev-shm-usage`), so headless works in Docker |
| `JOBPILOT_AUTO_SUBMIT_ENABLED` | `jobpilot_auto_submit_enabled` | `false` | Allows the `auto` apply method (JobPilot clicks the final submit). Off by default; enabling it still requires owner review and destination verification. [Autopilot](applying.md#autopilot) gives the same permission, and sends from the queue without a review. With both off, `POST /api/applications/{id}/apply` rejects `auto` with 409 and the UI hides Auto. Assisted and manual apply are unaffected. |
| `JOBPILOT_AUTOPILOT` | `jobpilot_autopilot` | `false` | Switches on [autopilot](applying.md#autopilot) for this run, as if you had confirmed it in Settings. Its options stay as saved, and a saved pause still holds |
| `JOBPILOT_ALLOWED_HOSTS` | `jobpilot_allowed_hosts` | `""` | Extra `Host` header names (comma-separated) accepted besides loopback and the hosts of `JOBPILOT_ALLOWED_ORIGINS`. Only needed behind a local reverse proxy; any other Host gets 403 (DNS-rebinding defence). |
| `JOBPILOT_DATA_DIR` | `jobpilot_data_dir` | `./data` | Resolved to absolute path under project root if relative |
| `JOBPILOT_ALLOWED_ORIGINS` | `jobpilot_allowed_origins` | `http://localhost:5173,http://127.0.0.1:5173,http://localhost:8000,http://127.0.0.1:8000` | Comma-separated CORS origins |

`JOBPILOT_ALLOWED_ORIGINS` is split on commas and trimmed into the CORS allow-list in `backend/main.py`. Set it if you serve the frontend behind a reverse proxy or a non-default host.

---

## Models

Model names are configured via `LLM_MODEL` for API generation, `LLM_CLI_MODEL` for CLI generation, and `BROWSER_LLM_MODEL` for the browser agent. Each is optional; when empty the provider adapter uses its default.

---

## Feature flags

| Env var | Field | Default | Effect |
|---|---|---|---|
| `SCRAPLING_ENABLED` | `SCRAPLING_ENABLED` | `true` | Enables the plain signed-out page fetcher and, with it, the paced search of the job boards. When false, no `ScraplingFetcher` is constructed and the job boards are not searched at all: a browser agent keeps no request budget, so it never stands in |
| `APPLY_TIER1_ENABLED` | `APPLY_TIER1_ENABLED` | `true` | Enables the Tier 1 Playwright direct filler (mirrors `SCRAPLING_ENABLED`) |
| `APPLY_TIER2_MAX_STEPS` | `APPLY_TIER2_MAX_STEPS` | `25` | Step cap for one run of the browser agent; past it the run stops without submitting |
| `APPLY_TIER2_TIMEOUT_SECONDS` | `APPLY_TIER2_TIMEOUT_SECONDS` | `300` | Time cap for one run of the browser agent |

---

## Discovery monitor

| Env var | Field | Default | Effect |
|---|---|---|---|
| `MONITOR_ENABLED` | `MONITOR_ENABLED` | `false` | Schedules the monitor tick. Off: nothing polls |
| `MONITOR_TICK_SECONDS` | `MONITOR_TICK_SECONDS` | `30` | Seconds between ticks; each tick polls the sources that are due |
| `MONITOR_MAX_CONCURRENCY` | `MONITOR_MAX_CONCURRENCY` | `8` | Sources polled at the same time within a tick |
| `SHORTLIST_TICK_SECONDS` | `SHORTLIST_TICK_SECONDS` | `120` | How often the shortlist sorts new matches. It sorts nothing until you have saved criteria |
| `NTFY_URL` | `NTFY_URL` | empty | ntfy topic URL (`https://ntfy.sh/<topic>` or a self-hosted server) for alerts: a suitable new job, a form that needs you, an employer's answer, a disabled source. Empty: no outbound notification; new matches still reach the web app over the WebSocket. The topic name is the only protection: anyone who knows it can read the pushes |

Applied on restart. Per-source intervals are on the `job_sources` rows, not in `.env` (set with `interval_s` when a source is added). See [Getting started with the monitor](getting-started-monitor.md) for the owner's walkthrough and [Job scraping & sources](scraping.md#the-discovery-monitor) for the internals.

These monitor limits are fixed in code, not settings: LinkedIn job pages opened in the JobPilot Chrome are capped at 5 per poll and 80 per day, with 6–18 s between pages (`backend/monitor/linkedin_detail.py`); a failing source waits at most 6 h before its next try (`backend/monitor/poller.py`).

---

## Paced search of the job boards

A job board accepts few signed-out requests. These settings keep JobPilot inside what the site accepts; they are not a way to send more. Search pages and posting pages of one site share one budget, and its state is kept in the database across restarts.

| Env var | Field | Default | Effect |
|---|---|---|---|
| `BOARD_GAP_SECONDS` | `BOARD_GAP_SECONDS` | `480,720` | Shortest and longest gap, in seconds, between two requests to one site. Each gap is drawn at random between the two. The default gives about 6 requests per hour |
| `BOARD_DAILY_REQUESTS` | `BOARD_DAILY_REQUESTS` | `120` | Requests to one site per day (UTC) |
| `BOARD_BACKOFF_SECONDS` | `BOARD_BACKOFF_SECONDS` | `7200` | Silence after a refusal (HTTP 403, 429 or 999, a sign-in wall, a check page) that names no wait. Doubled at each refusal in a row. Never shorter than the longest gap. A `Retry-After` header is honoured |
| `BOARD_BACKOFF_MAX_SECONDS` | `BOARD_BACKOFF_MAX_SECONDS` | `86400` | Longest silence after repeated refusals |
| `SEARCH_TICK_SECONDS` | `SEARCH_TICK_SECONDS` | `30` | How often the search plan looks for a request it may send. A tick sends at most one request per site, and most ticks send none |
| `SEARCH_REPEAT_HOURS` | `SEARCH_REPEAT_HOURS` | `0` | Hours after which the finished searches of a board start again by themselves, from the automation level **Find** on. `0` means 24. At the level **Off**, a cycle starts only when you press "Scan for Jobs". While no level was ever saved, `0` means never |
| `ENRICH_DAILY_MAX` | `ENRICH_DAILY_MAX` | `50` | Posting pages asked for signed out per day to read descriptions, best title first. Reading also stops while three times your daily application limit of jobs in "Apply first" wait, or ten times that limit of described jobs wait for a verdict |
| `CHROME_READ_GAP_SECONDS` | `CHROME_READ_GAP_SECONDS` | `120,300` | Shortest and longest wait, in seconds, between two pages (postings or searches) opened in the signed-in JobPilot Chrome. Only for a site that you allowed JobPilot to use with your sign-in. Each wait is drawn at random between the two |
| `CHROME_READ_DAILY` | `CHROME_READ_DAILY` | `150` | Pages opened in the signed-in JobPilot Chrome per site and day (UTC): postings, and searches where `CHROME_SEARCH_SITES` allows them. `0` switches that reader off: posting pages are then asked for signed out |
| `CHROME_SEARCH_SITES` | `CHROME_SEARCH_SITES` | empty | Boards whose results pages are opened in the signed-in JobPilot Chrome instead of signed out. Only `linkedin` works, and only for France today. It needs the site to be allowed in Settings |

After a refusal the gap of `BOARD_GAP_SECONDS` is doubled for that site, up to one hour, and comes back by a small step with each accepted request. The numbers are fixed in code: see [the request budget](architecture/job-discovery.md#the-request-budget).

Applied on restart. With the defaults, 12 keywords in 2 places are 24 searches on one board: about 4 hours, and about 8 hours while a description is read between every two searches. Lowering the gap brings the refusal back: about 6 requests in 15 minutes were refused in a measurement on LinkedIn on 2026-12-28, for more than 40 minutes. See [job discovery](architecture/job-discovery.md#the-request-budget).

---

## Service

`./jobpilot install-service` (Linux) starts JobPilot with your session, restarts it after a failure and checks it every 15 minutes. It prints the three unit files before it writes them; `./jobpilot uninstall-service` removes them and stops JobPilot. Run `uv sync` first. Run the command again after you change the port.

The check sends one `NTFY_URL` alert when JobPilot does not answer or cannot read its database, and, with `MONITOR_ENABLED=true`, when no search has ever completed or no source has worked for 3 hours. It waits 10 minutes and checks again before it sends. It sends one more alert when JobPilot works again. The computer is not woken for it. While postings are read and forms are filled, JobPilot asks GNOME not to suspend; without `gnome-session-inhibit` this does nothing.

## Files in the data directory

Some behaviour is set by files in the data directory (`JOBPILOT_DATA_DIR`, default `./data`) rather than by `.env`:

| File | Effect |
|---|---|
| `my_skills.txt` | Your skills, one per line (`name \| alias \| alias`). When it lists at least one skill, jobs are scored against it instead of the skills read from the CV. Read and replace it with `GET` / `PUT /api/settings/skills`. Example: `scripts/defaults/my_skills.example.txt`. See [Matching](matching.md#your-own-skill-files-data-directory) |
| `skills.txt` | Optional. Replaces the bundled skill vocabulary (`backend/matching/data/skills.txt`) |
| `jobpilot-chrome/` | The JobPilot Chrome's own profile, where your sign-ins are kept, unless `--chrome-profile` chose another folder. Never your everyday Chrome profile. Requires Google Chrome (`google-chrome` on the PATH) |
| `choices.json` | What you chose with `--chrome-profile`, `--sites` or the switches in Settings, and which sites are paused because you are signed out. Delete it to return to `.env` and the default profile |
| `.session_secret` | Per-installation key. Every POST/PUT/PATCH/DELETE under `/api` must send it, as the `jobpilot_session` cookie (the web app does this) or the `X-JobPilot-Session` header (for `curl` and scripts). Created on first start |

---

## Timeouts (seconds)

| Env var | Field | Default | Notes |
|---|---|---|---|
| `TECTONIC_TIMEOUT_SECONDS` | `TECTONIC_TIMEOUT_SECONDS` | `60.0` | LaTeX (Tectonic) compile timeout — fail loudly instead of hanging |
| `LLM_TIMEOUT_SECONDS` | `LLM_TIMEOUT_SECONDS` | `180.0` | LLM request timeout. Defaults to 180 because local reasoning models can take 100s+ on a single CV-tailoring call |

---

## Gmail integration

All optional — leave empty to disable. Obtain client credentials at `console.cloud.google.com` (`.env.example:46-52`).

| Env var | Field | Default | Notes |
|---|---|---|---|
| `GMAIL_CLIENT_ID` | `GMAIL_CLIENT_ID` | `""` | OAuth client id |
| `GMAIL_CLIENT_SECRET` | `GMAIL_CLIENT_SECRET` (secret) | `""` | OAuth client secret |
| `GMAIL_REDIRECT_URI` | `GMAIL_REDIRECT_URI` | `http://localhost:8000/api/gmail/oauth/callback` | Must match the registered redirect URI |
| `GMAIL_BACKFILL_DAYS` | `GMAIL_BACKFILL_DAYS` | `30` | Days of history to backfill on first connect |
| `GMAIL_POLL_INTERVAL_MINUTES` | `GMAIL_POLL_INTERVAL_MINUTES` | `5` | Polling cadence for new mail |
| `MAILBOX_POLL_INTERVAL_MINUTES` | `MAILBOX_POLL_INTERVAL_MINUTES` | `30` | Least time between two reads of the mail list in the JobPilot Chrome (at least 5). Used only when the owner switched reply tracking on in Settings and no Gmail connection exists |
| `MAILBOX_LOOKBACK_DAYS` | `MAILBOX_LOOKBACK_DAYS` | `60` | How long after it was sent an application is still watched for replies in that mailbox |

---

## Startup validation rules (`validate_runtime_config`)

`Settings.validate_runtime_config()` returns a list of human-readable generation-provider problems; the lifespan **refuses to start** if non-empty. `auto` with no available writer is allowed and logs a warning. `Settings.validate_browser_llm_config()` checks the browser role separately; its problems warn and disable Tier 2.

The credential helper `is_configured()` (`backend/config.py#Settings.is_configured`) treats `""` and the literal `"placeholder"` as not-configured, and transparently unwraps `SecretStr`.

### Generation (`LLM_PROVIDER`)

| Provider | Requirement |
|---|---|
| invalid value | Must be one of `auto` \| `claude` \| `codex` \| `openai` \| `anthropic` |
| `auto` | No requirement; missing writing model is a warning |
| `claude` / `codex` | Selected executable must be on PATH; log in before generation |
| `openai` | `LLM_BASE_URL` (local/self-hosted) **or** `LLM_API_KEY` **or** `OPENAI_API_KEY` |
| `anthropic` | `ANTHROPIC_API_KEY` (or `LLM_API_KEY`) |

### Browser agent (`BROWSER_LLM_PROVIDER`)

| Provider | Requirement |
|---|---|
| invalid value | Must be `openai`, or `anthropic` with an OpenAI-compatible base URL |
| `openai` | `BROWSER_LLM_BASE_URL` **or** `BROWSER_LLM_API_KEY` **or** a provider API key |
| `anthropic` | `BROWSER_LLM_BASE_URL` is required; browser-use uses the OpenAI-compatible endpoint |

For `openai`-type roles, a configured `*_BASE_URL` (a local/self-hosted server, where the key is usually ignored) satisfies the requirement on its own; otherwise a hosted-OpenAI key is required (`_openai_compatible_ok`, `backend/config.py#Settings`).

On a generation configuration error the lifespan raises `RuntimeError` pointing you at the setup scripts (`scripts/setup.sh` / `scripts/setup.ps1`) or `.env.example`. Browser configuration errors never prevent startup.

---

## Related

- [System overview](architecture/README.md), [security](architecture/security.md), [deployment](deployment.md)
- [Config & Database module](architecture/configuration-and-database.md) — settings, DB engine, app entry point
- [LLM module](architecture/llm.md) — provider clients and the factory
- [User guide](user-guide.md) — onboarding and day-to-day use
- [API reference](api-reference.md) — REST + WebSocket endpoints
- [README](../README.md) — project overview and quick start
