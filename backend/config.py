"""Settings from the environment and ``.env``, and the paths built from them."""

import re
import shutil
import sys
from contextlib import suppress
from pathlib import Path
from typing import Annotated, Literal, cast, get_args

from cryptography.fernet import Fernet
from dotenv import dotenv_values
from pydantic import (
    BeforeValidator,
    Field,
    SecretStr,
    ValidationError,
    ValidationInfo,
    field_validator,
)
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

Writer = Literal["claude", "codex", "openai", "anthropic"]  # in the order of "auto"
NEEDS: dict[Writer, str] = {
    "claude": "claude on PATH",
    "codex": "codex on PATH",
    "openai": "LLM_BASE_URL (a local server), or LLM_API_KEY or OPENAI_API_KEY (a hosted one)",
    "anthropic": "ANTHROPIC_API_KEY or LLM_API_KEY",
}


def _or_auto(value: object) -> object:
    return value.strip().lower() or "auto" if isinstance(value, str) else value


def _names(value: object) -> object:
    """``"LinkedIn, indeed"`` as a list of different names."""
    parts: object = value.split(",") if isinstance(value, str) else value
    if not isinstance(parts, (list, tuple)):
        return value
    names = [str(part).strip().lower() for part in cast(list[object], parts)]
    return tuple(dict.fromkeys(name for name in names if name))


