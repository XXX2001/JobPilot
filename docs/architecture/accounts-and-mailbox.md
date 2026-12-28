# Accounts and mailbox

**Audience:** anyone who changes how JobPilot signs in to an employer site, creates an account or reads a confirmation mail.

This page tells when the [form driver](form-driver.md) signs in or signs up, where the password lives, how accounts are counted and which mails and links are used. Read it before you change the account flow or the mail reader.

## What it is

Some employer sites ask for an account before the form. Code, not a model, decides whether a page is an account page, fills the password, ticks terms and privacy boxes, uses an existing Google session and reads the mailed code or link. It does not sign in to LinkedIn, Indeed or Welcome to the Jungle: the owner does that once in the JobPilot Chrome. It does not type on Google pages.

## What lives where

| File | What it holds | The rule it must keep |
| --- | --- | --- |
| `backend/applier/harness/account_flow.py` | Account page detection, Google sign-in, password and terms, form mode, error handling | The password goes only into visible password inputs of the page's own origin |
| `backend/applier/harness/accounts.py` | Encrypted shared password, account registry, daily count | No per-site password is stored |
| `backend/applier/harness/mailbox.py` | Reads Gmail in a tab of its own, picks a code or link | Never a mail from before the sign-up, never another person's mailbox |
| `backend/browser/sessions.py` | Whether the JobPilot Chrome holds a session for a site | Cookie values are not kept or logged |

## How it works

### When a page counts as an account page

`backend/applier/harness/account_flow.py#_account_page` reads every frame, hidden ones and open shadow roots included. One application field anywhere (file input, text area, editable box, any non-account field) rejects the page. So does text near the form that speaks of sending an application. A page qualifies when it has a password input, or a Google button while a Google session exists, or, after a sign-up, a code field or a "check your e-mail" text. A code field counts only when it is the only input.

`backend/applier/harness/account_flow.py#AccountFlow.detect` stops looking once an application field was seen or written (`backend/applier/harness/account_flow.py#AccountFlow.observe_application`). Account pages are excluded on LinkedIn, Indeed, Welcome to the Jungle, Google, Outlook, Yahoo, Proton, Microsoft, Apple and the sites marked as needing the owner's sign-in (`backend/applier/harness/account_flow.py#account_allowed`).

### One turn of the flow

The loop calls `backend/applier/harness/account_flow.py#AccountFlow.prepare` each turn.

```mermaid
flowchart TD
    P[Account page] --> G{Google button, Google session,<br>no password account on record}
    G -->|yes| GS[Google sign-in]
    GS -->|success| Done[Record google, signed_in]
    GS -->|failure, password form| PW
    GS -->|failure, no form| Own[Owner]
    G -->|no| PW{Password, e-mail and<br>a password field}
    PW -->|no| Own
    PW -->|yes| M{Account on record?}
    M -->|yes| SI[Sign in]
    M -->|no| SU[Sign up, under the daily cap]
    SU --> V{Code or check e-mail}
    V --> Mail[Read the mailbox]
    Mail -->|code or link| Done2[Enter or open]
    Mail -->|none| Own
```

1. **Site key.** `backend/applier/harness/accounts.py#site_key` is the host name. On SuccessFactors hosts it adds the `company` parameter.
2. **Mode.** An account on record means sign in, otherwise sign up (`backend/applier/harness/account_flow.py#AccountFlow._choose_mode`). If the form shows the other mode, a non-submitting link switches it (`backend/applier/harness/account_flow.py#AccountFlow._switch_form`).
3. **Password and terms.** `backend/applier/harness/account_flow.py#fill_passwords` fills empty visible password inputs. In sign-up mode `backend/applier/harness/account_flow.py#tick_required_terms` ticks boxes whose label names terms or privacy and no marketing word. The ticked labels are listed for the owner.
4. **The button.** The model picks the sign-in, create-account or verify control. The click guard allows only exact account words (`backend/applier/harness/agent.py#_Run.click_stop`). `backend/applier/harness/account_flow.py#AccountFlow.before_click` notes the page text and the sign-up time.
5. **Result.** On the next turn, new error text ("incorrect", "already exists") switches the mode once, but never away from a known account. A refused sign-in to an account on record goes to the owner; a second account is not opened. When the page is no longer an account page, the registry records `created`, `signed_in` or `verified`.

A problem that the flow finds raises `backend/applier/harness/account_flow.py#AccountError`, and the loop hands the sign-in to the owner (`backend/applier/harness/agent.py#_Run.handoff`).

In an unattended run, `backend/applier/harness/agent.py#_Run.judge_account_page` first reads the sign-up page (`backend/applier/harness/unattended.py#account_asks_more`). A sentence that binds the owner to more than the terms and privacy notice (such as a fee or a subscription), a value or part of the page that cannot be shown, or a ticked box other than a notice leaves it to the owner.

### Google sign-in with an existing session

