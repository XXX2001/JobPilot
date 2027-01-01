# Apply engine

**Audience:** anyone who changes how an application is started, recorded or counted.

This page tells what happens between an "Apply" request and the stored application. Read it before you change `backend/applier/` outside `backend/applier/harness/`. The queue that calls the same engine is in [Prepare queue and autopilot](prepare-queue-and-autopilot.md).

## What it is

The engine takes one job match and one mode (`backend/applier/engine.py#ApplyMode`): `auto`, `assisted` or `manual`. It keeps one form at a time, holds the pace and the daily limit, and records the outcome. It does not read or fill form fields itself: the form driver does that (`backend/applier/harness/runner.py#harness_apply`; see [applying.md](../applying.md#form-driver)). Without a chosen form model JobPilot fills nothing and gives the owner the link. A CAPTCHA (a test that a person is at the browser) is the owner's, except for one automated try at a reCAPTCHA in the case on [captcha and bot-block](captcha.md). A form that JobPilot picked does not wait for the owner: it ends as not sent.

## What lives where

| File | What it holds | The rule it must keep |
| --- | --- | --- |
| `backend/applier/engine.py` | `ApplicationEngine`: form lock, pace, reservation, review decisions, the record of the outcome | One form at a time, one attempt per job |
| `backend/applier/review.py` | `Attempt`: one running attempt, its cancel signal, its review and the owner's corrections | An approval counts for one snapshot |
| `backend/applier/__init__.py` | The status words and the status sets | Writers use only `APPLICATION_STATUSES` |
| `backend/applier/recorder.py` | Writes the application row and its event, `mark_submitted`, the startup sweep | Only `confirmed` or the owner makes `applied` |
| `backend/applier/verification.py` | Reads the destination page and classifies it | A click is not proof |
| `backend/applier/daily_limit.py` | `DailyLimitGuard`: reserve a slot, count the day | The reservation is atomic |
| `backend/applier/manual_apply.py` | `open_for_owner`, `ApplicationResult` | No automation |
| `backend/applier/site_policy.py` | Which sites may be opened and typed on | `auto` and `assisted` do not open a blocked site. `manual` does not ask this module |
| `backend/applier/captcha_handler.py` | The automated try at a reCAPTCHA, and the name of a site's browser profile | What the try does not solve goes to the owner |
| `backend/applier/answers.py` | Stored answers, approved wordings, open questions | A private question is never remembered |
| `backend/applier/follow_up.py` | Adds `follow_up_due` events | One event per application |

`backend/applier/prepare.py` and `backend/applier/autopilot.py` are in [the other page](prepare-queue-and-autopilot.md). The full file list is in the [module map](../reference/generated/module-map.md).

## How it works

### One "Assisted Apply" request

This is the path with a form model chosen.

1. The job page sends `POST /api/applications/{match_id}/apply` with `method` (`frontend/src/routes/jobs/[id]/+page.svelte#applyWith`). The route is `backend/api/apply.py#apply_to_job`.
2. The route refuses with 409 when the job, or the same link, has an application that was or may still be sent (`backend/applier/prepare.py#blocking_application`). For `auto` it also refuses when nothing permits JobPilot to send (`backend/applier/autopilot.py#may_press_send`).
3. It takes the link from the request or the job. It builds the applicant, the CV and the letter (`backend/api/apply.py#application_inputs`). Selected documents are validated and pinned. Without a selection it takes the newest valid tailored CV and letter, else the base CV (`backend/api/apply.py#_Documents`).
4. `backend/applier/engine.py#ApplicationEngine.apply` refuses a second attempt on the same job, also through another match of it. It refuses when another form is being filled.
5. Under the form lock it asks the queue whether a form may start (`backend/applier/prepare.py#check_start`): no earlier application, no blocked site, a free place among the waiting tabs.
6. It waits for the pace (`backend/applier/engine.py#ApplicationEngine._pace`). A wait longer than the longest gap between two sites is refused with the time at which it works. Then it checks again.
7. It reserves a slot of the daily limit. The reservation is a `pending` application row (`backend/applier/daily_limit.py#DailyLimitGuard.reserve_slot`).
8. It creates or claims the job's row in the prepare queue (`backend/applier/prepare.py#begin`).
9. `backend/applier/engine.py#ApplicationEngine._fill` refuses a blocked site (`backend/applier/site_policy.py#may_automate`) and calls `backend/applier/harness/runner.py#harness_apply`.
10. `harness_apply` returns nothing when no form model is chosen: the result is `failed`, with the link and the request to choose one (`backend/applier/engine.py#NO_FORM_MODEL`).
11. The form driver opens a tab, fills the form and leaves the tab open (`backend/applier/harness/runner.py#Filling.run`). It returns `awaiting_user_submission` and saves the result on the queue row (`backend/applier/harness/runner.py#_save_request`).
12. `backend/applier/recorder.py#ApplicationRecorder.record` updates the reserved row: status `awaiting_submission`, no quota reservation, one event. The match becomes `applying`.
13. The engine gives the queue row its end state (`backend/applier/prepare.py#finish`) and returns an `ApplicationResult`.
14. Later the owner presses **Sent** (`backend/api/applications.py#confirm_submitted`) or **Not sent** (`backend/api/applications.py#not_sent`). A confirmation in the waiting tab also counts when the screen asks for a check of the tabs, and only if JobPilot kept the page text at the hand-over (`backend/applier/prepare.py#check_waiting`).

A refusal in steps 4 to 8 returns HTTP 200 with status `cancelled` and the reason. The screen reads the status, not the HTTP code.

### The three modes

```mermaid
flowchart TD
    A[ApplicationEngine.apply] --> M{mode}
    M -- manual --> MAN[open link, copy documents]
    M -- "auto or assisted" --> B{site allowed?}
    B -- no --> F[failed]
    B -- yes --> D{form model chosen?}
    D -- no --> F
    D -- yes --> H[form driver]
    H --> R[record, or release the slot]
    F --> R
    MAN --> R
```

- **auto** fills, then waits for the owner's approval of a review before it sends. The one exception is an unattended form of the queue. A form that is not ready or waits for the owner gets no review. The tab is left to him, except for a form that JobPilot picked: its tab is closed (`backend/applier/harness/runner.py#Filling.finished`).
- **assisted** fills and leaves the tab for the owner.
- **manual** (`backend/applier/manual_apply.py#open_for_owner`) copies the documents to `~/Downloads` and opens the link in the default browser, also a link to a site that JobPilot does not open otherwise. It takes no form lock, no pace, no reservation and no queue row. The engine still refuses a job that was or may still be sent. It records `awaiting_submission`.

### Outcomes

| Result of the attempt | Stored status | Keeps the quota slot |
| --- | --- | --- |
| `confirmed` | `applied`, confirmation source `destination` | yes |
| `needs_verification` | `needs_verification` | yes |
| `awaiting_user_submission` | `awaiting_submission` | no |
| `cancelled`, `failed` | `cancelled` | no |

For the first three rows the mapping is `backend/applier/__init__.py#normalize_result_status`. A `cancelled` or `failed` result does not reach the recorder: the release of the slot writes `cancelled`, with the reason in the notes and in an `attempt_failed` event (`backend/applier/recorder.py#ApplicationRecorder.release_reserved_slot`). The engine does not write the status `failed`. If the row already says that the application was sent (the owner said so while the form was being filled), the recorder only adds an event.

A result that may have been sent (`backend/applier/manual_apply.py#ApplicationResult`, field `maybe_sent`) is never `cancelled` or `failed`: the runner turns it into `needs_verification` (`backend/applier/harness/runner.py#Filling.outcome`). An error that escapes the form driver is also `needs_verification`. An error before a page is open is `failed`. When the record cannot be written, an attempt that may have been sent keeps its slot; any other releases it. Both leave a `db_write_failed` event (`backend/applier/engine.py#ApplicationEngine._recorded`).

`backend/applier/verification.py#classify_page` answers `confirmed`, `rejected` or `unknown`. A confirmation phrase does not count when a failure word is near it or when it was on the page before the click. No model judgement confirms a send: after the form driver's click, a page that this check does not confirm ends as `needs_verification` (`backend/applier/harness/runner.py#_submit`).

### The review before a send

In `auto`, the runner publishes a snapshot of the filled fields and a screenshot (`backend/applier/review.py#Attempt.publish`). The snapshot has a `review_id` and a `revision`, and the engine gives it to `GET /api/applications/{id}/review-state`. The owner answers with `POST /api/applications/{id}/review-decision` (`backend/api/apply.py#decide_review`, `backend/applier/engine.py#ApplicationEngine.decide`). The `{id}` in these two routes is the match id. Corrections travel inside the approval. A correction leads to a new review, at most `backend/applier/review.py#MAX_REVIEW_ROUNDS` rounds; then the tab is left to the owner. A review that nobody answers in 30 minutes ends the attempt as `cancelled` (`backend/applier/review.py#ReviewTimedOut`), and so does a cancelled review. If the owner may have pressed the button in the tab himself, the attempt ends as `needs_verification`. A running form is cancelled with the WebSocket message `cancel_apply` (`backend/applier/engine.py#ApplicationEngine.signal_cancel`). The click itself is on [form driver](form-driver.md#review-and-the-send-click).

### CAPTCHA

The form driver sees a CAPTCHA, waits for the owner and, on a form that autopilot may send, tries a reCAPTCHA once. For a form that JobPilot picked it waits 20 seconds only. Details: [captcha and bot-block](captcha.md).

### Sites

`backend/applier/site_policy.py#site_of` sorts a link into `linkedin`, `indeed`, `wttj` (Welcome to the Jungle), `known_system` (a known application system) or `other`. The first three are opened only when the owner switched that site on, and only on their own domains. `backend/applier/site_policy.py#may_type_here` says on which frames data may be typed. See [browser.md](../browser.md).

### Stored answers

`backend/applier/answers.py#load_facts` gives the form driver the profile and the stored answers that are valid for this company. An answer of the class `changes` expires after 90 days (`backend/applier/answers.py#expired`). `backend/applier/answers.py#is_known` says whether the owner approved this choice for the same question, options and value. Questions the driver could not answer are saved per match (`backend/applier/answers.py#save_open`). Answering one may store the answer and the approval (`backend/applier/answers.py#answer_open`).

### Follow-up reminders

`backend/applier/follow_up.py#scan_overdue` adds one `follow_up_due` event to each `applied` application with no news for 7 days. It runs at startup (`backend/main.py#lifespan`) and at the start of a batch run (`backend/scheduler/batch_runner.py#BatchRunner.run_batch`).

## Interfaces

Offered:

- HTTP routes under `/api/applications` and `/api/answers`: see [API routes](../reference/generated/api-routes.md).
- `ApplicationEngine.apply`, called by the apply route and by `backend/applier/prepare.py#_fill`.
- `backend/applier/recorder.py#mark_submitted`, used by the routes and the queue.
- `backend/applier/daily_limit.py#DailyLimitGuard`, also used by the batch runner and the limit screens.

Called: the form driver, the document pipeline, the model factory in `backend/llm/factory.py`, the browser module, the WebSocket manager and the phone notifier. Tables: see [database tables](../reference/generated/db-tables.md).

## Rules

- One attempt per job and one form at a time (`backend/applier/engine.py#ApplicationEngine.apply`). Tests: `tests/test_apply_engine.py#test_same_job_through_two_match_ids_is_applied_once` (one attempt per job), `tests/test_apply_engine.py#test_a_second_form_is_refused_while_one_is_being_filled` (one form at a time).
- Without a form model nothing is filled (`backend/applier/engine.py#ApplicationEngine._fill`). Test: `tests/test_apply_engine.py#test_without_a_form_model_the_owner_gets_the_link`.
- No new attempt while an application of the job or posting is unresolved or possibly sent (`backend/applier/__init__.py#BLOCKS_NEW_ATTEMPT`). Test: `tests/test_prepare.py#test_unresolved_or_sent_application_blocks_every_way_in`.
- The `auto` route needs a permission to send (`backend/api/apply.py#apply_to_job`). Test: `tests/test_apply_http.py#test_auto_apply_rejected_while_auto_submit_disabled`.
- Only destination evidence or the owner makes an application `applied` (`backend/applier/recorder.py#mark_submitted`). Test: `tests/test_submission_outcomes.py#test_prepared_application_is_not_applied`.
- After a click was dispatched, the outcome is final. Nothing clicks again (`backend/applier/harness/runner.py#_submit`). Test: `tests/test_harness_runner.py#test_after_the_click_only_a_receipt_on_the_page_confirms`.
- An error that escapes the form driver leaves the send in doubt (`backend/applier/engine.py#ApplicationEngine._fill`). Test: `tests/test_apply_engine.py#test_a_driver_that_raises_leaves_the_send_in_doubt`.
- A record that fails after a possible send keeps the reservation (`backend/applier/engine.py#ApplicationEngine._recorded`). Test: `tests/test_apply_engine.py#test_a_result_that_cannot_be_recorded`.
- A `pending` reservation left by a restart becomes `needs_verification` (`backend/applier/recorder.py#sweep_stale_pending`). Test: `tests/test_apply_engine.py#test_startup_runs_the_sweep_and_the_job_cannot_be_replayed`.
- The limit is reserved atomically (`backend/applier/daily_limit.py#DailyLimitGuard.reserve_slot`). Test: `tests/test_daily_limit.py#test_concurrent_reservations_never_exceed_limit`.
- A review approved after UTC midnight takes a slot of the new day (`backend/applier/daily_limit.py#DailyLimitGuard.renew_for_today`). Test: `tests/test_second_review_fixes.py#test_a_review_that_crossed_midnight_cannot_exceed_the_new_days_limit`.
- Approval counts only for the current review (`backend/applier/engine.py#ApplicationEngine.decide`). Test: `tests/test_review_decision.py#test_stale_revision_is_rejected`.
- Consent and private questions are never remembered (`backend/applier/answers.py#can_remember`). Test: `tests/test_answers.py#test_consent_is_not_stored`.

## Settings

Values and defaults are in the [configuration table](../reference/generated/config-vars.md).

| Name | Effect |
| --- | --- |
| `JOBPILOT_AUTO_SUBMIT_ENABLED` | Lets `auto` send after the owner's review |
| `OTHER_HOST_GAP_SECONDS`, `SAME_HOST_GAP_SECONDS` | Pace between forms |
| `WAITING_TABS_MAX` | Filled tabs that may wait |

The daily limit is a search setting stored in the database (`backend/applier/daily_limit.py#resolve_daily_limit`). The day starts at UTC midnight.

## Tests

The tests use fakes for the form driver and the models, a temporary database, and local pages for the form driver.

- `tests/test_apply_engine.py`, `tests/test_apply_http.py`
- `tests/test_submission_outcomes.py`, `tests/test_verification_languages.py`, `tests/test_review_decision.py`
- `tests/test_daily_limit.py`, `tests/test_quota_policy.py`, `tests/test_site_policy.py`, `tests/test_answers.py`, `tests/test_follow_up.py`
- `tests/test_second_review_fixes.py`, `tests/test_harness_runner.py`

## Known limits

- The daily guard counts reservations only. A form that the owner sends himself holds none, so it does not count there. The queue counts differently (see [the other page](prepare-queue-and-autopilot.md#daily-limit-and-attempts)).
- The confirmation phrases cover English, French and German. How well they match real sites is not established.
- Review snapshots and review decisions are in memory. A restart loses them.
- The behaviour of all paths on real sites is not established here.

## Related

- [Prepare queue and autopilot](prepare-queue-and-autopilot.md)
- [Form driver](form-driver.md), [Browser profile](browser-profile.md), [Accounts and mailbox](accounts-and-mailbox.md), [Documents](documents.md), [Data model](data-model.md)
- [Auto / assisted / manual apply](../applying.md), with the form driver
- [Browser](../browser.md)
- Reasons for the design: [2026-12-27](../decisions-2026-12-27.md), [2026-12-28](../decisions-2026-12-28.md), [sites](../decisions-2026-12-28-sites.md)
