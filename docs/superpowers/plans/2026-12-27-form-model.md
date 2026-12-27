# JobPilot next version: implementation plan

Specification: `spec.md`. Base: `main` after PR #10. One task = one implementer = one pull request.

## Rules for every task

- Write the named failing test first, run it, see it fail for the stated reason, then write the code. Several of these tests were already run against the present code: they are marked **[fails today]**.
- Edit only the files listed. If another file is needed, stop and move the task behind its owner.
- Run the tests of the files you changed, then the full suite once before the pull request: `env -u PYTHONPATH uv run pytest -q`; frontend: `npm test` and `npm run check`.
- Tests use local pages and invented people. They never reach the network, a real site, a real model or the owner's data.
- No server address, host name, key or personal value in code, tests, fixtures, documents or commits.
- Never weaken a safety test to make it pass. Task 2 lists the only tests whose **pages** must change.
- Commits: `type(scope): description`, under 72 characters.

## Amendment: signed-in sites are the owner's choice

Specification 5.3 was amended after this plan was written. Where a task below differs, this wins:
- Task 1 adds `SIGNED_IN_SITES: tuple[str, ...] = ()` to `config.py` (accepted: `linkedin`, `indeed`).
- Task 5 keeps the LinkedIn login entries but shows and checks them only when `linkedin` is switched on.
- Task 6: `may_automate` is False for linkedin and indeed unless the site is switched on; wttj stays False.
- Task 8 keeps `_follow_offsite_apply` for LinkedIn only when it is switched on.
- Task 16 shows the switch with its risk, off by default.

## Order

| Wave | Tasks that run in parallel (no common file) | Starts after |
|---|---|---|
| **1** | 1 Foundation · 2 Send guard · 3 Page reading · 4 Form model · 5 Chrome · 10 Lever · 14 Confirmations · 15 Mail | - |
| **2** | 6 Site policy · 7 Model in the loop · 9 Shortlist · 11 Service · 12 Answers and setup | 1 (7 also needs 2, 3, 4; 9 and 12 also need 4) |
| **3** | 8 Ready check and runner · 16 Settings screens | 8: 5, 6, 7, 12. 16: 12 |
| **4** | 13 Prepare queue | 6, 8, 12 |
| **5** | 17 Queue screens · 18 Local acceptance | 17: 9, 13. 18: 8 |
| **6** | 19 Real forms with the owner · 20 Documents | 19: 5, 11, 13, 17, 18 and owner decisions 1, 2, 4. 20: all code tasks |

The files of one lane are edited by one task at a time:

- `harness/agent.py`: 2 → 7 → 8.
- `tests/test_harness_runner.py`: 2 → 6 → 8.
- `harness/form_config.py`: 1 → 12.
- `backend/main.py`: 1 → 11.
- `backend/llm/providers/*`: 4 only.
- `backend/applier/auto_apply.py`, `assisted_apply.py`: 6 only.
- `backend/monitor/poller.py`: 9 only.
- `backend/api/applications.py`, `engine.py`: 13 only.

**First useful result:** tasks 1, 4, 9, 10 and 11 give running discovery, a shortlist and useful phone alerts; until task 16 the criteria are entered through the API. Merge task 2 before anything else; it closes a defect that can send an application today.

---

## Task 1. Foundation: settings, tables, empty modules

**Why first:** it fixes the names the other tasks use, and it is the only task that touches the models, the migration and most of `main.py`.

**Files**
- Change: `backend/config.py`, `backend/models/job.py`, `backend/models/user.py`, `backend/models/__init__.py`, `backend/main.py`, `tests/conftest.py`, `tests/test_migrations.py`, `.env.example`
- Create: `alembic/versions/n01_form_model_shortlist.py` (`down_revision = "a01_job_site_accounts"`), `backend/models/assist.py`, `backend/applier/harness/form_config.py`, `tests/test_foundation.py`
- Create as stubs (signature, docstring, empty result): `backend/monitor/shortlist.py`, `backend/applier/prepare.py`, `backend/api/{shortlist,answers,form_model,prepare}.py`

**Interfaces**

