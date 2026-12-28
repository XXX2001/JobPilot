# Prepare queue and autopilot

**Audience:** anyone who changes which form may start, or when JobPilot sends without the owner.

This page gives the states of a queued form, the pace rules and every condition for a send without a review. Read it before you change `backend/applier/prepare.py`, `backend/applier/autopilot.py` or the checks just before the click. The engine that runs one form is in [Apply engine](apply-engine.md).

## What it is

The prepare queue fills the picked jobs one at a time and leaves each tab for the owner. Every form JobPilot fills has a `prepare_requests` row, also one started with "Apply" (`backend/applier/prepare.py#begin`). Autopilot is the owner's permission for the queue to send a form without a review, and optionally to pick jobs itself. "Apply" never sends without a review, also with autopilot on. Autopilot does permit its `auto` method (`backend/applier/autopilot.py#may_press_send`).

## What lives where

| File | What it holds | The rule it must keep |
| --- | --- | --- |
| `backend/applier/prepare.py` | Queue, pace, waiting tabs, tab reading, the tick | State is in the database, so a restart forgets none of it |
| `backend/applier/autopilot.py` | The permission, active hours, the last check, job picking | The permission is read again just before the click |
| `backend/api/prepare.py` | `/api/prepare` routes | All picked jobs are queued, or none |
| `backend/api/autopilot.py` | `/api/autopilot` routes | Allowing more needs `confirm` |
| `backend/models/assist.py` | `PrepareRequest`, `AutopilotSetting` | One active request per match; one settings row |

Columns are in [database tables](../reference/generated/db-tables.md).

## How it works

### States of a prepare request

The values are `queued`, `filling`, `ready`, `needs_owner`, `failed` and `closed` (`backend/models/assist.py#PrepareRequest`). `filling` without a start time means that the queue claimed the row but no form has started.

```mermaid
stateDiagram-v2
    [*] --> queued: picked (enqueue)
    [*] --> filling: Apply button (begin)
    queued --> filling: tick claims, or Apply takes over
    queued --> closed: owner closes
    queued --> [*]: autopilot withdraws its pick
    queued --> failed: the form could not start
    filling --> queued: refused before it started, or site signed out
    filling --> ready: filled and ready
    filling --> needs_owner: something is left, or result unsure
    filling --> failed: error, or cut off by a restart
    filling --> closed: confirmed or cancelled
    ready --> closed: Sent, Not sent, confirmation seen, close
    needs_owner --> closed: Sent, Not sent, confirmation seen, close
    ready --> failed: autopilot parks the tab
    needs_owner --> failed: autopilot parks the tab
    failed --> closed: new attempt, Sent, Not sent, close
    closed --> [*]
```

| Change | Where |
| --- | --- |
| `queued` created; an active request for the same job is reused | `backend/applier/prepare.py#enqueue` |
| claim by the tick (guarded update, so only one gets it) | `backend/applier/prepare.py#_tick` |
| start of the form; old tabs of the posting are closed; old open questions are dropped | `backend/applier/prepare.py#begin` |
| back to `queued` when the engine returns `cancelled` before the form started; `failed` when it could not start | `backend/applier/prepare.py#_fill` |
| back to `queued` when the site's session is gone | `backend/applier/prepare.py#_wait_for_sign_in` |
| `ready`, `needs_owner`, `failed` or `closed` after the form driver | `backend/applier/harness/runner.py#_save_request` |
| end state from the engine's result | `backend/applier/prepare.py#finish` |
| `failed` with reason `interrupted` | `backend/applier/prepare.py#mark_interrupted` |
| `closed` because the application was resolved elsewhere; the answers are erased | `backend/applier/prepare.py#_settle` |
| `closed` by the owner; a running form is only told to stop | `backend/applier/prepare.py#close` |
| picks that are no longer wanted are deleted | `backend/applier/autopilot.py#withdraw` |

`ready` means that the form driver's ready report was complete (`backend/applier/harness/agent.py#check_ready`). `needs_owner` can name what the owner does first: sign-in or CAPTCHA (`backend/applier/prepare.py#waiting_for`).

Closing a request does not change its application, unless the tab shows a confirmation at that moment (`backend/applier/prepare.py#close`). An `awaiting_submission` application keeps blocking a new attempt until the owner says Sent or Not sent.

### One tick

One tick (`backend/applier/prepare.py#prepare_tick`, scheduled every `PREPARE_TICK_SECONDS`):

