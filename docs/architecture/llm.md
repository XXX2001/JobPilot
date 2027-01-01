# Language models

**Audience:** anyone who adds a model call, changes a provider, or wants to know which model receives what.

This page says which model setting each task uses, how the clients behave and where the prompts are. Read it before you change `backend/llm/` or add a call to a model.

## What it is

JobPilot uses large language models (LLMs) in separate roles, each with its own setting. The folder `backend/llm/` holds the provider clients for the writing model and the factory for the writing and browser models. The form model, the decision endpoint and the image decision model are built elsewhere but reuse these clients or their own small one. Job scoring uses no model; it runs on a skill list in `backend/matching/`.

## What lives where

| File | What it holds | Rule it must keep |
|---|---|---|
| `backend/llm/base.py` | The client protocol and three error types | Adapters raise only the neutral errors |
| `backend/llm/factory.py` | `make_llm_client`, `make_browser_llm` | Import an adapter only when it is chosen |
| `backend/llm/chain.py` | `WritingChain`: several models as one writing client | The first that answers writes; a model that failed on this form is not asked again |
| `backend/llm/providers/openai_compat.py` | Any OpenAI-compatible server | Form errors name no address and no data |
| `backend/llm/providers/anthropic_client.py` | Anthropic Messages API | Text in, text out |
| `backend/llm/providers/cli_agents.py` | The `claude` and `codex` programs | No tools for Claude, read-only for Codex, prompt on stdin |
| `backend/llm/usage.py` | The record of model calls and its totals | Numbers and labels only: no prompt, no answer |
| `backend/llm/prompts.py` | CV, job analysis and letter prompts | Fixed text first, per-job text last |
| `backend/llm/job_analyzer.py`, `backend/llm/cv_modifier.py`, `backend/llm/cv_editor.py` | The three writing tasks | See [documents.md](documents.md) |
| `backend/llm/job_context.py`, `backend/llm/validators.py` | Typed model answers | Invalid answers fail validation |
| `backend/applier/harness/form_config.py` | The confirmed form model | Unconfirmed means off |

A protocol here is a typed list of methods; any class with those methods fits. `backend/llm/base.py#LLMClient` asks for `generate_text` and `generate_json`.

## How it works

### Which task uses which model

