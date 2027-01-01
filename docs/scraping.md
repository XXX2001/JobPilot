# Job scraping & sources

JobPilot discovers postings on three paths:

- **The discovery monitor** (`backend/monitor/`, `backend/scraping/sources/`) — always on when enabled. Deterministic HTTP polls of job boards every minute or few, no LLM, no browser, logged out. Stores and scores; the shortlist then decides what to announce. See [The discovery monitor](#the-discovery-monitor).
- **The paced board search** (`backend/scraping/plan.py`) — the job boards, a few requests per hour per site. Described in [job discovery](architecture/job-discovery.md#the-paced-board-search).
- **The custom sites** — the addresses the owner added. Learnt at a first visit (`backend/scraping/first_visit.py`) and then searched with the boards; the others on demand, from `POST /api/queue/refresh`, by a browser agent (`backend/scraping/custom_sites.py`). See [below](#the-custom-sites).

## The discovery monitor

Off by default. Set `MONITOR_ENABLED=true` and restart: the app's APScheduler then runs `monitor_tick` every `MONITOR_TICK_SECONDS`. Architecture, concurrency, rescoring, migrations and known shortcuts: [monitor.md](monitor.md).

### What one tick does

`monitor_tick` (`backend/monitor/poller.py`) selects the enabled `job_sources` rows that carry an adapter and are due (`next_poll_at` null or past), and polls them concurrently, at most `MONITOR_MAX_CONCURRENCY` at a time. It does nothing while the automation level is Off. Where JobPilot picks the jobs itself, and jobs found earlier still wait to be read, judged or applied to, it polls only a source that was never polled. For each source, `poll_source`:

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

## The custom sites

A source of type `lab_url` or `custom` is an address that the owner added. JobPilot visits it once to learn where its jobs are and how to read them, and then searches it with the job boards: see [the first visit](architecture/job-discovery.md#the-first-visit-to-a-site-of-the-owner).

A site that could not be learnt is given to a [browser-use](https://github.com/browser-use/browser-use) agent by `backend/scraping/custom_sites.py`, with the owner's keywords, and the answer is a list of jobs. The prompt is the owner's own for that source, else the one of `backend/scraping/site_prompts.py`. The sites are searched one after the other, each inside its request budget, and one that fails does not stop the others. The agent starts without a saved sign-in. How a run goes on with what it finds is in [batch search](architecture/batch-scheduler.md).

The last outcomes of each source are kept in memory (`backend/scraping/source_health.py`) and shown as a green, yellow or red mark on the Today page (`GET /api/queue/source-health`): yellow after a run that found nothing, red after three.

## The page fetcher

`backend/scraping/scrapling_fetcher.py` sends one plain, signed-out request for the paced search, inside the [request budget](architecture/job-discovery.md#the-request-budget). The address of a search is a template per board in `backend/scraping/known_sites.py`. Google Jobs has no second page there, and the page suffix of Glassdoor is brittle. A page whose structure is known is read in code; of another page, the writing model reads the text. A page that could not be fetched or read is an error, never an empty result.

`SCRAPLING_ENABLED=false` switches the board search off: no other part searches a job board.

## Settings

See [configuration](configuration.md) and [config-vars](reference/generated/config-vars.md).

## Related

- [Architecture](architecture/README.md) — overall system design.
- [API reference](api-reference.md) — including `GET /api/queue/source-health`.
- [File map](file-map.md) — backend module layout.
- [User guide](user-guide.md) — running scans and managing sources.
- [Index](index.md) / [README](../README.md)
