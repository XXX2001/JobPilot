# Security and privacy

**Audience:** anyone who adds a route, sends data to a service, stores a secret or writes a log line.

This page describes who may call the backend, what is encrypted, what never goes to logs or models, and which outside service receives which data. Read it before you change `backend/security/`, `backend/api/access.py` or any code that sends data out.

## What it is

JobPilot is a local app for one person. It has no user accounts and no remote access. It protects against web pages that try to command the local server, limits what leaves the computer and encrypts a few stored secrets. It does not protect against other programs of the same user on the same computer.

## What lives where

| File | What it holds | The rule it must keep |
|---|---|---|
| `backend/api/access.py` | Host, origin and session checks | Guards every HTTP request and WebSocket |
| `backend/security/sanitizer.py` | Cleaning of untrusted text and links | Job text from the source adapters passes through it, and so does text in the prompts of the writing model, the older fillers and the shortlist. The form driver does not use it |
| `backend/gmail/credentials.py` | Encryption of the Gmail refresh token | No encryption without a key |
| `backend/applier/harness/accounts.py` | Job-site password and account records | A damaged password is an error, not a fallback |
| `backend/applier/harness/account_flow.py` | Password entry and redaction | The password reaches only password inputs |
| `backend/applier/harness/form_config.py` | Form model address rules | Plain HTTP to a public address needs a second yes |
| `backend/monitor/notify.py` | Phone notifications | Anyone with the topic can read them |
| `backend/__init__.py` | Turns off browser-use telemetry and cloud sync | Set before browser-use is imported |

## How it works

### Access boundary

`backend/api/access.py#AccessBoundary` is a middleware (code that sees each request before the routes). Only CORS runs before it, so that its refusals carry the CORS headers.

1. The `Host` header must be a loopback name, the host of an allowed origin, or a name from `JOBPILOT_ALLOWED_HOSTS`. This blocks DNS rebinding, where a web page points its own name at your computer.
2. A request that changes state (POST, PUT, PATCH, DELETE under `/api`) and every WebSocket needs the session secret, as a cookie or the `X-JobPilot-Session` header. It must not come from an unknown `Origin` or be marked cross-site.
3. The secret is created once and kept in a file of mode 600 in the data folder (`backend/api/access.py#load_or_create_secret`). The route `/api/session` sets it as an HttpOnly, SameSite=Strict cookie (`backend/main.py#establish_session`).
4. `/handover` and its socket `/handover/ws` are the one exception (`backend/api/access.py#PHONE_PATHS`): the page for the owner's phone has no cookie and may be asked for under the tailnet name the owner chose. Who is served, and what the link protects, is on [Phone hand-over](phone-handover.md#who-is-served).

Cross-origin resource sharing (CORS) is limited to `JOBPILOT_ALLOWED_ORIGINS`. The launcher and service bind `127.0.0.1`; Compose publishes on `127.0.0.1` only.

### Secrets

| Stored item | Protection |
|---|---|
| Gmail refresh token | Encrypted with Fernet (`backend/gmail/credentials.py#encrypt_refresh_token`) |
| Shared job-site password saved in the app | Encrypted (`backend/applier/harness/accounts.py#set_job_site_password`); never returned by the API |
| Account email per job site | Encrypted (`backend/applier/harness/accounts.py#record_account`); no password stored per site |
| Gmail access token | Memory only (`backend/gmail/auth.py#GmailTokenManager`) |
| API keys, Gmail client secret, `JOB_SITE_PASSWORD` | Plain text in `.env` or the environment |
| Everything else: profile, answers, CV files, job data, mail subjects and snippets | Plain text in the database and data folder |

The key is `CREDENTIAL_KEY`. It comes from the environment or `.env`; if empty, it is generated and written to `.env` with mode 600 (`backend/config.py`). In the container it is read from the environment, else created in a mode 600 file in the data folder (`docker/supervisor.py#prepare_credential_key`), beside the database that it protects. A lost key makes the encrypted items unreadable. The same key signs the Gmail sign-in state value (`backend/api/gmail_auth.py#_sign_state`).

### The encryption key

- **Loss.** There is no recovery. Save the job-site password again in Settings and connect Gmail again. The emails of accounts on record cannot be read any more either.
- **Change.** There is no script for it. Disconnect Gmail and remove the job-site password in Settings, set the new `CREDENTIAL_KEY`, restart, then connect and save again.
- **Backup.** `scripts/backup_db.py` copies the database, not `.env`. Keep the key in a password manager, not beside the database backup: the two together give every secret in plain text. After a new installation, put the old key back before the first start.

### What is never sent or logged

