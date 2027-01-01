# Auto / assisted / manual apply

How JobPilot fills job applications. You send them yourself, unless you switch on [autopilot](#autopilot). `ApplicationEngine` routes each request to one of three strategies, keeps one form at a time, and enforces a pace and a daily limit.

The code is in `backend/applier/`. The reasons for the design are in [the 2026-12-27 decisions](decisions-2026-12-27.md) and [those of 2026-12-28](decisions-2026-12-28.md).

## The three modes

`ApplyMode` (`backend/applier/engine.py`) has three values, surfaced to the API as the `method` of an application:

| Mode | Strategy | Browser | Submits? | Counts against daily limit |
|------|----------|---------|----------|----------------------------|
| `auto` | `AutoApplyStrategy` (`auto_apply.py`) | Visible Chrome | With `JOBPILOT_AUTO_SUBMIT_ENABLED=true`, after your approval; from the queue without it, with [autopilot](#autopilot). Both off by default | Yes |
| `assisted` | `AssistedApplyStrategy` (`assisted_apply.py`) | Visible Chrome, tab left open | No. You send it | No. It counts once it is sent ([prepare queue](#prepare-queue)) |
| `manual` | `ManualApplyStrategy` (`manual_apply.py`) | None | No | No |

`manual` is the fallback: it copies the CV/cover-letter PDFs into `~/Downloads` and opens the apply URL with `webbrowser.open` — no automation, no daily-limit reservation.

## Which driver fills the form

`auto` and `assisted` first refuse a [blocked site](#sites-and-accounts). Then:

| Setup | What fills the form |
| --- | --- |
| A form model is confirmed in Settings | The [form driver](#form-driver), with the form model |
| Form model off, `DECISION_MODEL_URL` set | The form driver, with that decision model |
| Both off | The older [Tier 1 and Tier 2](#older-tiers) fillers |

When the form driver is in use and stops, you get the reason. The older fillers are not tried on the same page, because they do not have the same guards.

## Entry point: `ApplicationEngine.apply`

`apply()` in `engine.py` is the single public entry. It is called by `POST /api/applications/{match_id}/apply` and by the prepare queue.

1. It refuses a second attempt on a job that already runs, also through a second match of the same job.
2. For `auto` and `assisted`, it takes the single form lock. If another form is being filled, it says so and you can use **Prepare**.
3. It refuses a job that has an unresolved or possibly sent application, or whose link leads to the same posting as one (`prepare.check_start`). For `auto` and `assisted` it also refuses a blocked site, and a new form while `WAITING_TABS_MAX` filled tabs already wait. This applies to **Apply** as well as **Prepare**.
4. It waits for the [pace](#pace). A wait longer than 1.5 times `OTHER_HOST_GAP_SECONDS` is refused with the time at which it works.
5. It reserves a daily-limit slot and creates or claims the job's row in the prepare queue.
6. It runs the state machine below, then records the result.

`manual` only opens the link: no lock, no pace, no reservation.

## The lifecycle FSM (`state.py`)

The apply lifecycle is a hand-rolled finite-state machine — no third-party FSM library, just dataclasses and a driver (`state.py`). States (`state.py`):

```
Reserved → CaptchaCheck → Filling → AwaitingConfirm → Submitting → Recording → Applied
                                                                              ↘ Cancelled
                                                                              ↘ Failed
                                                                              ↘ RemoteSubmittedLocalFailed
```

- `ApplyContext` (`state.py`) threads inputs, the `strategy_result`, the resolved outcome `(status, method, message)`, and an optional live `browser` handle through every transition.
- `Transition` (`state.py`) holds three optional async hooks: `on_enter`, `next` (returns the next `State`), and `on_exit`.
- `Statechart.run` (`state.py`) walks forward until it hits a terminal in `TERMINALS` (`state.py`), then runs the terminal state's `on_enter` as the compensation/cleanup step. If any non-terminal `on_enter` or `next` raises, the driver jumps straight to `State.FAILED` (`state.py`, `state.py`).

### What each state actually does

Most middle states (`CaptchaCheck`, `Filling`, `AwaitingConfirm`, `Submitting`) are **pass-through observability hooks** — they only log and advance. The real work happens in `RECORDING.on_enter` (`recording_on_enter`, `engine.py`), which calls `self._dispatch(ctx)` to run the chosen strategy. The middle states exist so the lifecycle is visible to tests and logs.

`recording_next` (`engine.py`) maps the strategy result to a terminal:

- `RESULT_CANCELLED` → `CANCELLED`
- `RESULT_FAILED` → `FAILED`
- success → call `ApplicationRecorder.record`; on success → `APPLIED`, on any record exception → `REMOTE_SUBMITTED_LOCAL_FAILED` (the remote submit may have succeeded while the local DB write failed).

### Submission outcomes and evidence (W06)

Opening a link, pre-filling a form, clicking submit and an agent saying "done" are not proof that an employer received an application. Strategies return one of:

| Outcome | Persisted `Application.status` | Meaning |
| --- | --- | --- |
| `confirmed` | `applied`, `confirmation_source=destination` | The destination page showed a confirmation (`backend/applier/verification.py`); the matched text and URL are stored in `confirmation_evidence`. A phrase with a failure word near it ("not successfully submitted", "an error occurred") or one already on the page before the click is `needs_verification` instead. |
| `awaiting_user_submission` | `awaiting_submission` | Manual opened the link / assisted pre-filled the form; the user submits. `next_action_url` carries the link (also when no browser could be opened). |
| `needs_verification` | `needs_verification` | Submit was clicked (or the submit agent was interrupted) but no confirmation was seen. The form driver reads the page again every half second for up to 20 s after its click (`backend/applier/harness/runner.py#_submit`), because a form that sends in the background confirms a moment later. Never retried automatically; counts against the daily cap. |
| `failed` | `cancelled` (the quota slot is released; the reason is kept in the notes and in an `attempt_failed` event) | Only when nothing can have been submitted — e.g. the page did not navigate and still shows invalid fields after the click. Validation-looking text alone, or invalid fields after navigating, is `needs_verification`. |
| `cancelled` | `cancelled` | Cancelled before submission. |

After a Tier-1 submit click the outcome is final for that attempt — it never falls back to Tier 2, which could submit twice; an exception from the click itself is `needs_verification`. A preparation agent that crashes is checked for a confirmation page too. If recording a confirmed or unverified outcome fails locally, the attempt becomes `needs_verification` and keeps its quota slot. While a job has a `pending`, `awaiting_submission`, `needs_verification`, `applied` or later application, a new attempt is refused (409), and such jobs (match status `applying`) are not re-queued by later batches. You resolve a waiting row with **Sent** (`POST /api/applications/{id}/confirm-submitted`, `confirmation_source=user`) or **Not sent** (`POST /api/applications/{id}/not-sent`); marking a row applied by hand with `PATCH` is recorded the same way as **Sent**. Rows that were `applied` before this change carry `confirmation_source=legacy_unknown`.

Terminal `on_enter` handlers (`engine.py`) perform compensation:

- **APPLIED** — closes the browser, *except* for `assisted` (its browser is intentionally left open for the user).
- **CANCELLED** / **FAILED** — release the reserved daily-limit slot and close the browser. The reason is saved with the application (`backend/applier/recorder.py#ApplicationRecorder.release_reserved_slot`).
- **REMOTE_SUBMITTED_LOCAL_FAILED** — record a `db_write_failed` `ApplicationEvent` in a fresh transaction, then close the browser (mode-aware, like APPLIED).

## Strategy dispatch (`engine._dispatch`)

`_dispatch` (`engine.py`) reads `ctx.extras["mode"]` and calls the matching strategy. For `auto`/`assisted` it gives the strategy an `on_browser` callback. The strategy calls it with its live browser, which sets `ctx.browser` for this run, so the cleanup of the failed state can stop it after a crash. `manual` runs without a browser.

## Older tiers

These run only when no form model is confirmed and `DECISION_MODEL_URL` is empty.

Both Tier-2 strategies are **provider-agnostic** — they get their LLM via the factory, never importing a vendor SDK directly. `make_llm_client()` (Tier-1 form filler) and `make_browser_llm()` (Tier-2 browser-use agent) in `backend/llm/factory.py` switch on [`LLM_PROVIDER` / `BROWSER_LLM_PROVIDER`](llm-providers.md), so the apply code works with any configured provider.

### Tier 1 — `PlaywrightFormFiller` (`form_filler.py`)

Direct Playwright DOM manipulation plus a **single** LLM call. Tried first, but **skipped for multi-step sites** like LinkedIn (`is_multi_step_site`, `_strategy_common.py`) and only when `settings.APPLY_TIER1_ENABLED`. Pipeline in `fill_and_submit` (`form_filler.py`):

1. Launch a persistent Chromium context under `data/browser_profiles/{site_profile_key}/` (reuses saved cookies/auth), or attach to the JobPilot Chrome when it runs. Nothing hides that the browser is automated. A dialog box raised in JobPilot's tab is refused and its text reported; once you have the tab, dialogs are yours to answer.
2. Inline CAPTCHA check via `check_and_handle_captcha` (passing the `cancel_event` so the user can bail out of a captcha wait).
3. `_clean_form_html` (`form_filler.py`) strips the page to a ~15 KB form skeleton.
4. `_build_fill_prompt` (`form_filler.py`) → one `llm.generate_text` call → `_parse_llm_response` (`form_filler.py`) returns `{fields, file_inputs, submit_selector}`.
5. `page.fill` each field; `page.set_input_files` for CV/cover-letter uploads.
6. Screenshot, broadcast `apply_review` over WS, cache the snapshot via `on_review`.
7. Wait on confirm/cancel (30-min timeout).
8. On confirm, apply the owner's field edits (`on_get_patches`, then a read-back and a new review), then `page.click(submit_selector)`.

`fill_only` (`form_filler.py`) is the assisted variant — same fill pipeline but it deliberately leaves the context open (`context = None` so the `finally` won't close it) and returns `status="assisted"` for the user to submit manually.

Any unrecoverable error raises so the caller falls back to Tier 2.

### Tier 2 — browser-use agent

When Tier 1 is skipped or raises, `auto_apply._browser_use_apply` (`auto_apply.py`) / the assisted Tier-2 block (`assisted_apply.py`) drive a `browser_use` `Agent`:

- Build a headed `Browser` of its own via `build_browser` (`_strategy_common.py`), loading the saved `state.json` storage state for the site. browser-use never attaches to the JobPilot Chrome, so in Docker, which has no other browser, this tier reports that it cannot run.
- Build a detailed task prompt (`_build_fill_task`) with explicit "STOP before clicking Submit" instructions, applicant details, the `PHONE_NUMBER_NOTE` (`_strategy_common.py`), and uploadable file paths.
- Run the agent to fill the form, extract a `filled_fields` JSON blob from its output, capture a screenshot.
- **Auto**: broadcast `apply_review`, wait for confirm/cancel, then run a *second* agent with a submit-only task. **Assisted**: stop after fill and leave the browser open (returns `RESULT_AWAITING_USER`; a crash before fill completes returns `RESULT_FAILED`, not a fake success — `assisted_apply.py`).
- If `browser_use` is not installed, both fall back to `webbrowser.open`.

## The `apply_review` confirm/cancel flow

Both tiers pause before submitting. The strategy calls the engine's `record_pending_review`, which assigns the snapshot a fresh `review_id` and the next `revision`, caches it for `GET .../review-state`, and the strategy then broadcasts an `ApplyReview` WS message carrying `job_id`, `filled_fields`, `screenshot_base64`, `review_id` and `revision`.

The user's decision is an acknowledged HTTP command, `POST /api/applications/{job_id}/review-decision` (W07), handled by `ApplicationEngine.decide`. It must name the current `review_id`/`revision` of a review that is actually waiting; premature, stale, unknown or already-consumed decisions get **409** and change nothing. An approval carries the user's field corrections (`fields`, selector → value) in the same command, so corrections and approval cannot arrive out of order. A retry with the same `idempotency_key` returns the original acknowledgment (one effect); reusing a key with different content is a 409. The queue modal stays open until the acknowledgment arrives and retries network failures with the same key. Only `cancel_apply` remains a WebSocket message (used to abort a running fill).

**Submission boundary (W08).** Corrections may only name fields of the server's own snapshot (unknown selectors → 409), and only values that differ from the snapshot count. Each review round then works like this, in both tiers:

1. Any correction is applied (Tier 1: `page.fill`, then every field is read back; Tier 2: a no-submit browser agent) and a **new snapshot** with the values actually on the page is sent for review, with a `note` such as "2 correction(s) could not be applied". A failed correction therefore never reaches submit.
2. An approval that changes nothing is re-checked immediately before the click: field values must still read back, the page must be on the same host, no field may be `:invalid`/`aria-invalid`, and the attached PDFs must hash to what they were when the attempt started. A mismatch opens another round (or, for a changed document, fails without submitting).
3. Only then is submit clicked, once, followed by destination verification. After 5 rounds without a stable approved state the attempt fails without submitting.

Browser agents get restricted tools (`restricted_tools` in `_strategy_common.py`): no `search`, `evaluate`, tab switching or file writes, and `navigate` only within the apply site's domain (`allowed_domains`); downloads are disabled so a site-delivered file can never become an upload; uploads only from `available_file_paths`, and the submit agent cannot upload at all. Because `click` cannot be narrowed to "not the submit button", the page is checked after every preparation/correction run, and a confirmation found there is recorded as `needs_verification` (submitted before approval) instead of continuing. Patches are purged on cancel and in `apply()`'s `finally`.

**Reconnect recovery.** Each broadcast also calls `on_review` → `record_pending_review` (`engine.py`), caching the snapshot in `_pending_reviews`. A client that lost its WS connection can re-fetch it over HTTP via `GET /api/applications/{job_id}/review-state` (`backend/api/applications.py`).

## Daily limit (`daily_limit.py`)

`DailyLimitGuard` (`daily_limit.py`) is the **automated-submission guard** (W11). There is one policy: `DailyLimitGuard.from_settings(db)` reads `SearchSettings.daily_limit` (default `DAILY_LIMIT`, 10) at reservation time, and the engine, the batch planner and `GET /api/applications/limit-status` all use it, so changing the setting changes enforcement immediately. A row counts when it holds a reservation for the current **UTC day** (`quota_reserved_at >= quota_day_start()`, the same midnight shown as `resets_at`) and its status is `pending`, `needs_verification`, `applied` or a later recruiting status (`interview`, `offer`, `rejected`). Those same possibly-submitted statuses block a new apply for the job. `reserve_slot` inserts the reservation and recounts inside one write transaction, so two connections cannot both take the last slot. The recorder clears `quota_reserved_at` once non-submission is established (prepared for the user, cancelled, failed before submit); it keeps it for confirmed and possibly-submitted attempts, so retries cannot evade the cap. Hand-recorded tracker entries and manual/assisted preparation never consume this reservation. The prepare queue counts differently, without forms that wait and with forms you sent yourself: see [Prepare queue](#prepare-queue). Lowering the limit blocks new reservations without touching existing rows; a reservation keeps the day it was made on, except that approving a review opened before UTC midnight moves it onto the new day, and the approval is refused with 409 (the review stays open) when the new day is already full.

The only safe gate is `reserve_slot` (`daily_limit.py`), which is **atomic**:

1. Insert a `pending` `Application` placeholder with `quota_reserved_at = now`, then `flush()` (issuing the INSERT takes SQLite's RESERVED write lock).
2. Re-`COUNT` the day's countable rows. If over the limit → `rollback()` and raise `DailyLimitExceeded`.
3. Otherwise `commit()` so a concurrent reservation on another connection sees it, and return the placeholder id.

This closes the TOCTOU race between a non-atomic `can_apply` check and the subsequent insert. The read-only helpers `remaining_today`, `can_apply`, `assert_can_apply` remain for informational use (e.g. the batch runner pre-computing how many CVs to generate) and must **not** be used as the submit gate.

The reserved placeholder is later updated in place by the recorder, or released (status → `cancelled`, `applied_at` cleared) by `ApplicationRecorder.release_reserved_slot` on cancel/fail. With a reason, it also writes the notes and an `attempt_failed` event.

## Recording the outcome (`recorder.py`)

`ApplicationRecorder.record` (`recorder.py`) persists the result. If `reserved_app_id` is set (the AUTO/ASSISTED path) it **updates the placeholder in place** — never inserts a duplicate (which would double-count the limit); for MANUAL it inserts a fresh row. It also writes an `ApplicationEvent` lifecycle row, and flips the parent `JobMatch.status` to `"applied"` only for a `confirmed` outcome (to `"applying"` for prepared or unverified ones). Strategy outcome strings are mapped to the canonical persisted status via `normalize_result_status` (`backend/applier/__init__.py`); the status vocabulary and legacy aliases (`manual`/`assisted` → `applied`) are defined in that same `__init__.py`. Any DB-write failure rolls back and raises `ApplicationRecordError`, which the FSM routes to `REMOTE_SUBMITTED_LOCAL_FAILED`.

## Form driver

`backend/applier/harness/`. It opens its own tab in the JobPilot Chrome, which it starts when needed (see [browser.md](browser.md)), and works step by step. Where no Google Chrome is installed, an employer's site gets a per-site profile.

### Form model modes

Choose in **Settings, Automation, Form model**. Nothing is used until you confirm; the screen says what is sent.

| Mode | Who chooses the next step | What is sent, and where |
| --- | --- | --- |
| Off (default) | No form model | Nothing to a form model. The older fillers send the form and your details to your writing model and, when the browser agent takes over, to the browser-agent model (`BROWSER_LLM_*`). With `DECISION_MODEL_URL` they go to the decision model, and open questions go to the writing model with your CV source. The shortlist uses your writing model |
| Automatic | Your server first, Claude if it cannot go on | The form text and questions, screenshots with password and code fields blacked out, stored answers and profile details. Also, for the shortlist, new postings, your criteria and your CV text with contact details removed as far as they can be recognised |
| Local only | Your server (OpenAI-compatible) | The same, to your server only |
| Claude only | Claude Sonnet through your logged-in `claude` program | The same, through your Claude account |

When a form has a free-text question, the model that fills the form also receives your CV source (as stored, not stripped of contact details) and your facts, to write the answer.

The model name must be an id that your server reports at `/models`; the screen offers them as choices. Saving in Local only or Automatic mode tries your server on an invented page. Local only refuses a model that fails. Automatic saves it and warns, on the card and on the dashboard, which also names the model that fills forms now.

The address and model name are stored in the database. An optional key comes only from `FORM_MODEL_API_KEY`. Plain HTTP is accepted without a second confirmation only for your own computer and for the address ranges of a Tailscale network. A redirect from your server is not followed.

### One step

The model gets a numbered list of the controls, a screenshot with the same numbers, and your facts. It answers with a page kind, one operation, one control number and one fact identifier. It never returns coordinates, and code types the fact's value. Only a written answer is free text, and it is always marked as new.

- A choice needs a fact about that very question. Without one the question is collected for you.
- The second model takes over, on the same page, after a failed call, a timeout (45 s; 120 s for the last model, which nobody follows), two invalid answers or two steps without effect.
- No screenshot is taken on account, code, sign-in or mail pages.
- Personal data is typed only on the host of your apply link, a host reached from it by the posting's apply button, or a known application system.
- A phone field beside a dialling code that the page shows, such as "+33", gets your number as it is dialled in that country, without the code. When the page shows another country, JobPilot first chooses the country of your number in the page's own list. When it cannot, the field is left to you, and the message names the code on the page and your stored number. Beside such a code, a number stored without its country is not typed at all: store your phone number with its country code ("+33 ..."). In any phone field, the digits of the whole number without their "+" do not count as your number.
- One form has at most `FORM_MODEL_CALLS` model calls (90), `HARNESS_MAX_ACTIONS` actions (60) and `FORM_WORK_SECONDS` of work (900). Your waiting time does not count.
- A form that requires the cover letter as a file gets one when the application has no letter: JobPilot writes it like a written answer, from your CV and profile, and attaches it as a one-page PDF with your name, contact details, the date and the employer's name above the text. You read the whole text on the request, marked as new. An optional letter field stays empty. If no text or no valid page comes out, the field stays yours and the request says why. Details: [form driver](architecture/form-driver.md#a-letter-asked-as-a-file).

### Send guard

The driver never presses a control that sends the application. A **Next**, **Continue** or **Review** button is pressed only when the form's own step bar or step counter shows that another part of the form follows. Otherwise you are asked to press it, and JobPilot goes on when the page changes. If a press may have sent the application and the form is then gone, or you pressed a button that JobPilot asked for and nothing changed, the result is `needs_verification` and there is no retry. When the form is still shown, it goes to you as `awaiting_submission`. A form that you cancel then is recorded `cancelled` ([known limit](architecture/form-driver.md#known-limits)).

### Ready check

Code decides *ready*, not the model. It scrolls through the form and needs: at least one filled field, no required field empty, no refused field, every value still there, a phone number that stands under the dialling code of its own country where the page shows one, the CV attached where there is a CV field, and no open question. A page whose only button is unknown, or a form with more steps, is not ready. Otherwise you get the list of what is missing, what was left empty and what the site filled in itself.

### What is always left to you

- Sending the application, unless [autopilot](#autopilot) is on.
- Consent, declarations, terms, signatures, newsletters and permission to contact you or keep your data.
- Sensitive questions: health, disability, origin, religion, gender, age, criminal record and the like. Which other questions stay yours: [the persona](#what-stays-yours).
- A title such as Madame or Mr when no answer states it.
- A question that no stored fact answers.
- Sign-ins, two-factor codes on a phone, and CAPTCHAs. One exception: on a form that autopilot may send, JobPilot tries a reCAPTCHA once when nothing else is missing ([how](architecture/captcha.md)).
- On a page without a form, buttons such as "Postuler" that could send a stored profile. JobPilot follows links, and opens the address that an "Apply" button of the same site carries itself. Else it names the button.
- A **Next** without proof that another step follows.

Code enforces these by reading the wording; it does not rely on the model.

One exception: when JobPilot creates an employer account, it ticks the required terms and lists them for you. A second one, off by default: autopilot with "Accept required privacy notices and terms" ticks those of the application. These rules belong to the form driver with a form model. The older fillers do not enforce them.

### Known limits

- A required mark that exists only as a CSS class name is seen for the usual names (`required`, `mandatory`, `obligatoire`, `pflicht`), not for others.
- Fields inside a closed shadow root are not read. Autopilot does not send a page that shows one.
- A form behind "Read more" is opened when that control is a button that only unfolds text. At most 3 such buttons are pressed on a page without a form.

The driver was tested on invented forms served on the local computer (`scripts/diagnostics/form_acceptance.py`, 25 forms in English, French and German). Those tests say nothing about real employer sites.

## Stored answers

An answer you gave is used again only when it fits the question, or when the persona below knows the wording. An answer that can change, such as salary or notice period, expires after 90 days. An answer about one company is used only for that company. Consent and sensitive answers are never stored. See **Settings, You, Answers**.

### The persona: answers to usual questions

Forms word the same question in many ways. With a form model, JobPilot knows the usual wordings in English, French and German and answers them from the answers below (`backend/applier/persona.py#answer`). Without a form model this does not happen.

When the persona has no answer, the question is handled like any other: the form model may still fit a stored answer to it, so check it in the review. Autopilot does not send such an answer unless it is proven by its words or you approved it before.

**Set it up.** In **Settings, You, Answers**, add each answer with exactly this **Meaning** (capitals and accents do not matter). **Common questions** offers most of the first eight rows, languages, regions and total years; type the others by hand. Leave **Language** empty: an answer with a language is not read for these questions. Choose the **Class** "Stays the same" for a lasting fact and "Can change" for the rest; do not use "One company". "Can change" expires after 90 days, until you press **Still correct**, and an expired answer is not read. Common questions saves notice, start date, salary, relocation, arrangement, regions and total years as "Can change". A field of your profile's extra information with the same name is read too; a stored answer wins over it.

| Meaning | What to store | When it answers |
| --- | --- | --- |
| Authorised to work in the EU | Yes or No | The right to work. See [places](#places) |
| Needs visa sponsorship in the EU | Yes or No | Sponsorship, now or later. See [places](#places) |
| Nationality | One word, such as "French" or "Italian". Only these are known: German, Spanish, French, Greek, Italian, Portuguese. Any other value, or two, is not used | A plain question for your nationality; "are you an EU citizen?" gets Yes, never No. It does not answer the right to work or present sponsorship |
| Notice period | A number and a unit, such as "1 month" | Notice period. A question "in weeks" needs an answer stored in weeks |
| Earliest start date | The date or words as you would type them | Earliest start date, "when can you start?" |
| Expected yearly gross salary | One yearly amount in euros, 5 or 6 digits, such as "45000" or "45 000 EUR"; nothing else beside the number but EUR or € after it | Expected yearly salary. Not when the field speaks of months, days, net, current pay, thousands, variable pay or another currency |
| Willing to relocate | Exactly Yes or No | Relocation |
| Preferred work arrangement | On-site, Hybrid or Remote | Your preferred arrangement; "are you comfortable working remote?" gets Yes only when it is your preference |
| English level, French level, German level, Greek level, Spanish level, Italian level | A CEFR level such as "B2", or "native" (not "fluent"). Only these six languages | The level in that language; "do you speak ...?" gets Yes from B2, never No |
| Languages and levels (or "Languages spoken and levels") | Your own words | "Which languages do you speak?" |
| Highest degree | Such as "Master's degree" | Highest degree; "have you completed this level?" gets Yes only for the same degree |
| Currently employed | Yes or No | "Are you currently employed?" With No, delete the next two answers: the persona skips them, but a field with the same words can still get them |
| Current employer | The name | Current employer |
| Current job title | The title | Current job title |
| Years of professional experience | A whole number, such as "4" or "4 years", not "4+" or "4.5" | Total years of experience |
| Years of experience by skill | A list, see below | "How many years of experience with X?" |
| Current city and country | Such as "Lyon, France" | Where you live. The address in your profile is not used for this |
| Regions accepted | Your own words | "Which regions would you work in?" |

The answer goes in the language of the question for yes or no and for a number of days, weeks or months. A typed nationality is written without accents ("Francaise"). In a list or a set of choices, JobPilot takes the one offered entry that says the same; when none or several do, the persona gives no answer. Only a whole known wording counts.

#### Years of experience by skill

One answer holds the list, as `names: whole number` entries separated by ";". Several names for one skill are separated by " / ". An entry may be `anything else`:

```text
Excel / Microsoft Excel: 1; laboratory analysis: 2; anything else: 0
```

- The subject of the question must be one of the names: "Excel VBA" is not "Excel". A bracket that only explains the name is left out: "C (programming language)" is "C". A skill that is not listed gets the number of `anything else` when that number is 0 or the CV names the skill; otherwise the list says nothing and the answer is [inferred](#inferred-answers).
- One entry that does not have this form makes the whole list unused.
- It fills typed fields only, not a drop-down list or a set of choices. It knows English and French wordings (`backend/applier/experience.py#answer`).
- A question on two subjects or on a level gets no answer from the list.
- The list itself is never shown to a model (`backend/applier/experience.py#is_list`). On 2027-01-01 a model typed the whole list into one field; the form was not sent.

#### Inferred answers

A required question about one named skill ("How many years with X?", "Do you have experience with X?", in English, French and German) without a stored answer is first put to your CV (`backend/applier/harness/infer.py#topic`, `backend/applier/harness/infer.py#infer`).

1. The form model proposes a short answer and quotes the line that proves it.
2. Code checks it (`backend/applier/harness/infer.py#accepted`): the quote stands in the CV and names the skill ("Java" does not prove "JavaScript"), and a number of years stands in the quote. A skill is denied, "0" or "No", only when neither the CV nor an answer of yours has a word of its name.
3. A second call, which sees the CV, the answer and the quote, tries to refute it. In doubt the question stays yours.
4. The answer is stored and used again (`backend/applier/answers.py#keep_inferred`). Settings shows it as written by JobPilot; **Still correct** or **Edit** makes it yours. It never replaces an answer of yours, and one that you delete does not come back. It is asked again after 90 days.

Every other question stays yours: consent, private matters, salary, dates, permits, diplomas and motivation.

#### Places

"The EU" means the 27 member states. A question that names no country is about the country of the job.

- "Authorised: Yes" and "Needs sponsorship: No" answer for any EU country and for the EU as a whole.
- "Authorised: No" and "Needs sponsorship: Yes" answer only a question on the EU as a whole.
- A country outside the EU, "Europe", or a job whose place is not known to be in the EU: no answer.
- "Can you work there without sponsorship?" gets Yes only when both answers are stored.
- "Now or in the future" gets No when your stored nationality is one of the known ones, even if the sponsorship answer says Yes. Without it, it gets Yes only when you need sponsorship today and the question is on the EU as a whole. "Needs sponsorship: No" alone never answers it.

#### What stays yours

- Consent and sensitive questions, which are never stored ([what is always left to you](#what-is-always-left-to-you)).
- Autopilot never sends an answer that identifies you: date or place of birth, passport, identity, social security or tax number, bank details, the number or document of a visa or permit. The one exception is a plain question for your nationality or EU citizenship, answered from your stored nationality. Other wordings, such as "Second nationality" or "Are you a French citizen?", wait for you.

## Sites and accounts

| Site | What JobPilot does |
| --- | --- |
| Employer sites and application systems | Fills the form, only for a job you picked |
| LinkedIn, Indeed | Off: opens nothing of theirs in your session; paste the employer's own link. On (`--sites` or Settings, Search, Sites): opens the posting with your sign-in. An employer's link there is followed; their own form is filled step by step once it is open. Both sites prohibit automation and may restrict your account |
| Welcome to the Jungle | The same switch. Off: not opened to apply. The batch search reads its public listings; switch that off in **Settings, Search, Sites** |

The same applies when a short link or redirect leads to one of these sites. JobPilot may create an employer account only while it fills a job you picked. It ticks the required terms, lists them in the review and leaves marketing unticked (see [browser.md](browser.md#job-site-accounts)).

## Prepare queue

Pick several jobs with **Prepare**. JobPilot fills them one at a time and leaves each tab open for you (`prepare.py`, `/api/prepare`). Every form JobPilot fills has a row in `prepare_requests`, also one started with **Apply**. A form model or `DECISION_MODEL_URL` is required.

### Pace

| Limit | Value |
| --- | --- |
| Forms being filled | 1 |
| Filled tabs waiting for you | `WAITING_TABS_MAX`, 3 |
| Pause between two forms on one site | `SAME_HOST_GAP_SECONDS`, 8 to 12 minutes |
| Pause between two forms on different sites | `OTHER_HOST_GAP_SECONDS`, 90 s |
| After a CAPTCHA or a refused page | The site pauses 15 minutes, then twice as long each time, at most 24 hours |
| Daily limit | Your limit in Search settings (10). The queue counts sent and possibly sent forms, and results that could not be recorded. Waiting forms do not count. The day starts at UTC midnight |
| Forms autopilot starts in a day | `ATTEMPTS_PER_DAY_MAX`, 30. Forms you queue yourself still start |

All of these are read from the database, so a restart does not shorten them. When the form model (Local only) or the JobPilot Chrome does not answer, the queued jobs keep their place. In Automatic mode Claude fills the forms while your server is off.

### Sent and Not sent

After you press send in the tab, come back to JobPilot. `POST /api/prepare/check` reads each waiting tab once. A confirmation that was not there when the tab was handed to you marks the application applied. Otherwise JobPilot asks:

- **Sent**: the application is recorded as applied by you.
- **Not sent**: JobPilot closes the old tab, cancels the application and frees the job. If the tab cannot be closed, shows what looks like a confirmation, or is not known, it asks you to look first.

A closed tab proves nothing. After a restart in the middle of a form, the form is marked interrupted and is not started again. A form that had not started yet goes back to the queue.

### Alerts

With `NTFY_URL` set, sign-ins, CAPTCHAs and a button you must press are announced at once. With the phone page switched on, that alert carries a link that shows the waiting tab on your phone: see [From your phone](browser.md#from-your-phone). Once a day, between 8:00 and 21:00, one summary counts the waiting forms and questions. Alerts about jobs, forms, mail and sources name no job, employer, site or source.

## Autopilot

Off by default. At the **Send** level of **Settings → Automation**, the prepare queue also sends (`autopilot.py`, `/api/autopilot`). The Settings page shows what you allow, and each part needs your confirmation.

**Settings → Automation → Level** has four levels: **Off**, **Find** (searches every day), **Prepare** (also picks the best jobs and fills their forms; you press Send) and **Send**. What each level starts: [the automation level](architecture/prepare-queue-and-autopilot.md#the-automation-level).

**The rule.** JobPilot may send without you when autopilot is confirmed in Settings, or `JOBPILOT_AUTOPILOT=true` for this run, and it is not paused. Pause always wins. `JOBPILOT_AUTO_SUBMIT_ENABLED` is another permission: it lets JobPilot send a form that you review first. Only the prepare queue sends without you, and only with a form model. **Apply** always asks you.

| Option, off by default | What it adds |
| --- | --- |
| Accept required privacy notices and terms | The required boxes are ticked, and forms that say "by sending you accept" are sent. A required question with one answer, "Yes", is such a box ("Do you agree to the Terms and the Privacy Policy of X?"). So is a required box for the use of your data for this application only ("I agree that my data is used by the company to process my application"). The words are kept with the application (`accepted_terms`), with the addresses of the pages they link to |
| Pick jobs from "Apply first" | The best jobs are queued up to the daily limit left. Never the other groups, a job you applied to or refused, a closed one, one that a hard filter now rejects, or one without a usable link. A form that failed with nothing filled in and nothing sent is picked [once more](architecture/prepare-queue-and-autopilot.md#one-retry) after an hour |
| Send texts the form model wrote | Open questions such as a motivation, and a cover letter that JobPilot wrote because the form asks for it as a file. Without it these forms wait for you |
| Send on LinkedIn, Indeed and Welcome to the Jungle | The profile you keep on that site goes with the application, as it is there. JobPilot does not check it. Without it, forms on these sites are filled and wait for you |
| Verify each form before sending | At each step the form model says whether this is a genuine application for the job. One finding on any page holds the form: it asks for money, sells your data, looks like a scam, is about something else, or cannot be judged. It also permits one thing: with the first option or the one for declarations, a required notice box with unknown words beside it is ticked when the model found nothing wrong. See [the form verifier](architecture/prepare-queue-and-autopilot.md#what-autopilot-adds) |

`JOBPILOT_AUTOPILOT=true` switches on none of the options that you did not confirm.

### When a form is sent

1. The [ready check](#ready-check) passes and nothing is left to you. One gap may remain: a CAPTCHA that is all the form lacks gets [one automated try](architecture/captcha.md) after the checks below have passed. You also must not have pressed anything in the tab while a model was asked.
2. Every answer comes from a stored fact, a stored answer (also through the [persona](#the-persona-answers-to-usual-questions)) or your CV (`harness/unattended.py`). The question must name the same thing as the fact: "City" is not answered by "City of birth". The title above the field and its hints count too: your name is not sent under "Emergency contact" or "Referee", nor under a title inside the form that JobPilot does not know. A value the site filled in itself must match one of them; a prefilled date, a slider, a hidden value or a hidden ticked box goes to you. One hidden value passes: the country that a phone widget sets by itself in its list of countries, when it is the country of the stored number that JobPilot typed beside it. A list that the site set, whose label holds only words for a phone, a country or a dialling code, also passes when its entry shows the dialling code with its "+" of your stored number, or its value is the two-letter code of that country. The stored number needs its own "+" or "00". An entry that only names the country does not pass.
3. The answer is not one that identifies you: date or place of birth, passport, identity, social security or tax number, bank details. These are always yours, also when you stored them. So is nationality, except a plain question for it or for EU citizenship that your stored [nationality](#the-persona-answers-to-usual-questions) answers. A nationality that the site filled in by itself still waits for you.
4. The field shows exactly what JobPilot typed. Only spaces and the writing of a phone number may differ. Beside a dialling code on the page, the field must hold your number under the code of its own country.
5. The button only sends, and no step of the page contains a word about money, subscriptions, marketing, a talent pool, sharing, background checks, authorisation, declarations or agreement. The words of a required notice pass when you allowed them, and so do those of an optional box that JobPilot left empty, if its label is one plain offer. The same box that came ticked ("Follow <company> to stay up to date with their page" on LinkedIn's own form) is unticked once and listed under "Left unticked"; when it stays ticked after that press, it goes to you. One that stands below the visible part of the form is brought into view first. A box such as "I do not want the newsletter" goes to you, because leaving it empty accepts. The list is generous on purpose: it also stops harmless pages. Three kinds of words pass although they hold a word of the list: the site's own share buttons, and their heading when it is a line of its own ("Share on LinkedIn", "Partager sur :"); what a field invites you to tell ("Add anything else you want to share"); and a pay range that stands alone on its line ("25 000 € - 35 000 €"). One amount, an amount below 1,000, a range with any other word, or a range under or over a word such as "fee", "penalty" or "caution" still holds the form. Three readings hold only on the own page of a job site that was looked at on the live page (LinkedIn): a bare count of the site's notifications or messages ("1 notification") passes, unless a line above gives it to the applicant ("Every week you get"); a pay range with the period after each amount ("$90K/yr - $120K/yr") passes; and a point between two digits is the point of a number, so that "Rémunération : à partir de 1897.35 € bruts/mois" is read as one sentence about pay. On every other page a count and such a range are judged by their words, a point ends a sentence, and these lines hold the form. LinkedIn's own rules (these three, its notice, its list of stored files, its form in a dialog) count only for a form that is LinkedIn's alone: the tab stays on LinkedIn from the moment it opens until the send, with no frame of another site shown. A form that stands partly on LinkedIn and partly elsewhere is judged as on any site, and goes to you when one of LinkedIn's rules could already have been used on it: a dialog of LinkedIn stood open on one of its pages, with or without a form in it.
6. The page does not say that a document or profile it already holds goes along, and shows no file name other than that of the document JobPilot attached. A summary line such as "First name: Bob" must show the value that JobPilot typed.
7. Every part of the page can be read. A closed shadow root that shows something holds the form.
8. The checks between review and click pass: same documents, same button, same values, no invalid field.
9. Read again from the database: autopilot is on, the options still hold, the form check was not switched on after the form started, the daily limit is not reached (counted again at the click), the application is still being filled, and a job it picked is still in "Apply first" and passes the hard filters.
10. Last, the whole page is read again and must be the page of points 1 to 7: its words, every field with the hidden ones, and what its forms do. Then JobPilot clicks.

**A form in a dialog.** Some sites show the form in a dialog over their own page, with their menu, their offers and the job text behind it. When the browser itself holds that dialog modal (a `<dialog>` opened with `showModal()`), nobody can press or fill what stands outside it. On the own form of a job site where this was looked at on the live page (LinkedIn), "the page" in points 5 to 7 and 10 is then the dialog and what is sent with it: the dialog itself with its name, its words and its fields; a popover that is shown over it; every form that a field or button of the dialog belongs to, wherever that form stands, with its words and all its fields; and the frames in the dialog. Behind the dialog, a box that is ticked holds the form, whatever its words: nobody ticked it in this form. So does a field there that is not shown and says yes to something, whatever its kind. Three more things are judged there like the form: every line that speaks of applying or of sending, is an agreement ("By continuing you accept ..."), or names what is yours (papers, answers, data, profile, name, contact details; "the information you provide", "personal data"), also when it is not shown, stands in an attribute or is drawn by a style sheet, and with such a line what stands under it when it is a heading ("When you apply" over a list), up to the next heading of its rank, with what a shadow root or a closed box holds there, the text of a picture, a tip, a text that a style sheet draws, and, when a frame stands under such a heading, every frame behind the dialog in full; a line that is shown there in so many words and names a price that is no pay; and what is chosen there in another way (a radio button, a pressed switch, an entry of a list or of a menu, the current item, the text of a list that shows its choice, what a field that is shown holds), by its words under the names of all the groups around it, or under the plain text right before a set of radio buttons that no group names. A frame behind the dialog is read in the same way. Such a line is kept from every step: a later step may take it away. A field there that changes between the check and the click holds the form, in a frame there as well. The rest behind the dialog is not judged: the names of links, buttons and choices, lines without any of those marks (the site's offers, the job text), and pictures. On a tab where JobPilot itself filled or chose something that stood in no modal dialog, answered there by a button or uploaded a file there, the page is the form and a dialog only its last step: everything is read, also after the page drew its fields again or put a summary in their place. A box that only calls itself a dialog, a dialog that is open without being modal, and two modal dialogs at once change nothing either: the whole page is read. On every other site the whole page is read as well, with or without a modal dialog: what such a page keeps behind its dialog was never looked at, and a form there may wait for you over the words of the page around it. Nothing treats a modal dialog in a special way there: the page reader sees what stands behind it, a field under the dialog counts as covered, and a heading of the page stands above a field in the dialog ("Emergency contact", then "First name"). An employer's frame on a page of LinkedIn is read whole too.

**Stored files on a job site.** This paragraph holds on the own form of a job site that was looked at on the live page (LinkedIn). On every other page a stored file that the page lists holds the form, whichever file is chosen. When the site lists files it holds, JobPilot's upload must add an entry to that list, and that entry must be the chosen one. Two entries with the name of JobPilot's file leave the form to you: which one is chosen cannot be told. The other files of a settled list are not counted as documents that go along, as long as each stands only as an entry of the list: a name, its kind, its date, its size, "Download". An entry is the box around one choice that names one file, once: a caption between two entries or between two lists is no entry, and neither is a box that names a second file or the same file twice, or one that holds a heading which names no file. Only the list as it stood when JobPilot pressed the upload button is settled: the list is the set of choices that the upload went to, and another set that shows the name of JobPilot's file later, alone and chosen, is another list. A file that the site chose in another list (a cover letter on an earlier step) stays the site's choice, and holds the form, also when it bears the name of the file that the list of the CV had chosen. A list behind a dialog pays for no name in the dialog. A stored file that any step shows somewhere else (under a caption, in a sentence, on a later step) holds the form; a sign before the name or a character nobody sees in it changes nothing, and a list that is not shown counts for nothing. On the page of the send only JobPilot's own files pass, by their whole name and after a label such as "Resume:". "Old cv.pdf", "Copy of cv.pdf" and a stored file whose name ends with the name of yours ("New cv.pdf") are other files.

On a job site, the form model is not offered the stored files to choose from. With a usable owner name, each CV that JobPilot uploads has its own file name, so that the site's list stays clear ([documents](architecture/documents.md#which-file-is-uploaded)).

**What the site keeps.** A sentence that says that the site saves your answers or your résumé for later holds the form. One notice is accepted for you when you allowed both "Send on LinkedIn, Indeed and Welcome to the Jungle" and "Accept required privacy notices": the notice of LinkedIn's own form as it was read there on 2026-12-29, word for word ("Your answers and resume will be saved to simplify future applications and personalize your experience. Learn more about how LinkedIn uses your data in AI-Assisted features that connect hirers and job seekers."). The review lists it under "Notice of the site, accepted" and the application keeps it. The notice is accepted as the last thing that the form says, on every step that shows it: nothing may stand after it in the code or be drawn beside it or under it, be it a sentence, the name of a link, a label of no field, a text that a style sheet draws (also at an entry of a list), the text of a picture, a tip, a frame with all that it says, or a form behind the dialog that a field of the dialog belongs to. These are not counted: the name of a button, a name that only a screen reader gets (the bar of the steps bears one after the notice), and, as a last part of the dialog, a bare count of notifications or LinkedIn's "Resume uploaded successfully". A line above it is judged as any line of the form is. One other word in it, a sentence more in it or after it, the same notice on another site (also on an employer's form that is reached from LinkedIn), or a withdrawn permission, and the form waits for you.

**Offers that come ticked.** A box that comes ticked is unticked only when every word of it belongs to a short list (a verb such as follow, subscribe, send me, receive; newsletter, job alerts, page, talent pool; small words) or to the employer's name: "Follow Example to stay up to date with their page", "Subscribe to the newsletter", "Send me job alerts". Any other word leaves the box as the site set it, and it is yours: less of something or another rhythm ("weekly instead of daily"), news of this application, of one job ("news about this job"), from the employer ("news from the employer", "company updates", "follow up with me") or of an offer ("your job offers", "offers from this employer"), an undertaking ("Follow the instructions on this page"), a list that keeps mail away, another name than the employer's. A box that the page ticks again after JobPilot unticked it is yours as well: the form waits, and when a later look sees the tick, the box is taken off "Left unticked" ([known limit](status.md#known-limits)). The send check reads the boxes in the page itself, by every name they have: those that are scrolled out of sight, those that another element names, and those behind a dialog.

Otherwise the tab stays open for you and the queue goes on with other jobs. After the click, only a confirmation on the page makes it "sent". Anything else is `needs_verification` and is never tried again by itself. The history gets "Autopilot pressed the button that sends" after the click, never before. A restart during the send has the same result.

### New accounts and lost sign-ins

With "Accept required privacy notices and terms", JobPilot may create the account that an employer's site asks for, and the form then goes on. Without it, a job that JobPilot picked gets no account, also not through "Sign in with Google"; it still signs in, by password or with Google, where an account is already on record. A job you queued gets one, but with autopilot on its form waits for you, because the account accepted terms. All jobs share one limit of 10 new accounts a day. When a form runs unattended, the sign-up page is read with the same list of words before the account is made, also what stands behind it when it is a modal dialog: a fee, a subscription or a ticked newsletter leaves it to you.

When a site has signed you out, its jobs stay in the queue, also the one that found it out. They take no room from other jobs, no more jobs of that site are picked, and the Jobs screen says what to do.

### What autopilot does not see

- Text inside a small picture (less than a line of text wide), in a background picture behind a box with text, and whether a picture's description says what the picture says. A larger picture, drawing or film without a description holds the form.
- Text inside a banner that the style sheet draws above the form. Such a picture counts as decoration when it stands before the first field, outside every form, dialog and group of fields, is not part of a link, a button or a label, does not float over the page, and is drawn above the first field and over no field or form. A picture of the page itself (`<img>`, drawing, film) holds the form wherever it stands.
- A change that scripts make to their own code after the page was read.
- Words that are not on its list. It knows English, French and German.
- A sentence about another person that stands in the box of some other field, or above the nearest heading. A sentence above a field, or under it in its own box, such as "whom should we call if something happens to you", holds that field.
- A value that a script changes after its field has left the page, if no later step shows it. A change made as the step leaves is seen.
- A wrong value in a summary that does not show the value right after the words of the question.

Some harmless pages always wait for you: those with a running clock, and those whose site fills a hidden document field after the upload.

### Pace of autopilot

| Limit | Value |
| --- | --- |
| Active hours | 08:30 to 20:30 local time. Each day starts up to 45 minutes later, drawn from the date |
| Pause between two sites, at Prepare or Send | `OTHER_HOST_GAP_SECONDS` plus up to half of it, drawn from the number of the last form |
| Filled tabs waiting for you | `AUTOPILOT_TABS_MAX`, 6. When they are full, the tab that waited longest, at least 1 hour, is closed; its application stays unresolved until you say Sent or Not sent. JobPilot cannot tell whether you are typing in that tab |

The other limits of the [pace](#pace) stay the same. At Prepare or Send, not paused and inside the active hours, JobPilot opens the JobPilot Chrome again when it was closed. At Send the hours hold back the start of every queued form; at Prepare only of the jobs JobPilot picked. At Send, a form that is ready after them waits for you. Autopilot does not hide that the browser is automated.

## CAPTCHA handling (`captcha_handler.py`)

With a form model, the form driver hands a CAPTCHA to you and waits; only on a form that autopilot may send, and only when nothing else is missing, it tries [once by itself](architecture/captcha.md). `captcha_handler.py` holds that try (`try_solver`). It also serves the older tiers and the decision model path. It detects CAPTCHAs (selector-based, `_CAPTCHA_SELECTORS`) and Cloudflare/bot block pages (title/body text, `_BLOCK_TITLE_FRAGMENTS`). Key functions:

- `site_profile_key(url)` (`captcha_handler.py`) — the **canonical** profile-dir key (lowercase host, `www.` stripped, dots → underscores, e.g. `linkedin_com`). It is the single source of truth shared by both tiers and the form filler, so Tier 2 looks in the same profile directory as Tier 1 rather than silently running as a guest.
- `check_and_handle_captcha` / `wait_for_captcha_resolution` (`captcha_handler.py`) — broadcast a `CaptchaDetected` WS message, poll until the user solves it in the visible browser (or the `cancel_event` fires), then `save_session` persists the storage state so future visits skip the challenge.
- `preflight_check_url` (`captcha_handler.py`) — a standalone headless probe that, on detecting a block, relaunches visibly for the user to solve and saves the session.

## Follow-up reminders (`follow_up.py`)

`scan_overdue` (`follow_up.py`) is a lazy scanner (run at startup and at the start of each batch — no background scheduler). It inserts a single `follow_up_due` `ApplicationEvent` for each `applied` application whose freshness anchor — `max(applied_at, last_correspondence_at)` — is at least `threshold_days` (default 7) old and that has no existing `follow_up_due` event (idempotent). The user resolves it by logging a `follow_up` event newer than the `follow_up_due`.

## Related

- [Architecture overview](architecture/README.md)
- [API reference](api-reference.md)
- [File map](file-map.md)
- [User guide](user-guide.md)
- [Documentation index](index.md)
- [Project README](../README.md)
