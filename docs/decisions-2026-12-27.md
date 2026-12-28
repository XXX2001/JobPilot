# Decisions of 2026-12-27 — form model and shortlist

What changed and why. Design: [form model design](superpowers/specs/2026-12-27-form-model-design.md). How it works today: [applying](applying.md).

| Decision | Why | Commit |
|---|---|---|
| The LinkedIn page reader is off by default. This reverses decision L6 of [2026-11-14](decisions-2026-11-14.md) | LinkedIn prohibits automation and may restrict the account | `cdd07dc`, `02a60aa` |
| LinkedIn and Indeed are opened with your sign-in only when `SIGNED_IN_SITES` names them. It is empty by default | Same reason. Using it is the owner's choice and risk. Without it you paste the employer's link | `cdd07dc` |
| The automation flag, the stealth patch and the stealth fetcher are removed | JobPilot does not hide that the browser is automated | `3b8d9ca` |
| A refused page stops its source. No second browser and no further keywords are tried | A refusal is an answer | `3b8d9ca` |
| Employer accounts are created only for a job you picked | An account is a lasting trace of the owner on a site | — |
| **Next** is pressed only with proof that another step follows | A button called "Next" or "Continue" can send the application | `8119f14` |
| Code, not the model, decides that a form is ready, and what is left to the owner | A model that says "done" is not evidence. Consent and sensitive answers are the owner's | `62c87a2` |
| One form model, chosen and confirmed on one screen that says what is sent; off until then | Form text, screenshots and profile details leave the program | `8119f14`, `722f4b8` |
| The older fillers are not tried after the form driver stops | They do not have its guards | `b9aa0a2` |
| The browser-use filler never attaches to the JobPilot Chrome | That Chrome holds the owner's sessions | `b9aa0a2` |
| Automatic sending stays off | The owner sends | — |
| One form at a time, a pause between forms, few waiting tabs; the state is in the database | A restart must not shorten the pace, and filled tabs must not pile up | `23d8580` |
| "Sent" needs a confirmation on the page or your word; "Not sent" closes the old tab first | A closed tab proves nothing, and an old filled tab can still be sent | `23d8580` |
| Alerts about jobs, forms and mail name no job, employer or site | Anyone who knows the ntfy topic can read them | `02a60aa` |
| New jobs are sorted by a model against your criteria; skipped jobs stay visible | A wrong skip must be findable | `02a60aa` |
| A mail that looks like an interview invitation or offer sends one phone alert | An employer's answer should not wait | `6880090` |
| Lever is added as a source | Its public postings API needs no account | `38d94f8` |
| The background service is optional | It changes the owner's computer, so it is asked for and shown first | `8d13607` |

## What was measured

`scripts/diagnostics/form_acceptance.py` runs the form driver on 25 invented forms in English, French and German and judges it by what a local server received. These are invented local forms: they say nothing about real employer sites.

## Known limits

A required mark that exists only as a CSS class name is not seen, closed shadow roots are not read, and a form reached only through "Read more" is not opened.
