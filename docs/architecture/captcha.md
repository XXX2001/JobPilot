# Captcha and bot-block handling

**Audience:** anyone who needs to know what JobPilot does when an application
form sits behind a captcha or a bot-detection block.

Who clears it depends on what fills the form.

| What fills the form | What happens at a captcha |
|---|---|
| A **form model**, on a form that the autopilot may send | One automated attempt at a reCAPTCHA v2, when nothing else is missing. Else the owner |
| A **form model**, on a form that the owner sends | The owner clears it, by hand |
| The decision model (`DECISION_MODEL_URL`) without a form model, with the phone page off | One automated attempt at a reCAPTCHA v2, then the owner |
| The same, with a phone link for this wait | The owner clears it |
| The older form filler Tier 1 in `auto`, when neither model is set | One automated attempt at a reCAPTCHA v2, then the owner |
| Tier 1 in `assisted`, and the browser agent (Tier 2) | No CAPTCHA step of JobPilot's own. The owner clears it |

With a form model the attempt is `backend/applier/harness/agent.py#_Run.solve_captcha`.
It comes last: an open CAPTCHA is the only thing the form lacks, and every check
before a send has passed (`may_solve` in `backend/applier/harness/runner.py#_harness_apply`).
A run makes one attempt, of at most 150 seconds (`backend/applier/harness/agent.py#_CAPTCHA_TRY_S`).
There are two reasons. The widget's own script may send the form as soon as it is
answered, and the answer of a reCAPTCHA ends after about two minutes. A CAPTCHA that
stands in front of a form goes to the owner.

From the attempt until the click that sends, the driver watches the page
(`backend/applier/harness/agent.py#SendWatch`). A press or a submit outside the
widget, a reload of the page, or a request that carries the answer counts as a send,
and the form is not sent a second time. A page that only checks the answer with its server looks the
same, so such a form goes to the owner too. The click on the widget is made only when
nothing lies over it
(`backend/applier/recaptcha_inpage/humanize.py#human_click_box`). Afterwards the page
decides whether the CAPTCHA is done, not the solver, and every check runs again. An
answer that ends before the click changes the page, and a changed page holds the form
for the owner.

After a failed attempt, with a phone link, or on a form the owner sends, the
hand-over (`backend/applier/harness/agent.py#_Run.owner_handoff`) tells the owner,
reads the page every few seconds and goes on when the challenge is gone. It waits
600 seconds, or 60 when no owner is expected
(`backend/applier/harness/runner.py#UNATTENDED_WAIT_S`); with a phone link, as long
as the link works. After that the form stays open for the owner. A Cloudflare check
goes to the owner on every path, also one that needs only a single click.
`captcha_solver_enabled` (on by default) switches every automated attempt off.

The hand-over is described on [form driver](form-driver.md), the owner's part on
[phone hand-over](phone-handover.md). The rest of this page is about the path with
the automated attempt.

## The entry point

That path starts at `backend/applier/captcha_handler.py#check_and_handle_captcha`.
The form driver without a form model and the older filler
(`backend/applier/form_filler.py`) call it. With a form model the driver calls
`backend/applier/captcha_handler.py#try_solver`, the automated try alone. The function
first asks `backend/applier/captcha_handler.py#detect_any_block` whether the
page is blocked:

- `backend/applier/captcha_handler.py#detect_captcha` — a captcha widget is
  present and visible (reCAPTCHA, hCaptcha, Cloudflare Turnstile, or a generic
  `[data-sitekey]`).
- `backend/applier/captcha_handler.py#detect_block_page` — the page title or the
  first of its body text matches a known block wording ("just a moment",
  "attention required", and so on).

If neither matches, the function returns at once and the form goes on.

## The path

```mermaid
flowchart TD
  D{blocked?} -->|no| GO[return, form goes on]
  D -->|yes| EN{solver on + model set?}
  EN -->|no| HUM[human wait]
  EN -->|yes| RC{reCAPTCHA + model reachable?}
  RC -->|no| HUM
  RC -->|yes| SOLVE[in-page solve]
  SOLVE -->|token| OK[resolved: broadcast + save session]
  SOLVE -->|no token / error| HUM
  HUM -->|solved in time| OK
  HUM -->|timeout / cancel| FAIL[unresolved]
```

## The automated solve

The solver lives in `backend/applier/recaptcha_inpage/` and runs in JobPilot's
own Playwright page — it never opens a second browser. The handler drives it
through `backend/applier/captcha_handler.py#_try_inpage_solve`, which never
raises: on any problem it returns an empty string and the handler falls through to the
human wait, so a broken or absent model cannot break the form.

### What it handles

