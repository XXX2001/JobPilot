# Job discovery

**Audience:** whoever changes how jobs enter the database: a source, the poller, deduplication or the on-demand search.

This page describes `backend/monitor/` and `backend/scraping/`. Read it before you add an adapter, change poll timing or change what makes two postings the same job.

## What it is

Discovery finds job postings and stores them. The monitor polls public job feeds on a timer, logged out and without a language model. The batch search runs only when the owner asks for it, and uses a language model to read web pages. Discovery does not apply to jobs. Scoring belongs to [matching and shortlist](matching-and-shortlist.md).

Jobs enter the database by two main ways:

| | Monitor | Batch search |
|---|---|---|
| Trigger | a scheduled tick, when `MONITOR_ENABLED` is on | `POST /api/queue/refresh` |
| Sources | `job_sources` rows with `config.adapter` | enabled rows of type `api`, `browser` or `lab_url` |
| Model | none | reads pages |
| Writes through | `backend/monitor/store.py#upsert_discovered` | `backend/scheduler/batch_runner.py#BatchRunner._store_matches` |
| Stores | every unseen posting | only postings that score at least the minimum |
| Sets `source_id` and `external_id` | yes | no |

A third, smaller way exists. `backend/api/jobs.py#search_jobs` (`POST /api/jobs/search`) runs one Adzuna search and stores unseen jobs without a match. No file in `frontend/src` calls it.

## What lives where

| File | What it holds | The rule it keeps |
|---|---|---|
| `backend/monitor/poller.py` | the tick, one poll, backoff, rescoring of stored matches | one source never breaks the tick |
| `backend/monitor/store.py` | insert or refresh jobs, create matches | it never commits; the caller owns the transaction |
| `backend/monitor/linkedin_detail.py` | reads matched LinkedIn job pages in the JobPilot Chrome | opt-in only; it closes its tabs, never the browser context |
| `backend/monitor/notify.py` | WebSocket frame and ntfy push | a lost push never fails anything |
| `backend/monitor/awake.py` | holds off computer suspend during a piece of work | the reason text names no employer |
| `backend/monitor/shortlist.py` | model judgement of matches | see [matching and shortlist](matching-and-shortlist.md) |
| `backend/scraping/sources/base.py` | the adapter contract, the registry, logged-out requests | every adapter request goes through `send_logged_out` |
| `backend/scraping/sources/` | one file per monitor adapter | a malformed item is skipped, not the poll |
| `backend/scraping/details.py` | reads one posting from a public endpoint | a refusal or odd answer is never proof that a posting closed |
| `backend/scraping/deduplicator.py` | the cross-source identity hash, link upgrades | every writer uses `dedup_key` |
| `backend/scraping/orchestrator.py` | runs the batch search over its sources | one failed source does not stop the others |
| `backend/scraping/scrapling_fetcher.py` | batch Tier 1: one plain HTTP fetch, one model call | after a refusal, no second attempt |
| `backend/scraping/adaptive_scraper.py` | batch Tier 2: a browser-use agent | no saved sign-in for LinkedIn, Indeed or Welcome to the Jungle |
| `backend/scraping/adzuna_client.py` | the Adzuna REST API client | non-200 raises |
| `backend/scraping/session_manager.py` | saved login state for batch sites; no shipped site configuration currently makes the search ask for a login | login is manual |
| `backend/scraping/source_health.py` | in-memory health of batch sources | no database, no file |
| `backend/scraping/site_prompts.py` | site list, extraction and agent prompts | one domain map for both tiers |
| `backend/scraping/json_utils.py` | parses model output and posted dates | dates are naive UTC (Coordinated Universal Time) |
| `backend/scraping/html_text.py` | HTML to Markdown | hidden elements are removed |

## How it works

### One monitor poll

An adapter is a function that polls one kind of feed. Each adapter module adds its function to the registry `backend/scraping/sources/base.py#ADAPTERS` under its name. A source row names its adapter in `config.adapter`.