A Google session means that the profile has an e-mail address and the tab's context has a `SID` cookie of `mail.google.com`. Whose session it is is not checked at this point (`backend/applier/harness/account_flow.py#_google_session`). `backend/applier/harness/account_flow.py#google_sign_in` clicks the site's Google button, follows the popup or the same tab, and `backend/applier/harness/account_flow.py#_google_step` handles each Google page:

- It returns to the owner on a password or code field, a CAPTCHA, a two-step check, or a permission beyond name, e-mail address, language and picture.
- On the account chooser it clicks only the row whose single address equals the profile e-mail.
- On consent it clicks only a Continue or Allow word, on the same document it checked.

Success needs the site to be back and to show no account page. The overall wait is 30 seconds, 15 of them for the Google window to appear. A failed attempt is not repeated; the password form is used if there is one.

### The password

One password is shared by all employer sites. `backend/applier/harness/accounts.py#job_site_password` reads it from the profile row, encrypted with the key of `backend/gmail/credentials.py#_fernet`, and falls back to `JOB_SITE_PASSWORD`. A stored value that cannot be decrypted is an error, not a fallback. `backend/applier/harness/accounts.py#generate_job_site_password` makes a 20-character one, which is never shown. It does nothing when a password already exists.

The runner passes no password for a job that autopilot picked when the owner did not allow accepting terms (`backend/applier/harness/runner.py#_harness_apply`). The password flow then goes to the owner. The Google path does not test this.

The password never reaches a model. `backend/applier/harness/account_flow.py#AccountFlow.clean` removes it from requests, results and messages, also in URL-encoded and HTML-entity forms. Password fields are blacked out of screenshots, and account pages get no screenshot.

### The registry and the daily cap

The registry is the `SiteCredential` table (`backend/models/user.py#SiteCredential`): key, method (`google` or `password`), encrypted e-mail, status, login address and dates. `backend/applier/harness/accounts.py#record_account` inserts or updates in one statement, keeps the first creation time and clears any stored per-site password.

A new sign-up does not start once 10 records were created on the local day (`backend/applier/harness/account_flow.py#MAX_NEW_ACCOUNTS_PER_DAY`, `backend/applier/harness/accounts.py#new_accounts_today`). The count includes failed attempts that were recorded, and first-time Google sign-ins.

### The mailed code or link

After a sign-up whose page asks for a code or says to check the mail, `prepare` calls `backend/applier/harness/mailbox.py#wait_for_verification` once.

1. It needs a Google session; without one it asks at once for a sign-in (`backend/applier/harness/mailbox.py#SignInNeeded`).
2. It opens a background tab. Chrome's request interception aborts any main-document navigation that leaves `mail.google.com`.
3. It finds the mailbox whose address is the applicant's among up to 6 Google accounts (`backend/applier/harness/mailbox.py#_find_account`). A mailbox it cannot name is not read.
4. Every 10 seconds, for up to 5 minutes, it reads the unread feeds of the inbox, its tabs and spam (`backend/applier/harness/mailbox.py#FEED_LABELS`).
5. `backend/applier/harness/mailbox.py#_matching_messages` keeps mails newer than the sign-up, by Google's clock, that come from the site's domain or its application system, or whose subject or sender name names the company. Mails that speak of a submitted application are dropped.
6. A code or link already visible in the feed is used, and nothing is opened (`backend/applier/harness/mailbox.py#_in_summary`). This also holds for a mail that only names the company.
7. Otherwise a mail is opened, which marks it read. A mail is opened only when it is from the site or its application system, or when it names the company, comes from an application-system domain and the site is not one. A company name alone on any other sender opens nothing.

**Codes.** `backend/applier/harness/mailbox.py#extract_code` takes 4 to 8 digits or 6 characters near a word such as "code" or "verification". It skips years, phone numbers, postal codes, references and durations. A code is preferred to a link.

**Links** (`backend/applier/harness/mailbox.py#pick_link`). Only HTTPS links without user information. The registered domain must be the site's, or an application system's (`backend/applier/harness/mailbox.py#ATS_MAIL_DOMAINS`) that matches the sender or the site host. The link or its text must say that it verifies. Refused: unsubscribe, deactivate, cancel, revoke, delete, report, "not me" and similar, and anything that reads like sending an application. A mail that holds application wording or an application link is skipped whole.

The code is typed like other text (`backend/applier/harness/account_flow.py#enter_code`). The link is opened in a new tab, which is closed, and the site page is reloaded. The owner sees one status sentence.

### Sign-in state in the browser

`backend/browser/sessions.py#session_state` answers `signed_in`, `signed_out` or `unknown` from a session cookie (`backend/browser/sessions.py#SESSION_COOKIES`). Indeed is never reported signed out, because its cookie name was never checked against a real session. Welcome to the Jungle has no known cookie. `backend/browser/sessions.py#note_state` pauses a signed-out site, shows a status and sends a phone alert that names no site. The site resumes when the session is back. `backend/browser/chrome.py#_need_session` applies this before a form on such a site is opened. The account flow and the mail reader test the Google cookie themselves.

### What goes to the owner

