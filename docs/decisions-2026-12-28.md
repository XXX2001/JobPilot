# Decisions of 2026-12-28 — autopilot

What changed and why. How it works: [autopilot](applying.md#autopilot). This reverses one decision of [2026-12-27](decisions-2026-12-27.md), "Automatic sending stays off": it is still off by default, but the owner can switch it on.

| Decision | Why |
|---|---|
| One sending path. Autopilot uses `ApplyMode.AUTO` and the existing checks between review and click; only the wait for the owner is replaced | Two paths would drift apart, and one of them would miss a check |
| `JOBPILOT_AUTO_SUBMIT_ENABLED` keeps its meaning: send after a review. Autopilot is needed to send without one | An old `.env` must not start sending unseen forms |
| `JOBPILOT_AUTOPILOT=true` counts as the confirmation for one run, without the options. A saved pause still holds | Whoever starts it that way asked for it. Pause must have no exception |
| Every answer must match a stored fact, a stored answer or the CV | The ready check proves that a form is full, not that its answers are true |
| Three separate options: required terms, picking jobs, texts by the model | Each gives away something else |
| What may be accepted is a list of known words. An unknown word leaves the form to the owner | A missed form costs a click; a wrong consent cannot be taken back |
| The state is read from the database just before the click, and an event is stored first | Pause works at once, and a restart during the send is never sent again |
| Up to 6 waiting tabs. When full, the oldest after 3 hours is closed and its application stays unresolved | Waiting tabs must not stop the queue for ever, and each one uses memory |
| JobPilot may create an account for a job it picked only when it may accept terms | Extends "accounts are created only for a job you picked": the owner confirms it in the text of the option |
| No CAPTCHA solving and no hiding of the automation | A refusal is an answer. The pace limits the load on a site; it is not a disguise |

## Known limits

Tested on local forms only. Sensitive questions always go to the owner, because JobPilot stores no answers to them. Forms that prefill a value JobPilot does not know, and buttons such as "Accept and send", also go to the owner.