1. The scheduler calls `backend/monitor/poller.py#monitor_tick`. It selects enabled sources whose `next_poll_at` is empty or past, and skips rows without an adapter. It runs at most `MONITOR_MAX_CONCURRENCY` polls at once, each with its own database session.
2. `backend/monitor/poller.py#poll_source` looks up the adapter and calls it. The fetch holds no lock.
3. The adapter sends its request through `backend/scraping/sources/base.py#send_logged_out`, which removes cookies and authorization and follows no redirect. It returns a `backend/scraping/sources/base.py#PollResult`, or raises `backend/scraping/sources/base.py#SourceError` with the kind `blocked`, `auth` or `transient`.
4. The poll takes one process-wide write lock (`backend/monitor/poller.py#_write_lock`).
5. `backend/monitor/store.py#upsert_discovered` stores unseen postings and refreshes known ones.
6. `backend/monitor/store.py#match_new` creates a `new` match for each inserted job that passes the hard filters and reaches the minimum score.
7. Jobs whose title, location or description changed are rescored with `backend/monitor/store.py#rescore_all`, then passed to `match_new` again. A match created at this step is not marked for an alert.
8. Each match from step 6 is marked as allowed to alert (`backend/monitor/store.py#ALERT_PENDING`), except on the seeding poll and, for windowed sources, for postings older than the seeding poll.
9. The poll resets the failure count, sets the next poll time and commits.
10. For LinkedIn only, when enabled and not on the seeding poll, `backend/monitor/poller.py#_read_linkedin_pages` reads the pages of new matched cards after the commit, then rescores them.

```mermaid
flowchart TD
  tick[monitor_tick] --> poll[poll_source]
  poll --> fetch[adapter fetch]
  fetch -->|SourceError or other exception| fail[rollback, store last_error]
  fail -->|kind auth| off[disable source, push alert]
  fail -->|other| back[fail_count + 1, later next_poll_at]
  fetch -->|not modified| sched[update schedule only]
  fetch -->|postings| store[upsert_discovered, match_new]
  store --> sched
```

The **seeding poll** is the first successful poll of a source. It stores and matches what it finds without marking any match for an alert.

A **windowed source** (`backend/monitor/poller.py#WINDOWED_ADAPTERS`) asks for the postings of the last hours. A later window can return a posting older than the seed, which is stored but not alerted.

### Identity and deduplication

A job is found first by `(source_id, external_id)`, then by `backend/scraping/deduplicator.py#dedup_key`. That key is a hash of the normalised company, title and the text of the location before the first comma. It merges the same posting across sources.

For a known row, `upsert_discovered`:

