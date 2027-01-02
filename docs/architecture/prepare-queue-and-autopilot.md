# Prepare queue and autopilot

**Audience:** anyone who changes which form may start, or when JobPilot sends without the owner.

This page gives the states of a queued form, the pace rules and every condition for a send without a review. Read it before you change `backend/applier/prepare.py`, `backend/applier/autopilot.py` or the checks just before the click. The engine that runs one form is in [Apply engine](apply-engine.md).

## What it is

The prepare queue fills the picked jobs one at a time. A form waits in its tab for the owner, except a form that JobPilot picked with autopilot on. Every form JobPilot fills has a `prepare_requests` row, also one started with "Apply" (`backend/applier/prepare.py#begin`). Autopilot is the owner's permission for the queue to send a form without a review, and optionally to pick jobs itself. "Apply" never sends without a review, also with autopilot on. Autopilot does permit its `auto` method (`backend/applier/autopilot.py#may_press_send`). Below the Send level, the [Prepare level](#the-automation-level) picks and fills without sending. On this page, "autopilot on" means the Send level.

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
    filling --> queued: refused before it started, restart before it started, or site signed out
    filling --> ready: filled and ready
    filling --> needs_owner: something is left, or result unsure
    filling --> failed: the form could not start, error, or cut off by a restart
    filling --> closed: confirmed or cancelled
    ready --> closed: Sent, Not sent, confirmation seen, close
    needs_owner --> closed: Sent, Not sent, confirmation seen, close
    filling --> failed: picked form ended without the owner
    needs_owner --> failed: picked form left open before, closed
    failed --> closed: new attempt, Sent, Not sent, close
    closed --> [*]
```

| Change | Where |
| --- | --- |
| `queued` created; an active request for the same job is reused | `backend/applier/prepare.py#enqueue` |
| claim by the tick (guarded update, so only one gets it) | `backend/applier/prepare.py#_tick` |
| start of the form; old tabs of the posting are closed; old open questions are dropped | `backend/applier/prepare.py#begin` |
| back to `queued` when the engine returns `cancelled` before the form started; `failed` when it could not start, also for a site that is switched off | `backend/applier/prepare.py#_fill` |
| back to `queued` when the site's session is gone | `backend/applier/prepare.py#_back_to_queue` |
| `ready`, `needs_owner`, `failed` or `closed` after the form driver | `backend/applier/harness/runner.py#_save_request` |
| end state from the engine's result | `backend/applier/prepare.py#finish` |
| after a restart: a claimed row without a start time goes back to `queued`, a started one becomes `failed` with reason `interrupted`. An application that was already reserved becomes `needs_verification` and still blocks the job | `backend/applier/prepare.py#mark_interrupted` |
| `closed` because the application was resolved elsewhere; the answers are erased | `backend/applier/prepare.py#_settle` |
| `closed` by the owner; a running form is only told to stop | `backend/applier/prepare.py#close` |
| picks that were rejected or closed since, or that a hard filter now excludes, are deleted | `backend/applier/autopilot.py#withdraw` |

`ready` means that the form driver's ready report was complete (`backend/applier/harness/ready.py#check_ready`). `needs_owner` can name what the owner does first: sign-in or CAPTCHA (`backend/applier/prepare.py#waiting_for`).

Closing a request does not change its application, unless the tab shows a confirmation at that moment (`backend/applier/prepare.py#close`). An `awaiting_submission` application keeps blocking a new attempt until the owner says Sent or Not sent.

### One tick

One tick (`backend/applier/prepare.py#prepare_tick`, scheduled every `PREPARE_TICK_SECONDS`):

