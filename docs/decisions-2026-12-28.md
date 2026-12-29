# Decisions of 2026-12-28 — autopilot

What changed and why. How it works: [autopilot](applying.md#autopilot). This reverses one decision of [2026-12-27](decisions-2026-12-27.md), "Automatic sending stays off": it is still off by default, but the owner can switch it on.

| Decision | Why |
|---|---|
| One sending path. Autopilot uses `ApplyMode.AUTO` and the existing checks between review and click; only the wait for the owner is replaced | Two paths would drift apart, and one of them would miss a check |
| `JOBPILOT_AUTO_SUBMIT_ENABLED` keeps its meaning: send after a review. Autopilot is needed to send without one | An old `.env` must not start sending unseen forms |
| `JOBPILOT_AUTOPILOT=true` counts as the confirmation for one run, without the options. A saved pause still holds | Whoever starts it that way asked for it. Pause must have no exception |
| Every answer must match a stored fact, a stored answer or the CV | The ready check proves that a form is full, not that its answers are true |
| Four separate options: required terms, picking jobs, texts by the model, the profile kept on LinkedIn, Indeed or Welcome to the Jungle | Each gives away something else. These three sites always send their profile, which JobPilot does not check |
| What may be accepted is a list of known words. An unknown word leaves the form to the owner | A missed form costs a click; a wrong consent cannot be taken back |
| One word about money, marketing, sharing, checks or agreement anywhere on the page holds the form | The first version looked for sentences that bind. A review found some twenty that it sent |
| Birth, nationality, identity, tax and bank data are never sent without a look. A stored salary is | The first group can be misused for ever; the salary was stored to be sent |
| The title above a field is part of its question | Name and e-mail were sent as the emergency contact |
| The state is read from the database just before the click; then the whole page is compared with the one that was judged | Pause works at once, and a late change anywhere counts |
| The click is written into the history after it. A crash in between leaves `needs_verification` | An entry without a click was untrue |
| A new account's terms need the same permission as the terms of the form. One limit of 10 accounts a day for all jobs | The daily limit of applications already bounds the jobs JobPilot picks; a second number would be one more to explain |
| The sign-up page is read before the account is made | Its terms bind as much as those of the form, and the first version did not look at them |
| Jobs of a signed-out site wait and take no room | They cannot start, and they kept other jobs out |
| Up to 6 waiting tabs. When full, the oldest after 3 hours is closed and its application stays unresolved | Waiting tabs must not stop the queue for ever, and each one uses memory |
| JobPilot may create an account for a job it picked only when it may accept terms | Extends "accounts are created only for a job you picked": the owner confirms it in the text of the option |
| No CAPTCHA solving and no hiding of the automation | A refusal is an answer. The pace limits the load on a site; it is not a disguise |

## Known limits

Tested on local forms only, also those of LinkedIn and Indeed. How often the list of words stops a harmless real page is not known: a job text that mentions "marketing" or "partners" on the page of the form is enough, and so is a cookie bar or a menu with "job alerts". LinkedIn's box to follow the company goes to the owner when LinkedIn has ticked it (changed on 2026-12-29: it is unticked, see [decisions-2026-12-29.md](decisions-2026-12-29.md)). Sensitive questions always go to the owner, because JobPilot stores no answers to them. Forms that prefill a value JobPilot does not know, and buttons such as "Accept and send", also go to the owner.