1. It does nothing while the engine is busy (`backend/applier/prepare.py#_tick`).
2. It marks rows that still say `filling` as interrupted, and closes resolved ones.
3. It withdraws picks that are not wanted (`backend/applier/autopilot.py#withdraw`).
4. With autopilot on and inside the active hours, it may park one old tab (`backend/applier/prepare.py#_park`) and pick new jobs (`backend/applier/autopilot.py#pick`).
5. `backend/applier/prepare.py#plan_next` names the request that may start, or the reason why none does.
6. It checks what every form needs: a form driver that is set up and the JobPilot Chrome, and in `local` mode that the server offers the model (`backend/applier/prepare.py#_obstacle`). If one is missing, the requests keep their place.
7. It claims the row and runs the form (`backend/applier/prepare.py#_fill`). The mode is `auto` and unattended when autopilot is on and the form model mode is not `off`. Otherwise it is `assisted`.
8. When nothing can start for a reason other than pace, it may send the daily summary (`backend/applier/prepare.py#_daily_alert`): at most once a day, between 8 and 21 o'clock, counts only, and only when the newest waiting form is at least 10 minutes old and newer than the last summary. It needs `NTFY_URL`.

Queueing is refused (`backend/applier/prepare.py#_enqueue`) for no usable link, a site JobPilot does not open, a link that another active request already has, and a job or posting that already has an application. A job that is already in the queue keeps its request. A posting is compared by `backend/applier/prepare.py#posting_key`, which ignores tracking parts and a final `/apply`.

### Pace rules

`plan_next` checks in this order. The owner's own picks come before autopilot's.

| Reason shown | Rule | Where |
| --- | --- | --- |
| `filling` | one form at a time | `backend/applier/prepare.py#plan_next` |
| `autopilot` | picked jobs wait while autopilot may not pick | `backend/applier/prepare.py#plan_next` |
| `hours` | with autopilot on, no queued form starts outside the active hours, also the owner's picks | `backend/applier/autopilot.py#opens_at` |
| `tabs` | at most `WAITING_TABS_MAX` waiting tabs; with autopilot on, the larger of that and `AUTOPILOT_TABS_MAX` | `backend/applier/prepare.py#tabs_max` |
| `daily_limit` | sent, possibly sent and waiting filled forms of the UTC day, manual ones excluded | `backend/applier/prepare.py#_used_today` |
| `signed_out` | jobs of a signed-out site wait | `backend/applier/prepare.py#plan_next` |
| `pace` | gap since the last form | `backend/applier/prepare.py#next_start` |
| `site_blocked` | the site asked for a CAPTCHA or refused the page | `backend/applier/prepare.py#next_start` |

The tick adds `form_model` and `chrome` (`backend/applier/prepare.py#_obstacle`).

- **Other site:** `OTHER_HOST_GAP_SECONDS` after the last form ended. With autopilot on, up to half as much again (`backend/applier/autopilot.py#site_gap`).
- **Same site:** a gap drawn from `SAME_HOST_GAP_SECONDS`. The draw is seeded with the row number, so a restart keeps it.
- **Site pause:** 15 minutes after a block, doubled for each block in a row, at most 24 hours. A form that went through ends the series; a failed or cancelled one does not. The form driver records a block when the first page answers HTTP 403 or 429, and when it hands a CAPTCHA to the owner (`backend/applier/prepare.py#note_blocked`). The CAPTCHA wait of the older decision-model path and of the older fillers records nothing.

The "Apply" button uses the same rules for tabs, blocks and gaps, but waits only for a short gap and refuses otherwise. It ignores the active hours (see [Apply engine](apply-engine.md)).

### Waiting tabs

A waiting tab is a `ready` or `needs_owner` request, or a `failed` one whose application is still unresolved, unless it was parked (`backend/applier/prepare.py#waiting_tabs`).

- When the form is handed over, JobPilot keeps the page text in memory (`backend/applier/prepare.py#finish`), if the tab shows a form and does not wait for a sign-in or a CAPTCHA. A confirmation counts only if it was not in that text. With no text, as after a restart, the queue records no confirmation and the owner is asked.
- When the owner returns to the screen, `POST /api/prepare/check` reads each tab once (`backend/applier/prepare.py#check_waiting`). Of what a tab shows, only a confirmation changes a state (`backend/applier/prepare.py#_confirmed`).
- A closed tab proves nothing: the owner may have sent the form first.
- **Parking** (autopilot only): when all places are taken, the oldest tab that has waited 3 hours is closed. Its request becomes `failed` and its application stays unresolved. Forms that may have been sent (`needs_verification`) are parked last, and their tab can be closed even when it looks sent. Another tab that looks sent is not parked. A tab that proves a confirmation is recorded instead (`backend/applier/prepare.py#_park`).