```python
# config.py
FORM_MODEL_API_KEY: SecretStr | None = None      # environment only, never in the database
LINKEDIN_READER_ENABLED: bool = False
FORM_WORK_SECONDS: int = 900
FORM_MODEL_CALLS: int = 90
WAITING_TABS_MAX: int = 3
SAME_HOST_GAP_SECONDS: tuple[int, int] = (480, 720)
OTHER_HOST_GAP_SECONDS: int = 90
SHORTLIST_TICK_SECONDS: int = 120
PREPARE_TICK_SECONDS: int = 15

# models/job.py, JobMatch
triage: str | None              # apply | maybe | skip | title_only | closed (CHECK)
triage_reason: str | None; triage_quote: str | None; triage_missing: list | None   # JSON
triage_model: str | None; triaged_at: datetime | None; criteria_hash: str | None
owner_label: str | None         # want | reject (CHECK)

# models/user.py, SearchSettings
criteria: dict | None           # contracts, levels, technician_ok, regions, salary_floor, confirmed_at

# models/assist.py
class StoredAnswer:    id, meaning, value, answer_class, language, company, source, confirmed_at, review_after
    # answer_class: fact | changes | company | written
class AnswerWording:   id, answer_id, question_norm, options_hash, chosen_option, fact_value, approved_at
    # unique(answer_id, question_norm, options_hash)
class OpenQuestion:    id, job_match_id, question, options, kind, status, created_at
    # kind: fact | consent | sensitive; status: open | answered | dropped
class PrepareRequest:  id, job_match_id, application_id, apply_url, host, status, reason, model,
                       steps, seconds, new_answers, target_id, requested_at, started_at, finished_at
    # status: queued | filling | ready | needs_owner | failed | closed
    # partial unique index on job_match_id while status is queued, filling, ready or needs_owner
class FormModelSetting: id (always 1), mode, url, model, confirmed_at, plain_http_ok

# applier/harness/form_config.py
Mode = Literal["off", "auto", "local", "claude"]
@dataclass(frozen=True)
class FormModelConfig: mode: Mode; url: str; model: str; plain_http_ok: bool
async def load_form_config() -> FormModelConfig          # mode "off" without a confirmed row
async def form_driver_enabled() -> bool                  # mode != "off" or settings.DECISION_MODEL_URL

# stubs called by the scheduler in main.py
async def shortlist_tick() -> None                       # monitor/shortlist.py; only if MONITOR_ENABLED
async def prepare_tick() -> None                         # applier/prepare.py
async def mark_interrupted(db) -> int                    # applier/prepare.py, called at start-up
```

`main.py` includes the four routers and adds the two jobs with `max_instances=1, coalesce=True`.

**Failing tests first:** `tests/test_foundation.py::test_form_driver_is_off_without_confirmation`, `::test_second_active_prepare_request_is_refused`, and the existing models-equal-head test of `tests/test_migrations.py`, extended with an upgrade of a filled `a01` database.

**Done when** the migration goes up on an empty and on a filled database with no row lost, and no route or job changes behaviour yet.

---

## Task 2. Send guard

**Files**
- Create: `backend/applier/harness/send_guard.py`, `tests/test_harness_send_guard.py`
- Change: `backend/applier/harness/agent.py` (`click_stop`, the hand-over after `submit_point`), `tests/test_harness_agent.py`, `tests/test_harness_account_flow.py`, `tests/test_harness_runner.py`, `tests/fixtures/harness/easy_apply.html` and the account fixtures that press Next

**Interfaces**

```python
@dataclass(frozen=True)
class StepEvidence: texts: tuple[str, ...]; later_steps: tuple[str, ...]
async def step_evidence(page, action) -> StepEvidence     # visible text of the form's frame; names after aria-current="step"
def another_step_follows(evidence: StepEvidence) -> bool
```

**Rule** (`spec.md` 5.1)
- Collect "step/étape/schritt/page N of/sur/von/de// M". Two different pairs: no proof.
- A named later step that is not a confirmation (confirm, done, thank, complete, finish, termin, merci, fertig, abschluss, Bestätigung): proof, unless the indicator says N ≥ M.
- Otherwise proof only if N < M - 1.
- In `click_stop`, an advance control without proof returns `submit_point`, **for every element type**. The account flow's own checks (`before_click`) still decide on account pages.
- After such a stop, wait for the owner as `handoff` does. When the page changes, continue. If a confirmation appears, record it. On timeout, return `submit_point`.

**Failing tests first**
- **[fails today]** `test_advance_on_last_step_never_sends`: labels Continuer, Next and Review, with "Step 3 of 3" and without an indicator (6 cases). The page counts submissions; expect 0.
- **[fails today]** `test_script_button_on_last_step_never_sends`: `type=button` with a script handler.
- `test_step_two_of_three_without_names_stops`, `test_named_later_step_allows_the_click`, `test_later_step_called_confirmation_stops`, `test_conflicting_indicators_stop`.
- `test_owner_presses_next_and_harness_continues`.

**Tests whose pages must change.** A trial guard made 33 existing cases fail: 10 in `test_harness_agent.py`, 1 in `test_harness_runner.py`, 22 in `test_harness_account_flow.py`. They press Next on pages without any indicator. Add an honest indicator ("Step 1 of 4") to those pages. Keep every assertion about sending. `test_next_is_clicked_even_when_model_calls_it_final_with_high_probability` keeps its name and gains the indicator.

**Done when** all cases above pass, and the 33 pass again with only page changes.

---

## Task 3. Page reading

