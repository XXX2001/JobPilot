# Gmail

**Audience:** anyone who changes the Gmail connection, the classification of replies or the alerts.

This page says how JobPilot reads the owner's Gmail through Google's API, what it stores and when it alerts. Read it before you change `backend/gmail/` or the Gmail routes.

## What it is

The module, built for one inbox, connects it with OAuth (the Google consent flow) with the read-only scope. It polls for new messages, stores headers and the short preview text (snippet), and puts each message in a category with fixed text patterns. It lets the owner link a message to an application. It never sends, changes or deletes mail, stores no message body, and does not change an application's status from a mail.

It is not the only mail reading in JobPilot. The form driver reads verification mail through the signed-in JobPilot Chrome, which needs no OAuth. That path is described in [accounts-and-mailbox.md](accounts-and-mailbox.md). The API connection described here does not feed the driver, and the driver stores no rows in these tables.

## What lives where

| File | What it holds | Rule it must keep |
|---|---|---|
| `backend/api/gmail_auth.py` | Start, callback and disconnect | Only the read-only scope; signed state |
| `backend/api/gmail.py` | Status and manual sync | |
| `backend/gmail/credentials.py` | Encrypted refresh token | Never stored in clear |
| `backend/gmail/auth.py` | Access token cache | Access tokens stay in memory |
| `backend/gmail/client.py` | Gmail REST calls | Read calls only; metadata format |
| `backend/gmail/sync.py` | `GmailSyncWorker` | The cursor moves only after a complete pass |
| `backend/gmail/classifier_heuristics.py` | Categories | No model, no network |
| `backend/api/correspondence.py` | Links between mails and applications | Only the owner links |
| `backend/models/gmail.py` | Three tables | |

## How it works

### Connect

`backend/api/gmail_auth.py#oauth_start` sends the browser to Google. The `state` value is signed with `CREDENTIAL_KEY` and lives ten minutes (`backend/api/gmail_auth.py#_sign_state`). `backend/api/gmail_auth.py#oauth_callback` checks it first, also when Google reports a refusal (the error is sent on URL-encoded to the settings page), then exchanges the code, reads the address and saves the refresh token, encrypted (`backend/gmail/credentials.py#save_credential`). Disconnect revokes the token at Google, without failing if that call fails, and deletes the credential row (`backend/api/gmail_auth.py#disconnect`).

### Sync

A scheduler job runs `backend/main.py#_run_gmail_poll` for each enabled account. The button calls `backend/api/gmail.py#sync_now`. Both reach `backend/gmail/sync.py#GmailSyncWorker.sync_now`.

1. The first pass lists messages of the Primary tab from the last `GMAIL_BACKFILL_DAYS` days, and remembers the account's history id.
2. Later passes ask only for messages added since that id. If Google no longer has it (HTTP 404), the first pass runs again.
3. Messages already stored are not downloaded again.
4. Each message is fetched as metadata. Rate limits, server errors and lost connections are retried twice (`backend/gmail/sync.py#GmailSyncWorker._safe_get`). A message that Gmail will never serve is skipped.
5. Sent, draft, spam, trash and non-personal category mail is dropped (`backend/gmail/sync.py#GmailSyncWorker._persist_one`).
6. The row is classified and saved. A WebSocket event tells the open pages.
7. If any download failed, the history id stays, so the next pass tries again.

When Google answers the token refresh with `invalid_grant` (revoked or expired), the credential is disabled: polling stops and the status route says not connected until a new consent (`backend/gmail/auth.py#GmailTokenManager`).

### Classification

