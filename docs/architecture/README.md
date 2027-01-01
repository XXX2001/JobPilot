# System overview

**Audience:** anyone who is new to the code, or who needs to find the page that owns a subject. What the owner wants and what is still open is on [direction](../direction.md).

The same parts as diagrams: the [architecture model](../c4/README.md).

This page says what JobPilot is, what runs, how the modules call each other and where a job goes from discovery to a sent application. Each step links to the page that owns it.

## What it is

JobPilot is a local app for one person. It finds job postings, scores them, prepares a CV (curriculum vitae) and cover letter, and fills application forms in a Chrome window of its own. The owner checks each form before it is sent, unless the level is Send. It has no user accounts and is not built for remote access ([security](security.md)).

## What runs

| Process or service | What it is | Owner page |
|---|---|---|
| Backend | one FastAPI process with the scheduler; serves the API, the WebSocket and the built frontend; data in SQLite | [runtime](runtime.md) |
| JobPilot Chrome | a Google Chrome on its own profile, attached over the Chrome DevTools Protocol (CDP); it outlives the backend | [browser profile](browser-profile.md) |
| Frontend | SvelteKit pages that run in the browser and call the backend | [frontend](frontend.md) |
| systemd user service (optional, Linux) | keeps the backend running, with a timer that checks it | [runtime](runtime.md#systemd-user-service-optional-linux) |
| Container (optional) | backend and Chrome under one supervisor | [runtime](runtime.md#container-optional) |
| Outside services | job sources, employer sites, model providers, ntfy (push notifications), Google | [security](security.md#which-service-receives-which-data) |

## Modules and their main calls

```mermaid
flowchart LR
  UI[frontend] -->|HTTP and WebSocket| API[API]
  SCHED[scheduler] --> MON[discovery monitor]
  SCHED --> PLAN[paced board search]
  API --> PLAN
  PLAN --> MATCH
  PLAN --> CHR
  SCHED --> SL[shortlist]
  SCHED --> PQ[prepare queue]
  SCHED --> GM[Gmail sync]
  API --> BATCH[batch search]
  API --> PQ
  API --> ENG[apply engine]
  API --> DOCS[documents]
  BATCH --> SRC[scraping]
  BATCH --> MATCH[matching]
  BATCH --> DOCS
  MON --> MATCH
  SL --> LLM[language models]
  DOCS --> LLM
  PQ --> ENG
  ENG --> DRV[form driver]
  DRV --> LLM
  DRV --> ACC[accounts and mailbox]
  DRV --> CHR[JobPilot Chrome]
  ACC --> CHR
  MON --> DB[(SQLite and data folder)]
  ENG --> DB
  DOCS --> DB
  GM --> DB
```

The diagram shows the main calls, not every import. Each file is listed in the [module map](../reference/generated/module-map.md).

## A day, from start to end

This follows one job from the search to the follow-up, at the level **Send**. At **Prepare** JobPilot stops after step 7, the filled form, and you press Send. At **Find** it stops after step 4. At **Off** nothing starts by itself (`backend/applier/autopilot.py#asleep`). The owner's own search and picked jobs still run.

### What runs all day

Interval jobs in the backend (`backend/main.py#lifespan`): the search plan, the shortlist, the prepare queue, mail reading (only when connected or switched on), and the monitor when it is on. Their intervals are in [scheduled jobs](batch-scheduler.md#scheduled-jobs).

### 1. Search

- From the level Find on, each board searches again about a day after its last search (`backend/scraping/plan.py#PacedSearch._repeat_if_due`, `backend/applier/autopilot.py#Autopilot.repeat_hours`). Where JobPilot picks the jobs, it also waits until the jobs already found are read, judged and applied to (`backend/scraping/jobs_left.py#count`).
- One request or page at a time, inside a budget per site (`backend/scraping/plan.py#PacedSearch.tick`, `backend/scraping/budget.py#reserve`). Signed out, or in the signed-in Chrome when `CHROME_SEARCH_SITES` names the board (`backend/scraping/plan.py#PacedSearch._open_in_chrome`, `backend/scraping/site_map.py#read_cards`).
- Cards are stored (`backend/scraping/plan.py#store_cards`). The monitor stores public feeds beside this (`backend/monitor/poller.py#monitor_tick`).

Owner pages: [job discovery](job-discovery.md).

### 2. Hard filters, score, title rejection

- A card that passes the hard filters gets a match, whatever its score (`backend/monitor/store.py#match_new`).
- At the start of each shortlist tick the decision model rejects clear misfits by their title, and the form model judges the rest (`backend/monitor/title_gate.py#run`).
- An approved posting is read next (`backend/scraping/readings.py#Readings.candidates`) and scored on its text (`backend/monitor/store.py#rescore_match`).

Owner pages: [title gate](matching-and-shortlist.md#the-title-gate), [score](matching-and-shortlist.md#the-score).

### 3. Shortlist

A model answers apply, maybe or skip, with a reason and a quote from the posting (`backend/monitor/shortlist.py#shortlist_tick`, `backend/monitor/judge.py#judge`). Code checks the quote. [Shortlist](matching-and-shortlist.md#the-shortlist).

### 4. Alert

A fresh "apply" sends a phone push that names no job, when `NTFY_URL` is set (`backend/monitor/notify.py#notify_new_match`).

### 5. Pick and queue

- At Prepare, and at Send with the option to pick jobs, autopilot takes jobs, "Apply first" before "Maybe", inside the active hours, best first (`backend/applier/autopilot.py#pick`, `backend/applier/autopilot.py#candidates`). You can also tick jobs and press Prepare (`backend/applier/prepare.py#enqueue`).
- The queue starts one form at a time when pace, tabs, daily limit and site blocks allow it (`backend/applier/prepare.py#plan_next`, `backend/applier/prepare.py#prepare_tick`).

Owner page: [prepare queue and autopilot](prepare-queue-and-autopilot.md).

### 6. Documents

The queue chooses which CV goes along before the form opens (`backend/applier/tailor.py#choose_cv`). [Documents](documents.md#the-cv-of-a-prepared-form).

### 7. Form

The engine reserves a place in the daily limit (`backend/applier/engine.py#ApplicationEngine.apply`). The form driver opens a tab in the JobPilot Chrome and fills the form step by step (`backend/applier/harness/runner.py#Filling.run`, `backend/applier/harness/form_model.py#ModelChain.step`). Answers come from the profile, stored answers (`backend/applier/answers.py#load_facts`) and your CV. It ends with a ready report (`backend/applier/harness/ready.py#check_ready`). [Form driver](form-driver.md).

### 8. Checks before the send

1. Every reason to leave the form to you must be absent (`backend/applier/harness/runner.py#check_send`), also the form model's concern about the form.
2. If an open reCAPTCHA v2 is the one thing missing, one automated try (`backend/applier/harness/agent.py#_Run.solve_captcha`). The page is watched from then until the click, so that nothing is sent twice (`backend/applier/harness/outcome.py#SendWatch`).
3. The page is read again and must be as before (`backend/applier/harness/runner.py#_review`).
4. The database is read again: pause, level, limit, hours, filters, permissions (`backend/applier/autopilot.py#before_click`).

The whole list: [when a form is sent without the owner](prepare-queue-and-autopilot.md#when-a-form-is-sent-without-the-owner).

### 9. Send

One click on the send button (`backend/applier/harness/runner.py#_submit`). The click is written to the history (`backend/applier/autopilot.py#note_pressed`). A form that fails a check is not sent. A form that JobPilot picked is closed with the reason. Any other waits for you in its tab.

### 10. Result

Only a confirmation on the page makes the application `applied` (`backend/applier/verification.py#classify_page`). Without one it is `needs_verification`, and nothing sends it again. The row and its events are written by `backend/applier/recorder.py#ApplicationRecorder.record`. [Outcomes](apply-engine.md#outcomes).

### 11. Follow-up

- You say **Sent** or **Not sent** for a form you handled or an unclear one (`backend/api/applications.py#confirm_submitted`, `backend/api/applications.py#not_sent`).
- A failed form that nobody used is tried once more ([one retry](prepare-queue-and-autopilot.md#one-retry)).
- An application with no news for 7 days gets a follow-up reminder, at startup and at a batch run (`backend/applier/follow_up.py#scan_overdue`).
- Replies by mail can be read and linked to an application (`backend/gmail/mailbox_tracking.py#mailbox_tick`, [Gmail](gmail.md)). A mail changes no status.

## Architecture map

| Page | Subject |
|---|---|
| [runtime](runtime.md) | start, stop, supervision, data folder |
| [configuration and database](configuration-and-database.md) | settings, database engine, migrations, backups |
| [data model](data-model.md) | entities, life cycles, constraints |
| [API](api.md) | HTTP routes, WebSocket, errors |
| [frontend](frontend.md) | screens, API calls, live updates |
| [browser profile](browser-profile.md) | the JobPilot Chrome, sign-ins, site switches |
| [job discovery](job-discovery.md) | sources, monitor, deduplication, batch search input |
| [matching and shortlist](matching-and-shortlist.md) | score, fit assessment, model verdicts |
| [batch search and scheduler](batch-scheduler.md) | on-demand run, scheduled jobs |
| [documents](documents.md) | CV and letter tailoring, compilation, file storage |
| [language models](llm.md) | which model does which task, providers, limits |
| [apply engine](apply-engine.md) | apply modes, outcomes, review |
| [prepare queue and autopilot](prepare-queue-and-autopilot.md) | queue states, pace, sending without the owner |
| [form driver](form-driver.md) | reading and filling a form |
| [phone hand-over](phone-handover.md) | the owner's turn in a waiting tab, from a phone |
| [captcha and bot-block](captcha.md) | who clears a captcha on which path |
| [accounts and mailbox](accounts-and-mailbox.md) | site accounts, sign-in, mail codes |
| [Gmail](gmail.md) | Gmail connection and reply classification |
| [security](security.md) | access boundary, secrets, what leaves the computer |
| [interfaces](interfaces.md) | every boundary in one place |

## Related

[Documentation portal](../README.md), [applying](../applying.md), [reference](../reference/README.md).