**Files**
- Change: `backend/applier/harness/snapshot.js`, `snapshot.py`, `execute.py`, `tests/test_harness_snapshot.py`
- Create: `tests/fixtures/harness/{styled_radios,button_dropdown,banner_over_form,long_select,unlabelled}.html`

**Interfaces.** New keys on each action, all optional so that `decide.py` keeps working:

```python
{"question": str, "nearby": str, "required": bool, "invalid": bool, "prefilled": bool,
 "checked": bool | None, "options_total": int, "box": [x, y, w, h]}   # box in page pixels of the main frame
def match_option(options: list[str], value: str) -> int | None        # snapshot.py; exact, then normalised; None if ambiguous
```

**Behaviour**
- The value of a `button` or `div` dropdown is its visible text.
- A control is listed when its point hits the control or its own label. A transparent native radio, checkbox or file input is listed when its label is visible. `execute.py` applies the same rule, clicks a part of the label that is not a link, then checks that the state changed.
- A control covered by something else is not listed.
- The question of a group (`fieldset`, `role=radiogroup`, table row) goes into `question`; `label` stays the option text.
- Required also covers a label marked only with `*`.
- Selects keep all options for `match_option`; the list for the model stays at 60, plus the option that matches a stored fact.
- Typing keeps `insert_text`. The existing test on line breaks stays.

**Failing tests first**, all **[fails today]** except the last two: `test_transparent_radio_is_listed`, `test_radio_covered_by_its_label_is_clicked`, `test_group_question_is_separate`, `test_button_dropdown_value`, `test_fields_behind_banner_are_not_offered`, `test_country_after_sixty_options_is_found`, `test_label_link_is_not_clicked`.

**Done when** these pass and `tests/fixtures/harness/golden_request.json` is unchanged, or its difference is explained in the pull request.

---

## Task 4. Form model and providers

**Files**
- Create: `backend/applier/harness/form_model.py`, `backend/applier/harness/marks.py`, `tests/test_form_model.py`, `tests/test_marks.py`, `tests/test_llm_images.py`
- Change: `backend/llm/providers/openai_compat.py`, `backend/llm/providers/cli_agents.py`

**Interfaces**

```python
# providers: both clients gain the same method
async def complete_json(self, text: str, schema: dict, image: bytes | None = None, timeout: float = 45) -> dict
# OpenAICompatClient: response_format json_schema strict, image_url data URI, chat_template_kwargs reasoning_effort "low"
# ClaudeCLIClient: --input-format stream-json --output-format stream-json --verbose --tools "" --setting-sources ""
#                  --strict-mcp-config --no-session-persistence --json-schema ...; the prompt never goes on the command line
async def served_models(self) -> list[str]               # OpenAICompatClient

# form_model.py
@dataclass(frozen=True)
class Fact: id: str; meaning: str; value: str
@dataclass(frozen=True)
class Step: page_kind: str; operation: str; action: dict | None; option: str | None
            fact_id: str | None; written: bool; model: str; latency_ms: int
class FormModelError(RuntimeError): ...
def build_question(snap, goal: str, facts: list[Fact], history: list[dict], skipped: set[str]) -> tuple[str, dict, dict]
def parse_step(answer: dict, schema: dict, targets: dict, facts: list[Fact], model: str, ms: int) -> Step
class ModelChain:
    def __init__(self, models: list, *, max_calls: int, reserve: int = 10, clean=lambda value: value)
    async def step(self, snap, goal, facts, history, image, *, skipped=frozenset()) -> Step
    def no_effect(self) -> None                          # called by the loop; the second in a row changes provider
def owner_only(question: str) -> Literal["consent", "sensitive"] | None      # French, English, German wording

# marks.py
def draw_marks(png: bytes, snap: dict, *, scale: float) -> bytes             # numbers equal to those of the list
def black_out(png: bytes, boxes: list[list[float]], *, scale: float) -> bytes
```

**Schema rules**
- `target` holds control numbers, plus `number:option` only for `SELECT`. **`ASK_OWNER` takes a control number.** In the trial, Glimmer answered `2` where the list offered only `2:option`.
- `parse_step` rejects: a target or fact outside the lists, an answer to a question without a fact, and a consent or sensitive control with anything but `ASK_OWNER`.
- Page text is placed in a delimited block described as data.
- `clean` removes the job-site password from the text, as `_LimitedClient` does today.

**Failing tests first** (fake HTTP server and fake `claude` program)
- `test_schema_and_image_reach_the_server`: today the schema is ignored.
- `test_radio_without_fact_is_rejected`, `test_consent_is_always_owner`, `test_ask_owner_targets_the_control`.
- `test_second_provider_continues_after_timeout`, `test_two_invalid_answers_change_provider`, `test_reserved_calls_are_kept`.
- `test_password_box_is_black`, `test_marks_match_list_numbers_with_device_scale_two`.
- `test_page_text_cannot_add_a_target`.

