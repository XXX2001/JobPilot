# Paced board search: open points

What the first version of the [paced board search](../architecture/job-discovery.md#the-paced-board-search) leaves open, after one review on 2026-12-28. The shipped behaviour is on the module page; this note lists what needs a decision, what is not established and what is not built.

## Needs the owner's decision

- **What the request says about its client.** `backend/scraping/scrapling_fetcher.py#ScraplingFetcher.fetch_page` calls the fetch library with `stealthy_headers=False`, which removes the forged search-engine referer. The library still sends its default Chrome signature: a Chrome user agent on macOS and Chrome client hints. A probe against a local server showed these headers; the TLS signature was not looked at. This was already so before the paced search, and the code says it in a comment. It does not agree with the rule "no browser signature that is not ours". The honest alternative is to switch the library's impersonation off and name the client. Whether LinkedIn then answers at all is not established, and it cannot be tried without real requests. Until the owner decides, the call is unchanged.
- **The manual description request.** `POST /api/queue/{match_id}/enrich-description` goes through the request budget, but it reads a posting whose title breaks a criterion and ignores `ENRICH_DAILY_MAX`, because the owner asks for that posting. Say if it should follow the two rules too.

## Not established

- **The LinkedIn readers on real pages.** No sample page could be fetched: the site refused for the whole session. `backend/scraping/boards.py#read_cards` and `backend/scraping/boards.py#read_posting` were written from the class names of the public pages and tested on invented pages. The first live run shows in the log, per page, "read in code" or a warning that the model reads it.
- **A sign-in page with HTTP 200.** `backend/scraping/boards.py#is_wall` treats a page as a refusal only when it asks to sign in, the reader finds nothing, and the page holds no posting link (search) or no `JobPosting` data (posting). Whether LinkedIn serves such a page, and whether a real page always holds these signs, is not established.
- **Whether a site refuses posting pages while it accepts search pages.** The code handles it; it was measured only that both kinds share one limit.
- **Two processes on one database.** Tested by removing the shared in-process lock, not with two real processes.
- **A database that stays locked** longer than the busy timeout while an answer is recorded: the refusal would be lost and the search counted as a failed fetch. Not probed.
- **Enrichment on a database that already holds many described matches.** Reading stops while three times the daily application limit of described `new` matches wait, whatever their source. A database that already holds that many reads no posting until the owner handles some.
- **The local model on a large real page.** It read a small LinkedIn-like page with other class names correctly (6 s). On a page without posting links it returned an empty list, which now counts as a failed search, not as "no job".

## Not built

- **A CV in advance for matches of the board search.** The batch run produces CVs for its own matches. A board match gets its description later, and no CV until the application is prepared.
- **Code readers for the other boards.** Indeed, Google Jobs, Welcome to the Jungle and Glassdoor are planned and paced; the writing model reads each of their search pages, and their posting pages are not read.
- **A closed posting.** The posting reader does not recognise "no longer accepting applications", and a 404 page goes to the model.
- **A separate budget per kind of page.** A refused posting page stops the whole site for the back-off time, searches included. After that the searches go first.
- **The daily allowance on the clock that cannot be set.** A wall clock set forward by a day gives a second allowance; the gap and the silence after a refusal are not affected.
- **A lower bound on `BOARD_GAP_SECONDS`.** `0,0` is accepted (the tests use it). The back-off has a floor in code.
- **The dry-run preview** covers the custom sites only.
- **Title words.** `backend/matching/prescore.py#title_fails` uses fixed word lists in French, English and German. A wrong "fails" keeps a posting without description; the manual request above still reads it.
