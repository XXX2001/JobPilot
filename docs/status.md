# Status

**Audience:** everyone. The state on 2026-12-30. Change this page when one of these lines changes.

## What works

"Works" here means: built, and covered by tests on invented local pages. Those tests say nothing about real sites.

| Part | Owner page |
| --- | --- |
| Finding jobs and sorting them | [job discovery](architecture/job-discovery.md), [matching and shortlist](architecture/matching-and-shortlist.md) |
| CV and letter for a job | [documents](architecture/documents.md) |
| Filling a form, the ready check, hand-overs | [form driver](architecture/form-driver.md) |
| Usual questions answered from stored answers | [the persona](applying.md#the-persona-answers-to-usual-questions) |
| Prepare queue, and sending with autopilot (off by default) | [applying](applying.md#autopilot) |

## Seen on live pages

On 2026-12-29 and 2026-12-30. Each line is something that was observed and then handled in code; it does not say that the whole path works on every site.

- LinkedIn: forms were filled. Its form stands in a dialog; its close button, a list of stored files, a pre-ticked "Follow" box, a closed posting, a posting that applies on the employer's site, and a step drawn anew under the mouse were met.
- Employer sites: a required letter file, share buttons, a phone list with another dialling code, an "Apply" link with the role of a button, a job that was closed.
- reCAPTCHA: the solver drove a live widget. How often it solves one depends on the decision model ([captcha](architecture/captcha.md)).

Details and reasons are in the decision records of [2026-12-29](decisions-2026-12-29.md) and [2026-12-30](decisions-2026-12-30.md).

## Open points

- As of 2026-12-30, no unattended LinkedIn application has been sent.
- Mailbox tracking is not verified on the live page ([mailbox open points](work/mailbox-tracking-open-points.md)).
- A few tests race a page timer of about 0.5 s and can fail on a loaded machine.
- The report line "Left unticked" may name a box that the page ticked again. Not investigated.
- Real forms of Indeed and Welcome to the Jungle are not captured yet; their handling is tested on invented copies.
- Other investigations are listed under [work](work/README.md).