- No password set, no profile e-mail, or a sign-in page without a password field.
- LinkedIn, Indeed, Welcome to the Jungle and identity providers.
- An account recorded with the other method, or a refused sign-in to a recorded account.
- A Google challenge, missing account or extra permission, when no password form exists.
- The daily cap, or a form mode that cannot be switched.
- No mail within 5 minutes, no usable code or link, a code that was not fully entered, no Google session for the mailbox.

The mailbox is read at most once per run. A page that still asks for a code afterwards is left to the loop.

The owner has 600 seconds (60 unattended) in the open tab. Then the result is "Sign-in needed on" the host, with the status `awaiting_user_submission`.

## Interfaces

- Offers `AccountFlow` to the loop and the runner, the password and account functions to the settings routes, and `session_state` to the browser routes, the LinkedIn reader and the browser module.
- Calls Gmail through the Chrome session only. The Gmail API of [gmail.md](../gmail.md) is not used here.
- Routes are in [API routes](../reference/generated/api-routes.md), tables in [database tables](../reference/generated/db-tables.md).

## Rules

| Rule | Anchor | Test |
| --- | --- | --- |
| An application field disqualifies an account page | `backend/applier/harness/account_flow.py#_account_page` | `tests/test_harness_account_flow.py#test_application_fields_disqualify_across_frames` |
| Only same-origin visible password inputs are filled | `backend/applier/harness/account_flow.py#fill_passwords` | `tests/test_harness_account_flow.py#test_only_visible_passwords_in_same_origin_frames_are_filled` |
| Marketing boxes are never ticked | `backend/applier/harness/account_flow.py#tick_required_terms` | `tests/test_harness_account_flow.py#test_signup_switches_first_and_ticks_only_terms` |
| A recorded account is not entered the other way | `backend/applier/harness/account_flow.py#AccountFlow.prepare` | `tests/test_harness_account_flow.py#test_a_recorded_account_is_never_entered_the_other_way` |
| The cap blocks only new accounts | `backend/applier/harness/account_flow.py#AccountFlow._cap` | `tests/test_harness_account_flow.py#test_daily_cap_blocks_only_new_accounts` |
| Google challenges get no typing and no click | `backend/applier/harness/account_flow.py#_google_step` | `tests/test_harness_account_flow.py#test_google_challenges_return_false_without_typing_or_clicking` |
| The mailbox of another person is never read | `backend/applier/harness/mailbox.py#_find_account` | `tests/test_harness_mailbox.py#test_wait_never_reads_another_persons_mailbox` |
| A mail that only names the company is not opened | `backend/applier/harness/mailbox.py#_matching_messages` | `tests/test_harness_mailbox.py#test_a_mail_that_only_names_the_company_is_never_opened` |
| Application confirmations give no code | `backend/applier/harness/mailbox.py#extract_code` | `tests/test_harness_mailbox.py#test_extract_code_rejects_application_confirmation` |
| Application links are refused | `backend/applier/harness/mailbox.py#pick_link` | `tests/test_harness_mailbox.py#test_pick_link_rejects_application_paths_and_queries` |
| The password is not echoed by errors or results | `backend/applier/harness/accounts.py#job_site_password` | `tests/test_job_site_accounts.py#test_credential_failure_does_not_expose_password_or_exception_chain` |

## Settings

Names only; values are in [config variables](../reference/generated/config-vars.md).

- `JOB_SITE_PASSWORD`: used when no password is stored in the app.
- `NTFY_URL`: phone alerts for sign-ins and signed-out sites.
- The profile e-mail selects the Google account and the mailbox.
- Autopilot's "accept required terms" option controls accounts for picked jobs ([autopilot](../applying.md#autopilot)).

## Tests

| File | Covers | Needs |
| --- | --- | --- |
| `tests/test_harness_account_flow.py` | Detection, passwords, terms, Google, cap, redaction | Local Chromium with routed pages |
| `tests/test_harness_mailbox.py` | Code and link choice, feed reading, tab handling | Local Chromium, every request routed |
| `tests/test_job_site_accounts.py` | Password storage, registry, migration | Test database |

`tests/test_browser_api.py` covers `session_state`; `tests/test_autopilot_holds.py` covers what the queue does with a signed-out site.

## Known limits

- Google sign-in and the mail reader are tested on local copies only. A live check on a real employer site is pending (stated in [browser.md](../browser.md#job-site-accounts)).
- The feeds for the Social and Forums tabs and spam follow Gmail label names that were not checked live.
- Only Gmail is read, and only unread mail.
- An account is recorded on the turn after the sign-up click. A run that ends before that turn leaves no record, so the daily count does not include it.
- A mail that holds a code, for a page without a code field, goes to the owner, even if the same mail also has a link.
- The list of application systems for mail differs from the list for typing data (`backend/applier/site_policy.py#KNOWN_SYSTEMS`): it has no Ashby, BambooHR, Breezy, Personio, `myworkdaysite.com` or `sapsf` domains.
- Whether the redirects of a followed verification link stay on the allowed domain is not checked.

## Related

- [Form driver](form-driver.md)
- [The JobPilot Chrome](../browser.md)
- [Auto, assisted and manual apply](../applying.md)
