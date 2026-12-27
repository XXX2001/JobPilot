"""Discovery watchdog, independent of the app and its credential-generating config."""

import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener, urlopen

ROOT = Path(__file__).resolve().parents[2]
# After a wake-up the first polls can fail before the network is back, and are then
# retried minutes later. That is not an incident.
SETTLE_S = 600


def check_alive(url: str, max_age_s: int = 10800) -> str | None:
    unanswered = "JobPilot is not answering."
    try:
        opener = build_opener(ProxyHandler({}))
        try:
            response = opener.open(url.rstrip("/") + "/api/health", timeout=10)
        except HTTPError as exc:
            response = exc
        with response:
            data = json.load(response)
        if not isinstance(data, dict) or "monitor_enabled" not in data:
            return unanswered
        if data.get("db") == "error":
            return "JobPilot cannot read its database."
        if data["monitor_enabled"] is False:
            return None
        value = data.get("last_poll_ok_at")
        if value is None:
            return "JobPilot has not completed any job search yet."
        old = f"JobPilot has found no working job source for {max_age_s / 3600:g} hours."
        try:
            polled = datetime.fromisoformat(value)
            if polled.tzinfo is None:
                polled = polled.replace(tzinfo=timezone.utc)
            age = (datetime.now(timezone.utc) - polled).total_seconds()
            return old if age > max_age_s else None
        except (ValueError, TypeError, OverflowError):
            return old
    except Exception:
        return unanswered


def send(url, title, body) -> bool:
    try:
        request = Request(url, data=body.encode(), headers={"Title": title}, method="POST")
        with urlopen(request, timeout=10) as response:
            return 200 <= response.status < 300
    except Exception as exc:
        print(type(exc).__name__)
        return False


def settle(sleep) -> None:
    def suspended():
        if not hasattr(time, "CLOCK_BOOTTIME"):
            return 0
        return time.clock_gettime(time.CLOCK_BOOTTIME) - time.clock_gettime(time.CLOCK_MONOTONIC)

    before = suspended()
    sleep(SETTLE_S)
    if suspended() - before > 60:
        sleep(SETTLE_S)  # the computer slept meanwhile: give the app its time again


def run(url: str, state: Path, *, notify, sleep=time.sleep, check=check_alive) -> int:
    alerted = state.exists()
    reason = check(url)
    if reason and not alerted:
        settle(sleep)
        reason = check(url)
    if reason and not alerted:
        print(reason)
        if not notify("JobPilot needs you", reason):
            return 1
        state.parent.mkdir(parents=True, exist_ok=True)
        state.write_text(json.dumps({"since": datetime.now(timezone.utc).isoformat()}) + "\n")
    elif not reason and alerted:
        if not notify("JobPilot works again", "The problem reported earlier is over."):
            return 1
        state.unlink(missing_ok=True)
    return 0


def ntfy_url() -> str:
    from pydantic_settings import BaseSettings, SettingsConfigDict

    class AlertSettings(BaseSettings):
        model_config = SettingsConfigDict(env_file=".env", case_sensitive=False, extra="ignore")
        ntfy_url: str = ""

    return AlertSettings().ntfy_url


def main() -> int:
    def notify(title, body):
        url = ntfy_url()
        if not url:
            print("NTFY_URL is not set; no alert sent")
            return False
        return send(url, title, body)

    return run(sys.argv[1], ROOT / "data/alive.json", notify=notify)


if __name__ == "__main__":
    raise SystemExit(main())
