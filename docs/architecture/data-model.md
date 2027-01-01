# Data model

**Audience:** anyone who adds a column or a status, or who needs to know how a record moves.

This page says which entities exist, how they relate, which statuses they take and how the schema changes. Read it before you change `backend/models/` or add a migration. Columns, types and indexes are in [db-tables.md](../reference/generated/db-tables.md).

## What it is

The data lives in one SQLite database, accessed with SQLAlchemy (a Python object-relational mapper) in async mode. `backend/models/` declares the tables, and Alembic (the migration tool) builds them. The module holds no business rules beyond constraints; the code that moves statuses is in the applier, monitor and API modules. Files such as PDFs are on disk; the database keeps their paths.

## What lives where

| File | What it holds | Rule it must keep |
|---|---|---|
| `backend/models/job.py` | Job sources, jobs, matches, the board search plan and the request budget of each site | The constraint allows one match per job and batch day; the writers keep one match per job |
| `backend/models/application.py` | Applications and their events | A non-manual application has a match |
| `backend/models/document.py` | Tailored documents | Type is `cv` or `letter` |
| `backend/models/operation.py` | Document operations | One active operation per match |
| `backend/models/assist.py` | Prepare requests, questions, answers, form model and autopilot settings | One active request per match |
| `backend/models/user.py` | Profile, search settings, site accounts | |
| `backend/models/gmail.py` | Gmail credential, messages, links | |
| `backend/models/session.py` | Browser sessions table | |
| `backend/models/schemas.py` | `RawJob` and `JobDetails`, not tables | |
| `backend/database.py` | Engine, sessions, upgrade at startup | Foreign keys on, write-ahead log |

## How it works

### Entities

```mermaid
erDiagram
  JobSource ||--o{ Job : found
  JobSource ||--o{ SearchPlanItem : searched
  Job ||--o{ JobMatch : scored
  JobMatch ||--o{ TailoredDocument : has
  JobMatch ||--o{ DocumentOperation : requests
  DocumentOperation }o--o| TailoredDocument : produced
  JobMatch |o--o{ Application : attempts
  JobMatch ||--o{ PrepareRequest : queued
  JobMatch ||--o{ OpenQuestion : asks
  Application |o--o{ PrepareRequest : linked
  Application ||--o{ ApplicationEvent : logs
  Application ||--o{ ApplicationCorrespondence : linked
  GmailMessage ||--o{ ApplicationCorrespondence : linked
  StoredAnswer ||--o{ AnswerWording : approved
```

