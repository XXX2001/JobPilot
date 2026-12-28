# Decisions of 2026-12-28 — sites, one Chrome profile, pace

What changed and why. How it works today: [the JobPilot Chrome](browser.md) and [applying](applying.md).

| Decision | Why |
|---|---|
| `./jobpilot setup` opens the sign-in pages; the owner signs in by hand | JobPilot never types a Google, LinkedIn or Indeed password and creates no account there |
| The profile folder and the sites are remembered in `data/choices.json`; `.env` is never written | A start script must not rewrite a file that holds keys |
| The last choice wins: `--sites` or a switch in Settings replaces `SIGNED_IN_SITES` | One rule in one place (`backend/browser/choices.py`). An unreadable file switches every site off |
| Everyday browser profiles are refused, also through a symlink, as is a folder inside any Chrome profile | JobPilot must never drive the owner's own browser |
| `--autopilot` counts for one start. With the service it is passed on once; a restart after a crash is without it | Sending without a look must be asked for each time |
| Welcome to the Jungle gets the same switch as LinkedIn and Indeed, off by default | It was always blocked before |
| One lasting Chrome for every run. It is started when needed; a separate profile per site is used only where no Google Chrome is installed, and never for the three sites | Two sessions of one account in two browsers get lost and look odd. Old profiles in `data/browser_profiles` are left alone |
| The search reads the three sites signed out | It used a second, saved sign-in in another browser |
| A site whose session is gone is paused, and the owner is told once | Otherwise each job fails for the same reason |
| Indeed without its cookie counts as "unknown", not "signed out" | The name of the cookie was never compared with a real session |
| JobPilot's tabs open behind the owner's | The owner may be using the same window |
| One account per employer site. A refused sign-in goes to the owner | A second account to get around a refusal is not acceptable |
| A generated job-site password is never shown | On a site, the owner uses "Forgot password". They can enter a password of their own instead |
| Only mail of the applicant's own address, received after the sign-up by Google's clock, is used | Several Google accounts can be signed in, and an older mail holds another code |
| On LinkedIn and Indeed, a progress bar below its end proves that **Next** does not send | Their forms number no steps. On any other site a bar proves nothing. A button called "Submit" is never pressed |
| Typing, mouse, scrolling and reading take a person's time (`INPUT_PACE`) | This is pacing, not disguise: nothing hides that the browser is automated, and it does not prevent a site from noticing |

CAPTCHAs, phone codes and identity checks go to the owner, as before.

## What was measured

Eight invented local forms, filled with a scripted model that answers at once, on 2026-12-28:

| | `INPUT_PACE=0` | `INPUT_PACE=1` |
|---|---|---|
| Four-page form | 5 s | 20 to 21 s |
| All eight forms | 3 to 5 s each | 10 to 20 s each |

The time of a real form model comes on top.

## Known limits

- The LinkedIn, Indeed and Welcome to the Jungle forms were tested on invented local copies only.
- `site_entry.open_site_form` opens the form behind the "Easy Apply" or Indeed "Apply now" button.
  The form driver does not call it yet: until then the owner presses that button.
- The feeds for the Social and Forums tabs and for spam follow Gmail's own label names. They were
  not checked with a real account. A feed that does not exist is skipped.
- Gmail marks a verification mail as read when JobPilot opens it.
