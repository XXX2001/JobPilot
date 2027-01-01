# Matching and shortlist

**Audience:** whoever changes scoring, the skill list, the model prompt of the shortlist, or what personal data a model receives.

This page describes how a stored job gets a score and then a verdict. Read it before you change `backend/matching/`, `backend/monitor/shortlist.py` or `backend/api/shortlist.py`.

## What it is

Matching scores a posting from 0 to 100 against the skills of the owner's CV (curriculum vitae) and the search filters. It is deterministic: no model, no embeddings, no network. A posting known only by its title also gets a title rank, which orders the queue and the reading of descriptions. For the cards of a job board's own search, the [title gate](#the-title-gate) first judges the title. The shortlist then asks a language model to sort each `new` match into `apply`, `maybe` or `skip` against the criteria the owner states. The shortlist applies to nothing; the queue screen and autopilot use its answer.

## What lives where

| File | What it holds | The rule it keeps |
|---|---|---|
| `backend/matching/gazetteer.py` | the skill vocabulary and its lookup | whole tokens only, longest alias first |
| `backend/matching/data/skills.txt` | bundled skills, aliases, families | an edit changes the score basis |
| `backend/matching/data/countries.txt`, `backend/matching/data/cities.txt` | place names for the location filter | an unknown place is not proof of a wrong country |
| `backend/matching/job_skills.py` | skills a posting asks for, with a weight | negated mentions do not count |
| `backend/matching/scorer.py` | hard filters and the score | a filtered posting scores 0 |
| `backend/monitor/title_gate.py` | the judgement of bare titles of a board's own search | it only judges; a later change of criteria judges again |
| `backend/matching/prescore.py` | the title rank of a posting without a description | it orders; it never replaces the score and never removes a match |
| `backend/matching/matcher.py` | builds the matcher from CV, keywords and skill files | one `score_basis` per input set |
| `backend/matching/filters.py` | the filter values | |
| `backend/matching/cv_parser.py` | LaTeX to text, skills per CV section | |
| `backend/matching/fit_engine.py` | gap severity and whether to tailor the CV | used by the batch run only |
| `backend/monitor/shortlist.py` | profile text, model prompt, checks on the answer, retries | a verdict needs a quotation from the posting |
| `backend/api/shortlist.py` | criteria, owner labels, sample and report | |

## How it works

### The score

A **gazetteer** is a fixed list of known names. Here each line is one skill with its aliases. `backend/matching/gazetteer.py#Gazetteer` removes accents, splits text into tokens and looks up token groups. A `!` marks a case-sensitive alias. An `@family` line starts a group whose members give each other partial credit; a family ending in `!` gives none.

The vocabulary comes from these inputs, built by `backend/matching/matcher.py#load_matcher`:

- `skills.txt` in the data folder when present, else the bundled file (`backend/matching/matcher.py#skill_files`);
- `my_skills.txt` in the data folder; when it lists a skill, those skills replace the CV's;
- the search keywords: a keyword that contains no known skill becomes a skill of its own.

`backend/matching/scorer.py#score_job` then works in this order. A title with a French inclusive ending, such as "Technicien(ne)", is read as the plain form by the excluded keywords, the score and the title rank (`backend/matching/gazetteer.py#plain_title`).

1. **Hard filters** (`backend/matching/scorer.py#_reject_reason`): an excluded keyword in the title, an excluded company, remote-only without a remote marker, or a location outside the filter. A rejected posting scores 0.
2. **Posting skills:** `backend/matching/job_skills.py#extract_job_skills` gives each skill a weight by the section it is in: required 1.0, neutral 0.6, company blurb 0.4, nice-to-have 0.3. A marker in the sentence overrides the section. A skill in the title is required.
3. **Credit:** 1 for a skill on the CV or a search keyword that became a skill of its own, 0.5 for a skill of the same family as a CV skill, 0 otherwise.
4. **Coverage:** the weighted share that is covered, 0.65 for required skills and 0.35 for the rest, shrunk so that a posting naming few skills cannot score high.
5. **Title factor:** `100 × coverage × (0.4 + 0.6 × T)`, where T is 1 for a keyword or CV skill in the title, 0.6 otherwise. A non-technical title without a keyword gets `100 × coverage × 0.1`.

A posting with fewer than 80 characters of description, or fewer than 2 skills in it, is **provisional**: it scores 50 for a keyword in the title, 40 for a CV skill in the title, else 0. Without a CV, the skills named by the keywords stand in for it.

For the location filter, an entry that is only a country rejects only a job proven to be elsewhere. A job that cannot be placed passes with `location_unverified`. A city entry matches when the job's location names it. With only city entries, a job elsewhere is rejected, but a remote job or a job with no location passes. With both kinds of entry, a job in a listed country also passes.

A match stores `score_basis`, a hash of the scorer version, CV or skill file, keywords and vocabulary. `backend/monitor/poller.py#rescore_stale` rescores stale `new` matches at startup and after a settings, CV or skill save. It also matches unmatched jobs stored in the last 30 days: after every save, and at startup when a stored score was stale.

`backend/monitor/store.py#match_new` creates a match for a job that passes the hard filters and reaches the minimum score. For a job of a `browser` source (a board's own search) the minimum score does not apply: every job that passes the filters gets a match, also one that another source stored first without a match (`backend/scraping/plan.py#store_cards`).

### The title rank

A card from a job board has a title, a company and a place, and no description. Its score is then one of three flat values, so the matches of one search have no order among themselves. `backend/matching/prescore.py#title_rank` gives them one, from 0 to 100, without a model:

| What the title or the place says | Points |
|---|---|
| a whole search keyword | 50 |
| part of a keyword, or the skill a keyword names | up to 50, by the share of the keyword's words in the title |
| a skill of the CV | 12 each; 6 for a skill of the same family; at most 25 |
| a skill the CV does not have | minus 5 each, at most minus 10 |
| a place the owner searches in | 10 |
| a contract or a level the owner asked for | 8 |
| a contract or a level other than those the owner asked for | minus 20 |
| a non-technical title; a technician title when the owner refused those | minus 30 |

Two words count as the same when they share their first five letters, which covers plurals and the French and English forms. A criterion the owner did not give changes nothing.

The rank is stored in `job_matches.pre_score` when the match is created (`backend/scraping/plan.py#store_cards`) and refreshed when descriptions are chosen. It is used in two places:

- the queue lists matches of equal score by rank (`backend/api/queue.py#get_queue`) and shows the rank while the match is provisional;
- the paced board search reads the description of the best rank first, and never that of a title that already breaks a given criterion (`backend/matching/prescore.py#title_fails`). See [reading descriptions](job-discovery.md#reading-descriptions).

Once the description is stored, the match gets its real score and is no longer provisional.

### The fit assessment

When a base CV exists, the batch run calls `backend/matching/fit_engine.py#FitEngine.assess` for matches whose posting names at least 2 skills. It compares them with the CV's skills and the search keywords; it does not read `my_skills.txt`. Severity is 1 minus coverage. `cv_modification_sensitivity` (`conservative`, `balanced`, `aggressive`) sets the severity from which the CV is tailored. See [batch search and scheduler](batch-scheduler.md).

### The title gate

A board's own search has already filtered by keyword and place, and the keyword score of a bare title loses many jobs that fit. On one board it dropped 627 distinct jobs, of which a careful model would open between 119 and 204. So every such job gets a match, and `backend/monitor/title_gate.py#run` judges the titles instead. It runs at the start of each shortlist tick, so only once criteria are saved. It takes up to 80 bare cards per tick (`backend/monitor/title_gate.py#BATCH`), newest first.

1. The form model writes a short brief of what to look for, once, from the criteria, the wanted places, the search keywords and the CV text without contact details (`backend/monitor/title_gate.py#_brief`). It is saved as `data/title_brief.json` and written again only when one of these changes. Without `CAPTCHA_MODEL_URL` no brief is written.
2. The decision model at `CAPTCHA_MODEL_URL` reads that brief beside each title, company and place. It only **rejects** clear misfits, under 0.15 (`backend/monitor/title_gate.py#REJECT_BELOW`). Without the address or a brief, or when a call fails, it rejects nothing more.
3. The form model judges the rest in one call. When unsure it says open. A job that its answer leaves out counts as worth opening.

| Answer | Match | Then |
|---|---|---|
| worth opening | status `new`, triage `title_only`, `triage_model` `title:` and a hash of the whole search text | its posting is read before the others |
| not | status `skipped`, triage `skip`, the reason "The title does not fit your search." | it leaves the queue; judged again when the criteria, the places, the keywords or the CV change |

The gate does not touch a match that the owner or a poll changed meanwhile, nor one that the owner skipped, marked "want" or queued. A new match of a board search carries the bare mark `title:`, so its title is judged also when another source stored the job first. An approved match keeps its `criteria_hash`, which can hold the mark for an alert. A short posting that the shortlist reads later keeps the gate's mark (`backend/monitor/shortlist.py#_save_detail`).

The form models are those of the [shortlist](#which-model). Without a model nothing is lost: the matches stay as they are and the old path goes on. When every model fails, the gate waits 15 minutes (`backend/monitor/title_gate.py#RETRY_AFTER_S`). What the decision model already rejected stays rejected.

### The shortlist

`backend/monitor/shortlist.py#shortlist_tick` runs on the scheduler, also when the monitor is off. It does nothing until the owner has saved criteria: no posting is fetched and no model is asked. It also does nothing at the automation level Off, except after a search that the owner asked for since (`backend/applier/autopilot.py#asleep`). It judges up to 5 matches per tick.

1. It picks `new` matches that have no verdict, were judged under other criteria, or were `title_only` and now have text. Newest first.
2. It builds the profile text once (`backend/monitor/shortlist.py#_profile_text`).
3. It reads the posting from its public endpoint when one is known ([details readers](job-discovery.md#details-readers)). A closed posting becomes `closed` and no model is asked.
4. `backend/monitor/shortlist.py#_save_detail` stores the text and apply link and rescores. A posting still without text becomes `title_only`. The shortlist never skips it; only the [title gate](#the-title-gate) rejects a title. For a job board card, the paced board search reads the description later; step 1 then picks the match again.
5. `backend/monitor/shortlist.py#judge` asks a model and checks the answer.
6. `backend/monitor/shortlist.py#_save_verdict` writes the verdict, only if the posting did not change meanwhile.
7. It alerts when the match still awaits an alert, the verdict is `apply`, the hard filters pass and the match is less than 24 hours old.

```mermaid
flowchart TD
  pick[new match] --> detail[read posting]
  detail -->|closed| closed[triage closed]
  detail -->|no text| title[triage title_only]
  detail --> model[judge]
  model -->|no answer| retry[defer and retry]
  model --> checks[quotation and cause checks]
  checks --> verdict[apply, maybe or skip]
  verdict -->|fresh apply awaiting alert| alert[push and WebSocket]
```

The HTTP requests and model calls hold no database transaction.

### Which model

`backend/monitor/shortlist.py#_models` follows the form-model setting that the form driver also uses (`backend/applier/harness/form_config.py#load_form_config`):

| Mode | Models, in order |
|---|---|
| automatic | the local server, then the Claude command-line client |
| local | the local server |
| claude | the Claude command-line client |
| off (also a setting the owner has not confirmed) | the writing model, when one is available |

A local server is used only if its address passes the address check and it serves the configured model. The Claude client is used only if the `claude` program is installed. In automatic mode an unusable local address leaves Claude.

### What is sent

The prompt of `judge` holds:

- the fixed instructions;
- the criteria the owner gave (`contracts`, `levels`, `technician_ok`, `regions`, `salary_floor`) and the names of those not given;
- the profile text;
- the job title, location, country, salary and description, cleaned by `backend/security/sanitizer.py#sanitize_for_prompt`, cut to 20 000 characters and wrapped as untrusted data (`backend/security/sanitizer.py#wrap_untrusted`).

The profile text comes from the base CV, else `my_skills.txt`, followed by the search keywords. Before it is sent, `_profile_text` removes:

- the LaTeX preamble and comments, and the heading before the first section (when the rest is longer);
- the profile's name (also its parts, with and without accents), e-mail, phone, location and LinkedIn address;
- other e-mail addresses, including "at" spellings, and web links;
- full dates, street addresses, postcodes with town, and phone numbers. Year ranges stay.

The CV part is cut to 6 000 characters. This is pattern matching, so unusual wording can still pass. The posting and the criteria are sent as they are, apart from the cleaning above.

### Checks on the answer

The answer must have exactly `quote`, `missing`, `reason`, `skip_because` and `decision`, with the right types. Then:

| Condition | Result |
|---|---|
| the quotation is under 12 characters or not in the posting | `maybe` |
| `skip` with cause `none` | `maybe` |
| `skip` for the profile, technician title, `technician_ok` not given | `maybe` |
| `skip` for `salary_floor`, no amount in the posting | `maybe` |
| `apply` with missing requirements | `maybe` |

`technician_ok` set to yes is not offered as a skip cause.

### When a model does not answer

An invalid answer or a failed call moves to the next model. A match without an answer is retried after 120 seconds, doubling up to 1 hour. If every failure was a call failure, the rest of the tick is dropped. After an hour of failures over at least 3 ticks, one alert is pushed; in local mode it says what to do. A posting whose detail fetch keeps failing is judged on its stored text at the third try, when that text has at least 80 characters. A shorter one stays without a verdict and is tried again.

### Criteria, labels and the report

A **criteria hash** (`backend/monitor/shortlist.py#criteria_hash`) identifies the criteria a verdict was made under. When the owner changes them, matches are judged again, without a new alert. `PUT /api/shortlist/criteria` also stores `confirmed_at`, which the hash ignores.

The owner can label a match `want` or `reject`. `backend/api/shortlist.py#get_report` counts wanted jobs that were skipped. Once at least 15 wanted jobs are labelled and none was skipped, `skips_may_hide` is true and the queue screen puts skipped jobs in its hidden group (`frontend/src/lib/utils/prepare.ts#shortlist`).

## Interfaces

- Offered: `load_matcher`, `JobMatcher.explain` for the monitor and the batch run; the `triage` fields on each match for `GET /api/queue`, the Today screen (`backend/api/today.py#get_today`) and autopilot (`backend/applier/autopilot.py#_wanted`), which takes only `apply` verdicts under the current criteria.
- Routes: `backend/api/shortlist.py#router`, listed in [api-routes](../reference/generated/api-routes.md). Columns: [db-tables](../reference/generated/db-tables.md).
- Called: the details readers, the model clients, `backend/monitor/notify.py#notify_new_match`, `backend/monitor/awake.py#stay_awake`.

## Rules

- Scoring uses no model and no network. `backend/matching/scorer.py#score_job`
- A hard filter rejects; it never only lowers the score. `backend/matching/scorer.py#score_job`, `tests/test_scorer.py#test_wrong_city_is_filtered_not_downscored`
- Nothing is judged before the owner saves criteria, with or without the monitor. `backend/monitor/shortlist.py#shortlist_tick`, `tests/test_shortlist.py#test_nothing_is_judged_before_criteria_are_saved`
- The title rank needs no model and a criterion that was not given changes nothing. `backend/matching/prescore.py#title_rank`, `tests/test_prescore.py#test_a_criterion_that_was_not_given_changes_nothing`
- A description read later is scored and then judged. `backend/scraping/plan.py#PacedSearch._read_posting`, `tests/test_search_plan.py#test_descriptions_are_read_best_rank_first_then_scored_and_judged`
- A card without a description gets a title-only score. `backend/matching/scorer.py#PROVISIONAL_MIN_CHARS`, `tests/test_scorer.py#test_description_less_card_gets_provisional_title_score`
- Bump `backend/matching/scorer.py#SCORER_VERSION` when a scoring rule or the location data changes. `tests/test_rescore.py#test_startup_rescores_matches_stored_by_an_older_scorer`
- The shortlist never skips a title-only posting. `backend/monitor/shortlist.py#_save_detail`, `tests/test_shortlist.py#test_title_only_is_never_skipped`
- A quotation not in the posting turns the answer into `maybe`. `backend/monitor/shortlist.py#judge`, `tests/test_shortlist.py#test_invented_quote_becomes_maybe`
- A criterion that was not given never causes a skip. `tests/test_shortlist.py#test_missing_criterion_never_skips`
- Posting text cannot change the answer schema. `tests/test_shortlist.py#test_posting_text_cannot_change_the_schema`
- Contact details are removed from the profile. `backend/monitor/shortlist.py#_profile_text`, `tests/test_shortlist.py#test_profile_removes_personal_data`
- The shortlist logs no CV line. `tests/test_shortlist.py#test_cv_lines_never_reach_the_log`
- The writing-model key never goes to a local form server. `backend/applier/harness/form_config.py#form_models`, `tests/test_shortlist.py#test_local_key_is_not_cloud_key`
- A criteria change judges again without a second alert. `tests/test_shortlist.py#test_criteria_change_rejudges_newest_first_without_alerting`

## Settings

Values and defaults are in [config-vars](../reference/generated/config-vars.md). Search keywords, filters, minimum score, criteria and CV sensitivity are stored in the database, not in the environment.

| Name | Effect |
|---|---|
| `jobpilot_data_dir` | where the CV templates and skill files are |
| `SHORTLIST_TICK_SECONDS` | how often the shortlist runs |
| `FORM_MODEL_API_KEY` | key for the local model server |
| `captcha_model_url` | the decision model of the [title gate](#the-title-gate); empty: the form model judges every title |
| `LLM_PROVIDER` | the writing model used when the form model is off |

## Tests

`tests/test_scorer.py`, `tests/test_gazetteer.py`, `tests/test_job_skills.py`, `tests/test_matcher.py`, `tests/test_skill_files.py`, `tests/test_rescore.py`, `tests/test_fit_engine.py`, `tests/test_fit_integration.py`, `tests/test_cv_parser.py`, `tests/test_shortlist.py`, `tests/test_prescore.py`. The shortlist tests use fake models.

## Known limits

- The vocabulary bounds what counts: a skill that is neither listed nor a keyword is invisible.
- Section headers, negation and remote markers are phrase lists in English and French.
- The Today page lists titles that the gate rejected under its skipped jobs: it shows every match since the last visit, whatever its status (`backend/api/today.py#get_today`).
- The average score of the analytics counts every match, also those with score 0 that the title gate made (`backend/api/analytics.py`).
- At startup, unmatched jobs are scored only when a stored score was stale. When no `new` match was stale, for example because all were handled, jobs without a match stay so until the next CV or settings save (`backend/monitor/poller.py#rescore_stale`). Jobs stored more than 30 days ago are not scored again.
- US states and Canadian provinces are the only subdivisions the location filter knows.
- The salary floor of the search settings does not enter the score.
- Contact removal is pattern matching.
- How often each model's verdicts agree with the owner is not established.
- The contract and level words of the title rank are a fixed list in French, English and German.

## Related

- [Job discovery](job-discovery.md)
- [Batch search and scheduler](batch-scheduler.md)
- [Applying](../applying.md)