`backend/applier/captcha_handler.py#_has_recaptcha` decides whether the block is
a reCAPTCHA v2 widget. Only reCAPTCHA v2 is solved in-page; a Cloudflare
challenge, hCaptcha, or any other block goes straight to the human wait.

### The availability gate

Before a solve the handler calls
`backend/applier/recaptcha_inpage/decisions.py#model_reachable`, a fast,
fail-safe pre-check: it treats any HTTP response from the model server as
reachable, and a connection error or timeout as not. On a miss the block goes
straight to the human wait without paying the solve budget. So the solver can stay
on by default and costs nothing when the model server is down.

### How it solves

`backend/applier/recaptcha_inpage/solver.py#solve_recaptcha_in_page` drives the
live widget: it clicks the "I'm not a robot" checkbox, and if an image challenge
appears it reads the prompt into a category
(`backend/applier/recaptcha_inpage/tiles.py#category_from_target`), screenshots
the whole grid, and hands the image to
`backend/applier/recaptcha_inpage/solve_tiles.py#solve_tiles` to decide which
tiles hold the target. It clicks those tiles, presses verify bound to the
widget's own response, and reads the verdict, looping until the widget issues the
`g-recaptcha-response` token or the round cap is reached. The widget sets the
token itself in the page, so it is genuine for the page's own origin; the
employer's server validates it on submit.

### Choosing which tiles to click

`backend/applier/recaptcha_inpage/solve_tiles.py#solve_tiles` offers four methods
and asks a decision model through
`backend/applier/recaptcha_inpage/decisions.py#decide`:

- **perTile** — one request per cropped tile
  (`backend/applier/recaptcha_inpage/crops.py#crop_tiles`). A clean single-tile
  classification; more requests, higher accuracy. The default for a 3×3 grid: it
  was the only method to solve a live widget in testing.
- **positional** — one request, the whole grid as one image, one yes/no question
  per cell. Cheapest, but weaker.
- **ensemble** — two opposite framings per tile in one request, averaged
  (`backend/applier/recaptcha_inpage/tiles.py#ensemble_prob`).
- **boxes** — one request for the object regions; a tile is clicked when a region
  covers enough of it (`backend/applier/recaptcha_inpage/tiles.py#tile_overlaps`,
  `backend/applier/recaptcha_inpage/tiles.py#boxes_decisions`). The default for
  the 4×4 "squares" variant, where a tile is a slice of one photo.

On top of a probability method a **band rule** improves the uncertain tiles: a
tile whose probability lands in the uncertain band is re-asked on its own as a
clean cropped tile, and that answer decides. Every image is scaled up to a
minimum short side before it is sent
(`backend/applier/recaptcha_inpage/decisions.py#at_least_min_side`), because the
model was benchmarked at that scale and a raw ~100 px tile crop would be out of
distribution.

On a token the handler mirrors the human-resolved path: it broadcasts a
`CaptchaResolved` notice and saves the browser session.

## The human wait (fallback)

`backend/applier/captcha_handler.py#wait_for_captcha_resolution` broadcasts a
notice to the screen and the phone, then polls `detect_any_block` until the
block clears or a timeout (default 300 s). A cancel from the UI ends the wait at
once. This is the only behaviour when the solver is disabled, unconfigured, or
unavailable, and it is unchanged from before the solver existed.

## Settings

The solver's settings are in the generated
[configuration variables](../reference/generated/config-vars.md) — the
`captcha_solver_enabled` kill switch, `captcha_model_url` (empty disables the
solver), `captcha_model_name`, `captcha_model_api_key`, the model and
reachability timeouts, the round cap and the input pace, the 3×3 and 4×4 methods
(`captcha_method`, `captcha_method_4x4`), the uncertainty band, the click
threshold, the box overlap and pad, and the per-tile request concurrency.

The [title gate](matching-and-shortlist.md#the-title-gate) uses the same address, name and key,
also when `captcha_solver_enabled` is off.

## Limits

- **Verified live on one page only.** On 2027-01-01 the solver passed on Google's
  public demo page; the answer came after 67 seconds. The try inside an application
  form is not yet tried on an employer's form.
- **The solve rate is bounded by the decision model.** All four methods, the
  band re-ask and image upscaling are in place, but whether a challenge is solved
  depends on the model picking the right tiles; when it does not, every round is
  rejected and the block goes to the human wait.
- **reCAPTCHA success means the token is issued, not accepted.** The final
  verdict is the employer's server on submit.
- **Only reCAPTCHA v2 is solved in-page.** Cloudflare and hCaptcha go to the
  human wait.
- **Multi-captcha reload sequences and the reload-on-uncertainty heuristic are
  not ported.** A challenge that asks for several grids in sequence may run out
  the round cap.