| Role | Chosen by | Built by | Used for |
|---|---|---|---|
| Writing | `LLM_PROVIDER` | `backend/llm/factory.py#make_llm_client` | CV and letter, CV import, job page extraction, description enrichment, older form filler, open form answers without a form model, shortlist while the form model is off, connection test |
| Browser agent | `BROWSER_LLM_PROVIDER` | `backend/llm/factory.py#make_browser_llm` | The browser-use library: custom sites, the fallback for search sites, and the older apply fallback |
| Form model | Settings page, stored in the database | `backend/applier/harness/form_config.py#form_models` | Each step of the form driver, open answers on forms, the CV adapted for a form, the shortlist, the title gate, site maps |
| Decision endpoint | `DECISION_MODEL_URL` | `backend/applier/harness/decide.py#SystemOneClient` | The older action-selection endpoint of the form driver |
| Image decision model | `captcha_model_url` | `backend/applier/recaptcha_inpage/decisions.py#decide` | The in-page [CAPTCHA](captcha.md) solver, and the [title gate](matching-and-shortlist.md#the-title-gate), which rejects clear misfits with it |

**Writing model.** `backend/config.py#Settings.resolve_llm_provider` turns `auto` into the first of: the `claude` program, the `codex` program, an OpenAI-compatible configuration, an Anthropic key, else `none`. With `none` the app still starts, and generation fails with "no writing model".

**Form model.** It has four modes: `off`, `local`, `claude`, `auto`. A row without a confirmation time counts as `off` (`backend/applier/harness/form_config.py#load_form_config`). `auto` is the local server, then Claude. The local address must pass `backend/applier/harness/form_config.py#address_problem`, and redirects are not followed. The Claude entry is always the model `sonnet`. The behaviour of the driver is in [applying.md](../applying.md).

**Shortlist, title gate, site maps.** `backend/monitor/shortlist.py#_models` gives the confirmed form model to all three. With the form model `off`, it gives the writing model, through `backend/monitor/shortlist.py#_WriterJSON` unless that is the Claude program.

**Writing for a form.** With a form model, the open answers and the adapted CV of a form are written by the form models in their order (`backend/llm/chain.py#WritingChain`, `backend/applier/tailor.py#_writing_pipeline`). Without one, the writing model writes them.

**Decision model.** The driver runs when the form mode is not `off` or `DECISION_MODEL_URL` is set (`backend/applier/harness/form_config.py#form_driver_enabled`). A configured form model takes the place of the endpoint.

### One writing call

One writing call, for a letter:

1. At startup `backend/main.py#lifespan` builds one writing client and passes it to the CV, letter and scraping objects. A change of provider needs a restart.
2. `backend/llm/cv_editor.py#CVEditor.edit_letter` fills a prompt. Posting text passes `backend/security/sanitizer.py#sanitize_for_prompt`.
3. It calls `generate_json` with the Pydantic type `backend/llm/validators.py#LetterEdit`.
4. The adapter returns text. `backend/llm/base.py#parse_json_response` removes code fences and parses it.
5. A parse or type failure raises `LLMJSONError`, a 429 from an HTTP adapter raises `LLMRateLimitError`, other failures raise `LLMCallFailed`. The command-line clients report a rate limit as `LLMCallFailed`.

The letter pipeline catches these errors and keeps the base paragraph ([documents.md](documents.md)). Errors that reach a route become HTTP answers in `backend/main.py`: invalid answer 500, rate limit 429, call failure 502.

### The adapters

- `backend/llm/providers/openai_compat.py#OpenAICompatClient`: default model `gpt-4o-mini`. `generate_json` sends the JSON schema as the answer format. A server that refuses that format is asked for a plain JSON object instead, and is not asked for a schema again. A bad answer is asked for once more without any format. A missing key is replaced by a placeholder for local servers.
- `backend/llm/providers/anthropic_client.py#AnthropicClient`: default model `claude-haiku-4-5-20251001`, at most 4096 output tokens. It asks for JSON with a system instruction and does not retry a bad answer.
- `backend/llm/providers/cli_agents.py#ClaudeCLIClient` and `backend/llm/providers/cli_agents.py#CodexCLIClient`: run the owner's signed-in command-line program as a subprocess. Claude runs with no tools, no setting sources and no session persistence. Its form and shortlist calls run in a temporary folder; its text calls run in the server's working folder. Codex runs read-only in a temporary folder, without the user's configuration and with browser features disabled. `ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `LLM_API_KEY`, `BROWSER_LLM_API_KEY` and `PYTHONPATH` are removed from the child environment (`backend/llm/providers/cli_agents.py#_run_cli`).

Claude is called with a short system prompt of JobPilot (`backend/llm/providers/cli_agents.py#CLAUDE_SYSTEM`) in place of the system prompt of the coding assistant, and with the prompt cache off (`backend/llm/providers/cli_agents.py#_CLAUDE_ENV`). A form step gives its fixed instructions as that system prompt (`backend/applier/harness/form_model.py#ModelChain.step`); the local server gets them at the head of its one message, as before. The reasons and the measurements are in [decisions of 2026-12-29](../decisions-2026-12-29.md).

`complete_json` is a second, stricter method used for forms and the shortlist, on the local server and Claude clients: one request, a JSON schema, an optional screenshot, no retry. A lock per provider lets one such request run at a time (`backend/llm/providers/cli_agents.py#one_at_a_time`). Waiting for the lock is not part of the time limit.

### Timeouts and limits

| Call | Limit | Where |
|---|---|---|
| Writing call | `LLM_TIMEOUT_SECONDS`; SDK retries are not changed by the code | adapters |
| Command-line program | Same value; the whole process group is killed | `backend/llm/providers/cli_agents.py#_run_cli` |
| Form step | 45 s per request; 120 s for the last model of the chain | `backend/applier/harness/form_model.py#ModelChain.step` |
| Calls per form | `FORM_MODEL_CALLS`, a few reserved for the end | `backend/applier/harness/form_model.py#ModelChain` |
| Shortlist judgement | 90 s | `backend/monitor/shortlist.py#JUDGE_TIMEOUT_S` |
| Title gate and site map | 60 s for the brief, 120 s for a batch of titles or a site map | `backend/monitor/title_gate.py#run`, `backend/scraping/plan.py#_ask_for_map` |
| Decision endpoint | 30 s; three tries on 429, 503, 529 | `backend/applier/harness/decide.py#SystemOneClient.post` |
| Connection test in Settings | 45 s | `backend/api/settings.py#_probe_generation` |
| Browser agent apply run | `APPLY_TIER2_TIMEOUT_SECONDS`, `APPLY_TIER2_MAX_STEPS` | the apply strategies |

The form chain changes to the next model after a call failure, after two invalid answers, or after two steps without effect. A model that failed is not asked again for that form.

### Where the prompts are

| Prompt | Location |
|---|---|
| Letter, job analysis, CV edits | `backend/llm/prompts.py` |
| CV import | `backend/latex/cv_import.py#_CONVERT_PROMPT` |
| Form step question and schema | `backend/applier/harness/form_model.py#build_question` |
| Open answer on a form | `backend/applier/harness/runner.py#_harness_apply` |
| Shortlist judgement | `backend/monitor/shortlist.py#judge` |
| Job page extraction and browser scraping | `backend/scraping/site_prompts.py` |
| Description enrichment | `backend/api/queue.py#enrich_job_description` |
| Older form filler and browser agent tasks | `backend/applier/form_filler.py`, `backend/applier/auto_apply.py`, `backend/applier/assisted_apply.py` |

The prompts in `backend/llm/prompts.py` keep the fixed text first so that a provider can cache the prefix.

### The record of calls

Each call to Claude or to an OpenAI-compatible server writes one line to `data/usage/calls-YYYY-MM.jsonl` when it ends, also when it failed or the caller gave up (`backend/llm/usage.py#record`). A line holds the time, the purpose, the provider, the model, the seconds, whether it succeeded and, when the provider reports them, the tokens read (new, written to the cache, read from the cache), the tokens written, the reasoning tokens, the turns and the list price. It never holds a prompt or an answer.

The caller names the purpose with `backend/llm/usage.py#purpose`; the innermost name counts. The names in use are `form step`, `form text`, `cv edit`, `job context`, `letter edit`, `shortlist`, `search page`, `site map`, `titles`, `posting text`, `cv import` and `connection test`; a call outside any of them is `other`.

`backend/llm/usage.py#summary` adds the lines up for today, per purpose and per model today, and per day. A day is a UTC day. The list price is what Claude reports for the tokens of the call. It is not a bill: a Claude plan is not charged per call.

The Anthropic API adapter and the `codex` program do not record their calls.

## Interfaces

- Offers `LLMClient` to the document, scraping, apply and shortlist code, and a browser-use chat object to the browser agent. For `anthropic`, the browser role needs an OpenAI-compatible address, because it uses the OpenAI class of browser-use.
- Routes: the form model page under `/api/form-model` (read, save, test) and the connection test in settings. See [api-routes.md](../reference/generated/api-routes.md). The test of the form model sends invented facts only (`backend/api/form_model.py#test_form_model`).
- What is sent in each form mode is listed in `backend/api/form_model.py#WHAT_IS_SENT`.
- `GET /api/usage` gives the totals of the record of calls (`backend/api/usage.py#read_usage`). Settings → Automation → Form model shows them (`frontend/src/lib/components/settings/ModelUse.svelte`), and `./jobpilot status` prints today's line (`scripts/launcher/main.py#usage_line`).

## Rules

- An unconfirmed form model receives nothing. `backend/applier/harness/form_config.py#load_form_config`; `tests/test_api_form_model.py#test_mode_stays_off_until_put`.
- A hosted key is never sent to the form server. `backend/applier/harness/form_config.py#form_models`; `tests/test_api_form_model.py#test_hosted_key_never_passed`.
- Errors of the form calls (`complete_json`, `served_models`) name no address and no data. `backend/llm/providers/openai_compat.py#_form_error`; `tests/test_llm_images.py#test_errors_are_private_and_not_retried`. A `generate_text` error of the same client does name the address; the form writer logs only its type (`backend/applier/harness/runner.py#_harness_apply`).
- The command-line programs do not get the writing or browser model keys. `backend/llm/providers/cli_agents.py#_run_cli`; `tests/test_cli_agents.py#test_child_env_has_no_pythonpath_or_api_keys`.
- The record of calls holds no prompt and no answer, and a record that cannot be written fails no call. `backend/llm/usage.py#record`; `tests/test_llm_usage.py#test_a_text_call_is_recorded_with_its_purpose_and_counts`, `tests/test_llm_usage.py#test_a_record_that_cannot_be_written_does_not_fail_the_call`.
- A startup without any writing model still works. `backend/main.py#_UnavailableWritingClient`; `tests/test_cli_agents.py#test_lifespan_without_writing_model_keeps_services_available`.
- An explicit provider that lacks its program, address or key stops the startup. `backend/config.py#Settings.validate_runtime_config`. A bad browser configuration only warns.
- Fixed prompt text comes before per-job text. `backend/llm/prompts.py`; `tests/test_prompts.py#test_no_variable_placeholder_precedes_invariant_data`.

## Settings

| Name | Effect |
|---|---|
| `LLM_PROVIDER` | Writing provider, or `auto` |
| `LLM_MODEL` | Model of the OpenAI-compatible or Anthropic adapter |
| `LLM_CLI_MODEL` | Model of the command-line program; Claude uses `sonnet` if empty |
| `LLM_BASE_URL` | Address of an OpenAI-compatible server |
| `LLM_API_KEY`, `OPENAI_API_KEY`, `ANTHROPIC_API_KEY` | Keys |
| `LLM_TIMEOUT_SECONDS` | Time limit of a writing call |
| `LLM_DISABLE_THINKING` | Asks a reasoning model to skip its thinking (OpenAI adapter) |
| `BROWSER_LLM_PROVIDER`, `BROWSER_LLM_MODEL`, `BROWSER_LLM_BASE_URL`, `BROWSER_LLM_API_KEY` | Browser agent model |
| `FORM_MODEL_API_KEY` | Key of the local form server |
| `FORM_MODEL_CALLS` | Call budget of one form |
| `DECISION_MODEL_URL`, `DECISION_MODEL_API_KEY`, `DECISION_MODEL_NAME` | Decision endpoint |
| `captcha_model_url`, `captcha_model_name`, `captcha_model_api_key` | Image decision model |

The form model mode, address and name are in the database, not in the environment. Values and defaults: [config-vars.md](../reference/generated/config-vars.md). Setup guide: [llm-providers.md](../llm-providers.md).

## Tests

`tests/test_llm_base.py`, `tests/test_llm_config.py`, `tests/test_llm_factory.py`, `tests/test_llm_images.py`, `tests/test_llm_usage.py`, `tests/test_cli_agents.py`, `tests/test_openai_compat.py`, `tests/test_anthropic_client.py`, `tests/test_prompts.py`, `tests/test_api_form_model.py`, `tests/test_form_model.py`, `tests/test_factory_wiring.py`, `tests/test_browser_llm_wiring.py`, `tests/test_provider_smoke.py`. Transports and subprocesses are faked. `tests/test_local_provider_smoke.py` needs a local server and skips without one.

## Known limits

- The `claude` and `codex` programs change outside this repository; the tests use fakes.
- The writing, browser and decision settings come from the environment; only the form model can be changed in the app.
- The decision endpoint does not record where an answer comes from, so autopilot does not use it for unattended sending (`backend/applier/prepare.py#_fill`).
- Whether a given local server honours the reasoning flags is not established.
- The record of calls has no limit: nothing stops the calls when a day's use is high.
- The record is never shortened. One month is one file.

## Related

[documents.md](documents.md), [applying.md](../applying.md), [llm-providers.md](../llm-providers.md), [data-model.md](data-model.md).
