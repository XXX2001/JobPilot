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

On 2026-12-29 and 2026-12-30. Apart from the first line on the send, each line is something that was observed and then handled in code; it does not say that the whole path works on every site.

- LinkedIn: the first unattended send of LinkedIn's own form was confirmed by the text of the site on 2026-12-30. It was a three-page form without extra questions.
- LinkedIn: forms were filled. Its form stands in a dialog; its close button, a list of stored files, a pre-ticked "Follow" box, a closed posting, a posting that applies on the employer's site, and a step drawn anew under the mouse were met.
- LinkedIn, later on 2026-12-30: an offer ticked below the fold, an upload button that the page changed under, a list of stored files from which the form model chose an old one, and two uploaded files of the same name.
- A job system: a step bar with a counter on every step, a drop area that says only "Drop file here", and an "Apply" button that carries its own address.
- Employer sites: a required letter file, share buttons, a phone list with another dialling code, an "Apply" link with the role of a button, a job that was closed.
- reCAPTCHA: the solver drove a live widget. How often it solves one depends on the decision model ([captcha](architecture/captcha.md)).

Details and reasons are in the decision records of [2026-12-29](decisions-2026-12-29.md) and [2026-12-30](decisions-2026-12-30.md).

## Open points

- As of 2026-12-30, a LinkedIn form with extra questions has not been sent.
- On one large job system, the country of the phone code is a search box with a long list. The site had preselected another country than that of the stored number. The form model typed a city and a country, which did not filter the list, and it then scrolled until the run was stopped by hand. Why the scrolling did not end in a choice is not established. A fix is in progress on another branch.
- A title (Mr/Ms) is answered only from a stored answer, and is never inferred. No form has been filled live with a stored title yet.
- Confirmation e-mails of sent applications are unchecked.
- Mailbox tracking has not been checked live ([mailbox open points](work/mailbox-tracking-open-points.md)).
- A few tests race a page timer of about 0.5 s and can fail on a loaded machine.
- The report line "Left unticked" may name a box that the page ticked again. Not investigated.
- Real forms of Indeed and Welcome to the Jungle are not captured yet; their handling is tested on invented copies.
- Other investigations are listed under [work](work/README.md).