- The job-site password is not given to any model. It is typed by code into visible password inputs, and `backend/applier/harness/account_flow.py#AccountFlow.clean` replaces echoes of it, also encoded or cut, with "[redacted]" in text that goes to models and results. Password and code fields are blacked out in the screenshots.
- Password route errors do not echo the input.
- The form model address is not logged and is shown only to a local caller (`backend/api/form_model.py#get_form_model`). The `httpx`, `httpcore` and `openai` loggers are limited to warnings.
- `ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `LLM_API_KEY` and `BROWSER_LLM_API_KEY` are removed from the environment of the Claude and Codex programs; other variables stay (`backend/llm/providers/cli_agents.py#_run_cli`).
- A redirect from your form model server is not followed.
- Discovery adapter requests carry no cookie and no authorization header (`backend/scraping/sources/base.py#send_logged_out`).
- Browser-use telemetry and cloud sync are off.

### Untrusted text

Job pages and mail are data written by strangers. `backend/security/sanitizer.py#sanitize_for_prompt` removes control and invisible characters and model markup, drops separator lines, logs lines that look like instructions (first 100 characters), keeps them, and cuts the text to a limit. `backend/security/sanitizer.py#wrap_untrusted` adds data delimiters; the shortlist uses it. `backend/security/sanitizer.py#sanitize_url` accepts only HTTP and HTTPS, and refuses `localhost` names and literal private, loopback and link-local addresses. These measures reduce, and do not remove, prompt injection. The stronger limits are in code: see the send guard and the site rules in [applying.md](../applying.md) and [browser-profile.md](browser-profile.md).

### Which service receives which data

