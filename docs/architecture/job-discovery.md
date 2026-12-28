# Job discovery

**Audience:** whoever changes how jobs enter the database: a source, the poller, deduplication, the paced board search or the on-demand search.

This page describes `backend/monitor/` and `backend/scraping/`. Read it before you add an adapter, change poll timing or change what makes two postings the same job.

## What it is

Discovery finds job postings and stores them. The monitor polls public job feeds on a timer, logged out and without a language model. The paced board search asks the job boards, signed out, a few requests per hour, and reads their pages in code. The batch search runs only when the owner asks for it, and uses a language model to read the owner's custom sites. Discovery does not apply to jobs. Scoring belongs to [matching and shortlist](matching-and-shortlist.md).

Jobs enter the database by three ways:

| | Monitor | Paced board search | Batch search |
|---|---|---|---|
| Trigger | a scheduled tick, when `MONITOR_ENABLED` is on | `POST /api/queue/refresh` fills the plan; a scheduled tick works through it | `POST /api/queue/refresh` |
| Sources | `job_sources` rows with `config.adapter` | enabled job boards (`backend/scraping/boards.py#PACED_SITES`) | enabled rows of type `lab_url` |
| Model | none | none when the page is read in code; the writing model otherwise | reads pages |
| Writes through | `backend/monitor/store.py#upsert_discovered` | `backend/scraping/plan.py#store_cards`, which calls `upsert_discovered` | `backend/scheduler/batch_runner.py#BatchRunner._store_matches` |
| Stores | every unseen posting | every unseen posting | only postings that score at least the minimum |
| Sets `source_id` and `external_id` | yes | yes | no |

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
| `backend/scraping/budget.py` | the request budget of one site: gap, daily count, back-off | every signed-out page request asks it first; its state is a database row |
| `backend/scraping/plan.py` | the search plan (keyword, place, page) and the reading of descriptions | at most one request per site and tick; a refused search stays in the plan |
| `backend/scraping/boards.py` | which sites are job boards; code readers for their search and posting pages | a page it does not recognise is `None`, never an empty result |
| `backend/scraping/orchestrator.py` | runs the batch search over its sources | one failed source does not stop the others; a job board is left to the plan |
| `backend/scraping/scrapling_fetcher.py` | one plain signed-out HTTP fetch through the budget; reads a page in code, else with one model call | after a refusal, no second attempt |
| `backend/scraping/adaptive_scraper.py` | a browser-use agent for custom sites | no saved sign-in for LinkedIn, Indeed or Welcome to the Jungle |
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

### The request budget

A job board accepts few signed-out requests. Measured on LinkedIn on 2026-12-28: about 6 requests in 15 minutes were refused with HTTP 429, without a `Retry-After` header, and the refusal lasted more than 40 minutes. Search pages and posting pages count together.

`backend/scraping/budget.py` therefore keeps one budget per site. The site is the registrable domain of the address (`backend/scraping/budget.py#site_key`), so a search page and a posting page of one board share it. The country domains of one board (Google, Indeed, Glassdoor, LinkedIn) are one site. The state is one row of the table `host_budgets`, so it survives a restart.

| Limit | Default | Setting |
|---|---|---|
| Gap between two requests to one site | 8 to 12 minutes, drawn at random for each request | `BOARD_GAP_SECONDS` |
| Requests to one site per day (UTC) | 120 | `BOARD_DAILY_REQUESTS` |
| Silence after a refusal without `Retry-After` | 2 hours, doubled at each refusal in a row, at most 24 hours; never shorter than the longest gap | `BOARD_BACKOFF_SECONDS`, `BOARD_BACKOFF_MAX_SECONDS` |

With the default gap a site receives about 6 requests per hour, and never more than 7.5.

1. `backend/scraping/budget.py#reserve` grants a request or raises `backend/scraping/budget.py#BudgetWait` with the time and the reason. A grant writes the next allowed time at once, in one conditional update, so two callers cannot both be granted.
2. `backend/scraping/scrapling_fetcher.py#ScraplingFetcher.fetch_page` sends the request only after a grant, without retry.
3. `backend/scraping/budget.py#settle` records the answer. A refusal is HTTP 403, 429 or 999, a redirect to a sign-in or check page, a page that asks for a check, or a sign-in page served in place of the content (`backend/scraping/boards.py#is_wall`). `Retry-After` is honoured when the site sends it; a repeated refusal waits at least as long as the doubling says.
4. Only an accepted answer to the same kind of request ends the doubling. An accepted search page does not forgive a refused posting page, and a request that got no answer forgives nothing.
5. When the request was redirected to another site, that site's wait starts too (`backend/scraping/budget.py#charge`).

