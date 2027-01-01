# Job discovery

**Audience:** whoever changes how jobs enter the database: a source, the poller, deduplication, the paced board search or the on-demand search.

This page describes `backend/monitor/` and `backend/scraping/`. Read it before you add an adapter, change poll timing or change what makes two postings the same job.

## What it is

Discovery finds job postings and stores them. The monitor polls public job feeds on a timer, logged out and without a language model. The paced board search asks the job boards, signed out, a few requests per hour, and reads their pages in code. Where the owner allowed it for a site, it reads the posting pages in the signed-in JobPilot Chrome instead, slowly and one at a time. The results pages can be opened there too (off by default). The batch search runs only when the owner asks for it, and uses a language model to read the owner's custom sites. Discovery does not apply to jobs. Scoring belongs to [matching and shortlist](matching-and-shortlist.md).

Jobs enter the database by three ways:

| | Monitor | Paced board search | Batch search |
|---|---|---|---|
| Trigger | a scheduled tick, when `MONITOR_ENABLED` is on | `POST /api/queue/refresh` fills the plan; a scheduled tick works through it | `POST /api/queue/refresh` |
| Sources | `job_sources` rows with `config.adapter` | enabled job boards (`backend/scraping/known_sites.py#SITES`) | enabled rows of type `lab_url` or `custom` that the first visit could not learn |
| Model | none | none when the page is read in code; the writing model otherwise, and the [form model](matching-and-shortlist.md#which-model) for a site map | reads pages |
| Writes through | `backend/monitor/store.py#ingest` | `backend/scraping/plan.py#store_cards`, which calls `upsert_discovered` | `backend/monitor/store.py#ingest` |
| Stores | every unseen posting | every unseen posting | every unseen posting |
| Creates a match | when the hard filters pass and the minimum score is reached | when the hard filters pass, whatever the score | when the hard filters pass and the minimum score is reached |
| Sets `source_id` and `external_id` | yes | yes | yes |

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
| `backend/scraping/sources/ats.py` | the boards of Greenhouse, Ashby, SmartRecruiters and Lever: a whole board, or one posting | a refusal or odd answer is never proof that a posting closed |
| `backend/scraping/deduplicator.py` | the cross-source identity hash, link upgrades | every writer uses `dedup_key` |
| `backend/scraping/budget.py` | the request budget of one site: gap, daily count, back-off, the widening of the gap after a refusal; a second budget for the site's signed-in reads, a third for its public interface | the paced search, the signed-in reader, the custom sites and every public feed ask it first; only `linkedin_detail.py` does not. Its state is a database row |
| `backend/scraping/plan.py` | the search plan (keyword, place, page) and the reading of descriptions | at most one signed-out request per site and tick; a refused search stays in the plan |
| `backend/scraping/known_sites.py` | the job boards as data: how a search is written as an address, and the maps that JobPilot ships | a board is one entry; a place the address cannot name gives no address |
| `backend/scraping/page_maps.py` | the form of a map of a page | a map is data, it runs no code |
| `backend/scraping/blocks.py` | what a refusal, a check page and a sign-in page look like | one rule for every reader |
| `backend/scraping/places.py` | whether the jobs of a page are where they were asked for | a country is stored only after the page proved it |
| `backend/scraping/boards.py` | which address belongs to which board; code readers for LinkedIn's signed-out pages | a page it does not recognise is `None`, never an empty result |
| `backend/scraping/chrome_reader.py` | reads one posting page or results page in the signed-in JobPilot Chrome | only with the owner's choice, a signed-in Chrome and no form in it; it stops for a day at the first objection |
| `backend/scraping/site_map.py` | reads a results page or a posting with a map, and has a model write one | a map is checked before it is stored; a page it does not read is an error |
| `backend/scraping/readings.py` | which posting is read next, in which way, and what the answer changes | a signed-in site is never read signed out |
| `backend/scraping/scrapling_fetcher.py` | one plain signed-out HTTP fetch through the budget; reads a page in code, else with one model call | after a refusal, no second attempt |
| `backend/scraping/first_visit.py` | the first visit to a site that the owner added: from its address to its jobs, a search and a posting | signed out; only links of the page, on the same site; another host needs the owner's yes |
| `backend/scraping/ways.py` | what the first visit learnt, in `JobSource.config["visit"]`: a feed or results pages, and the address of a search | the site's state is one of: learnt, asks, not learnt |
| `backend/scraping/plain_browser.py` | opens a page of an added site in a separate Chromium, signed out | its own name, no cookies, one at a time |
| `backend/scraping/public_net.py` | the only way out of that browser and of the feed reader | no address of this computer or the home network |
| `backend/scraping/feeds.py` | reads the RSS or Atom feed of a search | used only when it begins with the newest job |
| `backend/scraping/custom_sites.py` | the browser agent on the custom sites that no first visit could learn | one site that fails does not stop the others |
| `backend/scraping/plan_status.py` | the state of the plan in numbers and in one sentence | it reads, it changes nothing |
| `backend/scraping/source_health.py` | in-memory health of batch sources | no database, no file |
| `backend/scraping/site_prompts.py` | site list, extraction and agent prompts | one domain map for both tiers |
| `backend/scraping/json_utils.py` | parses model output and posted dates | dates are naive UTC (Coordinated Universal Time) |
| `backend/scraping/html_text.py` | HTML to Markdown | hidden elements are removed |

## How it works

### One monitor poll

An adapter is a function that polls one kind of feed. The registry is `backend/scraping/sources/__init__.py#ADAPTERS`. A source row names its adapter in `config.adapter`.

1. The scheduler calls `backend/monitor/poller.py#monitor_tick`. It does nothing while the automation level is Off. While a job found earlier still waits for JobPilot to read, judge or apply to it (`backend/scraping/jobs_left.py#count`), it polls only a source that was never polled. Else it selects enabled sources whose `next_poll_at` is empty or past, and skips rows without an adapter. It runs at most `MONITOR_MAX_CONCURRENCY` polls at once, each with its own database session.
2. `backend/monitor/poller.py#poll_source` looks up the adapter and calls it. The fetch holds no lock.
3. The adapter sends its request through `backend/scraping/sources/base.py#send_logged_out`, which waits for the turn of the host (see [public interfaces](#public-interfaces)), removes cookies and authorization and follows no redirect. It returns a `backend/scraping/sources/base.py#PollResult`, or raises `backend/scraping/sources/base.py#SourceError` with the kind `blocked`, `auth`, `transient` or `waits` (the host was not asked, because it has to wait).
4. The poll takes one process-wide write lock (`backend/monitor/store.py#write_lock`).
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

The batch search stores through the same function as the board searches, which reuses rows by `dedup_key`.

### Details readers

Two readers fetch the text of a single posting.

- `backend/scraping/sources/ats.py#fetch_detail` uses the public endpoint of SmartRecruiters, Greenhouse, Ashby or Lever. `backend/scraping/sources/ats.py#posting_ref` accepts only exact hosted posting URLs (Uniform Resource Locators). The answer says whether the posting is open. The shortlist calls it.
- `backend/monitor/linkedin_detail.py#read_jobs` opens a LinkedIn job page in the running JobPilot Chrome. It returns the description and how to apply (`easy_apply`, `external`, `closed` or `unknown`). It does nothing unless `LINKEDIN_READER_ENABLED` is on, the owner enabled LinkedIn for signed-in use, Chrome runs and the session is not signed out. It stops at a login or check page. It serves the matches of the monitor, reads the page by its words, and keeps no request budget. The paced search does not use it: see [reading postings in the signed-in Chrome](#reading-postings-in-the-signed-in-chrome).

### The request budget

A job board accepts few signed-out requests. Measured on LinkedIn on 2026-12-28: about 6 requests in 15 minutes were refused with HTTP 429, without a `Retry-After` header, and the refusal lasted more than 40 minutes. Search pages and posting pages count together.

`backend/scraping/budget.py` therefore keeps one budget per site. The site is the registrable domain of the address (`backend/scraping/budget.py#site_key`), so a search page and a posting page of one board share it. The country domains of one board (Google, Indeed, Glassdoor, LinkedIn) are one site. The state is one row of the table `host_budgets`, so it survives a restart.

| Limit | Default | Setting |
|---|---|---|
| Gap between two requests to one site | 8 to 12 minutes, drawn at random for each request | `BOARD_GAP_SECONDS` |
| Requests to one site per day (UTC) | 120 | `BOARD_DAILY_REQUESTS` |
| Silence after a refusal without `Retry-After` | 2 hours, doubled at each refusal in a row, at most 24 hours; never shorter than the longest gap | `BOARD_BACKOFF_SECONDS`, `BOARD_BACKOFF_MAX_SECONDS` |
| Gap after a refusal | doubled at each refusal, at most 60 minutes; 2 % of the configured gap shorter after each accepted request | fixed in code |

With the default gap a site that never refused receives about 6 requests per hour, and never more than 7.5.

1. `backend/scraping/budget.py#reserve` grants a request or raises `backend/scraping/budget.py#BudgetWait` with the time and the reason. A grant writes the next allowed time at once, in one conditional update, so two callers cannot both be granted.
2. `backend/scraping/scrapling_fetcher.py#ScraplingFetcher.fetch_page` sends the request only after a grant, without retry.
3. `backend/scraping/budget.py#settle` records the answer. A refusal is HTTP 403, 429 or 999, a redirect to a sign-in or check page, a page that asks for a check, or a sign-in page served in place of the content (`backend/scraping/blocks.py#of`, `backend/scraping/boards.py#is_wall`). `Retry-After` is honoured when the site sends it; a repeated refusal waits at least as long as the doubling says.
4. Only an accepted answer to the same kind of request ends the doubling. An accepted search page does not forgive a refused posting page, and a request that got no answer forgives nothing.
5. When the request was redirected to another site, that site's wait starts too (`backend/scraping/budget.py#charge`).

The gap and the silence after a refusal also hold when the computer's clock is set forward: the row keeps the time left on a clock of the running system that cannot be set and that also runs during suspend (`backend/scraping/budget.py#_monotonic`). A clock that was set back is repaired to one full wait from now (`backend/scraping/budget.py#_repair_clock`).

**The gap adapts to refusals.** The limit of a site is not known, and a fixed gap does not hold it. Measured on LinkedIn in the night of 2026-12-28, with the fixed gap of 8 to 12 minutes:

| Time | Requests | Answer |
|---|---|---|
| 23:23 to 23:45 | a posting page, a search page, a posting page | the third was refused (HTTP 429) |
| 01:46 to 03:13 | nine search pages, about 10.5 minutes apart | eight accepted, the ninth refused |
| 07:14 to 07:31 | a posting page, a search page, a posting page | the third was refused |

Each refusal cost the back-off time, and after it the same gap ran into the same limit again. The row of a site therefore keeps a factor (`host_budgets.gap_factor`, 1 at the start), and the gap that `reserve` draws is multiplied by it.

- A refusal doubles the factor (`backend/scraping/budget.py#GAP_GROWTH`). The widened gap is at most 60 minutes (`backend/scraping/budget.py#MAX_ADAPTED_GAP_S`), so with the default gap the factor is at most 5.
- An accepted answer of either kind takes 0.02 off the factor, down to 1 (`backend/scraping/budget.py#GAP_STEP`). A request without an answer changes nothing.
- The back-off after a refusal is unchanged. The factor only sets the pace after it.

Why these numbers. The longest run that was accepted was eight search pages at 10.5 minutes; the ninth was refused. After that refusal the gap is 16 to 24 minutes, about 3 requests per hour: half the pace that was refused. A second refusal gives 32 to 48 minutes, a third the 60-minute ceiling. The step back is small on purpose. A doubled gap needs 50 accepted requests, more than 12 hours, to return to the configured one, and the pace that was refused is reached again only at the end of that time. A site with a fixed limit is then refused about once in half a day, where the fixed gap was refused every two to four hours. The gap cannot help against a limit below about one request per hour: the ceiling is 60 minutes, so such a site goes on refusing, and the back-off sets the pace as before. A simulated site that accepts at most 8 requests in any 90 minutes, asked for 72 hours with the default settings, refused the fixed gap 22 times and accepted 176 requests; it refused the adapting gap 5 times and accepted 238 (`tests/test_budget.py#test_a_site_like_the_measured_night_is_refused_rarely_once_the_gap_adapts`). That site is a model. The real limit is not known, and it is not established that it is a fixed number per time.

The two refused posting pages of that night do not fit this model: each was the third request after a long silence. Posting pages seem to be refused much sooner than search pages when signed out. That is why they are read in the signed-in Chrome where the owner allows it, and why the signed-out requests then go to search pages only (see [reading postings in the signed-in Chrome](#reading-postings-in-the-signed-in-chrome)).

Pacing exists to stay inside what the site accepts. Requests are signed out, are sent once without retry, and use no proxy. When a site refuses, nothing is sent to it until the wait is over. What the request says about its client is under [known limits](#known-limits).

#### Public interfaces

The public feeds of the boards and of the companies have no count that a person could reach, but one host serves many of them: one address answers for every company on Greenhouse. All requests to one host therefore take turns, 2 to 5 seconds apart (`backend/scraping/budget.py#PUBLIC_GAP_S`), whichever source asks. A refusal (HTTP 403, 429 or 999, or a web page in place of the data) stops every source of that host for as long as the host asks in `Retry-After`, else for the back-off time. A source that was not asked has not failed: its next poll moves to the end of the stop. The shortlist, which reads postings through the same interfaces, obeys the same stop.

A stop of the signed-in reads holds the whole site, also its signed-out searches: an account that the site stopped is not followed by requests without it.

### The paced board search

A search is one row of the table `search_plan`: a board, a keyword, a place and a page number. `backend/scraping/plan.py#PacedSearch` owns the plan.

1. `POST /api/queue/refresh` calls `backend/scraping/plan.py#PacedSearch.top_up` and returns at once. For a board with no search waiting, every keyword and place is marked as waiting again. For a board in the middle of a cycle, only keywords and places that the plan does not hold yet are added, so a second refresh adds no request. Keywords, places and boards that the owner removed leave the plan.
2. The scheduler calls `backend/scraping/plan.py#PacedSearch.tick` every `SEARCH_TICK_SECONDS`. A tick sends at most one request per site, and only when the budget grants it. Most ticks send nothing.
3. The next search of a site is a first page before any further page, and among those the one fetched longest ago (`backend/scraping/plan.py#PacedSearch.searches`). Every keyword and place is reached before any of them is read deeper, and before any is fetched a second time.
4. `backend/scraping/boards.py#read_cards` reads the cards of a signed-out LinkedIn page in code. Each card gives a title, a company, a place, a posting link and the posting number. When the reader does not recognise the page, the writing model reads it instead and the log says so with a warning.
5. `backend/scraping/plan.py#store_cards` stores the cards through `upsert_discovered` and `match_new`, under the write lock of the monitor. Every card that passes the hard filters gets a match, whatever its score; the [title gate](matching-and-shortlist.md#the-title-gate) then judges its title. New matches are marked as allowed to alert and get a title rank (see [matching and shortlist](matching-and-shortlist.md#the-title-rank)).
   Before that, the page is checked against the place that was asked for (`backend/scraping/places.py#stamp`). When three cards or more name another country, and at most one in five of those that name one is in the country of the search, the site searched somewhere else: nothing is stored, the search counts as failed and says "the site searched another country than X". When at least one card is in that country, the cards that name no country get it. When no card says where it is, the jobs are stored without a country.
6. A full page adds the next page to the plan, up to the source's `config.max_pages` (default 1, at most 5).
7. Which request a site gets when it has both a search waiting and a description to read depends on how its posting pages are read (`backend/scraping/readings.py#Readings.next`):
   - In the signed-in Chrome: the signed-out request is always a search. The posting is read in the Chrome in the same tick, inside its own budget.
   - The signed-in reader is allowed but cannot be used now (a form has the Chrome or was just left to the owner, no Chrome, not signed in, stopped after an objection, paused because its pages did not load): the posting waits for the Chrome and is never asked for signed out; the searches of the site go on. A signed-in site is read only in the signed-in Chrome, so a Chrome that is away mid-tick does not turn a posting into a signed-out request.
   - The signed-in reader only waits for its own pace (the wait between two reads, or the day's number is used): no posting page is asked for signed out.
   - The owner did not allow the signed-in reader for the site: the two take turns. After a refused posting page the searches go first, so a site that refuses only postings does not hold them back.

A refused search stays in the plan and is asked again after the wait. A search whose page could not be fetched is retried up to 3 times in a cycle. A page that could not be read is not fetched again in that cycle. This includes a page without a job that does not say so: for a board with a code reader, a page that the reader does not recognise; for another board, a page whose visible text has no words of an empty result in French, English or Greek (`backend/scraping/empty_page.py#says_empty`). Such a page is an error, not "0 jobs". Both count as failed, not as done, and the next refresh asks for them again.

`backend/scraping/plan.py#PacedSearch.status` gives the state in numbers and in one sentence, for example "LinkedIn allows few requests: 5 of 24 searches done, next at 28 Dec 21:40". `GET /api/queue/status` returns it as `plan`, and the queue page shows it.

**The boards are data.** Each board is one entry of `backend/scraping/known_sites.py#SITES`: its address as a template with the keyword, the place, the country code or the host of a country, the age and the page. `backend/scraping/known_sites.py#Search.address` fills it in. A place that the template cannot name gives no address, so the search is not sent in that way.

**Site maps.** `backend/scraping/site_map.py` reads the job cards of any results page, and the text of any posting, with a small map: XPaths, and how a card gives its link. A map is one of these, in this order: the one a model wrote for the site, the one before it, and the one that JobPilot ships. Code follows it with no model call (`backend/scraping/site_map.py#read_cards`, `backend/scraping/site_map.py#read_posting`). When none reads the page, a model sees the reduced page once and answers one of: the map, "this search found nothing", "this is a notice or a check page", or "this is another kind of page" (`backend/scraping/site_map.py#learn_cards`, `backend/scraping/site_map.py#learn_posting`). A map may look through a page only a few times, so that none can read for minutes (`backend/scraping/page_maps.py#_check_steps`), and it is followed beside the main loop for ten seconds at most. A map is saved only when it reads the page it was written for: three cards or more where the page lists more, most with a company, links on the same host that open a posting (`backend/scraping/site_map.py#fault`); for a posting, a text and the title that was asked for. A notice is an objection of the site and stops it at once. The word of the model is not enough for that: a page that lists numbered items is no notice, and another page has to ask for a password or a check, say that it is one, or hold almost no words (`backend/scraping/blocks.py#can_be_notice`). After a map that failed twice, the model is not asked again for six hours. Cards that a person cannot see, and cards that lead to another host, are skipped. The reads in the signed-in Chrome use this module. Of a page that the owner is signed in to, the model gets the list or the posting only, without the bars, panes and dialogs around it that hold their name and messages (`backend/scraping/site_map.py#reduced`). A map from before 2027-01-01 had another form and is no longer used; for LinkedIn the shipped map takes its place.

**Apply first, then search.** Where JobPilot picks the jobs itself, a finished search starts again only when no job found earlier is left to read, to judge or to apply to (`backend/scraping/jobs_left.py#count`). A round goes on for one day, also one that you asked for: in the signed-in Chrome until the next 20:00, else for 24 hours. What is left of it then waits like a new round, and starts again with it (`backend/scraping/plan.py#Search.left_over`). Postings that wait for the JobPilot Chrome, also a closed or signed-out one, are left to read: the searches wait with them. These hold nothing back: a form left to the owner, a site that waits for a sign-in or refuses at the moment, postings that nobody reads because reading is switched off, and a job that cannot be queued. The owner's own request starts at once.

**How long a cycle takes.** With 12 keywords and 2 places a cycle is 24 searches on one board. At the default gap that is about 4 hours when no description is read, and about 8 hours while a description is read between every two searches. A refresh starts one cycle. The refresh is not the only start. From the automation level Find on, each board starts again by itself `SEARCH_REPEAT_HOURS` after its last search (0 means 24 once a level is saved, and never before that), once none of its own searches waits (`backend/scraping/plan.py#PacedSearch._repeat_if_due`). A board that keeps refusing does not hold the others back. At the level Off, the plan sends nothing, also no reading of a posting, until the owner presses "Scan for Jobs" (`backend/applier/autopilot.py#asleep`).

### Reading descriptions

A board card has no description, so its match starts with a provisional score. The plan reads posting pages (`backend/scraping/readings.py#Readings.candidates`): in the signed-in JobPilot Chrome where the owner allowed it for the site, and signed out through the budget of the searches only for a site the owner did not allow. The plan never fetches a posting of a signed-in site signed out; when the Chrome cannot be used, the posting waits. The [read on request](#reading-descriptions) is the exception. The rules below hold for both ways.

- A match is a candidate when it is `new`, its triage is not `closed` or `skip`, its job has less than 80 characters of description, its link is a posting page of a board with a code reader, and it was tried less than twice, the last time more than 6 hours ago. A posting that a public endpoint can read is left to the shortlist. On a site that is read in the signed-in Chrome, a link without a posting number is not read.
- A title that the [title gate](matching-and-shortlist.md#the-title-gate) has not judged waits for it, for 30 minutes at most (`backend/scraping/readings.py#_GATE_TIME`; then it is opened anyway), so that no page is spent on a job it would have rejected.
- A match whose title already breaks a criterion the owner gave is never read (`backend/matching/prescore.py#title_fails`). It keeps its place in the queue as `title_only`.
- A candidate that the [title gate](matching-and-shortlist.md#the-title-gate) approved is read first, then the best title rank.
- Nothing is read while enough work already waits for the owner (`backend/scraping/readings.py#demand`): either the actionable demand the prepare queue can act on reaches three times the daily application limit, or the undecided backlog (described matches that are not judged yet) reaches ten times that limit. The actionable count is what autopilot finds in "Apply first" (`backend/applier/autopilot.py#left_to_pick`). A `maybe` counts as decided and counts in neither, although autopilot picks it later: better jobs must still be found while the `maybe` ones are worked off. Signed out, no more than `ENRICH_DAILY_MAX` posting pages are asked for per day; the reads in the Chrome have their own daily number.
- Signed out, `backend/scraping/boards.py#read_posting` reads the text in code; the writing model reads a page the code does not recognise.
- A refused posting page is not a try of that posting: the budget holds the site back, and the posting is asked for again later. A page that was read and holds no usable text is a try.
- The stored description is then scored (`backend/monitor/store.py#rescore_match`). The shortlist picks the match up on its next tick, because its text became longer.

`POST /api/queue/{match_id}/enrich-description` reads one posting on request, signed out, through the budget of the searches. It answers HTTP 429 with `Retry-After` when the site has to wait. Because the owner asks for it, it ignores the title rule and the daily number. It does not use the signed-in Chrome, also for a site whose postings the plan reads only there (`backend/api/queue.py#enrich_job_description`).

### Searching in the signed-in Chrome

Off by default. For a board in `CHROME_SEARCH_SITES` (`linkedin`, `indeed` or `welcome_to_the_jungle`), the results pages are opened in the JobPilot Chrome instead of signed out (`backend/scraping/plan.py#PacedSearch._open_in_chrome`). The conditions, the pace, the daily number and the stops are the ones of the posting reader below: a search and a posting share them, and an objection to one stops both for a day.

- **Place.** Only a place that the address of the site can name is searched here (`backend/scraping/known_sites.py#SITES`). On LinkedIn that is a country code: France and Greece. With the bare word "France", LinkedIn searched India. Another place stays signed out.
- **Time.** The day's searches start at a time drawn for that day between 8h and 15h, and none starts after 20h (`backend/scraping/chrome_reader.py#search_start`). A day that was missed in the morning is searched later. By themselves, these searches start again once per calendar day at most, counted from the day they were asked for, not 24 hours after the last page.
- **Reading.** One page is opened, waited for until its text stays the same, and closed. Nothing is clicked or scrolled: on LinkedIn all 25 cards were there before any scroll. Code reads the page with the maps of the site; the form model is asked only when there is none, or when a second try of the page is not read either. "No result" counts only when a map exists and the page holds no list of long numbers, or when the model says so (`backend/scraping/site_map.py#lists_ids`). Any other page without a job is an error, never "0 jobs", and is tried up to three times. When no map can be written, no further results page is opened for six hours.
- **No fallback.** While the Chrome is away, busy or stopped, the search waits. It is not sent signed out instead. The places that are searched signed out go on: each group repeats by itself.
- **Daily number.** Posting reads leave as many of the day's pages as the searches still need (`backend/scraping/plan.py#PacedSearch._kept_for_searches`).

### Reading postings in the signed-in Chrome

`backend/scraping/chrome_reader.py#ChromePostings` reads a posting page the way the owner would open it: in the JobPilot Chrome, where they are signed in to the site. It is used for a site only when all of this holds (`backend/scraping/chrome_reader.py#ChromePostings.hold`):

1. The site is LinkedIn, or a board that the owner named in `CHROME_SEARCH_SITES`; the stored link is a posting of it; and `CHROME_READ_DAILY` is above 0.
2. The owner allowed JobPilot to use their sign-in on that site (`backend/browser/chrome.py#signed_in_site_enabled`: the choice in `./jobpilot` or in Settings, else `SIGNED_IN_SITES`). The autopilot option `site_profile` is not asked for: it lets a form go out with the owner's profile of the site, and a read sends nothing.
3. The JobPilot Chrome runs. A read never starts it (`backend/browser/quiet.py#running_chrome`).
4. The Chrome holds the site's session cookie, where JobPilot knows one (`backend/browser/sessions.py#session_state`). A signed-out session is noted for the owner the same way as for a form.
5. No form is being filled, waits for its turn or was left to the owner in the last 3 minutes (`backend/browser/quiet.py#busy`, `backend/browser/quiet.py#handed_over`).
6. The budget of the signed-in reads grants one.

Without 1 or 2, the reader is off for the posting: it is read signed out, except a link without a posting number on an allowed site, which is not read. When 3, 4 or 5 fails, nothing is opened and none of the day's reads is used; the posting waits for the Chrome and is never fetched signed out, because a signed-in site is read only in the signed-in Chrome. A Chrome that is closed or signed out is looked at again after 5 minutes.

**The address.** A stored link can name a country host of the board or carry the title before the number. The owner's session belongs to the main host, so the posting is opened there, by its number (`backend/scraping/boards.py#posting_address`). On another host the owner would be signed out, and the public page there asks to sign in.

**One read** (`backend/scraping/chrome_reader.py#read_page`). The reader opens one background tab (`backend/browser/quiet.py#own_tab`), loads the posting, waits until the description is drawn and no longer grows, reads the page and closes the tab. Nothing is clicked, typed or scrolled. The tab loads the posting only: a sign-in page, a check page or a page of another site that the posting leads to is failed before the request leaves (`backend/browser/quiet.py#guard_documents`), so there is never such a page to act on. A document navigation is authorised only for the exact signed-in host, over https and the default port (`backend/scraping/chrome_reader.py#_authorized`), not by the budget's site grouping (`backend/scraping/budget.py#site_key`, which folds country domains and ignores the scheme and port), so a look-alike host, an unexpected port or a cross-site redirect cannot pass. A form does not wait for a reader. When a form starts during a read, the reader notices within half a second, ends the read and closes its tab (`backend/browser/quiet.py#until_stopped`); until then its background tab is open behind the form's.

**What is read** (`backend/scraping/site_map.py#read_posting`). First the posting as the page describes it for search engines (JSON-LD, a block of data in the page), then the maps of the site. When neither gives a text, the model is asked at the first such page, and the new map reads the next ones. For LinkedIn a map is shipped. The class names of its signed-in page change with every build, so the map uses none of them, and no word of the interface.

- On LinkedIn the description is the first element with `data-testid="expandable-text-box"` that is not inside the block about the company (`componentkey` starting with `JobDetails_AboutTheCompany`). On the page that was measured this element holds the whole text, also when the page shows it shortened with a "more" button; the button is left out.
- On LinkedIn, `jobs.apply_method` becomes `external` (`backend/scraping/boards.py#linkedin_apply_method`) when a link with an icon before the description leaves LinkedIn through its redirect (`/safety/go` with the employer's address): that is the button to the employer's form. A plain link in a text does not count. It is stored only for a job whose apply link is still the board's own and for which nothing is known yet. The employer's address itself is not stored.
- Nothing else is concluded. A posting with LinkedIn's own form (`easy_apply`) and a closed posting are not recognised: see [known limits](#known-limits).
- The page must show the posting that was asked for (the same posting number in its address). Any other page is not read.

**Its own pace.** The signed-in reads of a site have a budget row of their own, with the key of the site followed by `#signed-in` (`backend/scraping/budget.py#signed_in_key`). The signed-out budget of the site is not touched by them, and the other way round.

| Limit | Default | Setting |
|---|---|---|
| Wait between two reads | 2 to 5 minutes, drawn at random | `CHROME_READ_GAP_SECONDS` |
| Pages per site and day (UTC), posting and results pages | 150 | `CHROME_READ_DAILY` |
| After an objection | no read for 24 hours | fixed in code (`backend/scraping/budget.py#SIGNED_IN_STOP_S`) |

This gap does not adapt: an objection does not slow the reader, it stops it.

**What stops the reader.** Each of these is an objection of the site (`backend/scraping/chrome_reader.py#Objection`):

- the posting leads to a sign-in page or a check page (`/login`, `/uas`, `/authwall`, `/signup`, `/checkpoint` and the like);
- HTTP 401, 403, 429 or 999;
- a page at the posting's address without the description that asks for a password, or whose title names a check;
- a page that the model recognises as a notice or a check, in any language;
- two pages in a row that are not what was asked for: a page at the posting's address without the description, a posting that leads to another page, or a results page that is not shown. Without a model the reader cannot tell a notice in words it does not know from a changed layout, so it stops for both.

After an objection no posting of that site is read in the Chrome for 24 hours. The stop is durable: it is kept in memory at once and recorded in the budget row (`backend/scraping/budget.py#settle`), so it holds across a restart; when the row cannot be written, the write is tried again at every later look. A later successful request to the site does not clear it. It ends when it expires; nothing lifts it early. The older reader of the monitor (`backend/monitor/poller.py#_read_linkedin_pages`) keeps to the same stop, and so do the forms, except when the stop came from pages that could not be read. An objection that a form meets stops the reader in the same way ([prepare queue](prepare-queue-and-autopilot.md)). Nothing of that site is asked for signed out meanwhile, neither a posting nor a search. The plan status says it in one sentence, for example "LinkedIn showed a sign-in page in the JobPilot Chrome: no posting is read there before 30 Dec 08:15", and the log holds a warning. Nothing is done to pass the page: no check is solved, nothing is typed, and the browser is the owner's own Chrome as it is.

**What does not stop it.**

- A posting that is gone (HTTP 404 or 410) is a try of that posting and says nothing about the reader.
- A single page without a description is a try of that posting.
- A page that does not load (a timeout, HTTP 5xx) is not a try of the posting, and the wait before the next read holds. Three reads in a row without an answer pause the reader for one hour (`backend/scraping/chrome_reader.py#SILENT_IN_A_ROW`), so a site that stalls is not asked at the full pace. The pause is kept in memory only.
- A failure of the reader itself counts the same way, and is a try of the posting, so that one posting is never opened again and again.

While the reader cannot be used, the plan status says why, for example "LinkedIn postings wait for the JobPilot Chrome: the JobPilot Chrome is not running".

### The first visit to a site of the owner

The owner adds a site by its address, which can be a bare home page. The settings page then asks for the first visit (`POST /api/settings/custom-sites/{id}/visit`, `backend/scraping/plan.py#PacedSearch.first_visit`). It starts at once, also while found jobs wait, because the owner asked for it. It takes one turn in the request budget of each site that it opens, and opens at most six pages, the learnt address once more and one posting, a few seconds apart (`backend/scraping/first_visit.py#learn`). Only one browser for added sites is open at a time; another visit waits for it.

1. It opens the address in a Chromium of its own, signed out (`backend/scraping/plain_browser.py#visit`). Every connection of that browser goes through a small proxy in the backend, which looks the name up itself, takes its IPv4 addresses only, refuses a name with one on this computer or a private network, and connects to the address that it checked (`backend/scraping/public_net.py#proxy`). So redirects, frames and scripts are held to the same rule. The browser opens no second tab.
2. When the address of the page holds a search word of the owner and the page names a feed of that same search, which begins with the newest job, the feed is the way to come back (`backend/scraping/feeds.py#newest_first`). Another feed is not used: a feed of the whole site can be news, one that is cut off at the new end hides the new jobs, and one of a single country beside a search for any place hides the other places. A feed is read from the address that was checked, without redirects, up to 5 MB and 20 seconds (`backend/scraping/feeds.py#fetch`).
3. Otherwise a model sees the reduced page once and answers one of: a list of jobs with its map, the link that leads to the jobs, an empty result, a notice, or nothing of use (`backend/scraping/site_map.py#learn_first`). It also names the search box.
4. A link is followed when it stands on the page and stays on the same site. When the link, a redirect, or the postings of the list lead to another site, the visit ends and the owner is asked once (`backend/scraping/ways.py#Asks`). After their yes the visit starts again from their address. A job board and the public interface of an application system are not asked about: they have their own rules.
5. Where the page has a search box and its address holds no search word, the visit types one keyword and the first place of the owner and presses Enter. It does so only in a form that is recognisably a search: it opens an address with GET, has the role or the box of a search, or says so on its button. It never does in one that asks for an e-mail address, nor in one that posts and speaks of an alert, a newsletter or a sign-up on its button or box (`backend/scraping/plain_browser.py#_no_search`). When the search cannot be made, the visit follows the link to the jobs instead. The address that this leads to, with the words replaced by `{keyword}` and `{place}`, is the way to come back (`backend/scraping/ways.py#template`). Names of a session, security tokens and page numbers are left out, and the address that remains is opened once before it is kept. A search with a place is then made once more without it. When more than the place differs between the two addresses, for example a number that the site gives the place, the address without the place is kept, and the place is not part of the searches there (`backend/scraping/ways.py#only_the_place_differs`). When something in the address belongs to one place and cannot be replaced (`country=FR`, `lat=45.7`, a country in the path), the address is kept for that place only: the site is not searched for the other places, and the settings page says so (`backend/scraping/ways.py#learn`). When the address does not hold the keyword, the whole list is the one search of the site.
6. It opens the first posting, unless the list brought its text, so that the map of the postings is learnt too, and because a menu can look like a list of jobs. When that page is no posting and the addresses carry no numbers either, nothing is learnt (`backend/scraping/site_map.py#like_postings`). A refused posting stops the site for a while, and what was learnt stays.

What was learnt stays in two places: the way in the source row, the maps per host in `site_maps.json`. The jobs of the first visit are stored. The other searches of the site, one for each address that the keywords and places make different, join the search plan as finished ones: they start with the next daily round, when all found jobs are done, or when the owner presses **Scan for Jobs**. A first visit does not wake a plan that is at level Off. From then on the plan treats the site as it treats a board: the same round, budget, title gate and reading of postings, with no model call while the maps read the pages. A list that changed its layout is learnt again by the visit that finds it. A site with a way has one results page per search. Work on these sites runs beside the ticks, one request at a time, so that a slow one holds up no board (`backend/scraping/plan.py#PacedSearch.tick`).

When the visit fails, the settings page says why, and the browser agent keeps the site. Learning again keeps the earlier way until the new visit succeeds.

### The batch search

`backend/scraping/custom_sites.py#search_all` searches what the plan does not. A site that was never visited gets its first visit before. The agent gets the enabled sources of type `lab_url` and `custom` that have no way, one after the other, with a browser agent that is asked for a list of jobs. Each site takes a turn in its own request budget. When a site shows a check or refuses, the run ends, the site is left alone for the back-off time, and there is no second attempt. Two sites on one domain share its budget: the one that waited longest goes first, the other at a later run. It never searches a job board. When the page fetcher is off (`SCRAPLING_ENABLED`), the boards are not searched at all, because a browser agent keeps no request budget.

Postings older than the age limit are dropped, when one is set. It writes nothing to the database. The [batch and scheduler page](batch-scheduler.md) covers what happens next.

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
| The host of the source was refused, by any source | kind `waits`: not asked; the next poll is at the end of the stop, and nothing counts as a failure |
| Network error, HTTP 5xx or other 4xx, unexpected body, unknown adapter, any other exception | backoff, the source stays enabled |
| Owner pauses it (`backend/api/monitor.py#switch`) | disabled until resumed; resume clears the failure count |

Refusals are seen in `backend/scraping/sources/base.py#send_logged_out`, the other answers in `backend/scraping/sources/base.py#classify_response`. The LinkedIn adapter classifies its own statuses and never raises `auth`.

In the paced board search, a `backend/scraping/scrapling_fetcher.py#SiteBlocked` refusal stops every request to that site for the back-off time: no further search, no description, no browser agent. The source stays enabled and its searches stay in the plan. In the batch search, a failed browser agent raises, so health shows an error.

### Alerts

- **Source disabled:** `backend/monitor/notify.py#notify_text` posts a fixed text to ntfy, a push notification service, at `NTFY_URL`. The source name and the error stay in the log. Without the URL nothing is sent.
- **New match:** not sent by the poll. The shortlist sends it after a model says "apply" (see [matching and shortlist](matching-and-shortlist.md)). `backend/monitor/notify.py#notify_new_match` sends a `new_match` WebSocket frame and a push that names no job, employer or link.
- **Batch health:** `GET /api/queue/source-health` returns `healthy`, `degraded` (1 or 2 runs in a row without jobs or with an error) or `down` (3 or more). It is kept in memory (`backend/scraping/source_health.py#SourceHealthTracker`).

## Interfaces

- Monitor status, refetch, pause, resume and add a source: `backend/api/monitor.py#router`. Refetch clears ETags and due times so that full boards are read again.
- Site switches and custom sites: `backend/api/sites.py#toggle_site`, `backend/api/sites.py#add_custom_site`, `backend/api/sites.py#visit_custom_site`.
- Bulk import of company boards as monitor sources: `scripts/import_watchlist.py`.
- Default batch sources are seeded into an empty table by `backend/database.py#_seed_default_sources`.
- Calls out: matching (`backend/matching/matcher.py#load_matcher`), the browser module for LinkedIn pages ([browser](../browser.md)), the writing model and the browser-agent model in the batch search.

Routes are listed in [api-routes](../reference/generated/api-routes.md), columns in [db-tables](../reference/generated/db-tables.md).

## Rules

- Adapter requests carry no cookie and no authorization header. `backend/scraping/sources/base.py#send_logged_out`, `tests/test_source_contract.py#test_request_carries_no_cookie_or_auth_header`
- A challenge page is never parsed as jobs. `backend/scraping/sources/base.py#send_logged_out`
- The sources of one host take turns, and a refusal stops them all. `backend/scraping/sources/base.py#send_logged_out`, `tests/test_monitor_poller.py#test_boards_of_one_host_take_turns_and_a_refusal_stops_them_all`
- Found jobs come before every poll, except the first poll of a new source. `backend/monitor/poller.py#monitor_tick`, `tests/test_monitor_poller.py#test_found_jobs_come_before_every_poll_but_the_first_of_a_new_source`
- Jobs of another country than the one asked for are not stored, and no country is stored without proof. `backend/scraping/places.py#stamp`, `tests/test_search_plan.py#test_jobs_of_another_country_than_the_one_asked_for_are_not_stored`
- A title waits for the title gate before its posting is opened. `backend/scraping/readings.py#Readings.next`, `tests/test_search_plan.py#test_a_title_waits_for_the_title_gate_before_its_posting_is_opened`
- A new layout of a posting costs one question to the model, and a notice stops the site at once. `backend/scraping/chrome_reader.py#ChromePostings.read`, `tests/test_chrome_reader.py#test_a_new_layout_is_learnt_at_its_first_page_and_a_notice_stops_at_once`
- A board other than LinkedIn is read in the Chrome only where the owner named it for searches. `backend/scraping/chrome_reader.py#ChromePostings.allowed`, `tests/test_chrome_reader.py#test_another_board_is_read_only_where_the_owner_named_it_for_searches`
- A later visit to a learnt site asks no model. `backend/scraping/plan.py#PacedSearch.tick`, `tests/test_first_visit.py#test_from_a_home_page_to_a_map_that_later_visits_use_without_a_model`
- Another host is opened only after the owner's yes. `backend/scraping/first_visit.py#learn`, `tests/test_first_visit.py#test_another_site_is_visited_only_after_the_owner_agreed`
- Postings on another site are opened only after the owner's yes. `backend/scraping/readings.py#Readings.next`, `tests/test_first_visit.py#test_postings_on_another_site_wait_for_the_owner_too`
- A page of an added site reaches neither this computer, nor the home network, nor a second tab. `backend/scraping/plain_browser.py#visit`, `tests/test_first_visit.py#test_a_page_reaches_neither_this_computer_nor_a_second_tab`
- A first visit that is refused stops, counts once, and keeps what was learnt before. `backend/scraping/first_visit.py#learn`, `tests/test_first_visit.py#test_a_site_that_objects_is_left_alone_and_keeps_what_was_learnt`
- A first visit starts no other search and leaves level Off in force. `backend/scraping/plan.py#PacedSearch.first_visit`, `tests/test_first_visit.py#test_a_first_visit_starts_nothing_else`
- Enter is pressed only in a search form. `backend/scraping/plain_browser.py#visit`, `tests/test_first_visit.py#test_enter_is_pressed_only_in_a_form_that_is_a_search`
- A custom site that objects gets no second run. `backend/scraping/custom_sites.py#search_site`, `tests/test_custom_sites.py#test_a_site_that_objects_gets_no_second_run_and_is_left_alone`
- One malformed item never fails a poll. `backend/scraping/json_utils.py#ITEM_ERRORS`, `tests/test_source_contract.py#test_malformed_item_is_skipped_and_the_rest_kept`
- A failed poll rolls back as a whole and keeps stored jobs. `backend/monitor/poller.py#poll_source`, `tests/test_monitor_poller.py#test_db_error_mid_poll_rolls_back_then_recovers`
- Polls fetch in parallel and write one at a time. `backend/monitor/poller.py#_write_lock`, `tests/test_monitor_poller.py#test_tick_polls_fetch_together_but_write_one_at_a_time`
- The seeding poll marks nothing for an alert. `backend/monitor/poller.py#poll_source`, `tests/test_monitor_poller.py#test_first_poll_seeds_without_notifying`
- One posting on two sources is one job. `backend/scraping/deduplicator.py#dedup_key`, `tests/test_monitor_store.py#test_same_job_from_two_sources_is_one_row`
- One match per job. `backend/monitor/store.py#match_new`, `tests/test_monitor_store.py#test_match_new_never_creates_second_match`
- A source that is failing closes none of its own postings. `backend/monitor/shortlist.py#_save_detail`, `tests/test_shortlist.py#test_failing_source_closes_nothing`
- The LinkedIn reader is off unless both switches are on. `backend/monitor/poller.py#_read_linkedin_pages`, `tests/test_monitor_poller.py#test_linkedin_reader_needs_its_switch_and_the_site`
- Two requests to one site are never closer than the gap, also after a restart, from two callers at once, and for a search page followed by a posting page. `backend/scraping/budget.py#reserve`, `tests/test_budget.py#test_the_gap_holds_after_a_restart`, `tests/test_budget.py#test_two_requests_at_once_send_one`, `tests/test_budget.py#test_search_pages_and_posting_pages_share_the_gap`
- A refusal doubles the gap of the site, up to one hour, and accepted requests narrow it again step by step. `backend/scraping/budget.py#settle`, `tests/test_budget.py#test_a_refusal_doubles_the_gap_and_accepted_requests_narrow_it_again`, `tests/test_budget.py#test_the_widened_gap_is_at_most_an_hour_and_no_answer_changes_nothing`
- Where the owner allowed the signed-in reader, the signed-out requests of the site are search pages only. `backend/scraping/plan.py#PacedSearch.tick`, `tests/test_search_plan.py#test_postings_are_read_in_the_chrome_and_signed_out_requests_are_searches_only`
- A site that the owner did not allow is never opened in the Chrome. `backend/scraping/chrome_reader.py#ChromePostings.allowed`, `tests/test_search_plan.py#test_a_site_the_owner_did_not_allow_is_never_opened_in_the_chrome`
- No posting is opened in the Chrome while a form has it or was just left to the owner, and a read ends when a form starts. `backend/scraping/chrome_reader.py#ChromePostings.read`, `tests/test_search_plan.py#test_while_a_form_has_the_chrome_the_site_waits_and_is_not_read_signed_out`, `tests/test_chrome_reader.py#test_a_form_that_starts_during_a_read_gets_the_chrome_back`, `tests/test_chrome_reader.py#test_a_form_left_to_the_owner_a_moment_ago_keeps_the_chrome_theirs`
- A posting is opened on the main host, by its number. `backend/scraping/boards.py#posting_address`, `tests/test_chrome_reader.py#test_a_posting_stored_with_a_country_host_is_opened_where_the_session_is`
- Postings that are gone do not stop the reader; two pages in a row that it cannot read do. `tests/test_chrome_reader.py#test_postings_that_are_gone_do_not_stop_the_reader_and_unknown_pages_do`, `tests/test_search_plan.py#test_a_posting_that_is_gone_is_a_try_and_does_not_stop_the_reader`
- Reads without an answer pause the reader, and one posting is never opened again and again. `backend/scraping/chrome_reader.py#ChromePostings.read`, `tests/test_search_plan.py#test_reads_without_an_answer_pause_the_reader_and_never_loop_on_one_posting`
- A stop holds when the budget row cannot be written, and is written later. `tests/test_search_plan.py#test_a_stop_that_cannot_be_written_holds_is_shown_and_is_written_later`
- An objection found just before a form starts is not lost. `tests/test_chrome_reader.py#test_an_objection_found_just_before_a_form_starts_still_stops_the_reader`
- After an objection the older reader of the monitor opens nothing either. `backend/monitor/poller.py#_read_linkedin_pages`, `tests/test_monitor_poller.py#test_linkedin_reader_opens_nothing_for_a_day_after_the_site_objected`
- A read leaves no tab behind, also when it is stopped. `backend/browser/quiet.py#own_tab`, `tests/test_chrome_reader.py#test_the_posting_is_read_and_the_tab_is_closed`, `tests/test_chrome_reader.py#test_a_read_that_is_stopped_closes_its_tab`
- A search in the signed-in Chrome is never sent signed out instead, and a page that is not read is never "0 jobs". `backend/scraping/plan.py#PacedSearch._open_in_chrome`, `tests/test_search_plan.py#test_a_page_in_a_new_layout_is_an_error_and_never_zero_jobs`, `tests/test_search_plan.py#test_the_chrome_is_not_searched_outside_its_hours_or_when_it_is_not_switched_on`
- A sign-in or check page is an objection and is never loaded. `backend/browser/quiet.py#guard_documents`, `tests/test_chrome_reader.py#test_a_sign_in_or_check_page_is_an_objection_and_is_never_loaded`
- An objection stops the signed-in reads of the site for a day, and the owner sees it. `backend/scraping/chrome_reader.py#ChromePostings.read`, `tests/test_search_plan.py#test_an_objection_stops_the_signed_in_reads_for_a_day_and_the_owner_sees_it`, `tests/test_chrome_reader.py#test_an_objection_stops_the_reader_for_a_day`
- A Chrome that is closed or signed out opens no page and uses none of the day's reads. `tests/test_chrome_reader.py#test_a_chrome_that_is_signed_out_opens_no_page_and_uses_no_read`, `tests/test_search_plan.py#test_without_a_usable_chrome_the_site_waits_and_is_not_read_signed_out`
- A signed-in site is never downgraded to a signed-out request: when the Chrome is away, busy or stopped, the posting waits and nothing is fetched signed out. `backend/scraping/readings.py#Readings.read`, `tests/test_search_plan.py#test_without_a_usable_chrome_the_site_waits_and_is_not_read_signed_out`, `tests/test_search_plan.py#test_while_a_form_has_the_chrome_the_site_waits_and_is_not_read_signed_out`
- Discovery reading is throttled by the actionable demand the prepare queue can act on, not by `maybe` matches, and the undecided backlog has its own bounded cap. `backend/scraping/readings.py#demand`, `tests/test_search_plan.py#test_reading_stops_for_actionable_or_undecided_jobs_and_never_for_maybe`
- A site-level stop is durable: a later successful request does not clear it, and it survives a restart. `backend/scraping/budget.py#settle`, `tests/test_budget.py#test_an_objection_holds_for_a_day_against_a_late_answer_and_a_restart`
- Signed-in navigation is authorised by an explicit host, scheme and port, not the budget grouping: a look-alike host, an odd port or a cross-site redirect is refused. `backend/scraping/chrome_reader.py#_authorized`, `tests/test_chrome_reader.py#test_navigation_is_authorized_only_for_the_exact_https_host`, `tests/test_chrome_reader.py#test_a_look_alike_host_an_odd_port_or_a_cross_site_redirect_is_refused`
- The signed-in reads keep their own pace and daily number. `backend/scraping/budget.py#signed_in_key`, `tests/test_budget.py#test_signed_in_reads_have_their_own_gap_daily_count_and_one_day_stop`, `tests/test_search_plan.py#test_the_signed_in_reads_keep_their_own_pace_and_daily_number`
- The signed-in posting is read whole, without class names and without words of the interface. `backend/scraping/site_map.py#read_posting`, `tests/test_boards.py#test_the_signed_in_posting_is_read_whole_without_the_page_s_own_words`, `tests/test_boards.py#test_the_signed_in_posting_does_not_depend_on_class_names_or_on_the_language`
- A refusal stops the site for the back-off time, and no search is lost. `backend/scraping/budget.py#settle`, `tests/test_search_plan.py#test_a_refusal_stops_the_site_and_no_search_is_lost`
- A refused posting page slows no search, uses no try, and waits longer each time. `backend/scraping/plan.py#PacedSearch.tick`, `tests/test_search_plan.py#test_refused_posting_pages_slow_no_search_use_no_try_and_wait_longer_each_time`
- A sign-in page served with HTTP 200 is a refusal, not a search without jobs. `backend/scraping/boards.py#is_wall`, `tests/test_search_plan.py#test_a_sign_in_page_with_http_200_is_a_refusal_not_an_empty_search`
- A page that nobody could read counts as failed, not as done. `backend/scraping/plan.py#PacedSearch.status`, `tests/test_search_plan.py#test_a_page_nobody_could_read_is_failed_not_done`
- A site that keeps refusing is asked more and more rarely. `backend/scraping/budget.py#settle`, `tests/test_search_plan.py#test_a_site_that_keeps_refusing_is_asked_ever_more_rarely`
- Every keyword and place is reached, one request per gap. `backend/scraping/plan.py#PacedSearch.searches`, `tests/test_search_plan.py#test_every_keyword_and_place_is_reached_one_request_per_gap`
- A board is searched by the plan, never by the batch run or a browser agent, also when the page fetcher is off. `backend/scraping/boards.py#is_paced`, `tests/test_batch_runner.py#test_a_run_stores_the_jobs_and_makes_a_cv_from_the_owners_notes`
- A board page that the code recognises asks no model. `backend/scraping/scrapling_fetcher.py#ScraplingFetcher.read_listing`, `tests/test_boards.py#test_a_known_page_asks_no_model_and_an_unknown_one_asks_once`
- No test sends a request to a job site. `tests/conftest.py#_no_request_to_a_job_site`. The browser of the posting-reader tests resolves no host name, so the next page of a redirect, which no route sees, fails inside it: `tests/test_chrome_reader.py#test_a_page_that_no_route_answers_cannot_leave_this_browser`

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
| `SEARCH_REPEAT_HOURS` | hours before a finished board starts again by itself, from the level Find on; 0 means 24 once a level is saved |
| `ENRICH_DAILY_MAX` | posting pages asked for signed out per day |
| `CHROME_READ_GAP_SECONDS` | shortest and longest wait between two pages read in the signed-in Chrome |
| `CHROME_READ_DAILY` | posting and results pages read in the signed-in Chrome per site and day; 0 switches that reader off |
| `CHROME_SEARCH_SITES` | boards whose results pages are opened in the signed-in Chrome; empty: none |
| `jobpilot_scraper_headless` | whether the search browser agent shows a window |

## Tests

| Area | Files |
|---|---|
| Poller, store, alerts | `tests/test_monitor_poller.py`, `tests/test_monitor_store.py`, `tests/test_monitor_notify.py`, `tests/test_api_monitor.py`, `tests/test_awake.py` |
| Adapters | `tests/test_source_contract.py`, `tests/test_source_ats.py`, `tests/test_source_indeed.py`, `tests/test_source_linkedin_guest.py` |
| Details | `tests/test_posting_details.py`, `tests/test_linkedin_detail.py` |
| Budget, plan, board readers | `tests/test_budget.py`, `tests/test_search_plan.py`, `tests/test_boards.py`, with the local board server `tests/boards_server.py` |
| Site maps | `tests/test_site_map.py` |
| First visit, feeds, learnt sites in the plan | `tests/test_first_visit.py`, on an invented employer served from this computer |
| Reader of the signed-in Chrome | `tests/test_chrome_reader.py`, on the invented page `tests/fixtures/boards/linkedin_member_posting.html`, in a browser that resolves no host name |
| Batch search | `tests/test_custom_sites.py`, `tests/test_batch_runner.py`, `tests/test_page_reader.py`, `tests/test_source_health.py`, `tests/test_deduplicator.py` |

## Known limits

- The dedup key uses only the city part of the location. Two openings with the same company, title and city become one job.
- Sustained polling of the LinkedIn guest endpoint is not proven (`backend/scraping/sources/linkedin_guest.py`).
- SmartRecruiters reads only the first page of 100.
- The Lever and Ashby adapters use the board slug as the company name.
- The LinkedIn daily count is in memory and resets on restart.
- How the adapters and site readers behave on the live sites today is not established here; the tests use fakes. The LinkedIn card and posting readers were written from the class names of the public pages and tested on invented pages with the same structure. The first live run shows in the log whether a page was read in code or by the model.
- Signed out, only LinkedIn has code readers. The other boards are planned and paced the same way, and the writing model reads each of their search pages; their posting pages are not read. In the signed-in Chrome every board is read with maps.
- Indeed and Welcome to the Jungle have not been searched in the signed-in Chrome yet. Their first page will ask the model for a map. Glassdoor and Google Jobs have no sign-in switch, so they stay signed out.
- A learnt site has one results page per search: the pages after the first are not opened.
- A learnt site whose jobs only appear after scrolling or a click shows its first jobs only.
- A home page that leads to a sign-in page ends the first visit. The owner gives the address of the list instead, after the wait of the site.
- The first visits were tried on two real employer sites on 2027-01-01. One home page led to a search, its feed and 14 jobs with one model call. The other led to a sign-in page; its saved list page, served from this computer, gave 20 jobs and the address of the search. Later visits were tested on the invented employer only.
- A learnt address is not tried with a second keyword before it is saved. When it does not fit, the next search shows an error at the site.
- In an address that the owner gives with a place in it, the place is recognised by the name of the value, or as a country or a large city. A country that is a short code in the path (`/fr/en/`) is not noticed. A company named like a country limits the site for nothing, and the settings page then says so.
- An employer whose site answers over IPv6 only cannot be read.
- A search is learnt from a text box that answers to Enter and changes the address. Another search form leaves the site with its whole list.
- A closed posting is not recognised by the posting readers, signed out or signed in.
- The reader of the signed-in page was written from one saved page and tested on an invented page with the same structure. Whether it reads today's live page is not established. It recognises an application on the employer's site, and nothing else about how to apply.
- An "unusual activity" notice that is shown at the posting's address, in words, is recognised by the model only. Without a form model it stops the reader through the rule of two pages in a row without a description.
- A posting that leads to another page of the site counts towards that rule. Two such postings in a row stop the reader for a day, also when they only expired.
- While the day's number of reads in the Chrome is used, or between two reads, no posting page is asked for signed out.
- The widening of the gap is per site, not per kind of page. A refused posting page also slows the searches of that site.
- **What the request says about its client.** The fetch library sends its default Chrome signature (a Chrome user agent and Chrome client hints), as it did before this module. Only its forged search-engine referer is switched off (`stealthy_headers=False`). Whether the boards answer a client that names itself honestly is not established. This is an open decision: see [the open points](../work/paced-search-open-points.md).
- A refusal on one posting page stops the whole site for the back-off time, searches included.
- The daily counts follow the UTC day. A clock set forward by a day gives a second daily allowance.
- The dry-run preview covers the custom sites only.
- `POST /api/queue/{match_id}/enrich-description` fetches a posting signed out also for a site that the plan reads only in the signed-in Chrome (`backend/api/queue.py#enrich_job_description`).
- The older LinkedIn reader of the monitor stops at a sign-in or check page for that poll only. It records no stop and takes no budget grant, so the next poll with new cards opens LinkedIn again (`backend/monitor/linkedin_detail.py#read_jobs`). Keep `LINKEDIN_READER_ENABLED` off to avoid this.
- A refusal of a public interface does not stop the paced search of the same site, nor the other way round. Only a stop of the signed-in reads holds all of them (`backend/scraping/budget.py#waits`).
- A CAPTCHA or a refused page on a form pauses further forms on that host only. Searches and posting reads of the site go on (`backend/applier/prepare.py#note_blocked`). LinkedIn is the exception: its reads in the signed-in Chrome and its forms share one stop.
- The other open points of this module are in [the work note](../work/paced-search-open-points.md).

## Related

- [Matching and shortlist](matching-and-shortlist.md)
- [Batch search and scheduler](batch-scheduler.md)
- [Browser](../browser.md)