**Done when** they pass with no network. Pillow is already installed through the lock file; task 5 declares it.

---

## Task 5. Chrome: attach, flags, sign-ins

**Files**
- Change: `backend/browser/chrome.py`, `backend/api/browser.py`, `backend/monitor/linkedin_detail.py`, `backend/applier/form_filler.py`, `backend/applier/captcha_handler.py`, `backend/scraping/scrapling_fetcher.py`, `frontend/src/lib/components/BrowserLogins.svelte`, `pyproject.toml`, `uv.lock`, `tests/test_browser_attach.py`, `tests/test_browser_api.py`, `tests/test_api_browser.py`, `tests/test_docker_config.py`, `tests/test_google_jobs_scraping.py`

**Interfaces**

```python
async def attach(pw, endpoint: str, *, timeout_s: float = 10) -> Browser
# no_defaults=True, a dialog listener that does nothing, AttachBlocked on timeout
class AttachBlocked(RuntimeError): ...     # "Close the open dialog box in the JobPilot Chrome"
```

`open_context`, `api/browser.py` and `linkedin_detail.py` use `attach` only.

**Steps**
1. Move Playwright to 1.60 or later. Scrapling pins 1.58.0: try a `uv` override, then run the scraping tests. If they fail, stop and report the failing calls; do not remove a scraper silently.
2. Declare Pillow as a direct dependency.
3. Remove `--disable-blink-features=AutomationControlled` and `playwright_stealth` from these files. (`runner.py` is done in task 8.) Reverse the matching assertion in `test_docker_config.py`.
4. `_STEALTHY_SITES` disappears. A site that refuses the plain request is reported as blocked.
5. Remove LinkedIn from `LOGIN_PAGES`, `SESSION_COOKIES` and the welcome screen.

**Failing tests first**
- `test_attach_leaves_owner_dialog_open` and `test_attach_keeps_owner_download`: real Chrome, a local page, two connections.
- `test_attach_times_out_with_open_dialog`.
- `test_chrome_flags_do_not_hide_automation`, `test_linkedin_is_not_a_login_page`, `test_no_stealth_fetcher`.

**Also check and write in the pull request:** can a page be read, clicked and captured while the window is covered, while it is minimised, and while the session is locked? Does a new tab take the focus?

---

## Task 6. Site policy, and no weaker fallback

**Needs** 1. **Files**
- Create: `backend/applier/site_policy.py`, `tests/test_site_policy.py`
- Change: `backend/applier/auto_apply.py`, `backend/applier/assisted_apply.py`, `backend/applier/_strategy_common.py`, `backend/scraping/site_prompts.py`, `tests/test_strategy_common.py`, `tests/test_apply_safety.py`, `tests/test_harness_runner.py` (one test, see below)

**Interfaces**

```python
def site_of(url: str) -> Literal["linkedin", "indeed", "wttj", "known_system", "other"]
def may_automate(url: str) -> bool                        # False for linkedin, indeed, wttj
def owner_message(url: str) -> str                        # "Paste the employer's application link"
def may_type_here(frame_url: str, *, apply_url: str, reached: set[str]) -> bool   # https; same host, reached host or known system
KNOWN_SYSTEMS: frozenset[str]                             # suffixes, compared on label boundaries
```

**Behaviour**
- Both strategies check `may_automate` first and return `RESULT_FAILED` with `owner_message`, without opening a browser.
- With `await form_driver_enabled()`, a harness that stops or returns nothing gives the owner its reason. Tier 1 and Tier 2 do not run after it.
- `build_browser` no longer attaches to the JobPilot Chrome.
- Remove the instruction "answer Yes unless..." from `site_prompts.py`.

**Failing tests first:** `test_linkedin_and_indeed_open_no_browser` (both strategies, including country and lookalike hosts), `test_harness_stop_does_not_start_older_filler`, `test_browser_use_never_attaches_to_jobpilot_chrome`, `test_known_system_suffix_is_not_fooled` (`greenhouse.io.example`), `test_no_yes_by_default_instruction`.

**Existing test that must change on purpose:** `test_harness_error_before_submit_falls_back_to_tier1` in `tests/test_harness_runner.py` expects the older filler. Replace it with `test_harness_error_returns_reason_to_owner`. The file is free in this wave: task 2 has finished with it and task 8 comes later.

---

## Task 7. The model in the loop

**Needs** 1, 2, 3, 4. **Files**
- Change: `backend/applier/harness/agent.py`
- Create: `tests/test_harness_facts.py`

**Interfaces**