class Settings(BaseSettings):
    # A name in .env that no version knows any more does not stop the app.
    model_config = SettingsConfigDict(env_file=".env", case_sensitive=False, extra="ignore")

    CREDENTIAL_KEY: SecretStr = SecretStr("")  # Fernet key for encrypting stored credentials
    JOB_SITE_PASSWORD: SecretStr = SecretStr("")  # Fallback for the app-stored password

    jobpilot_host: str = "127.0.0.1"
    jobpilot_port: int = 8000
    jobpilot_log_level: str = "info"
    jobpilot_scraper_headless: bool = True
    # Tier-2 apply uses a *visible* browser by default so the user can watch and
    # intervene (logins, captchas). Set true for native servers without a display.
    # Docker apply runs always attach to the supervised Chrome on its Xvfb display.
    jobpilot_apply_headless: bool = False
    # W02 containment (F02/F03/F05): automatic FINAL submission is opt-in.
    # Until destination verification and correction gating exist, `auto`
    # apply is refused; assisted (prefill + you submit) and manual remain.
    jobpilot_auto_submit_enabled: bool = False
    # Autopilot for this run only, as if the owner had confirmed it in Settings
    # (backend/applier/autopilot.py). A stored pause still wins.
    jobpilot_autopilot: bool = False
    # W07: extra Host names accepted besides loopback and the allowed origins'
    # hosts (comma-separated). Needed only behind a local reverse proxy.
    jobpilot_allowed_hosts: str = ""
    jobpilot_data_dir: str = "./data"
    # Set by Docker Compose: attach only, never launch a replacement browser.
    # Empty keeps the native Chrome controls and per-site browser fallback.
    JOBPILOT_CHROME_VIEW_URL: str = ""
    # Comma-separated list of allowed CORS origins. Default = local dev hosts.
    jobpilot_allowed_origins: str = (
        "http://localhost:5173,http://127.0.0.1:5173,http://localhost:8000,http://127.0.0.1:8000"
    )
    # ── Multi-provider LLM selection (applied on restart) ────────────────
    # Generation. "openai" means ANY OpenAI-compatible endpoint — hosted
    # OpenAI, a local server (Ollama, LM Studio, vLLM, llama.cpp), or any other
    # vendor exposing an OpenAI-compatible endpoint, selected with LLM_BASE_URL.
    LLM_PROVIDER: Annotated[Literal["auto"] | Writer, BeforeValidator(_or_auto)] = "auto"
    LLM_MODEL: str = ""  # provider default if empty
    LLM_CLI_MODEL: str = ""  # Claude: sonnet; Codex: its configured default
    LLM_BASE_URL: str = ""  # openai-compatible/local, e.g. http://localhost:11434/v1
    LLM_API_KEY: SecretStr = SecretStr("")
    # Reasoning models (Qwen3, DeepSeek-R1, …) emit a long chain-of-thought
    # before the answer, which can make a single CV-tailoring call take 100s+.
    # When true, the adapter asks the server to skip "thinking" via
    # chat_template_kwargs.enable_thinking=false (supported by llama.cpp/vLLM/
    # Ollama for these models) — typically a ~10x latency win. No effect on
    # models/servers that don't recognise the flag.
    LLM_DISABLE_THINKING: bool = False
    # Browser agent: an OpenAI-compatible endpoint, or "anthropic" with BROWSER_LLM_BASE_URL.
    # Any word starts the app: one that is not known only switches the browser agent off.
    BROWSER_LLM_PROVIDER: str = "openai"  # openai | anthropic
    BROWSER_LLM_MODEL: str = ""
    BROWSER_LLM_BASE_URL: str = ""
    BROWSER_LLM_API_KEY: SecretStr = SecretStr("")
    # System One browser harness (disabled until an endpoint is configured).
    DECISION_MODEL_URL: str = ""
    DECISION_MODEL_API_KEY: SecretStr = SecretStr("")
    DECISION_MODEL_NAME: str = "jev-latest"
    HARNESS_MAX_ACTIONS: int = 60
    # Form model selection and confirmation live in the app; the key never does.
    FORM_MODEL_API_KEY: SecretStr | None = None
    LINKEDIN_READER_ENABLED: bool = False
    # Sites JobPilot may open in the owner's session ("linkedin,indeed,wttj"). LinkedIn and
    # Indeed prohibit automation and may restrict the account, so none by default. A choice
    # made with "./jobpilot start --sites" or in Settings replaces it: browser/choices.py.
    SIGNED_IN_SITES: Annotated[
        tuple[Literal["linkedin", "indeed", "wttj"], ...], NoDecode, BeforeValidator(_names)
    ] = ()
    # Limits for one form, and for filled tabs waiting for the owner.
    FORM_WORK_SECONDS: int = 900
    FORM_MODEL_CALLS: int = 90
    WAITING_TABS_MAX: int = 3
    # With autopilot on: more tabs may wait, because nobody looks at them for hours.
    AUTOPILOT_TABS_MAX: int = 6
    # Forms started in one day, sent or not, after which autopilot starts no more of its own.
    ATTEMPTS_PER_DAY_MAX: int = 30
    SAME_HOST_GAP_SECONDS: Annotated[tuple[int, int], NoDecode] = (480, 720)
    OTHER_HOST_GAP_SECONDS: int = 90
    SHORTLIST_TICK_SECONDS: int = 120
    PREPARE_TICK_SECONDS: int = 15
    # Per-provider keys (used when the generic *_API_KEY is empty)
    OPENAI_API_KEY: SecretStr = SecretStr("")
    ANTHROPIC_API_KEY: SecretStr = SecretStr("")
    # The paced, signed-out search of the job boards (backend/scraping/plan.py). Off: the
    # boards are not searched at all; a browser agent keeps no request budget.
    SCRAPLING_ENABLED: bool = True
    # ── Pace of signed-out requests to one job site (backend/scraping/budget.py) ─────
    # Search pages and posting pages of a site share these limits. The wait between two
    # requests to the same site is drawn between the two values, in seconds.
    # Measured on LinkedIn (2026-12-28): about 6 signed-out requests in 15 minutes were
    # refused, and the refusal lasted more than 40 minutes, without a Retry-After header.
    BOARD_GAP_SECONDS: Annotated[tuple[int, int], NoDecode] = (480, 720)
    BOARD_DAILY_REQUESTS: int = 120  # per site and day
    # After a refusal (HTTP 429 or 403, a sign-in wall, a check page) without Retry-After:
    # the site is left alone this long, doubled at each refusal in a row, up to the maximum.
    BOARD_BACKOFF_SECONDS: int = 7200
    BOARD_BACKOFF_MAX_SECONDS: int = 86400
    SEARCH_TICK_SECONDS: int = 30
    # Descriptions read from posting pages per day, best title rank first. Reading also
    # stops while three times the daily application limit of described jobs wait.
    ENRICH_DAILY_MAX: int = 50
    # From the automation level Find on, a board starts again this many hours after its last
    # search; 0 means 24, or never while no level was saved.
    SEARCH_REPEAT_HOURS: float = 0
    # ── Posting pages read in the signed-in JobPilot Chrome (backend/scraping/chrome_reader.py)
    # Only for a site the owner allowed JobPilot to use with their sign-in, and only while
    # that Chrome runs, is signed in and is not busy with a form. The wait between two reads
    # is drawn between the two values, in seconds. At the first sign that the site objects
    # (a sign-in or check page, HTTP 429 or 999) nothing is read there for 24 hours.
    CHROME_READ_GAP_SECONDS: Annotated[tuple[int, int], NoDecode] = (120, 300)
    CHROME_READ_DAILY: int = Field(default=150, ge=0)  # per site and day, searches included
    # Boards whose results pages are opened in that Chrome too, instead of signed out, for the
    # places whose code is known (chrome_reader.py#PLACE_CODES). Only "linkedin" works today.
    CHROME_SEARCH_SITES: Annotated[
        tuple[Literal["linkedin"], ...], NoDecode, BeforeValidator(_names)
    ] = ()
    # Feature flag: enable Tier 1 Playwright direct filler (mirrors SCRAPLING_ENABLED)
    APPLY_TIER1_ENABLED: bool = True
    # Tier 2 (browser agent) caps per agent run. Past either one the run fails
    # closed: nothing is recorded as applied.
    APPLY_TIER2_MAX_STEPS: int = 25
    APPLY_TIER2_TIMEOUT_SECONDS: float = 300.0

    # Timeouts (seconds) — fail loudly instead of hanging forever.
    TECTONIC_TIMEOUT_SECONDS: float = 60.0
    # Per-request LLM timeout. Default sized for local/self-hosted *reasoning*
    # models (Qwen, DeepSeek-R1, etc.), where a single CV-tailoring call can
    # spend 100s+ generating a chain-of-thought before the answer. Hosted
    # models answer in a few seconds, so this only delays surfacing a genuine
    # hang; lower it (e.g. 45) if you exclusively use a fast hosted endpoint.
    LLM_TIMEOUT_SECONDS: float = 180.0

    # ── Gmail integration (Phase 1) ──────────────────────────────────────
    GMAIL_CLIENT_ID: str = ""
    GMAIL_CLIENT_SECRET: SecretStr = SecretStr("")
    GMAIL_REDIRECT_URI: str = "http://localhost:8000/api/gmail/oauth/callback"
    GMAIL_BACKFILL_DAYS: int = 30
    GMAIL_POLL_INTERVAL_MINUTES: int = 5
    # Replies read in the JobPilot Chrome's mailbox, without the Gmail connection. Off until
    # the owner switches it on in Settings.
    MAILBOX_POLL_INTERVAL_MINUTES: int = Field(default=30, ge=5)
    MAILBOX_LOOKBACK_DAYS: int = Field(default=60, ge=1, le=365)

    # ── Discovery monitor ────────────────────────────────────────────────
    # Off by default: nothing polls until the owner turns it on.
    MONITOR_ENABLED: bool = False
    MONITOR_TICK_SECONDS: int = 30
    MONITOR_MAX_CONCURRENCY: int = 8
    NTFY_URL: str = ""

    # ── Input pace in forms ──────────────────────────────────────────────
    # 1 = a person's pace for typing, mouse, scrolling and reading; 0 = no delays.
    INPUT_PACE: float = Field(default=1.0, ge=0, le=3)

    # ── In-page captcha solver (backend/applier/recaptcha_inpage/) ──────────
    # A reCAPTCHA v2 block gets an automated first attempt, solved inside
    # JobPilot's own browser page, before the human-wait fallback. No second
    # browser and no external solver service: a decision model is asked which
    # image tiles hold the target and the widget is driven in place. Default ON,
    # but guarded at runtime by a fast reachability pre-check — when the model
    # server is unreachable the block goes straight to the human path with no
    # hang. This flag is the kill switch: set it False to make the behaviour
    # human-only, contacting nothing. Cloudflare and hCaptcha always go to the
    # human path (the in-page solver handles only reCAPTCHA v2).
    captcha_solver_enabled: bool = True
    # The decision model's OpenRouter-compatible base URL; its
    # ``/api/v1/decisions`` endpoint classifies the challenge tiles. Empty
    # disables the solver (there is nothing to call), so the block goes to the
    # human path.
    captcha_model_url: str = ""
    # The model name sent in each request.
    captcha_model_name: str = "d1-2B"
    # Optional bearer token for the model server; a loopback server needs none.
    captcha_model_api_key: SecretStr = SecretStr("")
    # Per-request model timeout (seconds). The first inference on a cold GPU is
    # slow, so this is generous; it is not the whole-solve budget.
    captcha_model_timeout_seconds: float = 30.0
    # Timeout (seconds) for the fast reachability pre-check made before a solve.
    captcha_model_health_timeout_seconds: float = 2.0
    # Caps on one solve: how many challenge rounds to attempt, and the humanised
    # input pace (0 = no delays, higher = slower and more human).
    captcha_max_rounds: int = 8
    captcha_solver_pace: float = 0.05
    # The decision method for a 3x3 grid. "perTile" (one request per cropped
    # tile) is the default: it was the only method to solve the live widget in
    # testing, because a clean upscaled single tile is the easiest task for the
    # model. "positional" (one request, cheapest) and "ensemble" (two framings
    # per tile, averaged) are alternatives that cost fewer model calls but did
    # not solve. The 4x4 "squares" variant is always a region question ("boxes").
    captcha_method: str = "perTile"
    captcha_method_4x4: str = "boxes"
    # The uncertainty band: a tile whose probability lands in [low, high] is
    # re-asked on its own as a clean cropped tile, and that answer decides.
    captcha_band_low: float = 0.35
    captcha_band_high: float = 0.65
    # Click a tile when its deciding probability reaches this threshold.
    captcha_tile_threshold: float = 0.5
    # boxes method: the share of a tile a region must cover to click it, and how
    # far a region is grown first (as a share of a tile) to catch edge tiles.
    captcha_min_overlap: float = 0.05
    captcha_box_pad: float = 0.1
    # How many per-tile model requests run at once (perTile and the band re-ask).
    captcha_per_tile_concurrency: int = 16

    @field_validator("FORM_MODEL_API_KEY", mode="before")
    @classmethod
    def _no_empty_key(cls, value: object) -> object:
        return None if value == "" else value

    @field_validator(
        "SAME_HOST_GAP_SECONDS", "BOARD_GAP_SECONDS", "CHROME_READ_GAP_SECONDS", mode="before"
    )
    @classmethod
    def _two_numbers(cls, value: object, info: ValidationInfo) -> object:
        if not isinstance(value, str):
            return value
        default = cls.model_fields[info.field_name or ""].default
        return value.split(",") if value.strip() else default

    @field_validator("SAME_HOST_GAP_SECONDS", "BOARD_GAP_SECONDS", "CHROME_READ_GAP_SECONDS")
    @classmethod
    def _low_then_high(cls, value: tuple[int, int], info: ValidationInfo) -> tuple[int, int]:
        if not 0 <= value[0] <= value[1]:
            raise ValueError(f"{info.field_name} requires 0 <= low <= high")
        return value

    def _set(self, *names: str) -> bool:
        """Whether one of these settings holds a real value."""
        values = (getattr(self, name) for name in names)
        return any(
            (value.get_secret_value() if isinstance(value, SecretStr) else value)
            not in ("", "placeholder")
            for value in values
        )

    def _usable(self, provider: Writer) -> bool:
        match provider:
            case "claude" | "codex":
                return shutil.which(provider) is not None
            case "openai":
                return self._set("LLM_BASE_URL", "LLM_API_KEY", "OPENAI_API_KEY")
            case "anthropic":
                return self._set("LLM_API_KEY", "ANTHROPIC_API_KEY")

    def resolve_llm_provider(self) -> Writer | Literal["none"]:
        """The chosen writer, or with ``auto`` the first one that is set up. Starts nothing."""
        if self.LLM_PROVIDER != "auto":
            return self.LLM_PROVIDER
        # LLM_API_KEY alone means an OpenAI-compatible server: "openai" is asked before.
        return next((name for name in get_args(Writer) if self._usable(name)), "none")

    def writing_model_available(self) -> bool:
        provider = self.resolve_llm_provider()
        return provider != "none" and self._usable(provider)

    def validate_runtime_config(self) -> list[str]:
        """What stops a chosen writer from working; ``auto`` may find none."""
        if self.LLM_PROVIDER == "auto" or self._usable(self.LLM_PROVIDER):
            return []
        return [f"LLM_PROVIDER={self.LLM_PROVIDER} requires {NEEDS[self.LLM_PROVIDER]}."]

    def validate_browser_llm_config(self) -> list[str]:
        """Problems that switch the browser agent off without preventing startup."""
        provider = self.BROWSER_LLM_PROVIDER.lower() or "openai"
        if provider not in ("openai", "anthropic"):
            return [f"BROWSER_LLM_PROVIDER={provider} is not known (openai|anthropic)."]
        if provider == "anthropic" and not self._set("BROWSER_LLM_BASE_URL"):
            return ["BROWSER_LLM_PROVIDER=anthropic needs a base_url (set BROWSER_LLM_BASE_URL)."]
        # An Anthropic key is only usable through an OpenAI-compatible address, checked above.
        if not self._set("BROWSER_LLM_BASE_URL", "BROWSER_LLM_API_KEY", "OPENAI_API_KEY"):
            return ["BROWSER_LLM_PROVIDER=openai requires BROWSER_LLM_BASE_URL or an OpenAI key."]
        return []


