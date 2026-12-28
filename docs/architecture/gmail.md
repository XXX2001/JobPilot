# Gmail

**Audience:** anyone who changes the Gmail connection, the reader of replies in the JobPilot Chrome, the classification of replies or the alerts.

This page says how JobPilot learns of employers' replies: through Google's API, or from the mail list of the JobPilot Chrome. It says what is stored and when an alert goes out. Read it before you change `backend/gmail/` or the Gmail routes.

## What it is

The module, built for one inbox, connects it with OAuth (the Google consent flow) with the read-only scope. It polls for new messages, stores headers and the short preview text (snippet), and puts each message in a category with fixed text patterns. It lets the owner link a message to an application. It never sends, changes or deletes mail, stores no message body, and does not change an application's status from a mail.

Mail rows have two sources, and only one works at a time:

- the **Gmail connection** (OAuth, Google's API), described first;
- the **mailbox in the JobPilot Chrome**, for an owner who has not connected Gmail: see [Replies read in the JobPilot Chrome](#replies-read-in-the-jobpilot-chrome). It is off until the owner switches it on, and idle while the connection exists.

Both store the same rows, use the same categories and send the same alert.

A third reading is separate: the form driver reads verification mail through the signed-in JobPilot Chrome during an account sign-up. That path is described in [accounts-and-mailbox.md](accounts-and-mailbox.md). It stores no rows in these tables.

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
| `backend/gmail/chrome_list.py` | Reads the mail list in a tab of the JobPilot Chrome | No click, no typing; nothing kept when the list is not as expected |
| `backend/gmail/mailbox_tracking.py` | Which rows are kept, the store, the links, when a read runs | A row that fits no sent application is dropped at once |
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

The order matters: known job-board alert senders are `noise`; then `rejection`; then `offer`; then `interview_invite`; then `info_request` (the employer asks for a document, an answer or a test; a sentence that only offers help does not count); then `ats_ack` (a confirmation that the application arrived, unless the preview goes on with "unfortunately" or "after careful consideration": the decision is then in the part that is cut off, and the row stays `unknown`). A mail from a known ATS with none of these is `ats_ack` too, with a lower confidence; the rest is `unknown`. English and French patterns exist. The French ones for rejection, interview and offer read sentence by sentence and ignore conditional, negated and process wording.

### Alerts

An alert goes through ntfy (a push notification service) with a fixed text that names no sender and no subject (`backend/monitor/notify.py#notify_text`). All of these must hold:

- the category is `interview_invite` or `offer`;
- the mail, or an earlier one of its thread, shows evidence of an application (`backend/gmail/classifier_heuristics.py#about_an_application`);
- this is not the first pass, and Google's receipt time is no older than one hour before the last sync.

At most one alert per pass.

### Linking

The Inbox page lists messages that are not linked and not `noise`, at most 200 (`backend/api/correspondence.py#list_unlinked`). Linking the same message twice is refused. Linking adds a row and sets the application's last correspondence time to the time of linking, not of the mail (`backend/api/correspondence.py#link`). The follow-up scan counts its days from the later of that time and the application time ([data-model.md](data-model.md)). Removing a link sets that time back to the newest remaining link, or empty.

## Replies read in the JobPilot Chrome

The owner signs in to Gmail in the JobPilot Chrome (`./jobpilot setup`). With the switch on, JobPilot reads the mail list there. No OAuth client is needed.

### When a read runs

A scheduler job looks every minute (`backend/gmail/mailbox_tracking.py#mailbox_tick`). `backend/gmail/mailbox_tracking.py#tick` reads only when all of these hold:

1. The owner switched it on (`backend/browser/choices.py#mailbox_tracking`). It is off by default.
2. The last attempt is at least `MAILBOX_POLL_INTERVAL_MINUTES` old (`backend/gmail/mailbox_tracking.py#due`). An attempt counts whether it worked or not, so a signed-out mailbox is asked once per interval. The time is kept in `choices.json` and survives a restart. A read that a form interrupted, and a Chrome that was not running or did not let JobPilot in, are tried again after 5 minutes (`backend/gmail/mailbox_tracking.py#_soon`).
3. No form is being filled, waits for its turn or is in the owner's hands (`backend/gmail/mailbox_tracking.py#busy`): the apply engine has no attempt in flight, which covers the wait for the owner's sign-in, CAPTCHA or press inside a form, and no phone link is live (`backend/applier/handover.py#any_live`). A form that was left to the owner counts for 15 minutes after it was left (`backend/gmail/mailbox_tracking.py#handed_over`). After that it does not: such tabs can wait for days, and the reader's tab opens in the background. When a form starts during a read, the read is cancelled, its tab is closed and nothing of it is stored (`backend/gmail/mailbox_tracking.py#_read_unless_busy`). The same holds when the owner switches the reader off during a read.
4. No Gmail connection exists (`backend/gmail/mailbox_tracking.py#api_connected`).
5. At least one sent application is open: status `applied`, `needs_verification`, `interview` or `offer`, sent within `MAILBOX_LOOKBACK_DAYS` (`backend/gmail/mailbox_tracking.py#open_applications`).
6. The JobPilot Chrome is running. It is never started for this.

### What is read

`backend/gmail/chrome_list.py#read_list` opens one background tab, reads and closes it.

- The tab may load `mail.google.com` only. Any other page, Google's sign-in included, is refused before the request leaves (`backend/applier/harness/mailbox.py#keep_on_gmail`), so there is no Google account page to type or click on. The reader holds no click and no typing at all.
- It shows the search `after:<day> -in:sent -in:draft -in:chats`, where the day is one day before the oldest open application was sent (`backend/gmail/chrome_list.py#search_url`). Later pages of the search are loaded only while a page ends with mail newer than the last read, at most `backend/gmail/chrome_list.py#MAX_PAGES`.
- From each row it reads the sender's name and address, the subject, the preview line, whether the row is unread, and the numbers of the conversation and of its newest mail (`backend/gmail/chrome_list.py#_READ`). The time of the mail is taken from that number. No mail is opened, so nothing is marked read. A row whose newest sender is the owner is skipped: its preview line is the owner's own words (`backend/gmail/chrome_list.py#parse_rows`).
- Before the search, the reader asks Gmail's unread feed of up to 6 signed-in accounts which one has the profile's address (`backend/applier/harness/mailbox.py#_find_account`, as the verification reader does). Only the title of each feed is used. One read loads at most 6 feeds and 3 pages of the search.
- Each row goes at once through `backend/gmail/mailbox_tracking.py#decide`. A row that it does not keep leaves the reader nowhere: it is not stored, not logged and not sent anywhere. The log holds counts only.
- The mailbox of the profile's e-mail address is read when this Chrome is signed in to it. Otherwise the first mailbox is read, and the Settings card says "this mailbox is not the address on your applications: answers may arrive elsewhere". The two addresses are compared in memory and neither is logged. When Gmail's page names no address, nothing is said.

**Not readable.** When there is no Google session, when Gmail leads to a sign-in page, when the page is not the search that was asked for, or when the list is not in the expected structure (a consent page, a CAPTCHA, a changed page), the read ends with `backend/gmail/chrome_list.py#NotReadable`. Nothing is kept. The state "mailbox not readable: sign in again with ./jobpilot setup" is recorded for the Settings card, and the next attempt is one interval later.

### Which rows are kept

A row is kept when two things hold, for an application that was sent before the mail came (`backend/gmail/mailbox_tracking.py#decide`):

1. Its sender has to do with the application, as in the table.
2. It speaks of an application (`backend/gmail/classifier_heuristics.py#about_an_application`), holds the job title, or is worded as a rejection or an offer. An employer can also be the owner's bank or operator, and a form can pass through a page of somebody else: their other mail is dropped.

| The sender | Attached to the application | Can send the alert |
|---|---|---|
| Its domain is one the form was on, and the row names the employer | yes (`sender_domain`) | yes |
| Its domain is an application system that the form went through, or the job board it was on, and the row names the employer | yes (`application_system`) | yes |
| The site or the system of the form, without the employer's name | no | no |
| A domain named after the site of the form ("example-mail.com" for "example.io"), and the row names the employer | yes (`related_domain`), shown as not proven | no |
| Its domain is the employer's name ("acme-group.com" for Acme) | yes (`employer_domain`), shown as not proven | no |
| The row only names the employer (display name, address, subject) | no: the owner attaches it in the Inbox | no |
| A later mail of a conversation that is attached already, from a sender of this table | yes (`thread`); it needs no word about an application | no |
| Anything else, a job alert, a `noise` sender | dropped | |

- "Names the employer" means the company name as a whole word in the sender's name, the sender's address or the subject.
- "Is the employer's name" means the name itself, with at most one word such as "group" after it, or the first words of a longer name (`backend/gmail/mailbox_tracking.py#Tracked.owns`). A name inside another word ("pineapple.com" for Apple) and a name with a word such as "careers" ("acme-careers.net") do not count. Anybody can register such a domain, so it never sends the alert.
- The site and the systems of a form are the hosts of its prepare request: the link, and the hosts the form driver went through, which it saves with the request (`backend/applier/harness/runner.py#_save_request`, column `reached_hosts`). An application without a request uses the posting's apply link. Sign-in services and mailbox providers on the way are not sites (`backend/gmail/mailbox_tracking.py#_NOT_A_SITE`). The application systems are those of `backend/applier/site_policy.py#KNOWN_SYSTEMS`, with two domains that only send mail (`backend/gmail/mailbox_tracking.py#_MAIL_ONLY`).
- When several applications fit, the employer's name and then the job title choose. If they do not, the row is kept without an application.

### What is stored and shown

`backend/gmail/mailbox_tracking.py#store` writes a `gmail_messages` row with the same columns as the connection writes, and its category. For an attached row it adds the link (not confirmed by the owner, with the method above), sets the application's last correspondence time to the time of the mail, and adds an application event of type `mail` that holds the category and no word of the mail. Open pages get the same WebSocket message as for the connection, with the application.

The mail shows under "Linked Emails" on the job page, with its category and how it was attached (`frontend/src/routes/jobs/[id]/+page.svelte#linked-mail-note`), and as the newest event on the tracker card. Kept rows without an application are in the Inbox. The application's status is not changed.

The alert is the same fixed text as for the connection (`backend/gmail/sync.py#ALERT_TEXT`). It is sent once per read when a new row is attached by a domain of the form itself (`sender_domain`, `application_system`), speaks of an application or holds the job title, is unread, has the category `interview_invite`, `offer` or `info_request`, and is not older than one hour before the last read. The first read sends none. A row that cannot be stored does not stop the others or the alert, and the next read looks at the same mail again.

### The switch

`GET` and `PUT /api/gmail/mailbox` (`backend/api/gmail.py#set_mailbox_tracking`). The card `frontend/src/lib/components/MailboxTrackingCard.svelte` is below the Gmail connection card and shows the full text of what is read (`backend/gmail/mailbox_tracking.py#READS`), the last read, and the two states above. Switching off stops the reads and keeps the stored rows.

## Interfaces

- Routes under `/api/gmail` and `/api/correspondence`: see [api-routes.md](../reference/generated/api-routes.md).
- WebSocket messages for sync progress and new mail, defined in `backend/api/ws_models.py#GmailMessageReceived`.
- Calls Google's OAuth and Gmail endpoints, and ntfy. The reader in the JobPilot Chrome loads Gmail pages in the owner's session and calls nothing else.
- Tables: [db-tables.md](../reference/generated/db-tables.md).
- Interface: the connect card `frontend/src/lib/components/GmailConnectCard.svelte`, the card of the reader `frontend/src/lib/components/MailboxTrackingCard.svelte` and the Inbox page `frontend/src/routes/inbox/+page.svelte`.

## Rules

- The only scope asked is read-only. `backend/api/gmail_auth.py#PHASE_1_SCOPES`.
- A callback with a bad or old state is refused. `backend/api/gmail_auth.py#_verify_state`; `tests/test_gmail_oauth_routes.py#test_oauth_callback_with_bad_state_rejects`.
- The history id does not move past a download that failed and could succeed later, or that failed on the account (HTTP 401, 403). A message Gmail will never serve does not hold it. `backend/gmail/sync.py#GmailSyncWorker`; `tests/test_gmail_sync.py#test_download_errors_persist_others_and_only_permanent_ones_allow_cursor_advance`.
- The first pass sends no alert. `tests/test_gmail_sync.py#test_first_sync_sends_no_alert`.
- An alert holds no private text. `tests/test_gmail_sync.py#test_alert_contains_no_private_text`.
- A matching word alone does not alert. `tests/test_gmail_sync.py#test_private_mail_with_a_matching_word_does_not_alert`.

For the reader in the JobPilot Chrome:

- It is off until the owner switches it on, and idle while the Gmail connection exists. `backend/gmail/mailbox_tracking.py#tick`; `tests/test_mailbox_tracking.py#test_it_is_off_until_the_owner_switches_it_on`, `tests/test_mailbox_tracking.py#test_it_stays_idle_while_the_gmail_connection_exists`.
- It does not run while a form is filled or in the owner's hands, and gives the Chrome back when a form starts. `backend/gmail/mailbox_tracking.py#busy`; `tests/test_mailbox_tracking.py#test_it_does_not_run_while_a_form_is_filled_or_in_the_owners_hands`, `tests/test_mailbox_tracking.py#test_a_form_that_starts_during_the_read_gets_the_chrome_back`.
- No mail is opened and no row is clicked. `backend/gmail/chrome_list.py#read_list`; `tests/test_gmail_chrome_list.py#test_the_list_is_read_without_opening_a_mail`.
- A signed-out mailbox or an unexpected page keeps nothing, and nothing is typed. `tests/test_gmail_chrome_list.py#test_a_signed_out_mailbox_is_not_readable_and_nothing_is_typed`, `tests/test_gmail_chrome_list.py#test_an_unexpected_page_is_not_readable_and_keeps_nothing`.
- A mailbox that is not readable is asked once per interval. `backend/gmail/mailbox_tracking.py#due`; `tests/test_mailbox_tracking.py#test_a_mailbox_that_is_signed_out_is_recorded_and_not_asked_again_at_once`.
- Private mail is not stored and not logged. `backend/gmail/mailbox_tracking.py#decide`; `tests/test_mailbox_tracking.py#test_other_rows_are_dropped`, `tests/test_mailbox_tracking.py#test_private_mail_is_not_stored_and_not_logged`.
- A sender that only names the employer is never attached and never alerts. `tests/test_mailbox_tracking.py#test_a_look_alike_sender_is_kept_but_never_attached`, `tests/test_mailbox_tracking.py#test_what_does_not_ring_the_phone`.
- A domain that only resembles the employer's name is never attached, and a page of somebody else on the way of a form does not speak for the employer. `backend/gmail/mailbox_tracking.py#Tracked.owns`; `tests/test_mailbox_tracking.py#test_a_domain_that_only_resembles_the_employer_is_never_attached`, `tests/test_mailbox_tracking.py#test_a_page_of_somebody_else_on_the_way_does_not_speak_for_the_employer`.
- Only a sender of the form itself can send the alert. `tests/test_mailbox_tracking.py#test_only_a_sender_of_the_form_itself_can_ring`.
- Switching it off during a read keeps nothing of that read. `tests/test_mailbox_tracking.py#test_switching_it_off_during_a_read_keeps_nothing_of_it`.
- A form just left to the owner keeps the Chrome theirs. `backend/gmail/mailbox_tracking.py#handed_over`; `tests/test_mailbox_tracking.py#test_a_form_just_left_to_the_owner_keeps_the_chrome_theirs`.
- A row that cannot be stored loses neither the others nor the alert. `tests/test_mailbox_tracking.py#test_a_row_that_cannot_be_stored_loses_neither_the_others_nor_the_alert`.
- The first read sends no alert; a later one sends one. `tests/test_mailbox_tracking.py#test_the_first_read_sends_no_alert_and_a_later_one_sends_one`.
- A mailbox of another address is read and said, and no address is logged. `tests/test_mailbox_tracking.py#test_a_mailbox_of_another_address_is_read_and_said`.

## Settings

| Name | Effect |
|---|---|
| `GMAIL_CLIENT_ID`, `GMAIL_CLIENT_SECRET` | The owner's Google OAuth client; without them the connection answers 503 |
| `GMAIL_REDIRECT_URI` | Callback address registered at Google |
| `GMAIL_BACKFILL_DAYS` | Reach of the first pass |
| `GMAIL_POLL_INTERVAL_MINUTES` | Time between passes |
| `CREDENTIAL_KEY` | Encrypts the refresh token and signs the state |
| `NTFY_URL` | Where alerts go; empty means no alert |
| `MAILBOX_POLL_INTERVAL_MINUTES` | Least time between two reads of the mailbox in the JobPilot Chrome (at least 5) |
| `MAILBOX_LOOKBACK_DAYS` | How long after it was sent an application is still watched there |

Values and defaults: [config-vars.md](../reference/generated/config-vars.md). Google setup: [gmail.md](../gmail.md).

## Tests

`tests/test_gmail_auth.py`, `tests/test_gmail_classifier.py`, `tests/test_gmail_classifier_property.py`, `tests/test_gmail_credentials.py`, `tests/test_gmail_models.py`, `tests/test_gmail_oauth_routes.py`, `tests/test_gmail_scheduler.py`, `tests/test_gmail_smoke.py`, `tests/test_gmail_sync.py`, `tests/test_gmail_ws.py`. Google is faked.

For the reader: `tests/test_gmail_chrome_list.py` (local Chromium; every request is answered by a local copy of the list, `tests/fixtures/harness/mailbox_list.html`) and `tests/test_mailbox_tracking.py` (the list reader is replaced by rows).

## Known limits

- Status and manual sync use the first account only.
- Patterns miss wording they do not know, and French and English only are covered. English interview and offer patterns do not require evidence of an application, so the category label can be wrong. Alerts do require it.
- The links table has no unique constraint; the route checks for a duplicate before it adds one.
- Disconnecting keeps the stored message rows.
- Behaviour against the live Gmail API is not established here.
- The reader in the JobPilot Chrome was never run against the live Gmail page. The element names it reads (`backend/gmail/chrome_list.py#_READ`), the search address with its page suffix, the "nothing found" cell, the address in the page title and the time inside a message number are assumptions about that page. If one is wrong, the expected result is "mailbox not readable" or an empty read, not a wrong row. The open points are in [mailbox-tracking-open-points.md](../work/mailbox-tracking-open-points.md).
- Only the preview line is read. A mail whose decision comes after the preview keeps a weaker category.
- An application that was sent before the hosts of its form were recorded is known only by its link. A reply from an application system reached from a job board is then kept by the employer's name, without an application.
- A domain that carries the employer's name can be registered by somebody else. Such a link is marked on the job page as not proven; the alert names nothing.
- Mail from the site of a form is kept whatever it says. When that site belongs to a company that also writes to the owner for other reasons, that mail is stored too.

## Related

[accounts-and-mailbox.md](accounts-and-mailbox.md), [data-model.md](data-model.md), [gmail.md](../gmail.md).
