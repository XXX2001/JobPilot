# Decisions of 2026-12-31 and 2027-01-01 — a daily loop that keeps going

What changed and why, for pull requests #44 and #46 to #52. The form check of #45 has its own page: [2026-12-31](decisions-2026-12-31.md). How it works now: [a day from start to end](architecture/README.md#a-day-from-start-to-end).

**Who decided.** Only the first table holds decisions of the owner. Everything in the second table was chosen by an AI while building. Do not quote it as the owner's.

## Decided by the owner

The exact words stay with the owner. "Not recorded" means that no reason of the owner is written down; the text after it is what the change says.

| Decision | Reason | State in the code |
|---|---|---|
| Search results are read in the same signed-in Chrome as postings and forms. The owner accepts that LinkedIn may restrict the account | Search in the same place where postings are read and forms are filled | Built, off by default (`CHROME_SEARCH_SITES`), LinkedIn, France and Greece ([search](architecture/job-discovery.md#searching-in-the-signed-in-chrome)). Reading of live pages tried on 2027-01-01 ([status](status.md#verified-live)) |
| This withdraws "Discovery is always logged out" (D7 of [2026-11-14](decisions-2026-11-14.md)), which an AI had written | The same | The signed-out searches still run for other boards and places |
| One general search algorithm with saved site maps | After the first visit the way into a site is saved, which saves tokens; adding a site becomes easy | Built (`backend/scraping/site_map.py`), used by the signed-in search only |
| A stable loop: search, then send | Not recorded. The change: the daily loop stopped too easily | Built (#47) |
| One clear automation level | Not recorded. The change: one setting says how far JobPilot goes by itself | Built (#48): Off, Find, Prepare, Send |
| The models are Claude Sonnet and the small decision model. Muse is for coding only | The decision model does well when it gets the context it needs | A setting, not a code rule: in automatic mode a local form server is still asked before Claude when one is set ([which model](architecture/matching-and-shortlist.md#which-model)) |
| An inferred answer is allowed after a second agent has criticized it. It is then saved | Later answers must agree with earlier ones | Built ([inferred answers](applying.md#inferred-answers)). The second look is a separate call to the same model, and code checks the proof |
| JobPilot applies to every job the decision model recommends, and nothing waits for the owner | In their words: "I'm not very strict about choosing. Nothing should wait for me" | Built ([nothing waits](architecture/prepare-queue-and-autopilot.md#nothing-waits-for-the-owner)). What no paper shows is a no; private matters and the right to work are never made up |
| Fewer automated tests, more live trials | Bugs are found faster | A way of working; no code |
| Nothing that is already built is removed | Not recorded | The five screens keep every old address |

## Decided by the AI

| Decision | Why | Where |
|---|---|---|
| Reading of postings is throttled by what autopilot can act on, not by "maybe" jobs | A "maybe" backlog stopped the daily sends | `backend/scraping/plan.py#reading_is_throttled` |
| A stop after an objection of a signed-in site is stored and survives a restart; a later success does not clear it | It was cleared by the next accepted request | `backend/scraping/budget.py#settle` |
| The search plan never reads a signed-in site signed out as a fallback (the owner's one-posting request still does, see [job discovery](architecture/job-discovery.md#known-limits)) | A signed-out request is not what the owner allowed | `backend/scraping/plan.py#PacedSearch._read_posting` |
| A phone box is also known by the dialling code it shows, and the country is set before the number | A number could go under another country's code | `backend/applier/harness/phone.py` |
| Every job of a board's own search is kept, whatever its score; models judge the titles | The keyword score of a bare title dropped most jobs | [title gate](architecture/matching-and-shortlist.md#the-title-gate) |
| The decision model may only reject, under 0.15, with a short brief that the form model writes once | Measured on 160 real titles: none of 80 good ones lost, 34 of 80 wrong ones rejected. A keyword list or the whole CV made it reject good jobs | `backend/monitor/title_gate.py#REJECT_BELOW` |
| A failed form is tried once more only when nothing was sent and nobody pressed a key or the mouse in it | The owner may have sent it by hand | [one retry](architecture/prepare-queue-and-autopilot.md#one-retry) |
| The daily limit counts sent and possibly sent forms and is checked again at the click; 30 starts a day at most for autopilot's picks | Waiting forms stopped the day | [daily limit](architecture/prepare-queue-and-autopilot.md#daily-limit-and-attempts) |
| The form model gets up to 40,000 characters of page text | A clause below 6,000 characters was never judged | `backend/applier/harness/snapshot.py#PAGE_TEXT_LIMIT` |
| Levels: going up to Prepare or Send needs a confirmation, Find does not; Prepare opens no new site account for a job it picked | A search sends nothing in the owner's name | [autopilot](architecture/prepare-queue-and-autopilot.md#what-autopilot-adds) |
| The signed-in search starts once a day at a time drawn between 8h and 15h, none after 20h; nothing is clicked or scrolled; only places with a known code | All 25 cards were on the page without a scroll. The bare word "France" searched another country | [search](architecture/job-discovery.md#searching-in-the-signed-in-chrome) |
| One automated try at a reCAPTCHA v2, only as the last thing before the send; the page is watched until the click so that nothing is sent twice | The widget's script may send the form by itself | [captcha](architecture/captcha.md), `backend/applier/harness/agent.py#SendWatch` |
| Five screens and four settings groups | Fewer places to look | [frontend](architecture/frontend.md) |
| The wait for a finished reading of the CAPTCHA widget removes the finished tasks itself | The wait could loop for ever and freeze the whole app | `backend/applier/recaptcha_inpage/widget.py` |
| 2027-01-02: a second look by the form model at the words that hold a complete form; only "harmless" lets an item pass | 95 of 100 recommended advertisements held a word of the lists. Each new site brought another false alarm, and no application was sent. Before this, code alone decided | `backend/applier/harness/second_look.py` |
| 2027-01-02: one try per repair for a form that a repaired fault held, up to 10 | The limit of two tries kept repaired forms out of the queue | `backend/applier/autopilot.py#REPAIR_TRIES` |

A lesson from the row on the CAPTCHA widget: the tests replace the solver, so a change of the solver needs a live trial on a public demo page.