def _load_settings() -> Settings:
    """A value that does not fit ends the program with the names, not with a traceback. The
    values stay out of the message: one of them can be a key."""
    try:
        return Settings()
    except ValidationError as exc:
        problems = "".join(
            f"  {str(error['loc'][0]).upper()}: {error['msg']}\n" for error in exc.errors())
        sys.stderr.write(f"\nJobPilot configuration error, see .env.example:\n{problems}")
        sys.exit(1)


def _stored_or_new_credential_key(env_path: Path) -> str:
    """The CREDENTIAL_KEY stored in *env_path*; without one, a new key written there."""
    exists = env_path.exists()
    if exists and (stored := dotenv_values(env_path).get("CREDENTIAL_KEY")):
        return stored  # .env is read from the current folder, which may be another one.

    key = Fernet.generate_key().decode()
    text = env_path.read_text(encoding="utf-8") if exists else ""
    # Only a real assignment is replaced; a comment that names the key is not one.
    text, replaced = re.subn(
        r"^[ \t]*CREDENTIAL_KEY[ \t]*=.*$", f"CREDENTIAL_KEY={key}", text, flags=re.MULTILINE
    )
    if not replaced:
        text = (text.rstrip("\n") + "\n" if text else "") + f"CREDENTIAL_KEY={key}\n"
    env_path.write_text(text, encoding="utf-8")

    # The .env now holds the Fernet master key that decrypts every stored
    # site/Gmail credential — restrict it to the owner. Best-effort: chmod is a
    # no-op on Windows and may fail on exotic filesystems, which is non-fatal.
    with suppress(OSError):
        env_path.chmod(0o600)
    return key


settings = _load_settings()

PROJECT_ROOT = Path(__file__).resolve().parent.parent
_chosen = Path(settings.jobpilot_data_dir)
DATA_DIR = _chosen if _chosen.is_absolute() else (PROJECT_ROOT / _chosen).resolve()
# Modules that read the setting itself must mean the same folder, from any current folder.
settings.jobpilot_data_dir = str(DATA_DIR)

# Auto-generate CREDENTIAL_KEY if not set, and persist it to .env so it
# survives restarts.  This runs once on first launch — no installer needed.
if not settings.CREDENTIAL_KEY.get_secret_value():
    settings.CREDENTIAL_KEY = SecretStr(_stored_or_new_credential_key(PROJECT_ROOT / ".env"))
