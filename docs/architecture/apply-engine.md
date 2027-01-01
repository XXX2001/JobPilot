# Apply engine

**Audience:** anyone who changes how an application is started, recorded or counted.

This page tells what happens between an "Apply" request and the stored application. Read it before you change `backend/applier/` outside `backend/applier/harness/`. The queue that calls the same engine is in [Prepare queue and autopilot](prepare-queue-and-autopilot.md).

## What it is

The engine takes one job match and one mode (`backend/applier/engine.py#ApplyMode`): `auto`, `assisted` or `manual`. It runs the matching strategy, keeps one form at a time, holds the pace and the daily limit, and records the outcome. It does not read or fill form fields itself when a form model is set up: the form driver does that (`backend/applier/harness/runner.py#harness_apply`; see [applying.md](../applying.md#form-driver)). A CAPTCHA (a test that a person is at the browser) is the owner's, except for an automated try at a reCAPTCHA in the cases on [captcha and bot-block](captcha.md).

## What lives where

| File | What it holds | The rule it must keep |
| --- | --- | --- |
| `backend/applier/engine.py` | `ApplicationEngine`: locks, pace, reservation, state machine, review decisions | One form at a time, one attempt per job |
| `backend/applier/state.py` | The finite state machine (FSM): `State`, `ApplyContext`, `Statechart` | A terminal state runs its cleanup |
| `backend/applier/__init__.py` | The status words and the status sets | Writers use only `APPLICATION_STATUSES` |
| `backend/applier/recorder.py` | Writes the application row and its event, `mark_submitted`, the startup sweep | Only `confirmed` or the owner makes `applied` |
| `backend/applier/verification.py` | Reads the destination page and classifies it | A click is not proof |
| `backend/applier/daily_limit.py` | `DailyLimitGuard`: reserve a slot, count the day | The reservation is atomic |
| `backend/applier/auto_apply.py` | `AutoApplyStrategy`, the older browser-agent path | No submit without approval or autopilot's checks |
| `backend/applier/assisted_apply.py` | `AssistedApplyStrategy` | Leaves the button that sends to the owner. The older browser agent is only told not to press it |
| `backend/applier/manual_apply.py` | `ManualApplyStrategy`, `ApplicationResult` | No automation |
| `backend/applier/_strategy_common.py` | Browser construction, agent limits, restricted agent actions | The agent gets no script action and no file read or write action |
| `backend/applier/form_filler.py` | `PlaywrightFormFiller`, the older one-call filler, and the review wait | One click at most |
| `backend/applier/site_policy.py` | Which sites may be opened and typed on | `auto` and `assisted` do not open a blocked site. `manual` does not ask this module |
| `backend/applier/captcha_handler.py` | CAPTCHA and block-page detection, the automated try, the wait, the browser-profile key | What the try does not solve goes to the owner |
| `backend/applier/answers.py` | Stored answers, approved wordings, open questions | A private question is never remembered |
| `backend/applier/follow_up.py` | Adds `follow_up_due` events | One event per application |

`backend/applier/prepare.py` and `backend/applier/autopilot.py` are in [the other page](prepare-queue-and-autopilot.md). The full file list is in the [module map](../reference/generated/module-map.md).

## How it works

### One "Assisted Apply" request

This is the path with a form model set up.

1. The job page sends `POST /api/applications/{match_id}/apply` with `method` (`frontend/src/routes/jobs/[id]/+page.svelte#applyWith`). The route is `backend/api/applications.py#apply_to_job`.
2. The route refuses with 409 when the job, or the same link, has an application that was or may still be sent (`backend/applier/prepare.py#blocking_application`). For `auto` it also refuses when nothing permits JobPilot to send (`backend/applier/autopilot.py#may_press_send`).
3. It takes the link from the request or the job. It builds the applicant, the CV and the letter (`backend/api/applications.py#application_inputs`). Selected documents are validated and pinned. Without a selection it takes the newest valid tailored CV and letter, else the base CV (`backend/api/applications.py#_select_documents`).
4. `backend/applier/engine.py#ApplicationEngine.apply` refuses a second attempt on the same job, also through another match of it. It refuses when another form is being filled.
5. Under the form lock it asks the queue whether a form may start (`backend/applier/prepare.py#check_start`): no earlier application, no blocked site, a free place among the waiting tabs.
6. It waits for the pace (`backend/applier/engine.py#ApplicationEngine._pace`). A wait longer than the longest gap between two sites is refused with the time at which it works. Then it checks again.
7. `backend/applier/engine.py#ApplicationEngine._attempt` reserves a slot of the daily limit. The reservation is a `pending` application row (`backend/applier/daily_limit.py#DailyLimitGuard.reserve_slot`).
8. It creates or claims the job's row in the prepare queue (`backend/applier/prepare.py#begin`).
9. The state machine reaches `RECORDING`. Its entry hook calls `backend/applier/engine.py#ApplicationEngine._dispatch`, which calls `backend/applier/assisted_apply.py#AssistedApplyStrategy.apply`.
10. The strategy refuses a blocked site (`backend/applier/site_policy.py#may_automate`). With a form driver (`backend/applier/harness/form_config.py#form_driver_enabled`) it calls `backend/applier/harness/runner.py#harness_apply`.
11. The form driver opens a tab, fills the form and leaves the tab open. It returns `awaiting_user_submission` and saves the result on the queue row (`backend/applier/harness/runner.py#_save_request`).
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
    B -- yes --> D{form driver on?}
    D -- yes --> H[form driver]
    D -- "no, unattended" --> F
    D -- no --> T1{Tier 1 usable?}
    T1 -- yes --> P[one-call Playwright filler]
    T1 -- "no, or it raises before a click" --> T2[browser-use agent]
    H --> R[record]
    P --> R
    T2 --> R
    MAN --> R
```

- **auto** (`backend/applier/auto_apply.py#AutoApplyStrategy.apply`) fills, then waits for the owner's approval of a review before it sends. The one exception is an unattended form of the queue. With the form driver, a form that is not ready or waits for the owner gets no review: the tab is left to him (`backend/applier/harness/runner.py#_harness_apply`).
- **assisted** fills and leaves the tab for the owner.
- **manual** (`backend/applier/manual_apply.py#ManualApplyStrategy.apply`) copies the documents to `~/Downloads` and opens the link in the default browser, also a link to a site that JobPilot does not open otherwise (`backend/applier/manual_apply.py#ManualApplyStrategy`). It takes no form lock, no pace, no reservation and no queue row. The engine still refuses a job that was or may still be sent. It records `awaiting_submission`.

### The state machine

A state machine is a table of states, each with an entry hook and a function that names the next state (`backend/applier/state.py#Transition`). The driver walks the table until a terminal state (`backend/applier/state.py#Statechart.run`). The table is built per attempt (`backend/applier/engine.py#ApplicationEngine._build_transitions`).

`RESERVED → CAPTCHA_CHECK → FILLING → AWAITING_CONFIRM → SUBMITTING → RECORDING → terminal`

The states before `RECORDING` only pass on. All the work, including CAPTCHA wait, filling, review and click, happens inside the strategy, which `RECORDING` calls on entry.

| Terminal state | Reached when | Cleanup |
| --- | --- | --- |
| `APPLIED` | the outcome was recorded (also a prepared form) | closes a browser-agent browser, except in `assisted` |
| `CANCELLED` | the strategy returned `cancelled` | releases the slot, closes the browser |
| `FAILED` | the strategy returned `failed`, or a hook raised | releases the slot, closes the browser |
| `REMOTE_SUBMITTED_LOCAL_FAILED` | the record could not be written | writes a `db_write_failed` event; the slot was released first only if nothing can have been sent |

For `CANCELLED` and `FAILED` the application row ends as `cancelled`, unless it already says that the application was sent (`backend/applier/recorder.py#ApplicationRecorder.release_reserved_slot`). The engine does not write the status `failed`.

### Outcomes

| Strategy result | Stored status | Keeps the quota slot |
| --- | --- | --- |
| `confirmed` | `applied`, confirmation source `destination` | yes |
| `needs_verification` | `needs_verification` | yes |
| `awaiting_user_submission` | `awaiting_submission` | no |
| `cancelled`, `failed` | `cancelled` | no |

For the first three rows the mapping is `backend/applier/__init__.py#normalize_result_status`. A `cancelled` or `failed` result does not reach the recorder: the release of the slot writes `cancelled`, with the reason in the notes and in an `attempt_failed` event (`backend/applier/recorder.py#ApplicationRecorder.release_reserved_slot`). If the row already says that the application was sent (the owner said so while the form was being filled), the recorder only adds an event.

`backend/applier/verification.py#classify_page` answers `confirmed`, `rejected` or `unknown`. A confirmation phrase does not count when a failure word is near it or when it was on the page before the click. No model judgement confirms a send: after the form driver's click, a page that this check does not confirm ends as `needs_verification` (`backend/applier/harness/runner.py#_submit`).

### The review before a send

In `auto`, the strategy publishes a snapshot of the filled fields and a screenshot. The engine gives it a `review_id` and a `revision` (`backend/applier/engine.py#ApplicationEngine.record_pending_review`) and keeps it for `GET /api/applications/{id}/review-state`. The owner answers with `POST /api/applications/{id}/review-decision` (`backend/api/applications.py#decide_review`, `backend/applier/engine.py#ApplicationEngine.decide`). The `{id}` in these two routes is the match id. Corrections travel inside the approval. A correction leads to a new review. The wait ends after 30 minutes (`backend/applier/form_filler.py#_wait_decision`). The form driver and the Tier 2 agent then end as `cancelled`. Tier 1 raises instead, so the attempt goes on to Tier 2, which fills the form again (`backend/applier/auto_apply.py#AutoApplyStrategy.apply`). A running form is cancelled with the WebSocket message `cancel_apply` (`backend/applier/engine.py#ApplicationEngine.signal_cancel`).

### The older fillers

They run only when no form model is confirmed and `DECISION_MODEL_URL` is empty. When the form driver is on and stops, no older filler is tried.

- **Tier 1** (`backend/applier/form_filler.py#PlaywrightFormFiller`): one model call maps the form's fields to values. Used when `APPLY_TIER1_ENABLED` is set, the filler could be built, and the link is not on LinkedIn (`backend/applier/_strategy_common.py#is_multi_step_site`). `auto` uses `fill_and_submit`, `assisted` uses `fill_only`.
- **Tier 2**: a `browser-use` agent (a model that drives a browser) with its own browser (`backend/applier/_strategy_common.py#build_browser`). It is limited to the apply host and its parent domain, to a step cap and a time cap, and it gets no script action and no file read or write action. It can upload the CV and the letter. It does not use the JobPilot Chrome. In `auto`, a first agent fills, the owner reviews, and a last agent is told only to click; a correction runs another agent and a new review (`backend/applier/auto_apply.py#AutoApplyStrategy`). If the page shows a confirmation after the fill or a correction agent, the outcome is `needs_verification` (`backend/applier/auto_apply.py#submitted_during_preparation`).

Tier 1 falls back to Tier 2 only for an error raised before the click, and not for a blocked site or a Chrome that cannot be attached. Without `browser-use` installed, Tier 2 opens the link in the default browser.

### CAPTCHA

`backend/applier/captcha_handler.py#check_and_handle_captcha` looks for a CAPTCHA widget or a block page. It may first try a reCAPTCHA by itself. Else it tells the screen and the phone, then polls until the page is free, the owner cancels, or 300 seconds pass. Tier 1 calls it in `auto`, not in `assisted`. The form driver calls it only without a form model; with one it has its own wait and its own try. Details: [captcha and bot-block](captcha.md).

### Sites

`backend/applier/site_policy.py#site_of` sorts a link into `linkedin`, `indeed`, `wttj` (Welcome to the Jungle), `known_system` (a known application system) or `other`. The first three are opened only when the owner switched that site on, and only on their own domains. `backend/applier/site_policy.py#may_type_here` says on which frames data may be typed. See [browser.md](../browser.md).

### Stored answers

`backend/applier/answers.py#load_facts` gives the form driver the profile and the stored answers that are valid for this company. An answer of the class `changes` expires after 90 days (`backend/applier/answers.py#expired`). `backend/applier/answers.py#is_known` says whether the owner approved this choice for the same question, options and value. Questions the driver could not answer are saved per match (`backend/applier/answers.py#save_open`). Answering one may store the answer and the approval (`backend/applier/answers.py#answer_open`).

### Follow-up reminders

`backend/applier/follow_up.py#scan_overdue` adds one `follow_up_due` event to each `applied` application with no news for 7 days. It runs at startup (`backend/main.py#lifespan`) and at the start of a batch run (`backend/scheduler/batch_runner.py#BatchRunner._run_batch_inner`).

## Interfaces

Offered:

- HTTP routes under `/api/applications` and `/api/answers`: see [API routes](../reference/generated/api-routes.md).
- `ApplicationEngine.apply`, called by the apply route and by `backend/applier/prepare.py#_fill`.
- `backend/applier/recorder.py#mark_submitted`, used by the routes and the queue.
- `backend/applier/daily_limit.py#DailyLimitGuard`, also used by the batch runner and the limit screens.

Called: the form driver, the document pipeline, the model factory in `backend/llm/factory.py`, the browser module, the WebSocket manager and the phone notifier. Tables: see [database tables](../reference/generated/db-tables.md).

## Rules

- One attempt per job and one form at a time (`backend/applier/engine.py#ApplicationEngine.apply`). Tests: `tests/test_apply_safety.py#test_same_job_through_two_match_ids_is_applied_once` (one attempt per job), `tests/test_apply_safety.py#test_a_second_form_is_refused_while_one_is_being_filled` (one form at a time).
- No new attempt while an application of the job or posting is unresolved or possibly sent (`backend/applier/__init__.py#BLOCKS_NEW_ATTEMPT`). Test: `tests/test_prepare.py#test_unresolved_or_sent_application_blocks_every_way_in`.
- The `auto` route needs a permission to send (`backend/api/applications.py#apply_to_job`). Test: `tests/test_apply_http.py#test_auto_apply_rejected_while_auto_submit_disabled`.
- Only destination evidence or the owner makes an application `applied` (`backend/applier/recorder.py#mark_submitted`). Test: `tests/test_submission_outcomes.py#test_prepared_application_is_not_applied`.
- After a click was dispatched, the outcome is final. No tier or round clicks again (`backend/applier/auto_apply.py#_tier1_result`). Test: `tests/test_submission_outcomes.py#test_tier1_outcome_after_click_never_falls_back_to_tier2`.
- A strategy does not raise after a click: an escaping error ends in `FAILED`, which releases the slot (`backend/applier/state.py#Statechart.run`).
- A record that fails after a possible send keeps the reservation (`backend/applier/engine.py#ApplicationEngine._build_transitions`). Test: `tests/test_review_fixes.py#test_local_write_failure_after_submit_keeps_the_reservation`.
- A `pending` reservation left by a restart becomes `needs_verification` (`backend/applier/recorder.py#sweep_stale_pending`). Test: `tests/test_apply_safety.py#test_startup_runs_the_sweep_and_the_job_cannot_be_replayed`.
- The limit is reserved atomically (`backend/applier/daily_limit.py#DailyLimitGuard.reserve_slot`). Test: `tests/test_daily_limit.py#test_concurrent_reservations_never_exceed_limit`.
- A review approved after UTC midnight takes a slot of the new day (`backend/applier/daily_limit.py#DailyLimitGuard.renew_for_today`). Test: `tests/test_second_review_fixes.py#test_a_review_that_crossed_midnight_cannot_exceed_the_new_days_limit`.
- Approval counts only for the current review (`backend/applier/engine.py#ApplicationEngine.decide`). Test: `tests/test_review_decision.py#test_stale_revision_is_rejected`.
- Consent and private questions are never remembered (`backend/applier/answers.py#can_remember`). Test: `tests/test_answers.py#test_consent_is_not_stored`.

## Settings

Values and defaults are in the [configuration table](../reference/generated/config-vars.md).

| Name | Effect |
| --- | --- |
| `JOBPILOT_AUTO_SUBMIT_ENABLED` | Lets `auto` send after the owner's review |
| `DECISION_MODEL_URL` | Turns the form driver on when no form model is confirmed |
| `APPLY_TIER1_ENABLED` | Lets the older one-call filler run |
| `APPLY_TIER2_MAX_STEPS` | Step cap of a browser agent |
| `APPLY_TIER2_TIMEOUT_SECONDS` | Time cap of a browser agent |
| `JOBPILOT_APPLY_HEADLESS` | Runs the browser agent without a window |
| `JOBPILOT_CHROME_VIEW_URL` | Container setup: the browser agent reports that it cannot run |
| `OTHER_HOST_GAP_SECONDS`, `SAME_HOST_GAP_SECONDS` | Pace between forms |
| `WAITING_TABS_MAX` | Filled tabs that may wait |

The daily limit is a search setting stored in the database (`backend/applier/daily_limit.py#resolve_daily_limit`). The day starts at UTC midnight.

## Tests

The tests use fakes for models and strategies, a temporary database, and local pages for the form driver.

- `tests/test_apply_engine.py`, `tests/test_apply_state.py`, `tests/test_apply_http.py`, `tests/test_apply_safety.py`
- `tests/test_submission_boundary.py`, `tests/test_submission_outcomes.py`, `tests/test_verification_languages.py`
- `tests/test_review_decision.py`, `tests/test_review_state.py`, `tests/test_patch_fields.py`
- `tests/test_daily_limit.py`, `tests/test_quota_policy.py`, `tests/test_site_policy.py`, `tests/test_answers.py`, `tests/test_follow_up.py`
- `tests/test_review_fixes.py`, `tests/test_second_review_fixes.py`, `tests/test_form_filler.py`

## Known limits

- The daily guard counts reservations only. A form that the owner sends himself holds none, so it does not count there. The queue counts differently (see [the other page](prepare-queue-and-autopilot.md#daily-limit-and-attempts)).
- The confirmation phrases cover English, French and German. How well they match real sites is not established.
- A Tier 1 review that nobody answers in 30 minutes falls back to Tier 2 instead of ending the attempt (`backend/applier/form_filler.py#_wait_decision`).
- The older Tier 1 assisted path sends no additional answers to the model and has no CAPTCHA check (`backend/applier/form_filler.py#PlaywrightFormFiller.fill_only`).
- The browser agent runs with `disable_security=True` and without the Chromium sandbox (`backend/applier/_strategy_common.py#build_browser`, `backend/applier/assisted_apply.py#AssistedApplyStrategy.apply`).
- Review snapshots and review decisions are in memory. A restart loses them.
- The behaviour of all paths on real sites is not established here.

## Related

- [Prepare queue and autopilot](prepare-queue-and-autopilot.md)
- [Form driver](form-driver.md), [Browser profile](browser-profile.md), [Accounts and mailbox](accounts-and-mailbox.md), [Documents](documents.md), [Data model](data-model.md)
- [Auto / assisted / manual apply](../applying.md), with the form driver
- [Browser](../browser.md)
- Reasons for the design: [2026-12-27](../decisions-2026-12-27.md), [2026-12-28](../decisions-2026-12-28.md), [sites](../decisions-2026-12-28-sites.md)