### Sent and Not sent

The buttons are `frontend/src/lib/components/SentButtons.svelte#confirm-submitted`.

- **Sent** (`backend/api/applications.py#confirm_submitted`) makes the application `applied` with source `user` and closes its requests (`backend/applier/recorder.py#mark_submitted`).
- **Not sent** (`backend/api/applications.py#not_sent`) closes the filled tab, sets the application to `cancelled` and allows a new attempt (`backend/applier/prepare.py#release_not_sent`). It answers 409 when the tab looks sent or JobPilot does not know the tab; the owner can then insist with `sure=true`. It also answers 409 when the tab cannot be closed; `sure` does not skip that.
- Marking the application in the tracker as given up closes its tabs (`backend/applier/prepare.py#close_tabs_of`).

### What autopilot adds

**On** means: confirmed in Settings, or `JOBPILOT_AUTOPILOT=true` for this run, and not paused (`backend/applier/autopilot.py#load`). The launcher flag `--autopilot` sets that variable (`scripts/launcher/main.py`). The run switch turns on no option that was not confirmed.

| Part | Effect |
| --- | --- |
| Unattended forms | The queue may send, under the conditions below |
| Active hours | Default 08:30 to 20:30. Each day starts 0 to 45 minutes late, drawn from the date (`backend/applier/autopilot.py#_day`) |
| `accept_terms` | Ticks a required privacy notice or terms; sends forms that say that sending accepts them; lets a picked job create a site account |
| `auto_pick` | Queues the jobs of "Apply first", best first, up to what the daily limit leaves (`backend/applier/autopilot.py#candidates`) |
| `send_written` | Sends texts that the form model wrote |
| `site_profile` | Sends on LinkedIn, Indeed and Welcome to the Jungle, where the site's own profile goes along |
| More waiting tabs, parking | See above |

`PUT /api/autopilot` refuses with 422 to allow more without `confirm`, and refuses hours shorter than one hour (`backend/api/autopilot.py#put_autopilot`). `POST /api/autopilot/pause` stops before the next send. Switching off a run that was started with `--autopilot` pauses it, when the save changes no option and no hour. The confirmation texts shown to the owner are `backend/applier/autopilot.py#CONFIRMATION`.

### When a form is sent without the owner

All of these must hold. If one fails before the click, the form waits for the owner, unless this section says otherwise.

#### 1. The form runs unattended

| Condition | Where |
| --- | --- |
| It comes from the queue, autopilot is on and the form model mode is not `off` | `backend/applier/prepare.py#_fill` |
| When the form driver starts, autopilot is still on and there is a form model client (`DECISION_MODEL_URL` alone is not enough) | `backend/applier/harness/runner.py#_harness_apply` |
| The older fillers never run unattended | `backend/applier/auto_apply.py#AutoApplyStrategy.apply` |

#### 2. While filling

| Rule | Where |
| --- | --- |
| A required notice box is ticked only with `accept_terms`, and only when its words and what stands beside it ask for nothing more | `backend/applier/harness/agent.py#_Run.accept_required_terms`, `backend/applier/harness/unattended.py#required_terms`, `backend/applier/harness/unattended.py#hides_more` |
| A site account for a picked job is created only with `accept_terms`, by password or by Google | `backend/applier/harness/runner.py#_harness_apply`, `backend/applier/harness/account_flow.py#AccountFlow.prepare` |
| A sign-up page that asks for more than terms stops the form | `backend/applier/harness/agent.py#_Run.judge_account_page` |
| A CAPTCHA, a sign-in or a press by the owner is waited for 60 seconds, not longer. With a [phone link](phone-handover.md) the wait lasts as long as the link | `backend/applier/harness/runner.py#UNATTENDED_WAIT_S`, `backend/applier/harness/agent.py#_Run.owner_wait_s` |

#### 3. After filling