| Service | When | What it receives |
|---|---|---|
| Job source APIs and public pages (Greenhouse, Lever, Ashby, SmartRecruiters, LinkedIn guest search, Indeed, custom sites) | Discovery | Search words and location. The monitor adapters are logged out. The page scraper of the batch search may load a sign-in that it saved for a site other than LinkedIn, Indeed and Welcome to the Jungle (`backend/scraping/adaptive_scraper.py#session_allowed`) |
| LinkedIn job pages in your session | Monitor matches: only with the reader and the switch on | Page views from your account |
| LinkedIn pages in your session | Board search: the sign-in switch on; results pages also need `CHROME_SEARCH_SITES` ([job discovery](job-discovery.md#reading-postings-in-the-signed-in-chrome)) | Page views from your account, and for a search the search words and place (`backend/scraping/chrome_reader.py#ChromePostings`) |
| Employer and job sites | Filling or sending a form | The values and documents typed or uploaded into that form |
| Form model: your server, or Claude through the Claude program | Confirmed mode in Settings | Form text and questions, screenshots with password and code fields blacked out, stored answers and profile facts; for free text also your CV source as stored; for the shortlist postings, criteria and CV text with contact details removed where recognised (`backend/monitor/shortlist.py#_models`, `backend/api/form_model.py#WHAT_IS_SENT`) |
| Decision model (`DECISION_MODEL_URL`) | Form driver without a form model | Profile values, job details, page text and recent actions |
| Yes/no model (`captcha_model_url`) | When set: one reCAPTCHA attempt ([captcha](captcha.md)) and the [title gate](matching-and-shortlist.md#the-title-gate) | Pictures of the CAPTCHA tiles; for the gate, job titles with a short brief of your search, written without names or contact details (`backend/monitor/title_gate.py#_brief`) |
| Writing model (Claude or Codex program, OpenAI-compatible or Anthropic API) | CV and letter generation, CV import, description enrichment, web page extraction, older fillers, free-text answers without a form model, shortlist when the form model is off | Job text and your CV or CV body; the import sends the text of your PDF; page extraction sends page content; fillers send form content and your details |
| Browser-agent model (`BROWSER_LLM_*`) | Older browser-agent filler | Page content and your details |
| ntfy (`NTFY_URL`) | Alerts | With the [phone page](phone-handover.md) on: the link of a waiting tab. Short texts: new match, sign-in needed, CAPTCHA, your click needed, employer answered, waiting form counts, model outage, watchdog state, and "Source disabled" without the source name or the error |
| Gmail API | Mailbox connected | Read-only access; JobPilot asks for headers and the snippet and classifies them locally (`backend/gmail/sync.py#GmailSyncWorker`) |
| Gmail in the JobPilot Chrome | Account sign-up needs a code or link | JobPilot reads unread mail in your signed-in mailbox; a mail that it opens becomes read (`backend/applier/harness/mailbox.py#wait_for_verification`) |
| Gmail in the JobPilot Chrome | Reply tracking switched on in Settings, no Gmail connection | Google receives page views of your own mailbox, a request for the unread feed of each account signed in to this Chrome (to find the one with your address), and one search that holds a date only. JobPilot reads the mail list (sender, subject, preview line, date, unread), opens no mail and changes nothing. Rows that fit no sent application are dropped in memory; the kept ones are stored on this computer and sorted there without a model. Nothing of them goes to another service; the alert through ntfy is a fixed text (`backend/gmail/mailbox_tracking.py#decide`, [gmail.md](gmail.md#replies-read-in-the-jobpilot-chrome)) |
| Google sign-in | Employer site offers it | The account you are signed in with; JobPilot types nothing on Google pages |

Form model address rules (`backend/applier/harness/form_config.py#address_problem`): HTTPS, `localhost`, loopback and Tailscale address ranges are accepted; other plain HTTP needs your confirmation; addresses with user information, a query or a fragment are refused.

## Interfaces

The middleware is added in `backend/main.py`. The frontend obtains the session from `/api/session`. Routes: [api-routes.md](../reference/generated/api-routes.md).

## Rules

- State changes and WebSockets need the session and a trusted origin. `backend/api/access.py#AccessBoundary`; `tests/test_access_boundary.py#test_state_change_without_session_is_rejected`, `tests/test_access_boundary.py#test_websocket_requires_session_and_trusted_origin`.
- An unknown host is refused, also for reads. `tests/test_access_boundary.py#test_unknown_host_header_is_rejected_for_reads_too`.
- A new route that changes state must use POST, PUT, PATCH or DELETE under `/api`, or the guard does not see it.
- The container publishes on loopback only. `tests/test_privacy_defaults.py#test_compose_publishes_only_on_loopback`.
- The password is never returned or echoed. `tests/test_job_site_accounts.py#test_password_put_get_encrypts_and_never_returns_secret`, `tests/test_job_site_accounts.py#test_invalid_password_requests_are_rejected_without_echo`.
- A page echo of the password does not leave. `tests/test_harness_account_flow.py#test_page_echo_cannot_leak_into_requests_or_result`.
- The form server address is not logged. `tests/test_api_form_model.py#test_redirect_is_not_followed_and_address_is_not_logged`.
- CV lines do not reach the log. `tests/test_shortlist.py#test_cv_lines_never_reach_the_log`.
- A "Source disabled" alert names no source. `tests/test_monitor_poller.py#test_auth_error_disables_source`.
- A failed push does not log the topic address. `tests/test_runtime_notes.py#test_a_failed_push_does_not_log_the_topic`.
- Alerts about a new match name no job or employer. `tests/test_monitor_notify.py#test_ntfy_post_names_no_job_employer_or_link`.
- A Gmail alert holds no private text. `tests/test_gmail_sync.py#test_alert_contains_no_private_text`.
- The mailbox reader stores and logs no mail that fits no sent application. `tests/test_mailbox_tracking.py#test_private_mail_is_not_stored_and_not_logged`.
- The mailbox reader opens no mail and types nothing on a Google page. `tests/test_gmail_chrome_list.py#test_the_list_is_read_without_opening_a_mail`, `tests/test_gmail_chrome_list.py#test_a_signed_out_mailbox_is_not_readable_and_nothing_is_typed`.
- Adapter requests carry no cookie or authorization. `tests/test_source_contract.py#test_request_carries_no_cookie_or_auth_header`.
- Child programs get no writing-model or browser-model API keys. `tests/test_cli_agents.py#test_child_env_has_no_pythonpath_or_api_keys`.

## Settings

Values: [config-vars.md](../reference/generated/config-vars.md).

| Name | Effect |
|---|---|
| `JOBPILOT_ALLOWED_ORIGINS` | Origins accepted by CORS and the guard; their hosts are accepted |
| `JOBPILOT_ALLOWED_HOSTS` | Extra host names, for a local reverse proxy |
| `CREDENTIAL_KEY` | Encryption key |
| `NTFY_URL` | Turns phone alerts on |
| `DECISION_MODEL_URL`, `LLM_PROVIDER`, `BROWSER_LLM_PROVIDER` | Choose who receives data |
| `JOBPILOT_AUTO_SUBMIT_ENABLED`, `JOBPILOT_AUTOPILOT` | Permit sending; see [applying.md](../applying.md) |

## Tests

`tests/test_access_boundary.py`, `tests/test_sanitizer.py`, `tests/test_privacy_defaults.py`, `tests/test_gmail_credentials.py`, `tests/test_job_site_accounts.py`, `tests/test_harness_account_flow.py` (local pages), `tests/test_api_form_model.py` (fake model servers), `tests/test_monitor_notify.py`.

## Known limits

- Read requests need no session, and `/api/session` gives the cookie to any caller that passes the host check. Any local process that can reach the port can read and command the app.
- The Chrome debug port has no authentication (see [browser-profile.md](browser-profile.md)).
- There is no remote access with authentication. Do not publish the port, and keep `JOBPILOT_HOST` on a loopback address.
- The uvicorn access log is not disabled by the launcher, so request paths with their query, such as the Gmail sign-in callback, are probably written to the launcher log (inferred from uvicorn defaults, not tested).
- The link check does not resolve host names, so a name that points to a private address passes.
- The Gmail callback puts its `error` query value unescaped into the redirect address (`backend/api/gmail_auth.py#oauth_callback`).
- Redaction of contact details from CV text is a best effort by patterns.
- How a model provider stores or uses what it receives: not established.

## Related

[runtime.md](runtime.md), [browser-profile.md](browser-profile.md), [configuration-and-database.md](configuration-and-database.md), [applying.md](../applying.md), [gmail.md](../gmail.md), [llm-providers.md](../llm-providers.md).
