# Batch search and scheduler

**Audience:** whoever changes the on-demand job search or adds a periodic task.

This page describes `backend/scheduler/` and the jobs the app schedules. Read it before you change what a search run writes, or register a new timer.

## What it is

`backend/scheduler/` holds one class, `backend/scheduler/batch_runner.py#BatchRunner`. One run searches the owner's custom sites, scores the results, stores matches and prepares a CV (curriculum vitae) for the best ones. Despite the folder name, it is not on any timer: only a request starts it. The paced board search does repeat by itself; it is not a run. It fills and sends no application form. The timers of the app are registered elsewhere, in `backend/main.py#lifespan`.

The job boards are not searched by a run. The same request fills the search plan, and a timer works through it a few requests per hour ([job discovery](job-discovery.md#the-paced-board-search)).

## What lives where

| File | What it holds | The rule it must keep |
|---|---|---|
| `backend/scheduler/batch_runner.py` | the batch run and helpers that other modules import | one run at a time; a preview stores nothing |
| `backend/main.py` | creation of the runner, startup tasks, the scheduled jobs | a failed migration, interrupted-application cleanup or service setup aborts startup |
| `backend/api/queue.py` | start, status and health routes | a start during a run adds to the search plan and starts no second run |

The monitor, the shortlist and the matcher import `backend/scheduler/batch_runner.py#_extract_json_list` to read the stored keyword lists.

## How it works

### What triggers a run

`POST /api/queue/refresh` (`backend/api/queue.py#refresh_queue`), from the queue screen or onboarding. With `dry_run=true` the request waits and returns a preview of the custom sites; a preview during a run is refused with 409. Without it, the request does two things and returns at once:

- it fills or tops up the search plan of the job boards (`backend/scraping/plan.py#PacedSearch.top_up`), which sends no request by itself;
- it starts a run in the background, unless one is in progress.

The answer carries the state of the plan in numbers and in one sentence. Without a page fetcher there is no plan and no board is searched; a start during a run is then refused with 409.

Progress goes out as WebSocket status frames. `GET /api/queue/status` returns `running`, the last status and `plan`. When no run is in progress, the last status is the newer of the run's and the plan's.

### One run

`backend/scheduler/batch_runner.py#BatchRunner.run_batch`:

1. Load search settings, profile and all enabled sources.
2. Run `backend/applier/follow_up.py#scan_overdue` (not in a preview).
3. Search with `ScrapingOrchestrator.scrape_batch` ([job discovery](job-discovery.md#the-batch-search)).
4. Score with the owner's matcher, keep scores at or above the minimum, drop what a hard filter rejects, sort ([matching](matching-and-shortlist.md)).
5. **Preview stops here** and returns title, company, score and location.
6. `backend/scheduler/batch_runner.py#BatchRunner._store_matches` stores jobs and matches, under the monitor's write lock (`backend/monitor/poller.py#_write_lock`). A job already `applied`, `skipped`, `applying` or `rejected` is left out. An existing match is reused and keeps the higher score. A new match is marked as allowed to alert (`backend/monitor/store.py#ALERT_PENDING`).
7. If a base CV exists, `backend/matching/fit_engine.py#FitEngine.assess` rates each match whose posting names at least 2 skills, stores the result and broadcasts it.
8. Pick the matches with at least 80 characters of description, up to the applications left today (`backend/applier/daily_limit.py#DailyLimitGuard`).
9. If a base CV exists, produce a CV for each, at most 3 at once (`backend/defaults.py#CONCURRENCY_LLM`), into a new folder per run. Without one, no CV is produced.
10. Report what was found on the custom sites, how many matches are new, how many were already in the queue, and how many CVs are ready or failed. The state of the board search follows in the same message.

Which CV is produced:

| Case | Result |
|---|---|
| CV tailoring off | base CV, no model call |
| assessment says no change is needed | base CV, no model call |
| assessment says change | CV tailored to the gaps |
| no assessment | the general tailoring pipeline |

With tailoring on, a match whose newest CV was tailored, is intact and is newer than the base CV and the last change of the CV path or context gets no new one; it counts as ready (`backend/scheduler/batch_runner.py#BatchRunner._tailored_already`).

A model failure during tailoring leaves the base text, so that CV is compiled unchanged and counts as ready (`backend/latex/pipeline.py#CVPipeline.generate_tailored_cv`). A failed CV does not stop the others. An error elsewhere ends the run with a "Batch failed" status of progress -1.

### Relation to the monitor and the prepare queue

```mermaid
flowchart LR
  batch[batch run, on request] --> matches[(job matches)]
  monitor[monitor tick] --> matches
  plan[search tick, paced board search] --> matches
  matches --> shortlist[shortlist tick]
  shortlist --> matches
  matches -->|owner picks, or autopilot| queue[prepare queue]
  queue --> prepare[prepare tick fills one form]
```

- The batch run, the monitor and the paced board search are independent writers of the same tables. They share the dedup key and the write lock, so a job is one row. See [job discovery](job-discovery.md).
- A match found by the board search gets no CV from a run. Its description arrives later, and the CV is produced when the owner or autopilot prepares the application.
- The batch run does not enqueue any form. The owner picks matches on the queue screen, or autopilot, at the Prepare level or set to pick at Send, inside its hours, queues `apply` verdicts in the prepare tick (`backend/applier/autopilot.py#pick`). See [applying](../applying.md).

### Scheduled jobs

An **APScheduler** `AsyncIOScheduler` (a timer library that runs functions on the app's event loop) is created in `backend/main.py#lifespan`. These are all its jobs:

| Job ID | Function | Period from | Registered when | What it does |
|---|---|---|---|---|
| `gmail_poll` | `backend/main.py#_run_gmail_poll` | `GMAIL_POLL_INTERVAL_MINUTES` | always | syncs each enabled Gmail account |
| `mailbox_poll` | `backend/gmail/mailbox_tracking.py#mailbox_tick` | `backend/gmail/mailbox_tracking.py#TICK_SECONDS` | always | reads the mailbox only when a read is due ([Gmail](gmail.md)) |
| `monitor_tick` | `backend/monitor/poller.py#monitor_tick` | `MONITOR_TICK_SECONDS` | `MONITOR_ENABLED` | polls due sources, not at the automation level Off |
| `shortlist_tick` | `backend/monitor/shortlist.py#shortlist_tick` | `SHORTLIST_TICK_SECONDS` | always | judges new matches, only after criteria are saved. At the level Off, only what a search found that the owner asked for (`backend/applier/autopilot.py#asleep`) |
| `search_tick` | `backend/scraping/plan.py#PacedSearch.tick` | `SEARCH_TICK_SECONDS` | the page fetcher is on (`SCRAPLING_ENABLED`) | works through the search plan inside each board's request budget, and repeats a finished search ([job discovery](job-discovery.md#the-paced-board-search)) |
| `prepare_tick` | `backend/applier/prepare.py#prepare_tick` | `PREPARE_TICK_SECONDS` | always | fills one queued form if one may start |

Each job runs at most one instance at a time and merges missed runs. All are added with `max_instances=1` and `coalesce=True` (`backend/main.py#_add_periodic`). A job that cannot be added leaves the others.

### Startup tasks

Before serving, `backend/main.py#lifespan` also runs once: database migration (`backend/database.py#init_db`), rescoring of stale matches (`backend/monitor/poller.py#rescore_stale`), cleanup of interrupted applications (`backend/applier/recorder.py#sweep_stale_pending`, `backend/applier/prepare.py#mark_interrupted`), resumption of pending document operations (`backend/latex/regeneration.py#resume_pending`) and the follow-up scan.

## Interfaces

- Offered: `run_batch(dry_run)`, `running`, `last_status`.
- Called: the scraping orchestrator, the matcher, the fit engine, the CV pipeline, the daily limit guard, the search plan for its status text.
- Routes: [api-routes](../reference/generated/api-routes.md).

## Rules

- Only one run at a time. The flag is per process. `backend/scheduler/batch_runner.py#BatchRunner.run_batch`
- A refresh returns at once and sends no request to a board. `backend/api/queue.py#refresh_queue`, `tests/test_search_plan.py#test_refresh_route_returns_at_once_with_the_plan`
- A second refresh during a cycle adds no request. `backend/scraping/plan.py#PacedSearch.top_up`, `tests/test_search_plan.py#test_a_second_refresh_during_a_cycle_adds_no_request`
- The closing status says what was found and what is new. `backend/scheduler/batch_runner.py#BatchRunner._run_batch_inner`, `tests/test_batch_runner.py#test_batch_runs_all_steps`
- A preview writes nothing to the database. `backend/scheduler/batch_runner.py#BatchRunner._run_batch_inner`, `tests/test_batch_runner.py#test_dry_run_returns_preview_and_writes_nothing`
- A match keeps its own job through assessment and CV generation. `backend/scheduler/batch_runner.py#StoredMatch`, `tests/test_batch_runner.py#test_batch_preserves_job_identity_when_first_ranked_job_is_skipped`
- A job is not queued again the next day. `backend/scheduler/batch_runner.py#BatchRunner._store_matches`, `tests/test_monitor_store.py#test_batch_path_does_not_requeue_next_day`
- A rerun never overwrites an earlier PDF. `backend/scheduler/batch_runner.py#BatchRunner._run_batch_inner`, `tests/test_batch_runner.py#test_same_day_rerun_does_not_overwrite_the_previous_version`
- CV generation is capped at the applications left today. `backend/scheduler/batch_runner.py#BatchRunner._run_batch_inner`. No test checks this: the one named for it sets no base CV, so it generates none.
- A posting without a description gets no CV. `tests/test_batch_runner.py#test_description_less_card_gets_no_pre_generated_cv`

## Settings

Values and defaults are in [config-vars](../reference/generated/config-vars.md). Keywords, filters, results per source, maximum age, CV tailoring and sensitivity are search settings stored in the database.

| Name | Effect |
|---|---|
| `GMAIL_POLL_INTERVAL_MINUTES` | period of the Gmail poll |
| `MONITOR_ENABLED` | adds the monitor job |
| `MONITOR_TICK_SECONDS`, `SHORTLIST_TICK_SECONDS`, `PREPARE_TICK_SECONDS`, `SEARCH_TICK_SECONDS` | job periods |
| `SCRAPLING_ENABLED` | adds the search plan and its job |
| `jobpilot_data_dir` | base CV and output folders |

## Tests

`tests/test_batch_runner.py` and `tests/test_batch_runner_cv_fallback.py` use a fake scraper, matcher and CV pipeline. `tests/test_fit_integration.py` covers the fit step. `tests/test_main_lifespan.py#test_lifespan_registers_monitor_tick_only_when_enabled` checks the registration of `monitor_tick` and `gmail_poll`.

## Known limits

- A preview writes nothing, but it is not free: the search step can run the browser agent on the custom sites. It does not cover the job boards.
- A match found by the board search gets no CV in advance.
- The batch path stores no `source_id` or `external_id` on a job.
- If the scheduler cannot start, no periodic job runs. The app logs a warning and serves anyway.

## Related

- [Job discovery](job-discovery.md)
- [Matching and shortlist](matching-and-shortlist.md)
- [Applying](../applying.md)