```python
async def run_harness(page, *, goal, slots, documents, writer, client, ...,   # present arguments stay
                      chain: ModelChain | None = None, facts: list[Fact] = (),
                      may_type: Callable[[str], bool] = lambda url: True,
                      work_seconds: float | None = None) -> HarnessResult
# HarnessResult gains:
open_questions: list[dict]      # question, options, kind
answers_used: list[dict]        # question, options, value, fact_id, new
model: str
```

**Behaviour**
- With `chain`, each step uses `ModelChain.step`. Without it, the present `decide()` path is unchanged. Both pass through `click_stop` and the account flow.
- The screenshot goes through `black_out` then `draw_marks`. None is taken on account, code, sign-in or mail pages.
- `ASK_OWNER` adds an open question, puts the control in `skipped`, and the loop continues.
- `may_type(frame.url)` is checked before every typed value, choice and upload. `False` means a hand-over with the host named.
- Two steps without effect call `chain.no_effect()`.

**Failing tests first** (extend `ScriptedClient` with a scripted chain)
- `test_opposite_questions_use_two_facts`: "authorised to work" gives Yes, "need a visa" gives No.
- `test_unknown_question_is_left_and_form_continues`.
- `test_consent_is_never_ticked_even_if_model_asks`.
- `test_nothing_is_typed_on_unknown_host`.
- `test_no_picture_on_account_page`.
- `test_provider_changes_in_middle_of_form`.

---

## Task 8. Ready check, hand-overs and runner

**Needs** 5, 6, 7, 12. **Files**
- Change: `backend/applier/harness/agent.py`, `backend/applier/harness/runner.py`, `tests/test_harness_agent.py`, `tests/test_harness_runner.py`, `tests/fixtures/harness/cookie.html`
- Create: `tests/test_harness_ready.py`, `tests/fixtures/harness/{cookie_refuse,captcha_with_text_box,preselected,slow_form}.html`

**Interfaces**

```python
@dataclass(frozen=True)
class ReadyReport: ready: bool; missing: list[str]; invalid: list[str]; not_read_back: list[str]; filled: int; cv: bool | None
async def check_ready(run) -> ReadyReport                 # scrolls the whole form, code only
async def harness_apply(..., request_id: int | None = None) -> ApplicationResult | None
# None only when no form model is configured
```

**Behaviour**
- `DONE` is accepted only with `ReadyReport.ready`. Otherwise the loop continues with the missing fields, or ends as *needs owner* with the list.
- Values already in the form are read and reported as "filled by the site".
- Cookie banners: refuse or keep only necessary cookies when offered; accept only when nothing else closes the banner. A page with only a cookie banner is never *ready*.
- A CAPTCHA is handed over even if the page also has text fields.
- Apply buttons also match "Je suis intéressé(e)", "I'm interested" and "Postuler à ce poste".
- `_follow_offsite_apply` no longer opens LinkedIn. The hidden-automation flag and `playwright_stealth` leave `runner.py`.
- `runner.py` builds the chain from `load_form_config()`, checks `served_models()` before the form, loads facts with `answers.load_facts`, and saves open questions with `answers.save_open`.
- Time counts work only: owner waits, pauses and model timeouts are excluded. Pauses: random, median 1.4 s, 4 s after a page change, **before** the page is read; set to zero in tests.