The run ends without a send when a dialog is open, a sign-in is needed, a confirmation is already shown, the form is gone after a step that may have sent it, a press of the owner changed nothing, or the form was cancelled. It goes to the owner when it waits for a CAPTCHA or a permission, when the ready report is not complete, or when there is no button that sends (`backend/applier/harness/runner.py#_harness_apply`). A ready report needs: something filled, nothing missing, invalid or not read back, no further step, the CV attached where asked, and nothing in doubt (`backend/applier/harness/agent.py#check_ready`).

Then every reason in `backend/applier/harness/runner.py#_left_to_owner` must be absent:

| Reason to hold | Where the check is |
| --- | --- |
| The site's profile goes along and `site_profile` is off | `backend/applier/harness/runner.py#_left_to_owner` |
| A new account accepted terms that `accept_terms` does not cover | `backend/applier/harness/unattended.py#notice_only` |
| An answer is not proven by a stored fact or an approval, or asks something private | `backend/applier/harness/unattended.py#unproven` |
| A written text and `send_written` is off | `backend/applier/harness/unattended.py#written` |
| A question is left for the owner | `backend/applier/harness/runner.py#_left_to_owner` |
| The button is not plainly a send button | `backend/applier/harness/agent.py#_CLEAR_SEND`, `backend/applier/harness/unattended.py#only_sends` |
| A part of the page cannot be read, also a closed shadow root that shows something | `backend/applier/harness/unattended.py#read_page` |
| A value is on the page that nobody was shown | `backend/applier/harness/unattended.py#read_page` |
| The site would send a document or profile that it holds | `backend/applier/harness/unattended.py#kept_by_the_site` |
| The page shows another answer than the owner's | `backend/applier/harness/unattended.py#contradicts` |
| A sentence may bind, cost or enrol the owner, and is not a notice that `accept_terms` covers | `backend/applier/harness/unattended.py#accepted_by_sending` |

#### 4. At the button

`backend/applier/harness/runner.py#_review` runs one round only for an unattended form. In order:

1. The submit control is still the same node.
2. The step markers of the page and the typed values are as they were at the ready check.
3. No dialog is open.
4. Every bound field can be read, and the page did not change in between.
5. No field is invalid.
6. The attached documents are unchanged. A change ends the form as `failed`, not as waiting.
7. The form was not cancelled. A cancelled form ends as `cancelled`.
8. A pause to read and a mouse move. Then `backend/applier/autopilot.py#before_click`.
9. The last read, then the click.

`before_click` reads the database again and stops the send when:

- the request is gone or no longer `filling`, or has no application;
- the reservation is from before today and today's limit is full;
- autopilot was paused or switched off;
- a picked job left "Apply first";
- a box was accepted and `accept_terms` is now off;
- a text was written and `send_written` is now off;
- the site's profile goes along and `site_profile` is now off;
- the application is no longer `pending`.

When it passes, it stores the accepted words on the application.

#### What is re-read just before the click

After `before_click`, `_review` compares the page with what it saw before (`backend/applier/harness/runner.py#_review`):

- `backend/applier/harness/unattended.py#read_page`: no closed part shows, and the signature is the same as the one taken in the checks after filling (section 3). The signature covers, for every frame, the address, the words, the hidden values and the state of every control (`backend/applier/harness/unattended.py#READ_PAGE`).
- `backend/applier/harness/snapshot.py#fresh`: the frames and the button are unchanged.
- The bound field values read the same.

Any difference leaves the form to the owner. The active hours and the waiting-tab limit are not checked again here.

#### After the click

A click that went through is written to the history (`backend/applier/autopilot.py#note_pressed`). Only a confirmation on the page makes the outcome `confirmed` (`backend/applier/harness/runner.py#_submit`). Otherwise it is `needs_verification`, the tab stays, and nothing sends it again. If the button could not be clicked and the page shows that the form is still unsent, the form goes to the owner. The words the owner is taken to have accepted by sending are kept only after `confirmed` or `needs_verification` (`backend/applier/harness/runner.py#_save_request`).

## Interfaces

- Routes: `/api/prepare` (queue, list, check, close) and `/api/autopilot` (read, save, pause). See [API routes](../reference/generated/api-routes.md). Sent and Not sent are under `/api/applications`.
- Offered to the engine: `check_start`, `begin`, `finish`, `next_start` in `backend/applier/prepare.py`.
- Calls: `ApplicationEngine.apply`, the form driver, the JobPilot Chrome through its local debugging port, the phone notifier.
- Screens: [frontend routes](../reference/generated/frontend-routes.md); `frontend/src/lib/components/PrepareList.svelte#/api/prepare`, `frontend/src/lib/components/settings/AutopilotTab.svelte#/api/autopilot`.