1. It keeps the computer awake (`backend/monitor/awake.py#keep_awake`) while JobPilot may still start a form by itself today (`backend/applier/prepare.py#_day_goes_on`): at Send with job picking, inside the active hours, below the limits of the day. The hold also keeps the screen from turning off. It then does nothing while the engine is busy (`backend/applier/prepare.py#_tick`).
2. It returns `filling` rows that never started to `queued`, marks the started ones as interrupted, and closes resolved ones.
3. It withdraws picks that are not wanted (`backend/applier/autopilot.py#withdraw`).
4. At the Prepare or Send level, not paused and inside the active hours, it reopens a closed JobPilot Chrome (`backend/applier/prepare.py#_reopen_chrome`), ends picked forms that were left open before (`backend/applier/prepare.py#_end_picked`) and picks new jobs (`backend/applier/autopilot.py#pick`). The reopening is tried at most once in 10 minutes. It does nothing in the container setup (`JOBPILOT_CHROME_VIEW_URL`), and nothing while a Chrome that was opened by hand holds the profile.
5. `backend/applier/prepare.py#plan_next` names the request that may start, or the reason why none does.
6. It checks what every form needs: a form driver that is set up and the JobPilot Chrome, and in `local` mode that the server offers the model (`backend/applier/prepare.py#_obstacle`). On Linux it also waits for a way to the internet, which is missing in the seconds after a sleep (`backend/applier/prepare.py#_offline`). If one is missing, the requests keep their place, and the text on the screen says what to do. In `auto` mode a server that is off stops nothing: the form starts and Claude fills it (`backend/applier/harness/form_config.py#usable_models`).
7. It claims the row and runs the form (`backend/applier/prepare.py#_fill`). The mode is `auto` and unattended when autopilot is on. Otherwise it is `assisted`. Without a form model no form starts. Before the form opens, `backend/applier/tailor.py#choose_cv` decides which CV goes along and writes it on the request (`cv_note`); see [Documents](documents.md#the-cv-of-a-prepared-form).

One tick fills one whole form, so the scheduler skips every tick in between. Its warning about that ("maximum number of running instances reached") is dropped for this job only (`backend/applier/prepare.py#_BusyTick`).

While a form is being filled, the driver writes each step to the attempt's trace and keeps `steps` and `seconds` of the request up to date (see [The trace](form-driver.md#the-trace)). `GET /api/prepare/{id}/trace` (`backend/api/prepare.py#trace`) returns the steps, and the request card lists them under "What it did". The card also shows the CV note and, beside each written text, the model that wrote it.
8. When nothing can start for a reason other than pace, it may send the daily summary (`backend/applier/prepare.py#_daily_alert`): at most once a day, between 8 and 21 o'clock, counts only, and only when the newest waiting form is at least 10 minutes old and newer than the last summary. It needs `NTFY_URL`.

Queueing is refused (`backend/applier/prepare.py#_enqueue`) for no usable link, a site JobPilot does not open, a link that another active request already has, and a job or posting that already has an application. A job that is already in the queue keeps its request. A posting is compared by `backend/applier/prepare.py#posting_key`, which ignores tracking parts and a final `/apply`.

### Pace rules

`plan_next` checks in this order. The owner's own picks come before autopilot's.

| Reason shown | Rule | Where |
| --- | --- | --- |
| `filling` | one form at a time | `backend/applier/prepare.py#plan_next` |
| `autopilot` | picked jobs wait while autopilot may not pick | `backend/applier/prepare.py#plan_next` |
| `hours` | at Send, no queued form starts outside the active hours, also the owner's picks. At Prepare, autopilot's picks wait and the owner's own start | `backend/applier/autopilot.py#opens_at` |
| `tabs` | at most `WAITING_TABS_MAX` waiting tabs; with autopilot on, the larger of that and `AUTOPILOT_TABS_MAX` | `backend/applier/prepare.py#tabs_max` |
| `daily_limit` | the [daily count](#daily-limit-and-attempts) has reached the daily limit | `backend/applier/prepare.py#_used_today` |
| `attempts` | `ATTEMPTS_PER_DAY_MAX` forms started today: autopilot's picks wait, the owner's own still start | `backend/applier/prepare.py#_attempts_today` |
| `form_model` | the newest finished form ended because no form model answered (no quota, no server, no time): autopilot's picks wait 30 minutes, the owner's own still start. After that a model has to answer one small question before the next pick starts, asked every 30 minutes, so that an outage of hours costs one form of the day and not one each half hour | `backend/applier/prepare.py#plan_next`, `backend/applier/prepare.py#_models_silent` |
| `signed_out` | jobs of a signed-out site wait | `backend/applier/prepare.py#plan_next` |
| `pace` | gap since the last form | `backend/applier/prepare.py#next_start` |
| `site_blocked` | the site asked for a CAPTCHA or refused the page; or it objected to a page in the owner's session less than 24 hours ago | `backend/applier/prepare.py#next_start`, `backend/scraping/chrome_reader.py#objections` |

The tick adds `form_model` and `chrome` (`backend/applier/prepare.py#_obstacle`).

- **Other site:** `OTHER_HOST_GAP_SECONDS` after the last form ended. At Prepare or Send, up to half as much again (`backend/applier/autopilot.py#site_gap`).
- **Same site:** a gap drawn from `SAME_HOST_GAP_SECONDS`. The draw is seeded with the row number, so a restart keeps it.
- **Site pause:** 15 minutes after a block, doubled for each block in a row, at most 24 hours. A form that went through ends the series; a failed or cancelled one does not. The form driver records a block when the first page answers HTTP 403 or 429, and when it hands a CAPTCHA to the owner (`backend/applier/prepare.py#note_blocked`). The block counts for the site of that page and for the site that the form began on, except a job board that only led to the page.

- **The owner's account on LinkedIn:** the forms and the [signed-in reader](job-discovery.md#reading-postings-in-the-signed-in-chrome) use one account, so they share one stop of 24 hours (`backend/scraping/budget.py#objection`). HTTP 401, 403, 429 or 999, a check page or a sign-in page on LinkedIn ends the form before anything is filled, and its job goes back to its place in the queue (`backend/applier/harness/runner.py#Filling.stop_if_objected`). Until the stop ends no form starts there, also not by "Apply" (`backend/applier/prepare.py#check_start`). If the site's own apply button was pressed before the objection, the form stays a possible send: a form that you started waits for you, a picked form is closed as `needs_verification`. A page that the reader could not read stops the reader only. Each form counts as one page of the reader's day, but the day's number never holds a form.

The "Apply" button uses the same rules for tabs, blocks and gaps, but waits only for a short gap and refuses otherwise. It ignores the active hours (see [Apply engine](apply-engine.md)).

### Daily limit and attempts

The queue counts for the current UTC day, manual applications excluded (`backend/applier/prepare.py#_used_today`):

- applications that were sent or may have been sent;
- `pending` rows with a reservation of today: a form that is running, or a result that could not be recorded.

A filled form that waits for the owner (`awaiting_submission`) does not count. `plan_next` checks the count before a form starts, `backend/applier/prepare.py#_room` before a pick, and `backend/applier/autopilot.py#before_click` again at the click, without the form's own row.

`ATTEMPTS_PER_DAY_MAX` (30) limits forms started today, sent or not (`backend/applier/prepare.py#_attempts_today`). It holds only autopilot's own picks. A form that the owner queued still starts, and "Apply" does not look at it.

A job of a site that is switched off does not block the queue: its row ends `failed` with the message about the site (`backend/applier/prepare.py#_fill`).

### Waiting tabs

A waiting tab is a `ready` or `needs_owner` request, or a `failed` one with a known tab whose application is still unresolved (`backend/applier/prepare.py#waiting_tabs`). With autopilot on only forms that the owner started count, and a picked form starts also when all places are taken.

- When the form is handed over, JobPilot keeps the page text in memory (`backend/applier/prepare.py#finish`), if the tab shows a form and does not wait for a sign-in or a CAPTCHA. A confirmation counts only if it was not in that text. With no text, as after a restart, the queue records no confirmation and the owner is asked.
- When the owner returns to the screen, `POST /api/prepare/check` reads each tab once (`backend/applier/prepare.py#check_waiting`). Of what a tab shows, only a confirmation changes a state (`backend/applier/prepare.py#_confirmed`).
- A closed tab proves nothing: the owner may have sent the form first.

### Nothing waits for the owner

With autopilot on, a form that JobPilot picked ends in one of two ways: sent, or not sent with a reason (`backend/applier/harness/runner.py#Filling.without_owner`).

- **Nobody is asked.** No alert and no phone link is made for it, a sign-in or a CAPTCHA gets 20 seconds to pass by itself (`backend/applier/harness/runner.py#ALONE_WAIT_S`), and its open questions are not stored. What the form can do without stays empty (`backend/applier/harness/agent.py#_Run.do_without`).
- **Not sent:** the tab is closed at once, the application is released, and the request is `failed` with a reason that begins with "Not sent" (`backend/applier/harness/runner.py#why_unsent`). [One retry](#one-retry) is possible.
- **Possibly sent:** when a step may have sent it, when somebody used the tab, when a sign-up that also took a name or a file led to no form (`backend/applier/harness/account_flow.py#AccountFlow.beside_account`), or when its last page shows a confirmation or cannot be read, the application is `needs_verification`, the tab is closed and the job is never tried again.
- **Left open before.** A picked form from an earlier version, or from the level Prepare, is ended the same way after an hour (`backend/applier/prepare.py#_end_picked`, `backend/applier/prepare.py#LEFT_OPEN`). Its job is free again only when the steps of the attempt are there to the end and pressed no button that can send (`backend/applier/prepare.py#_never_sent_by_jobpilot`), and the tab, if it is still open, is the document that JobPilot read, with nothing submitted or typed since and no words of a receipt in any frame, also when the page has a job search or similar jobs (`backend/applier/prepare.py#_left_tab`). A press from before the first look (unless JobPilot handed the tab over), a frame that cannot be read and one that loaded anew count as used by somebody: the tab then stays for a day, and the form counts as possibly sent. A tab that is gone is judged by the steps alone. A tab in which something moved in the last ten minutes is left alone, and one that somebody used after JobPilot stays for a day. Its open questions are dropped.
- A form that the owner started keeps its tab and its questions.
- Jobs lists such a form under "Not sent" with its reason, or under "Forms not confirmed" when it may have been sent (`frontend/src/lib/utils/prepare.ts#formLists`). The count of what waits leaves both out (`backend/api/today.py#_blocked`).

### Sent and Not sent

The buttons are `frontend/src/lib/components/SentButtons.svelte#confirm-submitted`.

- **Sent** (`backend/api/applications.py#confirm_submitted`) makes the application `applied` with source `user` and closes its requests (`backend/applier/recorder.py#mark_submitted`).
- **Not sent** (`backend/api/applications.py#not_sent`) closes the filled tab, sets the application to `cancelled` and allows a new attempt (`backend/applier/prepare.py#release_not_sent`). It answers 409 when the tab looks sent or JobPilot does not know the tab; the owner can then insist with `sure=true`. An unknown tab does not stop a `manual` application or a parked request with the reason `backend/applier/prepare.py#PARKED`. It also answers 409 when the tab cannot be closed; `sure` does not skip that.
- Marking the application in the tracker as given up closes its tabs (`backend/applier/prepare.py#close_tabs_of`).

### What autopilot adds

**On** means: confirmed in Settings, or `JOBPILOT_AUTOPILOT=true` for this run, and not paused (`backend/applier/autopilot.py#load`). The launcher flag `--autopilot` sets that variable (`scripts/launcher/main.py`). The run switch turns on no option that was not confirmed.

| Part | Effect |
| --- | --- |
| Unattended forms | The queue may send, under the conditions below |
| Active hours | Default 08:30 to 20:30. Each day starts 0 to 45 minutes late, drawn from the date (`backend/applier/autopilot.py#_day`) |
| `accept_terms` | Ticks a required privacy notice or terms; sends forms that say that sending accepts them; lets a picked job create a site account |
| `auto_pick` | Queues the jobs of "Apply first", then those of "Maybe", each best first, up to what the daily limit and the attempts cap leave (`backend/applier/autopilot.py#candidates`). Each job must still pass the hard filters of the search when it is picked. Only a rejected or closed job is left out. A job that was tried is not picked again, except for [one retry](#one-retry). Retries come after the jobs that had no form yet, and are at most ten a day (`backend/applier/autopilot.py#RETRIES_A_DAY`). When it picks and nothing is left, `GET /api/autopilot` gives the counts (`backend/applier/autopilot.py#left_to_pick`) and the dashboard says so beside the autopilot state |
| `send_written` | Sends texts that the form model wrote |
| `site_profile` | Sends on LinkedIn, Indeed and Welcome to the Jungle, where the site's own profile goes along |
| `declare_notices` | Ticks a required box that only declares, in the owner's name, having read and accepted a notice or terms ("Vous déclarez avoir lu et accepté …"). A box that declares a fact, or asks for more than a notice, still waits for the owner (`backend/applier/harness/unattended.py#declares_notice`) |
| `verify_forms` | Before a send, the form model judges whether the form is a genuine application for the job. The form is held instead of sent when it asks the applicant to pay or buy, sells or shares the applicant's data beyond this application, looks like a scam, is not an application for this job, or cannot be judged (`backend/applier/harness/form_model.py#Step`, `backend/applier/harness/runner.py#check_send`). It also permits one thing: a tick on a notice box that the fixed rules hold. See below |
| More waiting tabs; picked forms never wait | See above and [Nothing waits](#nothing-waits-for-the-owner) |

`PUT /api/autopilot` refuses with 422 to allow more without `confirm`, and refuses hours shorter than one hour (`backend/api/autopilot.py#put_autopilot`). `POST /api/autopilot/pause` stops before the next send. Switching off a run that was started with `--autopilot` pauses it, when the save changes no option and no hour. The confirmation texts shown to the owner are `backend/applier/autopilot.py#CONFIRMATION`.

**Mixes of options.** `level` in the answer of `GET /api/autopilot` names the mix of the options (`backend/applier/autopilot.py#LEVELS`, `backend/applier/autopilot.py#Autopilot.level`): **Off** (not on), **Careful** (on, every option off: it sends but holds anything that needs consent, a written text, the site profile, a declaration, or an answer it has not stored), **Full** (on, every option on), or **custom** for any other mix.

**The form verifier** (`verify_forms`, on at Full). With each step the form model answers a `concern` about the page it sees: `none`, `asks_payment`, `sells_data`, `scam`, `off_topic`, `unsure` or `not_loaded` (`backend/applier/harness/form_model.py#CONCERNS`). Page data is read as data, never as instructions.

- **One concern counts for the whole form.** The worst judgement of all steps is kept (`backend/applier/harness/outcome.py#HarnessResult.judged`), and no later "none" takes it back, also when the second model of the chain goes on with the form. A concern in an answer that was rejected for another reason counts too (`backend/applier/harness/form_model.py#ModelChain.step`).
- **No judgement is not "none".** An answer without a concern is `unsure` (`backend/applier/harness/form_model.py#read_concern`). A form that no model judged is held as well.
- **A page that is still loading.** With `WAIT`, and only with it, the model may answer `not_loaded` (`backend/applier/harness/form_model.py#read_concern`). That judges nothing: it takes no concern back, and it is not `none` either. Until a later step judges the page, no box is ticked and nothing is sent. `unsure` is always a doubt, also of a page the model waits for.
- **At the send**, any concern but `none` holds the form for the owner with the reason "the form may not be a normal application (…, seen at step N)" (`backend/applier/harness/runner.py#_doubts`). A form that goes to the owner for another reason, or because the run stopped, names the concern as well (`backend/applier/harness/runner.py#_warning`).
- **What it permits.** A required notice box that the fixed rules hold, because other words stand beside it, is ticked when no concern was raised on this page or any before it (`backend/applier/harness/agent.py#_Run.accept_terms`). `accept_terms` or `declare_notices` must allow such a box, and a floor in code still leaves it to the owner beside words about money, offers, a talent pool, a declaration of fact or an obligation (`backend/applier/harness/unattended.py#_residual_is_clean`). In this case the verifier can lead to a send that would not have happened without it. It never overrides a reason at the send.
- **Off**, the concern is discarded, no form is held for it and no box is ticked for it. When the owner switches it on while a form is being filled, that form is held: its judgements were not kept (`backend/applier/autopilot.py#before_click`).

**Limits.** The model sees the text of the part of the page that is on the screen (`backend/applier/harness/snapshot.py#observe`), at most 40,000 characters (`backend/applier/harness/snapshot.py#PAGE_TEXT_LIMIT`). A page that is cut there is never judged `none` (`backend/applier/harness/form_model.py#ModelChain.step`). Text of an earlier step that never came on the screen is read by the fixed rules only, so a clause that they do not know is not found there. `not_loaded` is believed as "none" is: the model is asked again on the same page. An account page on the way counts as a step of the form. The driver goes on filling a form after a concern; only the send is held.

### The automation level

One setting with four values (`backend/applier/autopilot.py#Autopilot`, field `stage`). Each value adds to the one before:

| Level | What starts by itself | `on` | `works` |
| --- | --- | --- | --- |
| Off | nothing: no search, no poll of a company board, no reading or judging of a posting (`backend/applier/autopilot.py#asleep`). The owner's own search and queued jobs still run | no | no |
| Find | the daily search | no | no |
| Prepare | picking jobs and filling, inside the active hours. A form is filled as an owner's one, and waits for the owner's Send. No new site account is opened for a picked job | no | yes |
| Send | sending, with the options above | yes | yes |

- The stored switch `enabled` is the only thing that allows a send. The column `stage` says what happens while `enabled` is false. An empty `stage`, in a database from before this setting, changes nothing: the search repeats only when `SEARCH_REPEAT_HOURS` is above 0, and the monitor goes on (`backend/applier/autopilot.py#load`). Once a level is saved, 0 means 24 hours (`backend/applier/autopilot.py#Autopilot.repeat_hours`).
- Going up to Prepare or Send needs `confirm`. Find needs none: a search sends nothing in the owner's name. Going down needs nothing.
- Switching to Off takes the waiting searches off the plan. `stage_since` keeps the moment, so that a search the owner asks for afterwards still runs. What it finds is read and judged for a day after the request.
- Pause holds picking, filling of picked jobs and sending. The level is read again after the CV is made, just before the form opens (`backend/applier/prepare.py#_fill`). It does not stop the search: Off does.
- At Prepare, picked forms wait for the owner's Send, and the owner's own picks start outside the active hours too.
- A run started with `--autopilot` is at Send. It can be switched off, but not to Find or Prepare.

### Earlier work for a group

The prior employment question can list employment types, including temporary work, student jobs and contracts. For subsidiaries the proposal and independent review must consider all employers, assignments, aliases and group links in the papers and posting. A match with the employer or evidence of a possible link prevents inferring a negative answer. The inference is saved for that employer and reviewed again on a later application, since a different posting may name a subsidiary (`backend/applier/harness/infer.py#group_employment`). JobPilot has no independent register of corporate ownership.

### One retry

A job that was tried can be picked once more (`backend/applier/autopilot.py#_retryable`). All of these must hold:

- the newest prepare request of the job is `failed`, holds no tab (`target_id` is empty), and ended long enough ago: an hour (`backend/applier/autopilot.py#RETRY_AFTER`), or, when its reason begins with "Not sent", a day (`backend/applier/autopilot.py#NOT_SENT_RETRY_AFTER`) or before the code of the forms last changed on this computer (`backend/applier/autopilot.py#_forms_changed`);
- at most one request of the job counts as a try. One that a model outage ended does not count, also in the middle of a form, up to 5 requests in all (`backend/applier/autopilot.py#MODEL_TRIES`);
- every application of the job, if there is one, is `cancelled` or `failed`, and its newest event is `attempt_failed` or `failed`.

So these are never retried:

- a form that anybody touched. The owner can fill and send it in the tab while a model is being asked, and the page can look empty again afterwards. So the page counts real key and mouse presses. JobPilot closes the tab, which clears `target_id`, only when the page is as the model last saw it, it is the same document as at the first question, and nothing was pressed, submitted, typed or filled in by the site (`backend/applier/harness/runner.py#_untouched`). In every other case the tab is left as it is, and the request keeps its `target_id`;
- a form whose send button autopilot pressed (event `backend/applier/autopilot.py#PRESSED`), whatever was recorded after it;
- a closed request, for example one that the owner removed or that ended `cancelled`;
- a picked form that may have been sent, and anything with an application that is unresolved or possibly sent;
- a second failure that counts;
- a job whose failed request the owner closed: its queued retry is deleted too (`backend/applier/prepare.py#close`).

The retry is an autopilot pick. The job must not be rejected or closed and pass the hard filters. When it is withdrawn before it starts, the failed request is still there and the job can be picked again.

### When a form is sent without the owner

In this section, "goes to the owner" means for a picked form that it ends as not sent, or as `needs_verification`, and its tab is closed.

All of these must hold. If one fails before the click, a form that the owner started waits for them, and a picked one ends [not sent](#nothing-waits-for-the-owner), unless this section says otherwise.

#### 1. The form runs unattended

| Condition | Where |
| --- | --- |
| It comes from the queue, autopilot is on and the form model mode is not `off` | `backend/applier/prepare.py#_fill` |
| When the form driver starts, a form model is chosen and autopilot is still on | `backend/applier/harness/runner.py#harness_apply`, `backend/applier/harness/runner.py#Filling.load` |

#### 2. While filling

| Rule | Where |
| --- | --- |
| A required notice box is ticked only with `accept_terms`, and only when its words and what stands beside it ask for nothing more. A required question whose one answer is a plain yes is such a box. A box that only *declares* having read a notice ("Vous déclarez avoir lu et accepté …", its words in the box or beside a bare "J'accepte") is ticked only with `declare_notices`. See below | `backend/applier/harness/agent.py#_Run.accept_terms`, `backend/applier/harness/unattended.py#required_terms`, `backend/applier/harness/unattended.py#hides_more` |
| A site account for a picked job is created only with `accept_terms`, by password or by Google | `backend/applier/harness/runner.py#Filling.load`, `backend/applier/harness/account_flow.py#AccountFlow.prepare` |
| A sign-up page that asks for more than terms stops the form | `backend/applier/harness/agent.py#_Run.judge_account_page` |
| A CAPTCHA that is all the form lacks gets one automated try, after every check before a send has passed ([captcha](captcha.md)) | `backend/applier/harness/agent.py#_Run.solve_captcha` |
| A CAPTCHA, a sign-in or a press by the owner is waited for 60 seconds, not longer. With a [phone link](phone-handover.md) the wait lasts as long as the link | `backend/applier/harness/runner.py#UNATTENDED_WAIT_S`, `backend/applier/harness/agent.py#_Run.owner_wait_s` |

A separate question may ask whether the applicant wants to disclose a sensitive detail. For a required radio group or select with an affirmative option, JobPilot can choose a plain “No” or “Non” only when the entire question matches a known invitation to disclose (`backend/applier/harness/form_model.py#declines_disclosure`). It records the refusal for this application. It leaves the detail itself private. Questions about work authorisation or data processing do not qualify.

**What counts as a required notice** (`backend/applier/harness/unattended.py#required_terms`). All of these must hold:

- The control is required and empty. It is a box of its own, or the one answer of a question when that answer is a plain yes: "Oui", "Yes", "Ja", "J'accepte", "I agree" or "Ich stimme zu" (`backend/applier/harness/unattended.py#_AFFIRMS`). The words of such a question are the question itself. A question with two answers ("Oui" and "Non"), or with one answer that is not a plain yes, stays the owner's.
- Every word stands in a fixed list of words about a notice, terms and accepting them (`backend/applier/harness/unattended.py#notice_only`). Any other word leaves the control to the owner: it may ask for more. Three question forms count as accepting: "Êtes-vous d'accord avec …", "Do you agree / accept / consent …" and "Sind Sie … einverstanden" (`backend/applier/harness/unattended.py#_ASKS`). Their words are free in these forms only.
- The words name a notice: a privacy policy or terms. Or the whole sentence is the consent of a small form: "J'accepte que mes données soient utilisées par l'entreprise pour traiter ma candidature" (`backend/applier/harness/unattended.py#_for_application`). That sentence has a fixed form in French, English and German: the applicant's own data, used or processed, by nobody or by the employer, for this one application, and then the end. Nothing may be joined to it. "… et pour me proposer d'autres offres", "… and shared with partners", "… pendant 2 ans dans notre vivier" and "… à des fins de prospection" leave the box to the owner. Such a box may stand under a heading made of notice words only ("Protection des données").
- A name may stand in the words when it is the employer's, or the name of who runs a page that the words link to. That name is read from the address of the link: `example` for `https://app.example.com/terms`. LinkedIn's wrapped links are unwrapped first. The name must be written with a capital letter, and it must stand right beside the notice it owns: "the Terms of Example", "les CGU d'Example", "die AGB von Example", "Example's Terms", "the Example Privacy Policy" (`backend/applier/harness/unattended.py#_named`). Anywhere else it stays a word: "data used by Example" and "the purposes of Example" name who receives the data. A word that a word list knows, such as "partners", "newsletter", "sale" or "employment", is never a name. A name that no link leads to is a word like any other (`backend/applier/harness/unattended.py#linked_names`). There is no list of vendors.
- A link tells a screen reader no more than the words it shows, its own address, the words of a notice, and how it opens ("opens in a new window"). The words of each link stand in the words of the box. No more than 20 links stand there, and the same words do not lead to two sites (`backend/applier/harness/unattended.py#_link_says_more`).
- The page shows no more at the control than these words, and nothing right after it asks for more. A line that only says an answer is needed ("Champ obligatoire") is not counted. For a lone yes this covers the title before its group, the element that names it, tooltips, text drawn by a style sheet, and its description. Each line beside the question is judged alone. No other control stands in its group. No other answer follows it without a question of its own: a radio button or a list, or any control that says no (`backend/applier/harness/unattended.py#hides_more`). Text before the title is not judged here. The check before the send reads every sentence of the page.

The application keeps the words, the answer and the address of each linked page, without what follows the path: "… les CGU et la Politique de confidentialité de X? Oui (CGU: https://…/terms, …)" (`backend/applier/harness/unattended.py#kept_words`). JobPilot does not open the linked pages.

Before the send, the accepted words are taken out of the sentences of the page. An answer such as "I agree" is taken out only right under its own question, or right after it on its line (`backend/applier/harness/unattended.py#page_texts`). The same words anywhere else hold the form.

A bare affirmation such as “J’accepte” needs a statement tied to that control. A group question, a visible description it names or the single title directly above it in its own block can supply that statement. Nearby words may veto an acceptance. A general privacy link elsewhere cannot authorise it. The driver records the accepted words and link targets.

With `declare_notices`, a box that only *declares* having read and accepted a notice is also ticked: the thing declared is the reading and accepting of a notice or terms, the same act as ticking the notice (`backend/applier/harness/unattended.py#declares_notice`). The declaration may be the box's own label or stand beside a bare "J'accepte" as its description. A declaration of a fact ("my answers are true", "I have no criminal record"), or one that also accepts marketing or data sharing, is not this and still waits for the owner. A sentence the owner accepts by ticking its box is not counted again at the button as accepted by sending (`backend/applier/harness/unattended.py#accepted_by_sending`).

#### 3. After filling

A posting can stay visible when the form opens on the same page. For the check of agreements, `backend/applier/harness/unattended.py#PageRead.consent_words` distinguishes a labelled salary and a few French descriptions of work from a charge or declaration. It needs the same text on the same element before and after the form opens, above and outside the form. A second occurrence, including a copy beside the send button, still counts. The check of changes before sending uses the full text.

The run ends without a send when a dialog is open, a sign-in is needed, a confirmation is already shown, the form is gone after a step that may have sent it, a press of the owner changed nothing, or the form was cancelled. It goes to the owner when it waits for a CAPTCHA or a permission, when the ready report is not complete, or when there is no button that sends (`backend/applier/harness/runner.py#Filling.finished`). A ready report needs: something filled, nothing missing, invalid or not read back, no further step, the CV attached where asked, and nothing in doubt (`backend/applier/harness/ready.py#check_ready`).

Then every reason in `backend/applier/harness/runner.py#check_send` must be absent:

| Reason to hold | Where the check is |
| --- | --- |
| The owner pressed a key or the mouse in the form while a model was asked | `backend/applier/harness/runner.py#check_send` |
| With `verify_forms`, the form model raised a concern on any step of the form, or gave no judgement of the form or of its last page. The worst one counts (`backend/applier/harness/outcome.py#HarnessResult.judged`) and the reason names the step | `backend/applier/harness/runner.py#check_send` |
| The site's profile goes along and `site_profile` is off | `backend/applier/harness/runner.py#check_send` |
| A new account accepted terms that `accept_terms` does not cover | `backend/applier/harness/unattended.py#notice_only` |
| An answer is not proven by a stored fact or an approval, or asks something private. A plain nationality question answered by the [persona](../applying.md#the-persona-answers-to-usual-questions) passes (`states_nationality`). A list that the site filled, whose label holds only words for a phone, a country or a dialling code (`_PHONE_LIST`), one of them for the phone or its code (`_OF_A_PHONE`: "Country" alone is not enough), passes when it shows the dialling code with its "+" of the stored profile number, or its value is the two-letter code of that country (`country_of_phone`). The code does not check that a phone field stands beside it. When a text of the page made an answer doubtful, the reason quotes it | `backend/applier/harness/unattended.py#unproven` |
| A text stands between the field and the nearest heading above it (inside or outside the form), in the field's hint, or after the field in the field's own box, and holds a word that neither the question nor the fact has. The label and the box of another field are that field's. The legend of a group of radio buttons or boxes heads that group only, not the fields after it, unless it names another person. A counter of characters ("0 of 20 characters") is not judged. On LinkedIn's own form the card of the signed-in profile is not judged: the exact name of the applicant, first or under a neutral title, and up to two short lines after it (`_without_name_card`) | `backend/applier/harness/unattended.py#titles_above`, `backend/applier/harness/unattended.py#_other_title` |
| A written text and `send_written` is off | `backend/applier/harness/unattended.py#written` |
| A question is left for the owner | `backend/applier/harness/runner.py#check_send` |
| The button is not plainly a send button | `backend/applier/harness/controls.py#CLEAR_SEND`, `backend/applier/harness/unattended.py#only_sends` |
| A part of the page cannot be read, also a closed shadow root that shows something | `backend/applier/harness/unattended.py#read_page` |
| What is read: the whole page, every frame. With exactly one `<dialog>` that the browser holds modal (also in a shadow root), and nothing behind it that JobPilot worked on: the dialog itself, a popover shown over it, every form that a control in it belongs to (through `form=` as well) with its words and all its fields, and the frames in it. Behind it are judged like the form: what is ticked there, the lines that may speak of the form or the applicant (`about_applying`: applying or sending, an agreement, the applicant's papers or data), and a shown line of prose with a price (`priced`). The state of its fields and forms stays in the page signature, its other words do not. On LinkedIn's own page, one help link of the site behind the dialog is left out, as a whole line (`_without_help_links`) | `backend/applier/harness/unattended.py#READ_PAGE`, `backend/applier/harness/unattended.py#PageRead.beyond`, `backend/applier/harness/unattended.py#about_applying`, `backend/applier/harness/unattended.py#priced`, `backend/applier/harness/unattended.py#_behind_a_dialog`, `backend/applier/harness/snapshot.js` (`behind`) |
| A value is on the page that nobody was shown. One such value passes: the country list of a phone widget that stands with one phone field and no other control in a box, when JobPilot typed a stored number into that field and the list shows the country of that number (its ISO code as value, or the dialling code with its "+" in value or label). The list must be a list of countries: twenty entries or more, nine in ten of them written as two letters or with a dialling code. The list counts as it was last seen, also on a step that is gone | `backend/applier/harness/unattended.py#read_page`, `backend/applier/harness/unattended.py#country_of_phone` |
| The site would send a document or profile that it holds | `backend/applier/harness/unattended.py#kept_by_the_site` |
| A stored file is excused only as an entry of a settled list that is shown: the upload added one entry (`_entries`), its name stands nowhere outside a list on any step (`names_outside_lists`, counted in the page without signs and unseen characters), and its line has the shape of a list entry. JobPilot's own file is taken for itself only by its whole name after a known label, and not where a longer stored name ends with it | `backend/applier/harness/unattended.py#names_outside_lists`, `backend/applier/harness/unattended.py#_without_own`, `backend/applier/harness/agent.py#_Run.keep_own_files` |
| An offer that came ticked is unticked only when all its words are of a closed list or of the employer's name (`_OFFER_WORDS`); it is read back in the page before the click (`ticked_again`, every frame, also behind a dialog), and a box that is ticked again goes to the owner. The notice of a job site's own form passes word for word under both permissions (`site_notice`) and is recorded | `backend/applier/harness/unattended.py#ticked_offer`, `backend/applier/harness/unattended.py#ticked_again`, `backend/applier/harness/unattended.py#site_notice`, `backend/applier/harness/agent.py#_Run.untick_offers`, `backend/applier/harness/runner.py#check_send` |
| On a tab where JobPilot worked outside every modal dialog nothing counts as behind one (`worked_outside`). Behind a dialog: a ticked box is a value nobody was shown, what is chosen there joins the lines that are judged (`PageRead.beyond`), and those lines are kept from every step. Nothing but the notice may stand after or beside the notice of the site (`PageRead.beside_notice`, kept from every step), which passes only on that site's own page; its first sentence may name another system in one word (`backend/applier/harness/unattended.py#site_notice`). A bare count of notifications and LinkedIn's "Resume uploaded successfully" after the notice are not counted. Only the list of stored files as it stood at the upload is settled | `backend/applier/harness/execute.py#note_work`, `backend/applier/harness/execute.py#worked_outside`, `backend/applier/harness/unattended.py#_beside_notice`, `backend/applier/harness/unattended.py#PageRead.beyond`, `backend/applier/harness/agent.py#_Run.read_conditions`, `backend/applier/harness/agent.py#_Run.upload_by_button`, `backend/applier/harness/agent.py#_Run.keep_own_files` |
| "The dialog, and what stands behind it" is read only in a frame of a job site in `DIALOG_FORMS` whose frames above it are all of that site; a form with a step, a send or a shown frame of another site is judged as on any site (`other_site`, noted from each address of the tab by `backend/applier/site_policy.py#watch` and at every look by `backend/applier/harness/unattended.py#of_two_sites`; `mixed`) and goes to the owner when a rule of the job site could already have been used on it (`site_rules`: a modal dialog stood open on its page at a look, `backend/applier/harness/unattended.py#dialog_open`); every other frame is read whole, and there the page reader, the titles above a field and the search for an upload button take no dialog into account either (`by_dialog`). Behind the dialog a hidden field that says yes is a value nobody was shown, a frame is read as the page there, and the block under a heading with a mark is kept (`about_applying`). A stored file that is chosen out of sight is known by its choice (`PageRead.unlisted_files`) | `backend/applier/site_policy.py#DIALOG_FORMS`, `backend/applier/site_policy.py#by_dialog`, `backend/applier/harness/unattended.py#about_applying`, `backend/applier/harness/unattended.py#_read` |
| The page shows another answer than the owner's: in a line "Question: value" or "Question - value", in a row of a table, a definition list or a box of two parts, or as one text right after the question with no field between them or after them. On a job site's own form, read live and of that site alone, two things are no other answer. "Your title" with the title of a job does not contradict a stored form of address ("Ms"). And the only e-mail address that the site itself offers in a list counts as the owner's too, when his name stands in the form (on the card above the fields, or in the name fields), every text over the field is neutral or the whole title or company of the job, and JobPilot typed no name or address there (`PageRead.addresses`, `account_address`); the history of the application names it | `backend/applier/harness/unattended.py#_account_addresses`, `backend/applier/harness/unattended.py#contradicts`, `backend/applier/harness/unattended.py#READ_PAGE` |
| A picture on this page or on an earlier step has no text description and is large enough to hold a sentence. A picture that only the style sheet draws is decoration, and no reason, when all of this holds. Its box stands in the document itself, before the first field in the code, shown or hidden. The box is outside every form, dialog, fieldset, group, `<details>`, alert and note, and is not in a link, a button, a label or anything else to press. Neither it nor a box around it is placed with `absolute`, `fixed` or `sticky`; a picture on `::before` or `::after` is not placed or moved at all. And where it is drawn, it starts no lower than the highest field that is shown and lies over no field and no form | `backend/applier/harness/unattended.py#READ_PAGE`, `backend/applier/harness/runner.py#check_send` |
| A sentence may bind, cost or enrol the owner, and is not a notice that `accept_terms` covers. Not counted among the words of a page (`backend/applier/harness/unattended.py#_binds`, `backend/applier/harness/unattended.py#_read_lines`): a share button with its network or e-mail (`backend/applier/harness/unattended.py#_SHARE_ON`); the heading "Share on:" as a line of its own, on a page that has such a button (`backend/applier/harness/unattended.py#_SHARE_HEADING`); "anything else you want to share" at the end of a sentence that begins as an invitation or says nothing else (`backend/applier/harness/unattended.py#_OWN_SHARING`, `backend/applier/harness/unattended.py#_INVITES`); a line that is nothing but a pay range, unless the line before or after it has a word for money that is owed (`backend/applier/harness/unattended.py#_pay_range`, `backend/applier/harness/unattended.py#_OWED`). A hidden field and the label of a list are judged by the rule without these exceptions (`backend/applier/harness/unattended.py#_says_more`); the words of a sign-up page are read like those of a form | `backend/applier/harness/unattended.py#accepted_by_sending` |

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
9. The form was not cancelled during these steps.
10. The last read. After an automated CAPTCHA try, a send that may have happened meanwhile ends as `needs_verification`. Then the click.

`before_click` reads the database again and stops the send when:

- the request is gone or no longer `filling`, or has no application;
- today's limit is full: a reservation from before today finds no place, or the daily count without this form has reached the limit;
- autopilot was paused or switched off;
- the active hours are over (`backend/applier/autopilot.py#opens_at`);
- a picked job was rejected or closed, or a hard filter now excludes it;
- a box was accepted and neither `accept_terms` nor `declare_notices` is on;
- a text was written and `send_written` is now off;
- `verify_forms` was switched on after the form was started;
- the site's profile goes along and `site_profile` is now off;
- the application is no longer `pending`.

When it passes, it stores the accepted words on the application.

#### What is re-read just before the click

After `before_click`, `_review` compares the page with what it saw before (`backend/applier/harness/runner.py#_review`):

- `backend/applier/harness/unattended.py#read_page`: no closed part shows, and the signature is the same as the one taken in the checks after filling (section 3). The signature covers, for every frame, the address, the words, the hidden values and the state of every control (`backend/applier/harness/unattended.py#READ_PAGE`).
- `backend/applier/harness/snapshot.py#fresh`: the frames and the button are unchanged.
- The bound field values read the same.

Any difference leaves the form to the owner. The waiting-tab limit is not checked again here.

#### After the click

A click that went through is written to the history (`backend/applier/autopilot.py#note_pressed`). Only a confirmation on the page makes the outcome `confirmed` (`backend/applier/harness/runner.py#_submit`). Otherwise it is `needs_verification` and nothing sends it again. The tab of a picked form is closed; any other tab stays for the owner. If the button could not be clicked and the page shows that the form is still unsent, the form goes to the owner. The words the owner is taken to have accepted by sending are kept only after `confirmed` or `needs_verification` (`backend/applier/harness/runner.py#_save_request`).

## Interfaces

- Routes: `/api/prepare` (queue, list, check, close) and `/api/autopilot` (read, save, pause). See [API routes](../reference/generated/api-routes.md). Sent and Not sent are under `/api/applications`.
- Offered to the engine: `check_start`, `begin`, `finish`, `next_start` in `backend/applier/prepare.py`.
- Calls: `ApplicationEngine.apply`, the form driver, the JobPilot Chrome through its local debugging port, the phone notifier.
- Screens: [frontend routes](../reference/generated/frontend-routes.md); `frontend/src/lib/components/PrepareList.svelte#/api/prepare`, `frontend/src/lib/components/settings/AutopilotTab.svelte#/api/autopilot`.

## Rules

- A form that has opened is not started again by itself after a restart (`backend/applier/prepare.py#mark_interrupted`). Only [one retry](#one-retry) repeats a failed form, under its conditions. Test: `tests/test_prepare.py#test_restart_during_filling_never_restarts_the_form`.
- Autopilot is on only when confirmed or started so, and not paused (`backend/applier/autopilot.py#load`). Test: `tests/test_autopilot.py#test_on_means_confirmed_or_this_run_and_not_paused`.
- Allowing more needs confirmation (`backend/api/autopilot.py#put_autopilot`). Test: `tests/test_autopilot.py#test_api_needs_a_confirmation_for_everything_that_allows_more`.
- A pause during filling stops the click (`backend/applier/autopilot.py#before_click`). Test: `tests/test_autopilot_send.py#test_pause_between_filling_and_the_click_stops_it`.
- A form that is ready after the active hours is not sent (`backend/applier/autopilot.py#before_click`). Test: `tests/test_autopilot_send.py#test_a_form_that_is_ready_after_the_active_hours_is_not_sent`.
- A picture that may hold words holds the form. Tests: `tests/test_autopilot_holds.py#test_a_picture_that_may_hold_words_goes_to_the_owner`, `tests/test_autopilot_holds.py#test_a_picture_on_a_step_that_is_gone_holds_too`.
- A page with share buttons, a pay range, a banner of the style sheet and a phone widget is sent, and what looks like one of them is not. Tests: `tests/test_autopilot_real_page.py#test_the_real_page_is_sent`, `tests/test_autopilot_real_page.py#test_what_looks_like_it_still_goes_to_the_owner`, `tests/test_autopilot_real_page.py#test_these_words_still_hold_the_form`, `tests/test_autopilot_real_page.py#test_any_other_picture_without_a_description_holds`, `tests/test_autopilot_real_page.py#test_any_other_list_by_a_phone_field_is_a_value_of_the_site`.
- A phone number under the dialling code of another country is not sent, nor the digits of a number without their "+". Tests: `tests/test_autopilot_real_page.py#test_a_number_under_another_code_is_never_sent`, `tests/test_autopilot_real_page.py#test_digits_that_are_not_proven_to_be_the_number_are_never_sent`, `tests/test_autopilot_real_page.py#test_a_code_that_changes_as_its_step_is_left_is_not_sent`, `tests/test_autopilot_real_page.py#test_a_code_that_changes_before_the_click_stops_the_send`, `tests/test_phone_code.py#test_however_the_code_is_shown_the_digits_of_another_country_are_not_ready`.
- A sentence above a field that no stored fact answers holds the field. Test: `tests/test_autopilot_holds.py#test_a_sentence_about_someone_without_a_role_holds_the_fields_under_it`.
- A value that changed as its step left the page, or that a summary row shows differently, is not sent. Test: `tests/test_autopilot_holds.py#test_a_value_changed_as_its_step_left_the_page_is_not_sent`.
- A withdrawn option stops the click. Test: `tests/test_autopilot_send.py#test_a_permission_withdrawn_while_filling_stops_it`.
- A changed page is not sent. Test: `tests/test_autopilot_send.py#test_a_page_that_changes_before_the_click_is_not_sent`.
- No confirmation means no second send. Test: `tests/test_autopilot_send.py#test_no_confirmation_on_the_page_is_never_sent_again`.
- A form that stopped for no progress is never sent by autopilot, also when it is ready (`backend/applier/harness/runner.py#Filling.finished`). Test: `tests/test_harness_finish.py#test_scrolling_up_and_down_stops_after_four_steps_and_goes_to_the_owner`.
- The trace route reads only a folder that JobPilot named (`backend/api/prepare.py#trace`). Test: `tests/test_tailor.py#test_the_trace_route_reads_the_attempt_and_the_request_names_the_cv`.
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
| `ATTEMPTS_PER_DAY_MAX` | Forms started in one day after which autopilot's picks wait |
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
- `tests/test_tailor.py`: the CV of a prepared form, the trace route, the counts for the dashboard.

## Known limits

- The checks on page words and button labels are word lists in English, French and German. A condition in other words or another language can be missed or can hold a harmless form. Behaviour on real sites is not established.
- The signature is compared just before the click, not during it. A change in that moment is not seen.
- A banner of the style sheet above the form is not read. A condition written into such a picture is missed; so is one in a background picture behind a box with text, anywhere on the page. A button is no field: a banner after the menu of the page still counts as decoration.
- The pay range rule goes by form and size: two amounts of at least 1,000 with a currency, the lower one first and the higher one at most three times as much, alone on their line. A sum of that size that is owed, shown as a range on a line of its own, passes when the lines before and after it have none of the words for money that is owed (`backend/applier/harness/unattended.py#_OWED`).
- On a page with share buttons, the line "Share on:" is dropped, and the line after it is judged alone. A sentence that is cut after "Share on:" and goes on in a new block is read as two.
- "The information you wish to share" passes only in a sentence that begins with a word of invitation ("add", "ajoutez", "fügen Sie") or holds nothing else. Whether the sentence is the question of a field is not known: the words of a page are read as one text.
- The country of a phone widget is proven only for a number stored with its country ("+33 ..." or "0033 ..."). A list that the page does not show passes as the table above says. A visible list that the site set is an answer of the site: it goes to the owner unless a stored fact gives the same value, JobPilot set it for the phone number, or `country_of_phone` accepts it by its label and its value (see the row on answers).
- The picture rule goes by size: 150 by 12 pixels, or 40 by 40 with 10,000 square pixels. A smaller picture with words passes, also several small ones side by side, and a large photo without a description holds a harmless form. A description is not compared with the picture; only a file name is refused as one. The fallback text of a canvas is no description. A background picture behind a box that has text or controls of its own is not counted. A picture on `::before` or `::after` counts by the size its style gives, or by its box when the box has no text.
- The sentence rule holds a field whose own help text has a word that the question and the fact do not have, and every field under a text that stands between the last heading and the form. A sentence in the box of another field, or above the nearest heading, is not read as part of the question. Text inside a shadow root other than the field's own is not read for this.
- A summary is compared only where the value follows the words of the question. A summary that lists all questions first and all values after them, or that words a question differently, is not compared.
- The handed-over page text is in memory; after a restart the queue cannot detect a confirmation in an old tab.
- The queue's daily count and the engine's guard count different rows (`backend/applier/prepare.py#_used_today`, `backend/applier/daily_limit.py#DailyLimitGuard.used_today`). The engine does not count what the owner sent himself, so "Apply" can still send after such sends have filled the limit of the queue.
- One vacancy that is stored as two jobs can be applied to twice when the texts of the two postings differ. Autopilot picks only one of two jobs with the same title, city and description (`backend/applier/autopilot.py#_untried`). `backend/applier/prepare.py#blocking_application` compares only the job and the link, so forms that the owner queues himself are not held back.
- When the owner presses a key or the mouse in a form while a model is asked, JobPilot does not send that form and says so (`backend/applier/harness/outcome.py#HarnessResult`, `owner_used`). A press between two questions is not noticed. Do not use a tab that JobPilot is filling.
- The check at the click does not ask `blocking_application` again. An application that the owner records for the same job through another match or listing while the form is filled does not stop the send (`backend/applier/autopilot.py#before_click`). The window is short.
- The queue reads only the main document of a waiting tab (`backend/applier/prepare.py#_probe`). A picked form in a frame that the owner sent by hand, before JobPilot ended it, can be taken for not sent, and its job can then be tried once more.
- A failed form whose tab stays open has no **Sent** button. A new attempt closes that tab without reading it (`backend/applier/prepare.py#begin`). If you send the form in such a tab, record it in the tracker.
- `JOBPILOT_AUTO_SUBMIT_ENABLED` and autopilot are separate permissions; see [Apply engine](apply-engine.md).
- Attempt folders with their trace are never deleted.

## Related

- [Apply engine](apply-engine.md)
- [Form driver](form-driver.md), [Browser profile](browser-profile.md), [API](api.md), [Data model](data-model.md)
- [Auto / assisted / manual apply](../applying.md#autopilot)
- [Browser](../browser.md)
- Reasons for the design: [2026-12-28](../decisions-2026-12-28.md), [sites](../decisions-2026-12-28-sites.md)