The gap and the silence after a refusal also hold when the computer's clock is set forward: the row keeps the time left on a clock of the running system that cannot be set and that also runs during suspend (`backend/scraping/budget.py#_monotonic`). A clock that was set back is repaired to one full wait from now (`backend/scraping/budget.py#_repair_clock`).

Pacing exists to stay inside what the site accepts. Requests are signed out, are sent once without retry, and use no proxy. When a site refuses, nothing is sent to it until the wait is over. What the request says about its client is under [known limits](#known-limits).

### The paced board search

A search is one row of the table `search_plan`: a board, a keyword, a place and a page number. `backend/scraping/plan.py#PacedSearch` owns the plan.

1. `POST /api/queue/refresh` calls `backend/scraping/plan.py#PacedSearch.top_up` and returns at once. For a board with no search waiting, every keyword and place is marked as waiting again. For a board in the middle of a cycle, only keywords and places that the plan does not hold yet are added, so a second refresh adds no request. Keywords, places and boards that the owner removed leave the plan.
2. The scheduler calls `backend/scraping/plan.py#PacedSearch.tick` every `SEARCH_TICK_SECONDS`. A tick sends at most one request per site, and only when the budget grants it. Most ticks send nothing.
3. The next search of a site is a first page before any further page, and among those the one fetched longest ago (`backend/scraping/plan.py#PacedSearch._next_searches`). Every keyword and place is reached before any of them is read deeper, and before any is fetched a second time.
4. `backend/scraping/boards.py#read_cards` reads the cards of the page in code. Each card gives a title, a company, a place, a posting link and the posting number. When the reader does not recognise the page, the writing model reads it instead and the log says so with a warning.
5. `backend/scraping/plan.py#store_cards` stores the cards through `upsert_discovered` and `match_new`, under the write lock of the monitor. New matches are marked as allowed to alert and get a title rank (see [matching and shortlist](matching-and-shortlist.md#the-title-rank)).
6. A full page adds the next page to the plan, up to the source's `config.max_pages` (default 1, at most 5).
7. When a site has both a search waiting and a description to read, the two take turns. After a refused posting page the searches go first, so a site that refuses only postings does not hold them back.

A refused search stays in the plan and is asked again after the wait. A search whose page could not be fetched is retried up to 3 times in a cycle. A page that could not be read is not fetched again in that cycle; this includes a page that the code reader does not recognise and in which the model finds no job. Both count as failed, not as done, and the next refresh asks for them again.

`backend/scraping/plan.py#PacedSearch.status` gives the state in numbers and in one sentence, for example "LinkedIn allows few requests: 5 of 24 searches done, next at 28 Dec 21:40". `GET /api/queue/status` returns it as `plan`, and the queue page shows it.

**How long a cycle takes.** With 12 keywords and 2 places a cycle is 24 searches on one board. At the default gap that is about 4 hours when no description is read, and about 8 hours while a description is read between every two searches. A cycle runs once per refresh. `SEARCH_REPEAT_HOURS` above 0 starts it again by itself that many hours after it finished.

### Reading descriptions

A board card has no description, so its match starts with a provisional score. The plan reads posting pages through the same budget (`backend/scraping/plan.py#PacedSearch._next_readings`).

- A match is a candidate when it is `new`, its job has less than 80 characters of description, its link is a posting page of a board with a code reader, and it was tried less than twice, the last time more than 6 hours ago.
- A match whose title already breaks a criterion the owner gave is never read (`backend/matching/prescore.py#title_fails`). It keeps its place in the queue as `title_only`.
- The candidate with the best title rank is read first.
- Nothing is read while three times the daily application limit of described jobs wait for the owner (`backend/scraping/plan.py#described_enough`), and no more than `ENRICH_DAILY_MAX` per day.
- `backend/scraping/boards.py#read_posting` reads the text in code; the writing model reads a page the code does not recognise.
- A refused posting page is not a try of that posting: the budget holds the site back, and the posting is asked for again later. A page that was read and holds no usable text is a try.
- The stored description is then scored (`backend/monitor/poller.py#rescore_match`). The shortlist picks the match up on its next tick, because its text became longer.

`POST /api/queue/{match_id}/enrich-description` reads one posting on request, through the same budget. It answers HTTP 429 with `Retry-After` when the site has to wait. Because the owner asks for it, it ignores the title rule and the daily number.

### The batch search

`backend/scraping/orchestrator.py#ScrapingOrchestrator.scrape_batch` searches what the plan does not: the custom sites (`lab_url`), in parallel, with the browser agent (`backend/scraping/adaptive_scraper.py#AdaptiveScraper`). It never searches a job board. When the page fetcher is off (`SCRAPLING_ENABLED`), the boards are not searched at all, because a browser agent keeps no request budget.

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

The limits of the paced board search are in [the request budget](#the-request-budget).

Batch limits: `max_results_per_source` is split across keywords, with at least 5 per keyword. A browser-agent search run has 20 steps, 180 seconds and 2 attempts.

### What stops a source

| Cause | Effect |
|---|---|
| Error of kind `auth` (HTTP 401) | the source is disabled and an alert is pushed |
| HTTP 403, 429, 999, a redirect to a login wall, a page without cards, HTML instead of data | kind `blocked`: backoff, the source stays enabled |
| Network error, HTTP 5xx or other 4xx, unexpected body, unknown adapter, any other exception | backoff, the source stays enabled |
| Owner pauses it (`backend/api/monitor.py#pause`) | disabled until resumed; resume clears the failure count |

The classification is in `backend/scraping/sources/base.py#classify_response`. The LinkedIn adapter classifies its own statuses and never raises `auth`.

In the paced board search, a `backend/scraping/scrapling_fetcher.py#SiteBlocked` refusal stops every request to that site for the back-off time: no further search, no description, no browser agent. The source stays enabled and its searches stay in the plan. In the batch search, a failed browser agent raises, so health shows an error.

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
- Two requests to one site are never closer than the gap, also after a restart, from two callers at once, and for a search page followed by a posting page. `backend/scraping/budget.py#reserve`, `tests/test_budget.py#test_the_gap_holds_after_a_restart`, `tests/test_budget.py#test_two_requests_at_once_send_one`, `tests/test_budget.py#test_search_pages_and_posting_pages_share_the_gap`
- A refusal stops the site for the back-off time, and no search is lost. `backend/scraping/budget.py#settle`, `tests/test_search_plan.py#test_a_refusal_stops_the_site_and_no_search_is_lost`
- A refused posting page slows no search, uses no try, and waits longer each time. `backend/scraping/plan.py#PacedSearch.tick`, `tests/test_search_plan.py#test_refused_posting_pages_slow_no_search_use_no_try_and_wait_longer_each_time`
- A sign-in page served with HTTP 200 is a refusal, not a search without jobs. `backend/scraping/boards.py#is_wall`, `tests/test_search_plan.py#test_a_sign_in_page_with_http_200_is_a_refusal_not_an_empty_search`
- A page that nobody could read counts as failed, not as done. `backend/scraping/plan.py#PacedSearch.status`, `tests/test_search_plan.py#test_a_page_nobody_could_read_is_failed_not_done`
- A site that keeps refusing is asked more and more rarely. `backend/scraping/budget.py#settle`, `tests/test_search_plan.py#test_a_site_that_keeps_refusing_is_asked_ever_more_rarely`
- Every keyword and place is reached, one request per gap. `backend/scraping/plan.py#PacedSearch._next_searches`, `tests/test_search_plan.py#test_every_keyword_and_place_is_reached_one_request_per_gap`
- A board is searched by the plan, never by the batch run or a browser agent, also when the page fetcher is off. `backend/scraping/boards.py#is_paced`, `tests/test_orchestrator_source_health.py#test_a_paced_board_is_not_searched_by_the_batch_run`, `tests/test_orchestrator_source_health.py#test_without_the_page_fetcher_a_board_is_not_searched_at_all`
- A board page that the code recognises asks no model. `backend/scraping/scrapling_fetcher.py#ScraplingFetcher.read_listing`, `tests/test_boards.py#test_a_known_page_asks_no_model_and_an_unknown_one_asks_once`
- No test sends a request to a job site. `tests/conftest.py#_no_request_to_a_job_site`

## Settings

Values and defaults are in [config-vars](../reference/generated/config-vars.md).

| Name | Effect |
|---|---|
| `MONITOR_ENABLED` | schedules the monitor |
| `MONITOR_TICK_SECONDS` | how often due sources are looked for |
| `MONITOR_MAX_CONCURRENCY` | polls that run at once |
| `NTFY_URL` | where pushes go |
| `LINKEDIN_READER_ENABLED` | allows reading matched LinkedIn pages |
| `SIGNED_IN_SITES` | sites usable in the owner's session, when no choice is remembered |
| `SCRAPLING_ENABLED` | turns the page fetcher, and with it the search of the job boards, on or off |
| `BOARD_GAP_SECONDS` | shortest and longest gap between two requests to one site |
| `BOARD_DAILY_REQUESTS` | requests to one site per day |
| `BOARD_BACKOFF_SECONDS`, `BOARD_BACKOFF_MAX_SECONDS` | first and longest silence after a refusal |
| `SEARCH_TICK_SECONDS` | how often the plan looks for a request it may send |
| `SEARCH_REPEAT_HOURS` | starts a finished cycle again by itself; 0 means only on refresh |
| `ENRICH_DAILY_MAX` | posting pages asked for per day |
| `jobpilot_scraper_headless` | whether the search browser agent shows a window |

## Tests

| Area | Files |
|---|---|
| Poller, store, alerts | `tests/test_monitor_poller.py`, `tests/test_monitor_store.py`, `tests/test_monitor_notify.py`, `tests/test_api_monitor.py`, `tests/test_awake.py` |
| Adapters | `tests/test_source_contract.py`, `tests/test_source_greenhouse.py`, `tests/test_source_lever.py`, `tests/test_source_ashby.py`, `tests/test_source_smartrecruiters.py`, `tests/test_source_indeed.py`, `tests/test_source_linkedin_guest.py` |
| Details | `tests/test_details.py`, `tests/test_linkedin_detail.py` |
| Budget, plan, board readers | `tests/test_budget.py`, `tests/test_search_plan.py`, `tests/test_boards.py`, with the local board server `tests/boards_server.py` |
| Batch search | `tests/test_orchestrator_source_health.py`, `tests/test_scraping.py`, `tests/test_scrapling_fetcher_urls.py`, `tests/test_session_manager.py`, `tests/test_source_health.py`, `tests/test_deduplicator.py` |

## Known limits

- The dedup key uses only the city part of the location. Two openings with the same company, title and city become one job.
- Sustained polling of the LinkedIn guest endpoint is not proven (`backend/scraping/sources/linkedin_guest.py`).
- SmartRecruiters reads only the first page of 100.
- The Lever and Ashby adapters use the board slug as the company name.
- The LinkedIn daily count is in memory and resets on restart.
- How the adapters and site readers behave on the live sites today is not established here; the tests use fakes. The LinkedIn card and posting readers were written from the class names of the public pages and tested on invented pages with the same structure. The first live run shows in the log whether a page was read in code or by the model.
- Only LinkedIn has code readers. The other boards are planned and paced the same way, and the writing model reads each of their search pages; their posting pages are not read.
- A closed posting is not recognised by the posting reader.
- **What the request says about its client.** The fetch library sends its default Chrome signature (a Chrome user agent and Chrome client hints), as it did before this module. Only its forged search-engine referer is switched off (`stealthy_headers=False`). Whether the boards answer a client that names itself honestly is not established. This is an open decision: see [the open points](../work/paced-search-open-points.md).
- A refusal on one posting page stops the whole site for the back-off time, searches included.
- The daily counts follow the UTC day. A clock set forward by a day gives a second daily allowance.
- The dry-run preview covers the custom sites only.
- The other open points of this module are in [the work note](../work/paced-search-open-points.md).

## Related

- [Matching and shortlist](matching-and-shortlist.md)
- [Batch search and scheduler](batch-scheduler.md)
- [Browser](../browser.md)