## Rules

- A form that has opened is not started again by itself, also after a restart (`backend/applier/prepare.py#mark_interrupted`). Test: `tests/test_prepare.py#test_restart_during_filling_never_restarts_the_form`.
- Autopilot is on only when confirmed or started so, and not paused (`backend/applier/autopilot.py#load`). Test: `tests/test_autopilot.py#test_on_means_confirmed_or_this_run_and_not_paused`.
- Allowing more needs confirmation (`backend/api/autopilot.py#put_autopilot`). Test: `tests/test_autopilot.py#test_api_needs_a_confirmation_for_everything_that_allows_more`.
- A pause during filling stops the click (`backend/applier/autopilot.py#before_click`). Test: `tests/test_autopilot_send.py#test_pause_between_filling_and_the_click_stops_it`.
- A withdrawn option stops the click. Test: `tests/test_autopilot_send.py#test_a_permission_withdrawn_while_filling_stops_it`.
- A changed page is not sent. Test: `tests/test_autopilot_send.py#test_a_page_that_changes_before_the_click_is_not_sent`.
- No confirmation means no second send. Test: `tests/test_autopilot_send.py#test_no_confirmation_on_the_page_is_never_sent_again`.
- A closed tab is not "Not sent" (`backend/applier/prepare.py#_confirmed`). Test: `tests/test_prepare.py#test_closed_tab_is_not_not_sent`.
- A silent Chrome is not a closed tab (`backend/applier/prepare.py#_chrome_tab`). Test of what the queue does with that refusal: `tests/test_prepare.py#test_chrome_without_an_answer_is_not_a_closed_tab`.
- The daily summary holds counts only. Test: `tests/test_autopilot.py#test_alerts_hold_counts_only`.

## Settings

Values and defaults are in the [configuration table](../reference/generated/config-vars.md).

| Name | Effect |
| --- | --- |
| `PREPARE_TICK_SECONDS` | How often the queue looks for work |
| `WAITING_TABS_MAX` | Filled tabs that may wait |
| `AUTOPILOT_TABS_MAX` | The same with autopilot on |
| `SAME_HOST_GAP_SECONDS` | Gap range between two forms on one site |
| `OTHER_HOST_GAP_SECONDS` | Gap between two sites |
| `JOBPILOT_AUTOPILOT` | Autopilot on for this run |
| `NTFY_URL` | Where the daily summary and alerts go |

The options, the active hours and the pause are stored in `autopilot_settings`. `JOBPILOT_AUTO_SUBMIT_ENABLED` plays no part in unattended sends.

## Tests

- `tests/test_prepare.py`: queue, pace, tabs, Sent and Not sent. Fake Chrome and engine; one test uses a real tab.
- `tests/test_autopilot.py`: permission, hours, picking, parking.
- `tests/test_autopilot_send.py`: queue to click with local pages and a scripted model, no network.
- `tests/test_autopilot_holds.py`, `tests/test_autopilot_answers.py`: what holds a form.

## Known limits

- The checks on page words and button labels are word lists in English, French and German. A condition in other words or another language can be missed or can hold a harmless form. Behaviour on real sites is not established.
- The signature is compared just before the click, not during it. A change in that moment is not seen.
- A form that starts near the end of the active hours can be sent after them.
- The handed-over page text is in memory; after a restart the queue cannot detect a confirmation in an old tab.
- The queue's daily count and the engine's guard count different rows (`backend/applier/prepare.py#_used_today`, `backend/applier/daily_limit.py#DailyLimitGuard.used_today`). The queue can show the limit as reached while "Apply" still has slots.
- `JOBPILOT_AUTO_SUBMIT_ENABLED` and autopilot are separate permissions; see [Apply engine](apply-engine.md).

## Related

- [Apply engine](apply-engine.md)
- [Form driver](form-driver.md), [Browser profile](browser-profile.md), [API](api.md), [Data model](data-model.md)
- [Auto / assisted / manual apply](../applying.md#autopilot)
- [Browser](../browser.md)
- Reasons for the design: [2026-12-28](../decisions-2026-12-28.md), [sites](../decisions-2026-12-28-sites.md)