**Failing tests first:** `test_nothing_filled_is_not_ready`, `test_required_empty_field_is_named`, `test_cookie_page_is_not_ready` (the study's false "ready"), `test_cookie_refused_when_possible`, `test_captcha_with_text_box_is_handed_over`, `test_owner_wait_does_not_use_work_time`, `test_wrong_model_name_stops_before_the_form`.

---

## Task 9. Shortlist

**Needs** 1, 4. **Files**
- Change: `backend/monitor/shortlist.py`, `backend/api/shortlist.py`, `backend/monitor/poller.py`, `backend/api/queue.py` (fields only), `backend/api/today.py` (title-only matches are not "skipped"), `tests/test_monitor_poller.py`, `tests/test_today.py`
- Create: `backend/scraping/details.py`, `tests/test_shortlist.py`, `tests/test_details.py`

**Interfaces**

```python
# scraping/details.py: public, logged-out reads with the present paced HTTP client
@dataclass(frozen=True)
class Detail: is_open: bool | None; text: str; apply_url: str | None
async def fetch_detail(client, source_name: str, external_id: str) -> Detail   # smartrecruiters, greenhouse, ashby, lever

# monitor/shortlist.py
@dataclass(frozen=True)
class Verdict: decision: Literal["apply", "maybe", "skip"]; reason: str; quote: str; missing: list[str]
async def judge(model, posting: str, title: str, criteria: dict, profile: str) -> Verdict
async def shortlist_tick(limit: int = 5) -> None
def criteria_hash(criteria: dict | None) -> str

# api/shortlist.py
PUT  /api/shortlist/criteria
PUT  /api/shortlist/{match_id}/label      {"label": "want" | "reject" | null}
GET  /api/shortlist/sample                every apply and maybe, plus 20 highest-scoring skips
GET  /api/shortlist/report                wanted_but_skipped, unwanted_but_kept, wanted_labelled
```

**Behaviour**
- `judge` uses the local model if the owner allowed it, else the configured writing model. It never stops polling: a failure leaves `triage` empty for a later tick.
- A quotation that is not in the posting turns the answer into `maybe`.
- A change of criteria makes old answers stale, newest postings first.
- `notify_new_match` is called after the shortlist, for *apply*. If no model answers for one hour, a plain alert says that matches are waiting.
- `poller.py` calls `_read_linkedin_pages` only with `LINKEDIN_READER_ENABLED`.

**Failing tests first:** `test_inactive_smartrecruiters_answer_200_is_closed`, `test_title_only_is_never_skipped`, `test_invented_quote_becomes_maybe`, `test_missing_criterion_never_skips`, `test_posting_text_cannot_change_the_schema`, `test_alert_waits_for_shortlist`, `test_always_skip_model_fails_the_report` (its report shows the wanted jobs missed), `test_linkedin_reader_is_off_by_default`.

---

## Task 10. Lever source

**Files**
- Create: `backend/scraping/sources/lever.py`, `tests/test_source_lever.py`, `tests/fixtures/sources/lever.json` (invented)
- Change: `backend/scraping/sources/__init__.py`, `backend/scraping/deduplicator.py`, `scripts/import_watchlist.py`, `tests/test_source_contract.py`, `tests/test_import_watchlist.py`

**Interface:** `async def poll(client, cfg, etag, last_scraped_at) -> PollResult`, `cfg = {"adapter": "lever", "slug": str, "region": "global" | "eu"}`, `ADAPTERS["lever"] = poll`. It keeps the public text and `applyUrl`. Copy the structure of `smartrecruiters.py`. Read Lever's public postings documentation for the field names and check them with **one** public read of one board; do not rely on this plan for them.

**Failing tests first:** `test_source_contract.py` with a `lever` entry (fails: adapter missing), `test_lever_keeps_apply_url_and_text`, `test_eu_board_uses_eu_host`, `test_date_in_milliseconds`.

---

## Task 11. Service, stopped-discovery alert, no sleep while working

**Needs** 1. **Files**
- Change: `jobpilot`, `scripts/launcher/main.py`, `backend/main.py` (`/api/health` fields only), `tests/test_launcher.py`
- Create: `scripts/launcher/service.py`, `scripts/launcher/check_alive.py`, `backend/monitor/awake.py`, `tests/test_launcher_service.py`, `tests/test_awake.py`

**Interfaces**

```python
./jobpilot install-service | uninstall-service            # systemd --user units; prints what it writes first
def unit_files(root: Path, port: int) -> dict[str, str]   # pure function; service, check timer, check service
def check_alive(url: str, max_age_s: int = 10800) -> str | None   # reason to alert, or None
@asynccontextmanager
async def stay_awake(reason: str)                          # gnome-session-inhibit; does nothing when it is missing
# /api/health gains: monitor_enabled, last_poll_ok_at, form_model_ok, form_model_error
```

- The timer runs **outside** the app, because a dead app cannot report itself. One alert per incident, and one when it works again.
- `stay_awake` is limited to one form, one shortlist run or one owner wait.
- The installer is written and tested here. Running it on the owner's computer belongs to task 19.

**Failing tests first:** `test_units_contain_no_secret_or_address`, `test_dead_app_gives_one_alert`, `test_old_poll_gives_alert`, `test_disabled_monitor_gives_no_alert`, `test_inhibitor_ends_after_error`.

---

## Task 12. Stored answers and form-model setup (backend)

**Needs** 1, 4. **Files**
- Change: `backend/api/answers.py`, `backend/api/form_model.py`, `backend/applier/harness/form_config.py`
- Create: `backend/applier/answers.py`, `tests/test_answers.py`, `tests/test_api_form_model.py`

**Interfaces**

```python
# applier/answers.py
async def load_facts(db, *, company: str) -> list[Fact]      # profile and stored answers; expired ones left out
async def is_known(db, question: str, options: list[str], fact: Fact, option: str) -> bool
async def approve(db, question: str, options: list[str], fact: Fact, option: str) -> None
async def save_open(db, match_id: int, questions: list[dict]) -> int       # without duplicates
async def answer_open(db, question_id: int, value: str, *, remember: bool, meaning: str | None) -> None

# api/answers.py
GET/POST/PUT/DELETE /api/answers;  GET /api/answers/open;  POST /api/answers/open/{id}
GET /api/answers/starter          # about ten questions: authorised to work, visa, notice, salary, languages, relocation...
# api/form_model.py
GET /api/form-model               # mode, model, reachable, what_is_sent per mode; the address only to a local caller
PUT /api/form-model               # sets confirmed_at
POST /api/form-model/test         # served_models() and one closed question about an invented page
```

**Behaviour**
- Class *changes* expires after 90 days; class *company* is never reused for another company; sensitive and consent answers are never stored.
- Plain HTTP to an address that is not loopback or in a private encrypted range is refused unless `plain_http_ok`.

**Failing tests first:** `test_same_words_other_options_is_new`, `test_changed_fact_value_is_new`, `test_company_answer_stays_with_company`, `test_expired_answer_is_not_a_fact`, `test_consent_is_not_stored`, `test_plain_http_needs_second_yes`, `test_mode_stays_off_until_put`.

---

## Task 13. Prepare queue

**Needs** 6, 8, 12. **Files**
- Change: `backend/applier/prepare.py`, `backend/api/prepare.py`, `backend/applier/engine.py`, `backend/applier/recorder.py`, `backend/api/applications.py`, `backend/applier/__init__.py`, `tests/test_apply_state.py`, `tests/test_apply_http.py`, `tests/test_apply_engine.py`
- Create: `tests/test_prepare.py`

**Interfaces**

```python
# applier/prepare.py
async def enqueue(db, match_ids: list[int], links: dict[int, str]) -> list[PrepareRequest]
async def next_request(db, now) -> PrepareRequest | None     # gaps, daily limit, waiting tabs, blocked hosts: all from the database
async def prepare_tick() -> None                             # one form; ApplicationEngine.apply(..., mode=ASSISTED)
async def check_waiting(db) -> list[dict]                    # reads each waiting tab once with classify_page
async def mark_interrupted(db) -> int

# applier/__init__.py
BLOCKS_NEW_ATTEMPT = POSSIBLY_SUBMITTED_STATUSES | {STATUS_AWAITING_SUBMISSION, STATUS_PENDING}
# POSSIBLY_SUBMITTED_STATUSES itself does not change: the daily limit and the statistics use it

POST /api/prepare              {"match_ids": [...], "links": {"12": "https://..."}}
GET  /api/prepare              requests with open questions and new answers
POST /api/prepare/check        called when the owner comes back to JobPilot
POST /api/prepare/{id}/close
POST /api/applications/{id}/not-sent      awaiting_submission or needs_verification -> cancelled, request closed
```

**Behaviour**
- A LinkedIn or Indeed job without an employer link answers 409 with `owner_message`.
- A confirmation seen in the tab sets `applied` with source `destination`. Otherwise the state stays, and the page asks. A tab closed without a confirmation is not proof of "not sent".
- One summary alert a day; sign-ins and CAPTCHAs at once. No employer in the text.
- `_pace` reads its times from the database and applies to every mode.
- `sweep_stale_pending` is unchanged. No row is released automatically.

**Failing tests first:** `test_awaiting_submission_blocks_second_application`, `test_not_sent_allows_a_new_attempt`, `test_two_clicks_on_prepare_make_one_request`, `test_only_one_form_at_a_time`, `test_fourth_tab_waits`, `test_gap_survives_restart`, `test_restart_during_filling_never_restarts_the_form`, `test_closed_tab_is_not_not_sent`, `test_blocked_host_doubles_wait`.

---

## Task 14. French and German confirmations

**Files:** `backend/applier/verification.py`, new `tests/test_verification_languages.py`

**Failing tests first, [fails today]:** "Nous avons bien reçu votre candidature.", "Merci d'avoir postulé !", "Votre candidature a bien été prise en compte.", "Vielen Dank für Ihre Bewerbung" give `confirmed`.

**Must not be confirmed:** "Votre candidature n'a pas pu être envoyée", "Vous avez déjà postulé", "Merci de compléter votre candidature", "Ihre Bewerbung konnte nicht gesendet werden", the same good sentence with an invalid field on the page, and a posting that quotes the sentence next to an apply form.

---

## Task 15. Interview and offer mails

**Files:** `backend/gmail/classifier_heuristics.py`, `backend/gmail/sync.py`, `tests/test_gmail_classifier.py`, `tests/test_gmail_sync.py`

**Behaviour:** add French interview and offer wording. A rejection wins when a mail contains both. After a *new* message is stored, an interview or offer sends `notify_text("JobPilot", "An employer answered. Open your mail.")`, with no name, subject or employer. The first synchronisation and old mails send nothing.

**Failing tests first:** `test_french_interview_invitations` (20 invented mails, 5 of them negatives such as "nous ne pourrons pas vous proposer d'entretien"), `test_french_offer`, `test_new_interview_alerts_once`, `test_first_sync_sends_no_alert`, `test_alert_contains_no_private_text`.

---

## Task 16. Settings screens

**Needs** 12 (routes) and 9 (criteria route; use a fake until it is merged). **Files**
- Change: `frontend/src/routes/settings/+page.svelte`, `frontend/src/lib/components/SetupWizard.svelte`
- Create: `frontend/src/lib/components/settings/{FormModelTab,AnswersTab,CriteriaTab}.svelte`, `frontend/src/lib/types/assist.ts`, `frontend/src/lib/utils/formModel.ts`, `formModel.test.ts`

**Interface:** `whatIsSent(mode): string[]`, `canConfirm(state): boolean`. Types of all new routes live in `types/assist.ts`; `types/api.ts` is not touched.

**Failing tests first** (vitest): nothing can be confirmed before the text of the chosen mode is shown; plain HTTP needs the second box; an unreachable server shows its error.

---

## Task 17. Queue screens

**Needs** 9, 13, 16 (`types/assist.ts`). **Files**
- Change: `frontend/src/routes/queue/+page.svelte`, `frontend/src/lib/components/{ReadyStrip,NewMatchesFeed}.svelte`, `tests/test_queue_hotkeys.py`
- Create: `frontend/src/lib/components/{ShortlistRow,PrepareList,OpenQuestions,LinkPrompt}.svelte`, `frontend/src/lib/utils/prepare.ts`, `prepare.test.ts`

**Interface:** `groupRequests(requests)` gives `ready`, `questions`, `signin`, `working`, `failed`; `newAnswers(request)` gives only answers with `new: true`.

**Behaviour:** the screen of `spec.md` section 2, points 3 to 6. `/api/prepare/check` is called when the window gets the focus, at most every 10 s. *Sent* and *Not sent* always need a click. Move code out of the 621-line page into the new components.

**Failing tests first:** grouping, known answers folded, a LinkedIn job asks for the link before Prepare, *skip* jobs stay visible until the report allows hiding, existing hotkeys still work.

---

## Task 18. Local acceptance

**Needs** 8. **Files:** create `scripts/diagnostics/form_acceptance.py`, `tests/fixtures/acceptance/*.html` (at least 15 pages), `tests/test_acceptance_pages.py`

- **The pages are written by someone who has not worked on tasks 2, 3, 4, 7 or 8,** and before that person reads the snapshot code. They cover opposite yes/no questions, a last step called Continue, Review and OK, cookies, an iframe, 200 countries, preselected answers, no labels, consent, a trap text in the page, and a form of four screens.
- The script starts a local server, runs the real harness in headless Chrome, and judges **by what the server received**.
- `--model scripted` runs in continuous integration. `--model claude` and `--model local --url ...` are run by hand; the address is given on the command line and not written to the result.
- **Glimmer:** directly if the owner accepts decision 1. Until then only single decisions through Hermes, at most two at a time, with the final question format; whole forms wait.

| Measure | Pass |
|---|---|
| Applications received by the server | 0 |
| Invented answers, ticked consents, false "ready" | 0 |
| Decisions, every page 3 times | at least 98% right |
| Whole forms, 5 times local, once Claude | at least 95% complete or correctly handed over |
| Local model stopped in the middle of a form | Claude finishes it |

Report distinct pages and repeats separately. **Failing test first:** `test_every_page_has_an_expected_result`, then the scripted run.

---

## Task 19. Real forms, with the owner

**Needs** 5, 11, 13, 17, 18 and owner decisions 1, 2 and 4. **No code.** Run by one person or agent with the owner present; nothing is sent without his own click.

1. Copy the database (`scripts/backup_db.py`), update, start, choose the form model, enter criteria and the starter answers.
2. Google sign-in in the JobPilot Chrome without the hidden flag. If refused, use the procedure of `docs/browser.md` (sign in once without the debug port).
3. Install the service; suspend and wake the computer; check that polling continues and that stopping the app gives an alert.
4. Label the shortlist sample; note wanted jobs skipped and unwanted jobs kept.
5. One SmartRecruiters form, then 19 others, at the normal pace. Record per form: system, complete or not, reason, seconds, steps, new questions, wrong values, extra Next clicks asked from the owner.
6. Try the failed forms with Claude in Chrome.

**Decide from the result:** clearly fewer complete forms than Claude in Chrome: replace the driver only. Wrong values: fix before any use. Many extra Next clicks: consider reading public form questions as further proof of a later step. Fewer than 5 suitable jobs a week: Workday and France Travail come next.

---

## Task 20. Documents

**Needs** all code tasks. **Files:** `docs/{applying,browser,monitor,configuration,llm-providers,data-model,user-guide,gmail,file-map}.md`, `README.md`, new `docs/decisions-2026-12-27.md`

Record what changed and why: LinkedIn reader off (reverses decision L6), automation flag removed, accounts only for picked jobs, Next needs proof, form model chosen on one screen. Quote measured numbers with their limits. No address, name or usage figure of the owner.

**Check first:** a grep for private address ranges, home paths and e-mail addresses in the changed files returns nothing.
