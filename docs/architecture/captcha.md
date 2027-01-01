# Captcha handling

**Audience:** anyone who needs to know what JobPilot does when an application
form sits behind a CAPTCHA.

| The form | What happens at a CAPTCHA |
|---|---|
| The autopilot may send it | One automated attempt at a reCAPTCHA v2, when nothing else is missing. Else the owner; a form that JobPilot picked is closed as not sent |
| The owner sends it | The owner clears it, by hand or from the phone page |

Without a chosen form model JobPilot fills nothing, so it meets no CAPTCHA.

## Detection

The driver sees a CAPTCHA in two ways. The form model calls the page a CAPTCHA
page, or the ready check finds an open one
(`backend/applier/harness/controls.py#captcha_open`: a widget of reCAPTCHA,
hCaptcha, Turnstile and others that is shown and not answered, or an empty field
that asks for the characters of a picture). A small badge beside a usable form
blocks nothing.

## The one attempt

The attempt is `backend/applier/harness/agent.py#_Run.solve_captcha`. It comes
last: an open CAPTCHA is the only thing the form lacks, and every check before a
send has passed (`backend/applier/harness/runner.py#Filling.may_solve`). A run
makes one attempt, of at most 150 seconds
(`backend/applier/harness/agent.py#_CAPTCHA_TRY_S`). There are two reasons. The
widget's own script may send the form as soon as it is answered, and the answer
of a reCAPTCHA ends after about two minutes. A CAPTCHA that stands in front of a
form goes to the owner.

From the attempt until the click that sends, the driver watches the page
(`backend/applier/harness/outcome.py#SendWatch`). A press or a submit outside the
widget, a reload of the page, or a request that carries the answer counts as a
send, and the form is not sent a second time. A page that only checks the answer
with its server looks the same, so such a form goes to the owner too. Afterwards
the page decides whether the CAPTCHA is done, not the solver, and every check
runs again. An answer that ends before the click changes the page, and a changed
page holds the form for the owner.

## The solver

`backend/applier/captcha_handler.py#try_solver` is the entry. It runs only when
`captcha_solver_enabled` is on, `captcha_model_url` is set, a visible reCAPTCHA
widget stands on the page and the model server answers
(`backend/applier/recaptcha_inpage/decisions.py#model_reachable`). It never
raises: on any problem the CAPTCHA stays the owner's. A Cloudflare check or an
hCaptcha gets no attempt.

The solver works in JobPilot's own Playwright page and opens no second browser
(`backend/applier/recaptcha_inpage/solver.py#solve`). It ticks the box. For an
image challenge it screenshots the grid, chooses tiles, presses verify and reads
the verdict: from the widget's own server answer first, then from the checkbox,
then from the challenge (`backend/applier/recaptcha_inpage/widget.py#Watch`,
`backend/applier/recaptcha_inpage/widget.py#verdict`). Tiles that get a new
picture are looked at again. It stops when the widget holds its answer, after
`captcha_max_rounds` rounds, or when the widget says to try again later. A click
is made only when the widget is what lies under the pointer
(`backend/applier/recaptcha_inpage/widget.py#click`).

### Choosing which tiles to click

`backend/applier/recaptcha_inpage/tiles.py#choose` asks the decision model
through `backend/applier/recaptcha_inpage/decisions.py#decide`. It has four
methods:

- **perTile**: one request per cropped tile
  (`backend/applier/recaptcha_inpage/tiles.py#crop_tiles`). The default for a
  3×3 grid.
- **positional**: one request with the whole grid, one yes/no question per tile.
- **ensemble**: two opposite questions per tile in one request, averaged.
- **boxes**: one request for the regions of the object. A tile is clicked when a
  region covers enough of it (`backend/applier/recaptcha_inpage/tiles.py#coverage`).
  The default for the 4×4 grid, where a tile is a part of one photo.

With positional and ensemble, a tile whose probability stays in the uncertain
band is asked about again on its own, and that answer decides. A small image is
scaled up before it is sent (`backend/applier/recaptcha_inpage/decisions.py#image_url`),
because the model was measured at that size.

## The owner

After a failed attempt, with a phone link, or on a form the owner sends, the
hand-over (`backend/applier/harness/agent.py#_Run.owner_handoff`) tells the
owner, reads the page every few seconds and goes on when the page changes or the
challenge is gone. It waits 600 seconds, or 60 when no owner is expected
(`backend/applier/harness/runner.py#UNATTENDED_WAIT_S`); with a phone link, as
long as the link works. After that the form stays open for the owner. A form that JobPilot picked waits 20 seconds, gets no link and is closed.

The hand-over is described on [form driver](form-driver.md#hand-overs), the
owner's part on [phone hand-over](phone-handover.md).

## Settings

The solver's settings are in the generated
[configuration variables](../reference/generated/config-vars.md):
`captcha_solver_enabled`, `captcha_model_url` (empty means no attempt),
`captcha_model_name`, `captcha_model_api_key`, the model and reachability
timeouts, the round cap and the input pace, the two methods (`captcha_method`,
`captcha_method_4x4`), the uncertainty band, the click threshold, the box overlap
and pad, and the number of tile requests at once.

The [title gate](matching-and-shortlist.md#the-title-gate) uses the same address,
name and key, also when `captcha_solver_enabled` is off.

## Limits

- **Verified live on one page only.** On 2027-01-01 the solver passed on Google's
  public demo page; the answer came after 67 seconds. The try inside an
  application form is not yet tried on an employer's form.
- The solve rate depends on the decision model picking the right tiles.
- An answer of the widget means the token is issued, not accepted. The final
  verdict is the employer's server.
- Only reCAPTCHA v2 is tried.

## Tests

`tests/test_recaptcha_inpage.py` covers the model requests, the tile methods, the
verdicts and a widget solved on a local page.
