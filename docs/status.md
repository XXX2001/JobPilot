# Status

**Audience:** everyone. The state on 2027-01-02, version 1.0.0, after pull request #74. Change this page when one of these lines changes.

## What works

"Works" here means: built, and covered by tests on invented local pages. Those tests say nothing about real sites.

| Part | Owner page |
| --- | --- |
| Finding jobs: monitor, paced board search, batch search; keeping every job of a board search and judging its title; one algorithm that reads every board by its map | [job discovery](architecture/job-discovery.md), [title gate](architecture/matching-and-shortlist.md#the-title-gate) |
| Scoring and shortlist (apply, maybe, skip) | [matching and shortlist](architecture/matching-and-shortlist.md) |
| Learning a site that you add by its address, at a first visit | [first visit](architecture/job-discovery.md#the-first-visit-to-a-site-of-the-owner) |
| No new search before the found jobs are read, sorted and applied to | [job discovery](architecture/job-discovery.md) |
| CV and letter for a job | [documents](architecture/documents.md) |
| Filling a form, the ready check, hand-overs | [form driver](architecture/form-driver.md) |
| Usual questions answered from stored answers | [the persona](applying.md#the-persona-answers-to-usual-questions) |
| The computer kept awake during the active hours (GNOME); no form while no model answers | [one tick](architecture/prepare-queue-and-autopilot.md#one-tick) |
| Prepare queue; one level Off, Find, Prepare, Send; jobs in "Maybe" after "Apply first" | [autopilot](architecture/prepare-queue-and-autopilot.md#what-autopilot-adds) |
| A form that JobPilot picked ends sent, not sent with a reason, or not confirmed; second tries | [nothing waits](architecture/prepare-queue-and-autopilot.md#nothing-waits-for-the-owner) |
| Answers that no stored answer gives, from the CV, stored answers and posting | [inferred answers](applying.md#inferred-answers) |
| Notices about cookies refused, "apply manually" chosen, a form behind an "Apply" button opened | [form driver](architecture/form-driver.md#apply-on-a-page-without-fields) |
| One stop for the LinkedIn account, for forms and reader | [pace rules](architecture/prepare-queue-and-autopilot.md#pace-rules) |
| One automated try at a reCAPTCHA v2 before a send | [captcha](architecture/captcha.md) |
| Five screens: Today, Jobs, Applications, Documents, Settings, dark until you choose light; the Tracker opens on the list of sent applications | [frontend](architecture/frontend.md) |

## Off until it is switched on

| Part | Switch |
| --- | --- |
| Automation. With no level chosen yet, nothing is picked or sent. The daily search repeats only when `SEARCH_REPEAT_HOURS` is above 0 | Settings, Automation, Level |
| Form model (who fills forms) | Settings, Automation, Form model |
| LinkedIn, Indeed, Welcome to the Jungle with your sign-in | Settings, Search, Sites, or `./jobpilot start --sites` |
| Search results pages in the signed-in Chrome | `CHROME_SEARCH_SITES=linkedin` (or `indeed`, `welcome_to_the_jungle`; not tried live) |
| Monitor of public job feeds | `MONITOR_ENABLED` |
| Title rejection by the decision model, and the CAPTCHA solver | `CAPTCHA_MODEL_URL` |
| Reading LinkedIn pages for the monitor's matches | `LINKEDIN_READER_ENABLED` |
| Reading employers' replies | Gmail connection, or mailbox tracking in Settings, System, Integrations |

## Not built

- Reading LinkedIn's recommended jobs.
- Scrolling a feed or a results list. One results page is read as it loads.
- LinkedIn place codes of other places than France and Greece (`backend/scraping/known_sites.py#SITES`). Those places are searched signed out. Both codes were seen live.
- Following a sent application by mail: no mail changes the status of an application. Reading employers' replies is built (see above) and was not checked live.
- A button or route that lifts the one-day stop of a signed-in site (`backend/scraping/budget.py#resume` exists, nothing calls it).

## Verified live

Live means on a real site or service, not on an invented page. Each line says what was observed. It does not say that the whole path works on every site.

| Date | What was seen | How |
| --- | --- | --- |
| 2026-12-29 and 30 | LinkedIn forms filled in their dialog, with a stored-file list, a pre-ticked "Follow" box, a closed posting and an employer-site posting. A job system with a step bar and a drop area. Employer sites with a required letter file, share buttons, a phone list with another code | Runs of JobPilot, each finding then handled in code |
| 2026-12-30 | The first unattended send of LinkedIn's own form, three pages without extra questions, confirmed by the text of the site | Autopilot run |
| 2026-12-31 | The country picker of the phone number on two job-system forms. Read only; no form was filled with the fix on these pages | Page structure read for #46 |
| 2026-12-31 | LinkedIn search results open signed in without a warning. A bare "France" searched another country; with the place code it searched France. A saved site map read all cards of an unseen page. Indeed answered a signed-out posting page with HTTP 401 | Read-only trial |
| 2027-01-01 | LinkedIn results pages read in the signed-in Chrome with the program's own functions. France, two searches: 25 of 25 cards each, no objection, about 8 s a page; the first page had no map, the model wrote one in 7 s and it was saved; the second and third pages were read with it and no model. Greece with its place code: 6 jobs, all in Greece | Trial of `read_results` and `site_map.read`; not a run of the search plan |
| 2027-01-01 | A first visit to one company site found its list and read 10 jobs in 60 s. The return visit needed one request and no model | Trial of the first visit |
| 2027-01-01 | Applications sent in all, up to this date: 4, and one more that may have been sent | Count of the tracker |
| 2027-01-01 | The CAPTCHA solver answered a reCAPTCHA v2 on Google's public demo page in 67 s, after the fix of #52 | Trial in a separate Chromium |

## Checked, but not on a live site

- The daily routine (#73: awake during the active hours, a search round of one day, the question to a silent model, the wait for the network) was checked with tests and a simulation on a copy of a database, with a movable clock and invented browser and models. It was not observed over a live day.
- Account creation on an employer's site, second tries and the newest rules for forms (#67, #68, #70) have not run on a real employer's form.
- A form behind an "Apply" button that sends a POST (#71) was tried on recordings of public pages with simulated answers only, never on a live form. What the live sites answer is not known.
- The Indeed and Welcome to the Jungle search in the signed-in Chrome has not been tried live.
- The title rejection was measured on 160 real titles: no good job lost, 34 of 80 wrong ones rejected. The change of #47 ran once on a copy of the database with the real models.
- The site maps were checked on results pages saved from two sites (#49). Its reading of live pages was tried on 2027-01-01 (above). A full day of the search plan with it has not been observed.
- The automated CAPTCHA try inside a form (#50) was not tried on an employer's form.
- The screens with the new look (#74) were checked with tests and a browser run on invented data, wide and phone, in dark and light. They were not observed with the real data over a live day, nor with a screen reader.
- The form check was measured with Claude Sonnet on invented pages ([2026-12-31](decisions-2026-12-31.md#before-and-after-on-the-25-invented-forms)).

## Known limits

- The daily limit of the queue and of "Apply" count different rows ([autopilot limits](architecture/prepare-queue-and-autopilot.md#known-limits)).
- A page that only checks a CAPTCHA answer with its server looks like a send; that form counts as not confirmed.
- A reCAPTCHA inside an embedded form is not found. Cloudflare checks and hCaptcha are not solved: such a form is not sent, or waits for the owner who started it.
- A title (Mr/Ms) is answered only from a stored answer and is never inferred.
- A LinkedIn form with extra questions had not been sent on 2026-12-30. Whether one has been sent since is not established.
- Real forms of Indeed and Welcome to the Jungle are not captured; their handling is tested on invented copies.
- The figure "Sent today" on Today and the counter of the limit can differ: the counter leaves out forms that the owner sent from the tab.
- The report line "Left unticked" may name a box that the page ticked again. Not investigated.
- Each module page lists its own limits; other open points are under [work](work/README.md).

## Tests that fail now and then

On GitHub's slow machines; they pass on a second run.

- `tests/test_harness_one_tab.py#test_a_form_that_opens_in_another_tab_is_filled_in_this_one`: the page is read before the new tab is followed.
- `tests/test_harness_facts.py#test_apply_button_without_a_form_is_the_owners`: the short wait of the test ends before the notice.

Other tests race a page timer of about 0.5 s and can fail on a loaded machine.