- follows a new title, unless another row already owns the new hash;
- follows a new external ID when the old one is no longer listed;
- keeps the longer description;
- replaces the apply link only when `backend/scraping/deduplicator.py#better_link` accepts it (a missing link, or an aggregator link replaced by an employer form);
- clears the shortlist verdict of a `new` match in some cases (`backend/monitor/store.py#_judge_again`): a new title; a longer description, when the posting has no public detail endpoint; an apply link that becomes readable by a [details reader](#details-readers). A verdict `closed` is cleared only when the posting is listed again, under a new ID or after 12 hours of absence.

Two sessions can insert the same hash at once. The insert uses "on conflict do nothing", and the loser treats the winner's row as known.

`backend/monitor/store.py#match_new` also refuses a second match for a repost: same title, city and description under another company name.

The batch search first removes duplicates in memory (`backend/scraping/deduplicator.py#JobDeduplicator`), then reuses rows by `dedup_key`.

### Details readers

Two readers fetch the text of a single posting.

- `backend/scraping/details.py#fetch_detail` uses the public endpoint of SmartRecruiters, Greenhouse, Ashby or Lever. `backend/scraping/details.py#posting_ref` accepts only exact hosted posting URLs (Uniform Resource Locators). The answer says whether the posting is open. The shortlist calls it.
- `backend/monitor/linkedin_detail.py#read_jobs` opens a LinkedIn job page in the running JobPilot Chrome. It returns the description and how to apply (`easy_apply`, `external`, `closed` or `unknown`). It does nothing unless `LINKEDIN_READER_ENABLED` is on, the owner enabled LinkedIn for signed-in use, Chrome runs and the session is not signed out. It stops at a login or check page.

### The batch search

`backend/scraping/orchestrator.py#ScrapingOrchestrator.scrape_batch` runs three phases.

1. **API sources** (Adzuna), in parallel. When no enabled source has type `api`, it still runs Adzuna once if there are keywords.
2. **Browser sources**, one after another, one keyword at a time, with a pause of 1 to 3 seconds between sites. Tier 1 (`backend/scraping/scrapling_fetcher.py#ScraplingFetcher`) fetches the search page over plain HTTP and asks the writing model to extract jobs. Tier 2 (`backend/scraping/adaptive_scraper.py#AdaptiveScraper`) runs a browser agent when Tier 1 returns nothing or does not apply.
3. **Custom sites** (`lab_url`), in parallel, with the browser agent.

It then drops postings older than the age limit, when one is set, removes duplicates and returns them. It writes nothing to the database. The [batch and scheduler page](batch-scheduler.md) covers what happens next.

### Per-source limits

| Monitor adapter | One poll reads | Default interval | Truncation |
|---|---|---|---|
| `greenhouse` | the whole board, with ETag | 60 s | none |
| `ashby` | the whole board, with ETag | 60 s | none |
| `lever` | the whole board, with ETag; `region` `global` or `eu` | 60 s | none |
| `smartrecruiters` | the first 100 postings, no descriptions, with ETag | 60 s | logged as a warning |
| `indeed` | up to 100 postings of a time window of 1 to 72 hours | 420 s | halves `window_hours` |
| `linkedin_guest` | up to 5 pages of 10 cards, window of 30 minutes to 24 hours, no descriptions | 300 s | logged as a warning |

An ETag is a version tag that lets the server answer "not modified". The intervals are in `backend/monitor/poller.py#DEFAULT_INTERVAL_S`. A source row can override them with `poll_interval_s`. A success schedules the next poll at 0.8 to 1.2 times the interval. A failure doubles the delay each time, up to 6 hours (`backend/monitor/poller.py#next_due`).

LinkedIn pages are read at most 5 per poll and 80 per day, 6 to 18 seconds apart (`backend/monitor/linkedin_detail.py#MAX_PER_POLL`, `backend/monitor/linkedin_detail.py#MAX_PER_DAY`, `backend/monitor/linkedin_detail.py#GAP_S`).

Batch limits: `max_results_per_source` is split across keywords, with at least 5 per keyword. A source's `config.max_pages` is capped at 5. A browser-agent search run has 20 steps, 180 seconds and 2 attempts.

### What stops a source

| Cause | Effect |
|---|---|
| Error of kind `auth` (HTTP 401) | the source is disabled and an alert is pushed |
| HTTP 403, 429, 999, a redirect to a login wall, a page without cards, HTML instead of data | kind `blocked`: backoff, the source stays enabled |
| Network error, HTTP 5xx or other 4xx, unexpected body, unknown adapter, any other exception | backoff, the source stays enabled |
| Owner pauses it (`backend/api/monitor.py#pause`) | disabled until resumed; resume clears the failure count |

The classification is in `backend/scraping/sources/base.py#classify_response`. The LinkedIn adapter classifies its own statuses and never raises `auth`.

In the batch search, a `backend/scraping/scrapling_fetcher.py#SiteBlocked` refusal stops that site for the run: no browser agent and no further keyword. It is recorded for health only; the source stays enabled.

### Alerts

- **Source disabled:** `backend/monitor/notify.py#notify_text` posts a fixed text to ntfy, a push notification service, at `NTFY_URL`. The source name and the error stay in the log. Without the URL nothing is sent.
- **New match:** not sent by the poll. The shortlist sends it after a model says "apply" (see [matching and shortlist](matching-and-shortlist.md)). `backend/monitor/notify.py#notify_new_match` sends a `new_match` WebSocket frame and a push that names no job, employer or link.
- **Batch health:** `GET /api/queue/source-health` returns `healthy`, `degraded` (1 or 2 runs in a row without jobs or with an error) or `down` (3 or more). It is kept in memory (`backend/scraping/source_health.py#SourceHealthTracker`).

## Interfaces

- Monitor status, refetch, pause, resume and add a source: `backend/api/monitor.py#router`. Refetch clears ETags and due times so that full boards are read again.
- Site switches and custom sites: `backend/api/settings.py#toggle_site`, `backend/api/settings.py#add_custom_site`.
- Bulk import of company boards as monitor sources: `scripts/import_watchlist.py`.
- Default batch sources are seeded into an empty table by `backend/database.py#_seed_default_sources`.
- Calls out: matching (`backend/matching/matcher.py#load_matcher`), the browser module for LinkedIn pages ([browser](../browser.md)), the writing model and the browser-agent model in the batch search.

Routes are listed in [api-routes](../reference/generated/api-routes.md), columns in [db-tables](../reference/generated/db-tables.md).

## Rules

- Adapter requests carry no cookie and no authorization header. `backend/scraping/sources/base.py#send_logged_out`, `tests/test_source_contract.py#test_request_carries_no_cookie_or_auth_header`
- A challenge page is never parsed as jobs. `backend/scraping/sources/base.py#classify_response`
- One malformed item never fails a poll. `backend/scraping/sources/base.py#ITEM_ERRORS`, `tests/test_source_contract.py#test_malformed_item_is_skipped_and_the_rest_kept`
- A failed poll rolls back as a whole and keeps stored jobs. `backend/monitor/poller.py#poll_source`, `tests/test_monitor_poller.py#test_db_error_mid_poll_rolls_back_then_recovers`
- Polls fetch in parallel and write one at a time. `backend/monitor/poller.py#_write_lock`, `tests/test_monitor_poller.py#test_tick_polls_fetch_together_but_write_one_at_a_time`
- The seeding poll marks nothing for an alert. `backend/monitor/poller.py#poll_source`, `tests/test_monitor_poller.py#test_first_poll_seeds_without_notifying`
- One posting on two sources is one job. `backend/scraping/deduplicator.py#dedup_key`, `tests/test_monitor_store.py#test_same_job_from_two_sources_is_one_row`
- One match per job. `backend/monitor/store.py#match_new`, `tests/test_monitor_store.py#test_match_new_never_creates_second_match`
- A source that is failing closes none of its own postings. `backend/monitor/shortlist.py#_save_detail`, `tests/test_shortlist.py#test_failing_source_closes_nothing`
- The LinkedIn reader is off unless both switches are on. `backend/monitor/poller.py#_read_linkedin_pages`, `tests/test_monitor_poller.py#test_linkedin_reader_also_needs_site_opt_in`
- A refusal stops the batch source without another browser. `backend/scraping/orchestrator.py#ScrapingOrchestrator`, `tests/test_orchestrator_source_health.py#test_a_refusal_stops_the_source_without_another_browser`

## Settings

Values and defaults are in [config-vars](../reference/generated/config-vars.md).

| Name | Effect |
|---|---|
| `MONITOR_ENABLED` | schedules the monitor and the shortlist |
| `MONITOR_TICK_SECONDS` | how often due sources are looked for |
| `MONITOR_MAX_CONCURRENCY` | polls that run at once |
| `NTFY_URL` | where pushes go |
| `LINKEDIN_READER_ENABLED` | allows reading matched LinkedIn pages |
| `SIGNED_IN_SITES` | sites usable in the owner's session, when no choice is remembered |
| `ADZUNA_APP_ID`, `ADZUNA_APP_KEY` | Adzuna API access |
| `SCRAPLING_ENABLED` | turns batch Tier 1 on or off |
| `jobpilot_scraper_headless` | whether the search browser agent shows a window |

## Tests

| Area | Files |
|---|---|
| Poller, store, alerts | `tests/test_monitor_poller.py`, `tests/test_monitor_store.py`, `tests/test_monitor_notify.py`, `tests/test_api_monitor.py`, `tests/test_awake.py` |
| Adapters | `tests/test_source_contract.py`, `tests/test_source_greenhouse.py`, `tests/test_source_lever.py`, `tests/test_source_ashby.py`, `tests/test_source_smartrecruiters.py`, `tests/test_source_indeed.py`, `tests/test_source_linkedin_guest.py` |
| Details | `tests/test_details.py`, `tests/test_linkedin_detail.py` |
| Batch search | `tests/test_orchestrator_source_health.py`, `tests/test_scraping.py`, `tests/test_scrapling_fetcher_urls.py`, `tests/test_adzuna_client.py`, `tests/test_session_manager.py`, `tests/test_source_health.py`, `tests/test_deduplicator.py` |

## Known limits

- The dedup key uses only the city part of the location. Two openings with the same company, title and city become one job.
- Sustained polling of the LinkedIn guest endpoint is not proven (`backend/scraping/sources/linkedin_guest.py`).
- SmartRecruiters reads only the first page of 100.
- The Lever and Ashby adapters use the board slug as the company name.
- `backend/api/monitor.py#create_source` does not check the config keys an adapter needs. A missing key shows as a failed poll.
- The LinkedIn daily count is in memory and resets on restart.
- In the batch search, Tier 2 and most Tier 1 failures return an empty list, so health reports them as "empty", not "error".
- Disabling every `api` source does not stop Adzuna: the default path runs when keywords exist.
- How the adapters and site readers behave on the live sites today is not established here; the tests use fakes.

## Related

- [Matching and shortlist](matching-and-shortlist.md)
- [Batch search and scheduler](batch-scheduler.md)
- [Browser](../browser.md)
