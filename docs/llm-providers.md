# Multi-provider LLM

> JobPilot talks to LLMs through a provider-agnostic layer: two independent roles (generation, browser agent) each pick a provider via env. The form filler and the shortlist use a separate [form model](#form-model) chosen in the app.

## Overview

The generation and browser-agent calls go through one of two factory functions in
[`backend/llm/factory.py`](../backend/llm/factory.py). Each factory reads a
`*_PROVIDER` setting, imports the matching adapter lazily, and returns an object
satisfying a small `Protocol`. Consumers depend only on the Protocol — they
never import a concrete provider class — so switching providers is a pure
config change.

```
            ┌─────────────────── role: generation ───────────────────┐
LLM_PROVIDER ─► make_llm_client() ─► LLMClient  (Claude CLI | Codex CLI | OpenAICompatClient | AnthropicClient)
                                       │
                                       ├─ CVEditor, CVModifier, JobAnalyzer
                                       ├─ ScraplingFetcher
                                       └─ PlaywrightFormFiller (auto_apply / assisted_apply)

            ┌─────────────────── role: browser agent ────────────────┐
BROWSER_LLM_PROVIDER ─► make_browser_llm() ─► browser_use Chat* (ChatOpenAI)
                                                ├─ AdaptiveScraper
                                                └─ auto_apply / assisted_apply browser-use fallback
```

## The contracts: `base.py`

[`backend/llm/base.py`](../backend/llm/base.py) defines two runtime-checkable
Protocols and the **neutral exception types** that every adapter raises (so
callers catch one set of errors regardless of provider).

### `LLMClient` Protocol (`base.py:33`)

```python
async def generate_text(self, prompt, *, response_mime_type=None, response_schema=None) -> str
async def generate_json(self, prompt, schema: Type[T]) -> T
```

`generate_text` is the primitive; `generate_json` builds on it (validating
against a Pydantic model). `response_mime_type="application/json"` is the
cross-provider signal that JSON output is wanted — each adapter implements that
however its provider allows (see the adapter table below).

### Neutral exceptions (`base.py:11-20`)

| Exception | Meaning |
|---|---|
| `LLMRateLimitError` | Provider returned a 429 / rate-limit error |
| `LLMCallFailed` | Non-rate-limit failure (bad key, network, 5xx) |
| `LLMJSONError` | Returned text could not be parsed as the expected JSON |

`parse_json_response` (`base.py:23`) is a shared helper that strips ```` ```json ````
fences before `json.loads`, used by every adapter.

## The factory: `factory.py`

Both raise a descriptive `ValueError` on an unknown value. Imports are deferred inside each branch so an unused provider's SDK never needs to be installed.

### `make_llm_client()` — generation

`LLM_PROVIDER` is `auto` (default), `claude`, `codex`, `openai` or `anthropic`. `auto` picks the first that is available (see [configuration](configuration.md#generation-llm_)). `claude` and `codex` run your logged-in command-line program (`providers/cli_agents.py`); Claude uses `sonnet` unless `LLM_CLI_MODEL` names another model.

### `make_browser_llm()` — browser agent (`factory.py:34`)

Returns a [browser-use](https://github.com/browser-use/browser-use) `Chat*`
instance, not an `LLMClient` — the browser agent runs its own loop. For
`BROWSER_LLM_PROVIDER` = `openai` / `anthropic` it returns `ChatOpenAI(...)`.
**browser-use ships no `ChatAnthropic`**, so `anthropic` is only usable through an
OpenAI-compatible endpoint and *requires* `BROWSER_LLM_BASE_URL`; without it
the factory raises a clear `ValueError`. The API key is
resolved from `BROWSER_LLM_API_KEY` → `OPENAI_API_KEY` → `ANTHROPIC_API_KEY`,
model defaults to `gpt-4o`.

## Form model

`backend/applier/harness/form_model.py` and `form_config.py`. It is chosen and confirmed in **Settings, Form model**, separately from `LLM_PROVIDER`. There are two providers:

| Provider | What it is |
|---|---|
| Local | Any OpenAI-compatible server: you give the address and the model name. It must accept images and a strict JSON schema. The key, if any, is `FORM_MODEL_API_KEY`. Redirects are not followed |
| Claude | The logged-in `claude` program, model `sonnet` |

`auto` tries the local server first and continues with Claude on the same page after a connection error, a timeout, two invalid answers or two steps without effect. A model that failed is not asked again for that form. Each provider handles one request at a time.

The Claude calls run with no tools, no settings sources, no MCP servers and no session persistence, with the prompt on stdin, in a temporary directory.

The shortlist uses the confirmed form model too, and falls back to the writing model while the form model is off. What is sent in each mode: [applying.md](applying.md#form-model-modes).

## The adapters

### `OpenAICompatClient` (`backend/llm/providers/openai_compat.py`)

Adapter for **any** OpenAI-compatible endpoint — hosted OpenAI, DeepSeek, or a
local server (Ollama, LM Studio, vLLM) via `LLM_BASE_URL`.

- Generation default model `gpt-4o-mini`; JSON via `response_format={"type": "json_object"}`.
- Key resolution: `LLM_API_KEY` → `OPENAI_API_KEY`, falling back to `"not-needed"`
  for keyless local servers (`openai_compat.py:22-26`, `:36`).

> **Local reasoning models** (Qwen3, DeepSeek-R1): set `LLM_DISABLE_THINKING=true`
> to skip chain-of-thought — typically a large latency win. `LLM_TIMEOUT_SECONDS`
> defaults to `180` to accommodate the latency of these models (a single
> CV-tailoring call can take 100s+).

### `AnthropicClient` (`backend/llm/providers/anthropic_client.py:21`)

Generation-only adapter over the Anthropic Messages API.

- Default model `claude-haiku-4-5-20251001`, `max_tokens = 4096`.
- Key resolution: `LLM_API_KEY` → `ANTHROPIC_API_KEY`.
- **No JSON-mode flag exists** on Anthropic, so JSON requests are steered with a
  system instruction (`"Respond with only a single valid JSON object…"`) and
  parsed downstream; unlike the other two adapters there is **no prose-retry**
  on parse failure — it raises `LLMJSONError` immediately (`anthropic_client.py:59-66`).

## Provider × role support matrix

| Provider | Generation (`LLM_PROVIDER`) | Browser agent (`BROWSER_LLM_PROVIDER`) |
|---|:---:|:---:|
| **openai** (+ compatible/local) | ✅ `OpenAICompatClient` | ✅ `ChatOpenAI` |
| **claude** / **codex** (CLI) | ✅ `ClaudeCLIClient` / `CodexCLIClient` | — |
| **anthropic** | ✅ `AnthropicClient` | ⚠️ only via OpenAI-compatible endpoint — requires `BROWSER_LLM_BASE_URL`; browser-use has no `ChatAnthropic` |

> Any other vendor exposing an OpenAI-compatible endpoint is reached through the `openai` provider by setting `*_BASE_URL` — it needs no dedicated adapter.

## The consumers (none hard-bind to a provider)

Each consumer accepts an injected client (defaulting to the factory) or calls a
factory directly — none imports a concrete provider class.

| Consumer | Role | Wiring |
|---|---|---|
| `CVEditor` | generation | `client or make_llm_client()` — `cv_editor.py:35` |
| `CVModifier` | generation | `client or make_llm_client()` — `cv_modifier.py:43` |
| `JobAnalyzer` | generation | `client or make_llm_client()` — `job_analyzer.py:18` |
| `ScraplingFetcher` | generation | `__init__(llm_client: LLMClient)`, wired with `gen_client` in `main.py:153` |
| `PlaywrightFormFiller` | generation | `llm_client=make_llm_client()` — `auto_apply.py:69`, `assisted_apply.py:64` |
| `AutoApply` (browser fallback) | browser | `make_browser_llm()` — `auto_apply.py:316`, `:426` |
| `AssistedApply` (browser fallback) | browser | `make_browser_llm()` — `assisted_apply.py:180` |
| `AdaptiveScraper` | browser | `_make_llm()` → `make_browser_llm()` — `adaptive_scraper.py:37` |

`backend/main.py` builds one shared `gen_client = make_llm_client()` (`main.py:141`)
and threads it into `CVEditor`, `JobAnalyzer`, `CVModifier`, and `ScraplingFetcher`. (Note: the
`gen_client` is still stored as `app.state.llm` for historical reasons, but
it may be any provider.)

## Startup validation: `Settings.validate_runtime_config`

[`backend/config.py:105`](../backend/config.py) returns a list of human-readable
generation problems (empty == ready). It is **provider-aware**: it validates only the
credentials the *chosen* provider for each role needs, so a fully-local OpenAI
setup is never asked for a hosted key. The app lifespan calls it fail-fast and
aborts startup if it returns anything (`main.py:99-108`).

Checks per role:

- **Generation** — `auto` needs nothing; `claude` and `codex` need the program on PATH. `openai` needs `LLM_BASE_URL`
  (local) **or** `LLM_API_KEY`/`OPENAI_API_KEY` (hosted); `anthropic` needs
  `ANTHROPIC_API_KEY` (or `LLM_API_KEY`).
- **Browser** — must be `openai`; needs `BROWSER_LLM_BASE_URL`
  or an OpenAI key.

The `_openai_compatible_ok` helper (`config.py:117`) encodes the rule that a
configured `*_BASE_URL` (a self-hosted server) satisfies the credential check
even without an API key.

## No embeddings

Job scoring and fit assessment run on a curated skill gazetteer
(`backend/matching/`), with no model call. The embedding role, its
`EMBEDDING_*` settings and `make_embedding_client()` were removed; such keys
left in a `.env` are ignored.

## Related

- [Configuration](configuration.md) — all `*_PROVIDER`, `*_MODEL`, `*_API_KEY`, `*_BASE_URL` env vars
- [Architecture](architecture.md) — how the LLM layer fits the overall system
- [API reference](api-reference.md)
- [File map](file-map.md) — `backend/llm/` layout
- [Deployment](deployment.md) — running with hosted vs local providers
- [Project README](../README.md)