`backend/gmail/classifier_heuristics.py#classify` returns a category, a confidence of at most 0.85 and the applicant tracking system (ATS, the employer's recruiting software) when the sender domain is known.

The order matters: known job-board alert senders are `noise`; then `rejection`; then `offer`; then `interview_invite`; a mail from a known ATS with none of these is `ats_ack` (acknowledgement); the rest is `unknown`. English and French patterns exist. The French ones read sentence by sentence and ignore conditional, negated and process wording.

### Alerts

An alert goes through ntfy (a push notification service) with a fixed text that names no sender and no subject (`backend/monitor/notify.py#notify_text`). All of these must hold:

- the category is `interview_invite` or `offer`;
- the mail, or an earlier one of its thread, shows evidence of an application (`backend/gmail/classifier_heuristics.py#about_an_application`);
- this is not the first pass, and Google's receipt time is no older than one hour before the last sync.

At most one alert per pass.

### Linking

The Inbox page lists messages that are not linked and not `noise`, at most 200 (`backend/api/correspondence.py#list_unlinked`). Linking the same message twice is refused. Linking adds a row and sets the application's last correspondence time to the time of linking, not of the mail (`backend/api/correspondence.py#link`). The follow-up scan counts its days from the later of that time and the application time ([data-model.md](data-model.md)). Removing a link sets that time back to the newest remaining link, or empty.

## Interfaces

- Routes under `/api/gmail` and `/api/correspondence`: see [api-routes.md](../reference/generated/api-routes.md).
- WebSocket messages for sync progress and new mail, defined in `backend/api/ws_models.py#GmailMessageReceived`.
- Calls Google's OAuth and Gmail endpoints, and ntfy.
- Tables: [db-tables.md](../reference/generated/db-tables.md).
- Interface: the connect card `frontend/src/lib/components/GmailConnectCard.svelte` and the Inbox page `frontend/src/routes/inbox/+page.svelte`.

## Rules

- The only scope asked is read-only. `backend/api/gmail_auth.py#PHASE_1_SCOPES`.
- A callback with a bad or old state is refused. `backend/api/gmail_auth.py#_verify_state`; `tests/test_gmail_oauth_routes.py#test_oauth_callback_with_bad_state_rejects`.
- The history id does not move past a download that failed and could succeed later, or that failed on the account (HTTP 401, 403). A message Gmail will never serve does not hold it. `backend/gmail/sync.py#GmailSyncWorker`; `tests/test_gmail_sync.py#test_download_errors_persist_others_and_only_permanent_ones_allow_cursor_advance`.
- The first pass sends no alert. `tests/test_gmail_sync.py#test_first_sync_sends_no_alert`.
- An alert holds no private text. `tests/test_gmail_sync.py#test_alert_contains_no_private_text`.
- A matching word alone does not alert. `tests/test_gmail_sync.py#test_private_mail_with_a_matching_word_does_not_alert`.

## Settings

| Name | Effect |
|---|---|
| `GMAIL_CLIENT_ID`, `GMAIL_CLIENT_SECRET` | The owner's Google OAuth client; without them the connection answers 503 |
| `GMAIL_REDIRECT_URI` | Callback address registered at Google |
| `GMAIL_BACKFILL_DAYS` | Reach of the first pass |
| `GMAIL_POLL_INTERVAL_MINUTES` | Time between passes |
| `CREDENTIAL_KEY` | Encrypts the refresh token and signs the state |
| `NTFY_URL` | Where alerts go; empty means no alert |

Values and defaults: [config-vars.md](../reference/generated/config-vars.md). Google setup: [gmail.md](../gmail.md).

## Tests

`tests/test_gmail_auth.py`, `tests/test_gmail_classifier.py`, `tests/test_gmail_classifier_property.py`, `tests/test_gmail_credentials.py`, `tests/test_gmail_models.py`, `tests/test_gmail_oauth_routes.py`, `tests/test_gmail_scheduler.py`, `tests/test_gmail_smoke.py`, `tests/test_gmail_sync.py`, `tests/test_gmail_ws.py`. Google is faked.

## Known limits

- Status and manual sync use the first account only.
- Patterns miss wording they do not know, and French and English only are covered. English interview and offer patterns do not require evidence of an application, so the category label can be wrong. Alerts do require it.
- The links table has no unique constraint; the route checks for a duplicate before it adds one.
- Disconnecting keeps the stored message rows.
- The manual sync and the poll use separate worker objects, so their per-account lock does not cover each other. The unique message id prevents duplicate rows.
- Behaviour against the live Gmail API is not established here.

## Related

[accounts-and-mailbox.md](accounts-and-mailbox.md), [data-model.md](data-model.md), [gmail.md](../gmail.md).
