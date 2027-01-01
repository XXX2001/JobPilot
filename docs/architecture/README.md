# System overview

**Audience:** anyone who is new to the code, or who needs to find the page that owns a subject. What the owner wants and what is still open is on [direction](../direction.md).

This page says what JobPilot is, what runs, how the modules call each other and where a job goes from discovery to a sent application. Each step links to the page that owns it.

## What it is

JobPilot is a local app for one person. It finds job postings, scores them, prepares a CV (curriculum vitae) and cover letter, and fills application forms in a Chrome window of its own. The owner checks each form before it is sent, unless the owner permits sending without review. It has no user accounts and is not built for remote access ([security](security.md)).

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

## The path of a job

| Step | What happens | Owner page |
|---|---|---|
| 1. Discover | the monitor polls public feeds, or the owner starts a batch search | [job discovery](job-discovery.md), [batch search and scheduler](batch-scheduler.md) |
| 2. Score | code scores the posting against the CV and the search filters | [matching and shortlist](matching-and-shortlist.md#the-score) |
| 3. Shortlist | models first judge the titles from a board's own search, then answer apply, maybe or skip from the posting | [matching and shortlist](matching-and-shortlist.md#the-shortlist), [title gate](matching-and-shortlist.md#the-title-gate) |
| 4. Pick | the owner picks matches, or autopilot picks them | [prepare queue and autopilot](prepare-queue-and-autopilot.md) |
| 5. Documents | a batch run or a regeneration tailors the CV; the upload takes the chosen or newest valid file, else the base CV | [documents](documents.md) |
| 6. Start | the engine holds the pace and the daily limit and reserves the attempt | [apply engine](apply-engine.md) |
| 7. Fill | the form driver fills the form in a tab of the JobPilot Chrome; with no form model and no decision model set, the older fillers do | [form driver](form-driver.md), [accounts and mailbox](accounts-and-mailbox.md) |
| 8. Send | the owner sends, approves a review, or autopilot sends after its checks | [apply engine](apply-engine.md#the-review-before-a-send), [when a form is sent without the owner](prepare-queue-and-autopilot.md#when-a-form-is-sent-without-the-owner) |
| 9. Record | the application row gets its status and an event | [apply engine](apply-engine.md#outcomes), [data model](data-model.md) |
| 10. Replies | Gmail sync classifies mail; the owner links it to an application | [Gmail](gmail.md) |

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
| [apply engine](apply-engine.md) | apply modes, state machine, outcomes |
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
