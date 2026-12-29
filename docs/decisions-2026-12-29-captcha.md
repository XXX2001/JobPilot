# Decisions of 2026-12-29 — the in-page captcha solver

Why the automated captcha solver is built as it is. What it does:
[captcha and bot-block](architecture/captcha.md); where it is called:
[form driver](architecture/form-driver.md).

| Decision | Why |
|---|---|
| A reCAPTCHA gets one automated attempt before the owner is asked | Otherwise every blocked form pauses the run and waits for a person, which is the one step that stops an unattended apply |
| The solver runs inside JobPilot's own browser page, not a separate solver service | A second browser doubles memory on a small host, and a token or cookie earned in another browser is bound to a different session, IP and fingerprint. Solving in place reuses the page's own origin, session and egress, so the token is genuine and nothing has to be transported |
| The solving logic is a port of an open-source reCAPTCHA solver; only its core is kept | The decision-model-driven loop is the valuable part. That solver's own browser, display stack, task queue and HTTP API are not needed when driving a page JobPilot already owns (`backend/applier/recaptcha_inpage/`) |
| The challenge is read by a decision model, with four methods selected per grid | A small decision model answers in one forward pass, no generation. A 3×3 grid defaults to the perTile method (one request per cropped tile) — the only method that solved a live widget in testing — with an uncertainty-band re-ask of unsure tiles; positional (cheaper) and ensemble are available by config. The 4×4 "squares" variant uses the boxes method (the model returns the object regions). Every image is scaled up to the size the model was benchmarked on (`backend/applier/recaptcha_inpage/decisions.py#at_least_min_side`) |
| The decision model must be a vision model | The tiles are classified from pixels, so the model has to accept images in its state. A text-only decision model — one that reads a rendered page or accessibility tree to decide what to click or type — cannot see the grid and cannot solve the challenge, whatever its size |
| All four methods, the band re-ask and image upscaling are ported, not just the baseline | A first cut used only the positional method on raw screenshots and solved none of five live challenges. The source's accuracy comes from the method set, the band re-ask and the upscaling the model was tuned for; leaving them out made the model look worse than it is |
| The solver is on by default, guarded by a runtime reachability gate, not a flag the owner flips | The owner wants it always on. A fast pre-check (`backend/applier/recaptcha_inpage/decisions.py#model_reachable`) means it costs nothing and never hangs when the model server is down; it falls to the human at once |
| Success is the `g-recaptcha-response` token the widget issues, read from the page | The widget sets its own token on a real solve and the grid stays visible, so the absence of the widget is not the signal. The employer's server validates the token on submit |
| Only reCAPTCHA v2 is solved in-page; Cloudflare, hCaptcha and the rest go to the human | reCAPTCHA v2 is the common case and the one the ported loop covers; the others are not ported in the first version |
| The solver never raises; any problem returns no token | A captcha solver must never break the human-wait path that already works. With the flag off, or no model configured, the behaviour is exactly the earlier human-only one |
| The module takes all its configuration as arguments and imports no app settings | So it stays a self-contained unit that can be exercised against a live widget on its own, apart from the app |

## Known limit at this version

The engine now matches the source — four methods, the band re-ask and image
upscaling — so the solve rate is bounded by the decision model's tile accuracy,
not by a missing mechanism. On a live widget the loop drives every step
correctly; when the model mislabels tiles the rounds are rejected and the block
falls to the human wait. Multi-captcha reload sequences and the
reload-on-uncertainty heuristic are not ported.