The other tables have no foreign keys: `UserProfile`, `SearchSettings`, `SiteCredential`, `BrowserSession`, `GmailCredential`, `FormModelSetting`, `AutopilotSetting` and `HostBudget`. `FormModelSetting` and `AutopilotSetting` allow one row only. `HostBudget` and `SearchPlanItem` belong to [job discovery](job-discovery.md#the-request-budget).

Deleting a match removes its documents, operations, requests and questions, and empties the match link of its manual applications. The database refuses the delete when an automatic or assisted application points to the match, because such a row needs a match. Deleting an application removes its events and mail links.

### Life cycles

A status is a string with a database check constraint.

#### Job

A job has no status. It is created by the monitor store (`backend/monitor/store.py#upsert_discovered`), the batch (`backend/scheduler/batch_runner.py`) or the manual search (`backend/api/jobs.py`), which adds no match. Its identity is the source with the source's own id, else a hash for the same job from several sources (`backend/models/job.py#Job`). Polls update `last_seen_at` and the text.

#### Match

A match is one job judged for the owner. It has two separate fields.

**`status`** (what happened to it), allowed values in `backend/models/job.py#JobMatch`:

```mermaid
stateDiagram-v2
  [*] --> new
  new --> skipped : owner skips
  new --> applying : prepared or possibly sent
  new --> applied : sent and confirmed
  applying --> applied : confirmed
  applying --> new : owner says not sent
```

`rejected` is set only through the status route (`backend/api/queue.py#update_match_status`), which also accepts the other values from any state. `selected` is allowed by the constraint; no code writes or reads it.

A match is created by `backend/monitor/store.py#match_new` or `backend/scheduler/batch_runner.py`. The batch reuses a job's existing match and does not queue a job that was applied, skipped, rejected or is being applied to.

**`triage`** (the shortlist verdict): empty, `apply`, `maybe`, `skip`, `title_only`, `closed`. The shortlist sets the verdict (`backend/monitor/shortlist.py#_save_verdict`). The [title gate](matching-and-shortlist.md#the-title-gate) also writes `title_only` and `skip`, with a `triage_model` that starts with `title:`; its `skip` also sets the status `skipped`. A changed posting clears the verdict of a `new` match (`backend/monitor/store.py#_judge_again`), and a change of criteria makes it judged again. `closed` means the employer closed the posting. `owner_label` (`want`, `reject`) is the owner's own answer.

#### Application and its events

An application is one attempt, or a tracker entry. The vocabulary is in `backend/applier/__init__.py`: `pending`, `awaiting_submission`, `needs_verification`, `applied`, `cancelled`, `failed`, `interview`, `offer`, `rejected`. The sets `UNRESOLVED_STATUSES`, `POSSIBLY_SUBMITTED_STATUSES` and `BLOCKS_NEW_ATTEMPT` in that file decide what blocks a second attempt. Methods are `auto`, `assisted`, `manual`.

```mermaid
stateDiagram-v2
  [*] --> pending : slot reserved
  pending --> applied : destination confirms
  pending --> awaiting_submission : prepared, the owner must send
  pending --> needs_verification : may have been sent
  pending --> cancelled
  pending --> failed
  awaiting_submission --> applied : confirmed
  needs_verification --> applied : confirmed
  awaiting_submission --> cancelled : not sent
  needs_verification --> cancelled : not sent
  applied --> interview : by hand
  applied --> offer : by hand
  applied --> rejected : by hand
```

- Automatic and assisted attempts reserve a `pending` row first, which counts in the daily limit (`backend/applier/daily_limit.py#DailyLimitGuard`).
- The outcome is written by `backend/applier/recorder.py#ApplicationRecorder.record`. Of the outcomes, only a confirmed one becomes `applied` (`backend/applier/__init__.py#normalize_result_status`).
- A later confirmation by the destination or the owner goes through `backend/applier/recorder.py#mark_submitted`. The update route can also set `applied` by hand, with source `user`. `confirmation_source` is `destination`, `user` or `legacy_unknown`.
- The "Not sent" answer goes through `backend/applier/prepare.py#release_not_sent`.
- After a restart, `backend/applier/recorder.py#sweep_stale_pending` turns reserved `pending` rows into `needs_verification`.
- The update route accepts any listed status from any state (`backend/api/applications.py#update_application`).

An event is a dated line of an application's history. Event types are free strings in the table. The route accepts a fixed list (`backend/api/applications.py#CreateEventRequest`). The code also writes outcome names such as `confirmed`, `follow_up_due` (`backend/applier/follow_up.py#scan_overdue`), `db_write_failed`, and markers of the queue (`backend/applier/prepare.py#SITE_BLOCKED`, `backend/applier/autopilot.py#PRESSED`).

#### Prepare request

A prepare request is one job in the queue that fills forms. Values are in `backend/models/assist.py#PrepareRequest`; `backend/applier/prepare.py#ACTIVE` and `backend/applier/prepare.py#WAITING` group them.

```mermaid
stateDiagram-v2
  [*] --> queued
  [*] --> filling : direct apply
  filling --> closed : confirmed or cancelled
  ready --> failed : tab parked
  needs_owner --> failed : tab parked
  failed --> queued : sign-in wait
  queued --> filling : queue starts it
  filling --> ready : filled, owner reviews
  filling --> needs_owner : sign-in, CAPTCHA or question
  filling --> failed
  filling --> queued : not its turn, or restart before it started
  ready --> closed : sent or removed
  needs_owner --> closed
  failed --> closed
  queued --> closed : removed
```

Writers: `backend/applier/prepare.py#enqueue`, `backend/applier/prepare.py#begin`, `backend/applier/prepare.py#finish`, `backend/applier/harness/runner.py#_save_request`. A restart turns a started `filling` row into `failed`, and one without a start time back into `queued` (`backend/applier/prepare.py#mark_interrupted`). Autopilot deletes its own queued picks that are no longer wanted (`backend/applier/autopilot.py#withdraw`). The behaviour of the queue is in [applying.md](../applying.md).

#### Other statuses

| Record | Values | Defined in |
|---|---|---|
| Document operation | `queued`, `running`, `succeeded`, `failed` | `backend/models/operation.py#DocumentOperation` |
| Open question | `open`, `answered`, `dropped`; kind `fact`, `consent`, `sensitive` | `backend/models/assist.py#OpenQuestion` |
| Stored answer class | `fact`, `changes`, `company`, `written` | `backend/models/assist.py#StoredAnswer` |
| Form model mode | `off`, `auto`, `local`, `claude` | `backend/models/assist.py#FormModelSetting` |
| Automation level kept while sending is off | `off`, `find`, `prepare` (column `autopilot_settings.stage`) | `backend/models/assist.py#AutopilotSetting` |
| Mail category | `noise`, `rejection`, `offer`, `interview_invite`, `ats_ack`, `unknown` | `backend/models/gmail.py#GmailMessage` |

### Migrations

- Alembic is the only source of the schema. Every start runs the upgrade to the newest revision (`backend/database.py#init_db`); a failure stops the app (`backend/main.py#lifespan`).
- A database made before Alembic is stamped at an old revision and then upgraded (`backend/database.py#_alembic_upgrade_head`).
- A model change needs a new file in `alembic/versions/`. `tests/test_migrations.py#test_upgrade_head_is_clean_and_in_sync` fails when models and migrations differ.
- Status lists live in check constraints, so a new value needs a migration.
- A rule for downgrades is not established.

## Interfaces

Code gets a session from `backend/database.py#AsyncSessionLocal`, or from `backend/database.py#get_db` in routes. Tables: [db-tables.md](../reference/generated/db-tables.md). Routes: [api-routes.md](../reference/generated/api-routes.md).

## Rules

- Foreign keys are enforced. `backend/database.py#_set_sqlite_pragmas`; `tests/test_db_integrity.py#test_foreign_keys_pragma_is_on`.
- An application status outside the list is refused. `backend/models/application.py#Application`; `tests/test_schema_checks.py#test_applications_status_rejects_out_of_vocab`.
- An automatic or assisted application needs a match. `tests/test_schema_not_null.py#test_applications_auto_without_match_rejected`.
- One match per job and batch day. `tests/test_schema_unique.py#test_job_matches_job_id_batch_date_rejects_duplicate`.
- At most one active prepare request per match and one active operation per match, by partial unique indexes. `backend/models/assist.py#PrepareRequest`, `backend/models/operation.py#DocumentOperation`.

## Settings

| Name | Effect |
|---|---|
| `JOBPILOT_DATA_DIR` | Folder of the database file |
| `CREDENTIAL_KEY` | Encrypts stored passwords and tokens |

Values and defaults: [config-vars.md](../reference/generated/config-vars.md).

## Tests

`tests/test_migrations.py`, `tests/test_db_integrity.py`, `tests/test_schema_checks.py`, `tests/test_schema_indexes.py`, `tests/test_schema_not_null.py`, `tests/test_schema_unique.py`. They use a temporary SQLite database.

## Known limits

- The document columns for the model prompt and answer are not written by any code found. The browser sessions table has no reader or writer found outside the model.
- Status changes by the update routes are not checked against the previous status. Marking an application `applied` there also marks its match; other status changes do not change the match.
- So the tracker can move an unresolved or sent application to a status such as `cancelled`, without a question (`backend/api/applications.py#update_application`). The job can then be applied to again, and the daily count drops. Use **Sent** or **Not sent** for an open application.
- No code found deletes old jobs or matches.

## Related

[documents.md](documents.md), [gmail.md](gmail.md), [llm.md](llm.md), [applying.md](../applying.md).
