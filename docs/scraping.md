# Job scraping & sources

JobPilot discovers postings on three paths:

- **The discovery monitor** (`backend/monitor/`, `backend/scraping/sources/`) — always on when enabled. Deterministic HTTP polls of job boards every minute or few, no LLM, no browser, logged out. Stores and scores; the shortlist then decides what to announce. See [The discovery monitor](#the-discovery-monitor).
- **The paced board search** (`backend/scraping/plan.py`) — the job boards, a few requests per hour per site. Described in [job discovery](architecture/job-discovery.md#the-paced-board-search).
- **The batch scrape** (`ScrapingOrchestrator`) — on demand, started from `POST /api/queue/refresh`: a browser-use agent over custom sites and `browser` sources that are not job boards. The rest of this page from [Overview](#overview) on describes it and the page fetcher.

## The discovery monitor

Off by default. Set `MONITOR_ENABLED=true` and restart: the app's APScheduler then runs `monitor_tick` every `MONITOR_TICK_SECONDS`. Architecture, concurrency, rescoring, migrations and known shortcuts: [monitor.md](monitor.md).

### What one tick does

`monitor_tick` (`backend/monitor/poller.py`) selects the enabled `job_sources` rows that carry an adapter and are due (`next_poll_at` null or past), and polls them concurrently, at most `MONITOR_MAX_CONCURRENCY` at a time. It does nothing while the automation level is Off. For each source, `poll_source`:

1. Calls the adapter with the stored `etag` and `last_scraped_at`. A `304 Not Modified` ends the poll there.
2. `upsert_discovered` stores the jobs. Identity is `(source, external_id)`, with `dedup_hash` as the cross-source fallback; a job already stored is not inserted again.
3. `match_new` scores each new job with the owner's CV (or `my_skills.txt`) and search settings ([Matching](matching.md)) and creates one `new` match per job at or above `min_match_score` that passes the hard filters. A job of a board's own search (a `browser` source) is matched whatever its score. A job has one match, ever.
4. LinkedIn guest only, and only when LinkedIn reading is switched on (`LINKEDIN_READER_ENABLED` and the switch in Settings, Search, Sites; off by default): up to 5 matched cards are opened in your signed-in JobPilot Chrome, when it is running, to read the description and apply method, and are rescored ([browser.md](browser.md#reading-linkedin-job-pages)). A closed posting is marked `closed` and hidden. One that now scores under the threshold stays in the queue but is not announced.
5. Each new match is shown live on the Today page (a `new_match` WebSocket frame). The phone alert comes later, from the [shortlist](monitor.md#shortlist): only for a suitable job, with the title "New match" and no job name, employer or link.
6. The source row records the outcome: `last_scraped_at`, `etag`, `fail_count`, `last_error`, `next_poll_at`. It is committed before step 4.

The first successful poll of a source **seeds** it: every job is stored and matched, none is announced. For Indeed and LinkedIn, postings older than the seed that surface later are stored and matched but not announced either. Their windows are cut differently from poll to poll, so old postings keep surfacing. Company boards do not get this guard: a board returns everything on every poll, so the seed has seen every old posting, and a newly (re)published posting can carry an old date.

Each source has its own DB session and transaction. A failed poll rolls back whole, increments `fail_count` and doubles the wait (interval × 2^fails, capped at 6 h). After a success the next poll is one interval away, ±20% jitter. An authentication failure (HTTP 401 from a board or Indeed, e.g. Indeed's app key revoked) disables the source and sends one "Source disabled" notification; it is not retried until resumed.

### Sources

Adapters live in `backend/scraping/sources/` and register in `ADAPTERS`. All are logged out: no account, no cookies.

| Adapter | Request | Default interval | Descriptions | `config` keys |
|---|---|---|---|---|
| `greenhouse` | Conditional GET of the whole board | 60 s | yes | `slug` |
| `ashby` | Conditional GET of the whole board | 60 s | yes | `slug` |
| `smartrecruiters` | Conditional GET, first 100 postings, newest first | 60 s | no (cards) | `slug` |
| `lever` | Conditional GET of the public postings API, with description, apply link and salary | 60 s | yes | `slug`, `region` (`global` or `eu`) |
| `indeed` | One GraphQL POST for the last N hours (vendored mobile-app query) | 420 s | yes | `what`, `where`, `country` (`FR`), `radius_km` (30), `window_hours` (2) |
| `linkedin_guest` | Guest search fragment, newest first, up to 5 pages of 10 cards | 300 s | no (cards) | `keywords`, `location` |

A source is a `job_sources` row with `type="monitor"` and `config = {"adapter": …, …}`. `poll_interval_s` overrides the default interval. Rows without an adapter belong to the batch scrape and are never polled by the monitor.

Cards without a description get a provisional, title-only score (see [Matching](matching.md)). For LinkedIn, step 4 replaces it with a full score when reading is on and the page could be read. When Indeed's window overflows one page, the source's window is halved for the next polls. LinkedIn's guest endpoint is not proven under sustained polling: anything that is not a card list counts as blocked and the source backs off.

### Adding sources

One source over the API (needs the local session, like every POST under `/api`):

```bash
curl -X POST http://localhost:8000/api/monitor/sources -H 'Content-Type: application/json' \
  -d '{"adapter": "linkedin_guest", "name": "linkedin:robotics:Paris",
       "config": {"keywords": "robotics", "location": "Paris"}}'
```

A company watchlist from a CSV (`company,sample_url,fr_jobs,relevant_jobs`; the board slug is read from `sample_url`):

```bash
env -u PYTHONPATH uv run python scripts/import_watchlist.py --ats greenhouse \
    --csv path/to/fr_greenhouse.csv [--title-regex 'robot|embedded|software'] [--limit 20]
```

With `--ats lever`, the URLs are on `jobs.lever.co` or `jobs.eu.lever.co`; an EU board is named `lever:eu:<slug>`.

Each board is polled once. It is kept, as `JobSource(name="<ats>:<slug>", type="monitor")`, when at least one of its jobs is in the owner's area (`SearchSettings.locations` / `countries`) and, with `--title-regex`, that job's title matches. Names that already exist are skipped without a request, so the script can be re-run. One request per second.

### Status API

| Route | Effect |
|---|---|
| `GET /api/monitor/status` | `{"enabled": bool, "sources": [...]}`; per source `id`, `name`, `adapter`, `enabled`, `interval_s`, `last_scraped_at`, `next_poll_at`, `fail_count`, `last_error`, `jobs_seen`, `median_lag_s` |
| `POST /api/monitor/sources` | Add a source: `{"adapter", "name", "config", "interval_s"?}`. `422` for an unknown adapter, `409` for a taken name |
| `POST /api/monitor/refetch` | Forget every stored `ETag` and poll the enabled sources at the next tick, so incomplete stored descriptions are replaced and rescored. Also a button in Settings → Search → Monitor |
| `POST /api/monitor/sources/{id}/pause` | Stop polling the source |
| `POST /api/monitor/sources/{id}/resume` | Resume; clears the backoff, so it is polled at the next tick |

`median_lag_s` is the median time from `posted_at` to first sighting over the last 7 days, the seeding poll left out.

### Settings

| Env var | Default | Effect |
|---|---|---|
| `MONITOR_ENABLED` | `false` | Schedules `monitor_tick`. Nothing polls when false |
| `MONITOR_TICK_SECONDS` | `30` | How often due sources are looked for. A source cannot be polled more often than this |
| `MONITOR_MAX_CONCURRENCY` | `8` | Sources polled at the same time within one tick |
| `NTFY_URL` | empty | ntfy topic URL (`https://ntfy.sh/<topic>` or self-hosted). Empty: no phone alert |
| `SHORTLIST_TICK_SECONDS` | `120` | How often new matches are judged |

Applied on restart.

### Measured

Live run, 2026-11-14, 27 minutes, 30 sources (18 Greenhouse, 5 Ashby, 5 SmartRecruiters, 1 Indeed, 1 LinkedIn guest): 3,447 jobs stored, no source in a failed state at the end, 13 ntfy notifications delivered. The LinkedIn source measured a median lag of 840 s from posting to first sighting; no other source published a posting during the run, so their lag is unmeasured.

Soak, 2026-11-14 16:00–18:00 UTC, 2 hours, same 30 sources, Saturday evening: no source in a failed state at the end, no SQLite lock errors, memory flat at 162–170 MB RSS, 32 s of CPU in total. The LinkedIn guest source went from 45 to 85 jobs seen (median lag 780 s), produced both notifications of the run, and returned an unparseable body 5 times, recovering each time. No company board published a posting during the window, so board lag is still unmeasured. The soak ran commit `ac5d2f1`, before the gazetteer scorer.

## Overview

The batch scrape lives in `backend/scraping/`. One `ScrapingOrchestrator` (`backend/scraping/orchestrator.py`) coordinates one run. It gets its collaborators by constructor injection, runs two phases, then filters by date and deduplicates.

| File | Role |
|------|------|
| `orchestrator.py` | Coordinates all sources for one batch; owns the 2-phase pipeline. |
| `scrapling_fetcher.py` | Tier 1 — HTTP fetch + single LLM extraction call (`ScraplingFetcher`). |
| `adaptive_scraper.py` | Tier 2 — browser-use agent that works on any site (`AdaptiveScraper`). |
| `session_manager.py` | Persists per-site login storage state across runs (`BrowserSessionManager`). |
| `deduplicator.py` | Collapses duplicate jobs by normalized (company, title, city) hash. |
| `source_health.py` | In-memory per-source health tracker feeding the UI status pills. |
| `site_prompts.py` | Per-site prompts, content selectors, domain maps, and `SITE_CONFIGS`. |
| `json_utils.py` | Robust JSON extraction + `RawJob` parsing/sanitization, shared by both tiers. |

Every source produces `RawJob` objects (`backend/models/schemas.py`). The orchestrator returns a deduplicated `list[RawJob]`.

## The orchestrator: two phases

`ScrapingOrchestrator.scrape_batch()` takes keywords, `JobSource` records, a `location` string, `max_results_per_source` and `max_age_days`. It splits the sources by `source.type`.

### Phase 1 — Browser sources (sequential, human-like delay)

Sources with `type == "browser"` that are not job boards are processed one at a time, with randomized delays (`asyncio.sleep(random.uniform(1, 3))` between sites, 1-2 s between keyword searches) to avoid hammering servers. For each source:

1. If the site `requires_login` (`SITE_CONFIGS`), a session manager is present and the site is not LinkedIn, Indeed or Welcome to the Jungle (their one session is in the JobPilot Chrome; the search reads them signed out), `session_mgr.get_or_create_session()` is invoked first. Without that, the search runs logged out.
2. A prompt template is chosen: `source.prompt_template` if set, else `SITE_PROMPTS[source.name]`, else `SITE_PROMPTS["generic"]`.
3. Keywords are searched **one at a time** so combined queries don't over-narrow results; `per_kw_max` distributes the per-source budget across keywords (min 5 each).
4. The browser agent searches each keyword. A job board is not searched here: the [paced board search](architecture/job-discovery.md#the-paced-board-search) owns it, and reads `config.max_pages`.

### Phase 2 — Custom (lab) URL sources (parallel)

Sources with `type == "lab_url"` need no login, so they run concurrently through `AdaptiveScraper`, with their own prompt template or `SITE_PROMPTS["lab_website"]`.

### Post-processing

After all phases:

- **Date filter**: if `max_age_days` is set, jobs older than the cutoff are dropped. Jobs with no `posted_at` are kept (can't be filtered) — a safety net for sources that lack URL-level date filtering.
- **Dedup**: `JobDeduplicator.deduplicate()` collapses duplicates.

Throughout, progress is streamed to the frontend via `broadcast_status(...)` (WebSocket), and every source attempt is recorded in `SourceHealthTracker`.

## The page fetcher and the browser agent

The job boards are not searched by the batch run or by the browser agent. The [paced board search](architecture/job-discovery.md#the-paced-board-search) sends their requests, one at a time, inside a request budget per site. The orchestrator has no fallback from the fetcher to the agent.

### `ScraplingFetcher`

`backend/scraping/scrapling_fetcher.py`. The paced search and the description reads use it.

1. **Search URL** — `_build_search_url()` turns keywords, location, country, age and page into a search URL per site:
   - LinkedIn — `?keywords=&location=&f_TPR=r{seconds}&sortBy=DD`, pagination `&start=`.
   - Indeed — regional domain, `&fromage={days}`, pagination `&start=`.
   - Google Jobs — `udm=8` results page. **Known gap:** it has no clean pagination, so `page` is ignored.
   - Welcome to the Jungle — `&page={N}` and a country refinement.
   - Glassdoor — `_IP{N}.htm` page suffix (brittle).
   - Unknown site — `base_url` unchanged.
2. **Fetch** — `fetch_page()` takes a grant from the [request budget](architecture/job-discovery.md#the-request-budget) and sends one plain request, without the saved sign-in and without retry. A refusal raises `SiteBlocked`.
3. **Read** — `read_listing()` and `read_posting()` read a page in code when the board's structure is known (LinkedIn). Else the page is cleaned (`_clean_html()`) and the writing model extracts the text with one call.

A page that could not be fetched or read raises an error. The plan treats an empty list from a page that does not say it has no result as an error.

### Tier 2 — `AdaptiveScraper`

`adaptive_scraper.py`. A full [browser-use](https://github.com/browser-use/browser-use) `Agent` that navigates and extracts without hardcoded selectors — it works on any site, at the cost of many LLM calls. `scrape_job_listings()`:

- Builds the task prompt via `format_prompt(site, ...)` for known templates, or a best-effort `.format()` for custom user templates.
- Launches a `Browser` with `headless=settings.jobpilot_scraper_headless`, optional `executable_path` from `get_chromium_executable()`, and an optional saved `storage_state` (login session; never for LinkedIn, Indeed and Welcome to the Jungle).
- Runs the `Agent` with `max_steps=20` under a 180 s `asyncio.wait_for`, with **2 attempts** and exponential backoff. The browser is always `stop()`-ed in `finally`.
- Parses the agent result through `_parse_agent_result()` (handles `final_result()`, `extracted_content`, or raw string) → `json_utils`.

`scrape_job_details()` is a sibling that opens a single posting (`max_steps=8`, 90 s timeout) and returns a `JobDetails`. Both return `[]` / `None` if `browser_use` isn't installed. A search in which the agent fails or gives no answer raises `RuntimeError`.

## Models

The page fetcher gets the writing model; the browser agent builds its own with `make_browser_llm()`. See [language models](architecture/llm.md). If `browser_use` cannot be imported, the agent does nothing.

## The `SCRAPLING_ENABLED` flag

`SCRAPLING_ENABLED` (default on) builds the page fetcher. When off, the job boards are not searched at all, because the browser agent keeps no request budget. Other `browser` sources go to the agent as before.

## Supporting components

### `BrowserSessionManager` (`session_manager.py`)

Persists login state so a user logs in once per site. Storage state lives at `data/browser_profiles/{site}/state.json` (with backward-compat for the old flat `data/browser_sessions/{site}_state.json`). `get_or_create_session()`:

- If a saved state exists, returns immediately (the scrapers load `state.json` directly).
- Otherwise the login is manual: JobPilot never types a stored password into a site. It opens a **headful** browser, broadcasts a `login_required` WebSocket message, navigates to the site's `login_url`, and waits up to 10 minutes for the frontend to call `confirm_login(site)` (or `cancel_login(site)`). On confirmation `browser.stop()` writes the storage state to disk.

`list_sessions()` / `clear_session()` manage saved sessions for the settings UI.

### `JobDeduplicator` (`deduplicator.py`)

Keys each job on `md5(normalized "company|title|city")`, where the city is the location text before the first comma. On collision it keeps the job with the **longer description**.

### `SourceHealthTracker` (`source_health.py`)

In-memory only — lives for the lifetime of the orchestrator singleton on `app.state`. `record(source, outcome=...)` logs each attempt as `ok` (≥1 job), `empty` (0 jobs, no error), or `error`, tracking a rolling history window of 5, consecutive failures, and the last error. `SourceRecord.status()` maps consecutive failures to `healthy` / `degraded` (≥1 non-ok) / `down` (≥3 non-ok) / `unknown`. `snapshot()` is served by `GET /api/queue/source-health` so the queue sidebar can render a green/yellow/red pill per source.

### `json_utils.py`

Shared by both tiers. `extract_json_from_text()` tries four strategies (direct parse, ```json fences, first `[...]`, first `{...}`). `parse_jobs_from_json()` normalizes a dict-with-`jobs`-key or bare list into `RawJob`s, resolves relative URLs against the source origin, parses fuzzy `posted_date` strings ("2 days ago", "yesterday", ISO, FR/EN relative forms via `_parse_posted_date`), and runs every field through `sanitize_for_prompt` / `sanitize_url` (`backend/security/sanitizer.py`). It never raises — malformed items are skipped.

### `site_prompts.py`

Single source of truth for site metadata:

- `INDEED_DOMAINS` / `GOOGLE_DOMAINS` + `indeed_domain()` / `google_domain()` — per-country domains used by **both** Tier 1's `_build_search_url` and Tier 2's `format_prompt`, so the two tiers can't drift.
- `SITE_PROMPTS` — Tier 2 navigation prompts (e.g. LinkedIn's "DO NOT CLICK ANYTHING" guardrails), plus `generic` and `lab_website` fallbacks. `format_prompt(site, **kwargs)` substitutes with safe defaults for every variable.
- `EXTRACTION_PROMPTS` — Tier 1 parse-only prompts (`default` + per-site), each ending in `{cleaned_content}`.
- `SITE_CONTENT_SELECTORS` — CSS selectors used to scope HTML before cleaning in Tier 1.
- `SITE_CONFIGS` — per-site `requires_login`, `apply_method`, `country_codes`, `base_url`, `login_url`, etc.

## Settings

See [configuration](configuration.md) and [config-vars](reference/generated/config-vars.md).

## Related

- [Architecture](architecture/README.md) — overall system design.
- [API reference](api-reference.md) — including `GET /api/queue/source-health`.
- [File map](file-map.md) — backend module layout.
- [User guide](user-guide.md) — running scans and managing sources.
- [Index](index.md) / [README](../README.md)
