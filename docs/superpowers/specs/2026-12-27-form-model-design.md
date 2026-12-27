# JobPilot next version: specification

Date: 2026-12-27. Base: `main` after PR #10 (the nine weekend bug fixes). The work order is in `plan.md`.

Marks: **[ran]** = run on local pages with invented applicants. **[read]** = seen in the code or document named. **[I]** = inference. **[J]** = a number chosen by judgement, to adjust after use.

## 1. Decision

**Keep the present harness and its dedicated Chrome profile. Put a vision model in charge of choosing each step, and let code decide what may be clicked.**

- **Browser:** the genuine Chrome profile `$DATA/jobpilot-chrome` on the owner's computer, driven through Chrome remote control. No virtual machine.
- **Models:** Muse Glimmer on a local server, then Claude Sonnet if Glimmer fails. One setting: *Automatic*, *Local only*, *Claude only*.
- **How a step works:** the model receives the numbered list of page elements, a screenshot carrying the same numbers, and the owner's stored facts. It returns one element number and one fact identifier. It never returns coordinates or free text for a fact.
- **What the owner does:** pick jobs from a short list, answer questions JobPilot has never seen, read any written text, and press the employer's send button.
- **What JobPilot does alone:** find jobs, drop closed and unsuitable ones, open and fill the chosen forms one after another, remember every answer, and detect replies.

The first release stops there. Sending without the owner stays behind the existing `JOBPILOT_AUTO_SUBMIT_ENABLED` switch, off by default.

**Why this should bring more interviews.** Filling is only one part. Discovery must run every day, closed and unsuitable postings must disappear before they cost time, and invitations in French must be noticed at once. These parts are built beside the form driver, not after it.

## 2. What the owner sees

1. **One setup screen.** He chooses the form model. The screen states what each choice sends: Glimmer receives the form, screenshots and stored answers on his own server; Claude receives the same through his Claude account. The form driver is off until he has chosen.
2. **Criteria,** asked once: contract types, level, technician jobs yes or no, regions, lowest salary.
3. **Shortlist** in the queue: *apply*, *maybe*, *skip*, each with a quoted reason. Skipped and closed jobs stay visible under a filter.
4. **Prepare.** He ticks several jobs and presses Prepare. JobPilot fills them one at a time. At most three filled tabs wait for him.
5. **Waiting for you:** forms ready to send, forms with open questions, sign-ins and CAPTCHAs. Known answers are folded, new ones are shown.
6. After pressing send in the tab, he returns to JobPilot, which reads the tab once. If it sees no confirmation, it asks "Sent" or "Not sent".
7. **Alerts:** one a day ("3 forms ready, 2 questions"); at once for an interview or offer mail, and when discovery has stopped. No name, employer or private link in an alert.

## 3. Architecture

```
job boards ─► monitor ─► title match ─► shortlist (full text, open?, criteria, model) ─► queue
                                                                                          │ owner ticks jobs
stored answers ◄── open questions ◄───────────── prepare queue (one form at a time) ◄─────┘
      │                                                 │
      └── facts ─► form model ─► harness ─► Chrome profile ─► filled tab ─► owner sends
                 Glimmer, Sonnet   │ send guard, site policy, ready check
                                   └ code only, the model cannot override
mail ─► classifier (French and English) ─► application status, phone alert
```

| Part | Module | Responsibility |
|---|---|---|
| Page reading | `harness/snapshot.js`, `snapshot.py`, `execute.py` | List every control a person could use, with question, value and state; perform one checked action |
| Screenshot marks | `harness/marks.py` (new) | Draw the numbers on the image in Python; black out password and code fields |
| Form model | `harness/form_model.py` (new) | Build the closed-list question, call the provider, validate, switch provider in the middle of a form |
| Send guard | `harness/send_guard.py` (new) | Decide whether an advance button may be clicked |
| Loop | `harness/agent.py`, `runner.py` | One action at a time, limits, hand-over, ready check |
| Site policy | `applier/site_policy.py` (new) | Which hosts JobPilot may act on, and where it may type personal data |
| Shortlist | `monitor/shortlist.py` (new) | Detail text, closed check, decision with reason |
| Answers | `applier/answers.py` (new) | Facts, wordings, open questions |
| Prepare queue | `applier/prepare.py` (new) | Background worker, order, pace, waiting tabs |

### 3.1 One step

1. Wait a random pause: median 1.4 s, 4 s after a page change [J].
2. Read all frames. Take a screenshot unless this is an account, verification-code or mail page.
3. Ask the form model. Its JSON answer has four closed fields:
   - `page_kind`;
   - `operation`: `CLICK`, `TYPE_TEXT`, `SELECT`, `ASK_OWNER`, `SCROLL`, `WAIT`, `DONE`;
   - `target`: an element number, or `number:option` for `SELECT`;
   - `value_source`: a fact identifier, `written_answer`, `needs_owner` or `none`.
4. Code checks the combination (3.2) and the guards (section 5), confirms that the page has not changed, acts, and reads the value back.

### 3.2 Facts for every answer

- `TYPE_TEXT` and `SELECT`, and a `CLICK` that ticks a radio button or checkbox or picks a dropdown option, need a fact identifier. Without one, the step is not executed.
- A `CLICK` that only opens, closes or moves on uses `none`.
- `ASK_OWNER` names the **control**, never one of its options. The question is saved, the control is left alone, and the harness goes on with the other fields.
- A consent, declaration or sensitive question (health, disability, origin, criminal record) is always `ASK_OWNER`. Code enforces this by wording and does not rely on the model. The one exception is the set of required sign-up terms described in 5.4.
- Yes/no facts are stored per meaning, so "authorised to work" and "needs a visa" are two facts.
- A choice is remembered only for the same question wording, the same options and the same fact value. Any difference counts as new and is shown to the owner.
- A text written by the model is always shown as new.

A valid fact identifier shows which fact was used, not that the chosen option follows from it. This is why new choices are shown before the owner sends.

### 3.3 Providers

| | Glimmer | Sonnet |
|---|---|---|
| Call | OpenAI-compatible server, `response_format: json_schema`, `chat_template_kwargs: {"reasoning_effort": "low"}` | `claude -p` with `stream-json` input, the image inline, no tools, no settings, no session saved |
| Concurrency | 1 request at a time | 1 |
| Timeout | 45 s [J] | 45 s [J] |

- The provider changes after a connection error, a timeout, two invalid answers, or two steps without effect. All state is in code, so the other provider continues the same form.
- One limit covers all model calls of a form (90 [J]); 10 are reserved for the end of the form.
- If both fail, JobPilot stops, keeps the tab, and says which provider failed and why.
- The existing `DECISION_MODEL_URL` (OpenJev) path stays for users who set it. The same guards apply. No new adapter is built.
- Neither provider returns usable probabilities. The thresholds of the OpenJev path are therefore not reused; code rules replace them.

### 3.4 Stored data

One Alembic migration adds: shortlist fields on `job_matches`, `criteria` on `search_settings`, and the tables `stored_answers`, `answer_wordings`, `open_questions`, `prepare_requests` and `form_model_settings`. The `applications` table stays the only record of what was sent.

`prepare_requests.status`: `queued` → `filling` → `ready` | `needs_owner` | `failed` → `closed`. After a restart, `filling` becomes `failed` with the reason "interrupted", and the matching application keeps the state given by the present startup check (`needs_verification`). Nothing is released automatically.

## 4. Shortlist

For each new title match, outside the polling path:

1. Fetch the full text and the open state from the public posting. For SmartRecruiters, read the field `active`, not the HTTP status, and keep `applyUrl`.
2. Closed: hide, with the reason.
3. No full text: mark *title only*. Never skip or recommend it automatically.
4. Rescore on the full text.
5. Ask the model for `apply`, `maybe` or `skip`, a short reason with a quotation from the posting, and the hard requirements that are missing. Code checks that the quotation occurs in the posting. If it does not, the result is `maybe`.
6. Send the phone alert for *apply* only.

A criterion the owner has not given never causes a skip. The posting is untrusted text; the answer can only be one of the three values.

**Test with the owner's labels.** He labels every *apply* and *maybe*, plus the 20 *skip* results with the highest scores. Two numbers are reported separately: wanted jobs that were skipped, and unwanted jobs that were kept. *Skip* results stay in the main list, greyed, until about 15 wanted jobs are labelled and none of them was skipped. A single agreement rate is not used: a program that always answers *skip* would pass it.

**More jobs.** Lever is added in this release. Workday is next, because it usually needs an account per employer. France Travail's official API needs the owner's registration.

## 5. Safety rules (enforced in code)

### 5.1 Sending

1. A control whose text or type means "send" is never clicked by the form driver. With the owner's opt-in switch, only the existing reviewed submission may click it, once.
2. **An advance button (Next, Continue, Suivant, Continuer, Weiter, Review...) on an application form is clicked only with proof that another step follows.** Any of these is proof:
   - a single, consistent indicator "step N of M" with at least two steps left;
   - a named later step that is not a confirmation, read from the step bar (`aria-current="step"`), and no indicator that contradicts it.

   Otherwise the owner presses the button and JobPilot continues when the page changes. The rule covers buttons of every type, because a script can send from any of them. "Step 2 of 3" is not proof by itself, since step 3 may be the confirmation page.
3. Typed text goes in with `insert_text`, never as key events. In a one-line field, a line break sent as a key submits the form.
4. After an uncertain click there is no retry. The application becomes `needs_verification`.
5. A job with an application that is `awaiting_submission`, `needs_verification`, pending or applied cannot be started again until the owner answers "Sent" or "Not sent".

### 5.2 Ready check

A form is called *ready* only when code has scrolled through it and found: at least one filled field, no required field empty, no invalid field, every value read back as typed, the CV attached where a CV field exists, and no open question. Otherwise it is *needs owner*, with the list of what is missing. This applies to the message shown to the owner too: "Review the open tab" with nothing filled is a failure.

### 5.3 Sites and accounts

| Site | Rule |
|---|---|
| Employer forms and application systems | Fill after the owner has picked the job |
| LinkedIn, Indeed | By default no page of theirs is opened, read or clicked by JobPilot in the owner's session. The owner pastes the employer's link, and JobPilot fills that form. The owner can switch this on per site (`SIGNED_IN_SITES`, empty by default); the setting states that both sites prohibit automation and may restrict the account. The send guard, pace and limits still apply |
| Logged-out LinkedIn and Indeed search | Unchanged, low volume. It uses no account, but it is still against LinkedIn's terms as quoted in the study. The owner can switch it off |
| Welcome to the Jungle | Not read, as already decided |

- LinkedIn sign-in is offered in the JobPilot Chrome setup only when the owner has switched LinkedIn on. The logged-in reader is off by default.
- Personal data is typed or uploaded only on the host of the apply link, on a host reached from it by the posting's own apply button, or on a known application system. On any other host JobPilot asks first.
- CAPTCHA, two-factor codes on a phone and unexpected sign-ins go to the owner. No solving, no proxy, no change of browser after a refusal.
- **No hidden automation signals.** The Chrome flag that hides remote control, `playwright_stealth` and scrapling's stealth fetcher are removed. Sites that refuse the plain request are reported as blocked.

### 5.4 Employer accounts

The recorded decision of 2026-11-15 stays valid: JobPilot may create an employer account and tick its *required* terms, and it lists them afterwards. This now happens only for a job the owner has picked, never before. Marketing consent stays unticked. The daily limit stays at 10.

### 5.5 Pace

| Limit | Value |
|---|---|
| Forms filled at the same time | 1 |
| Filled tabs waiting | 3 [J] |
| Gap between two forms on one host | 8 to 12 min [J], kept in the database, in every mode |
| Gap between two forms on different hosts | 90 s [J] |
| Applications per day | 10, the existing limit |
| After a CAPTCHA or a block | Pause that host 15 min, doubled each time up to 24 h [J] |
| Working time per form | 900 s without owner waits [J]; 60 actions |

Pace reduces load and mistakes. No study found a measure of how much it lowers the risk of a ban. The strongest protections are the genuine browser, few and suitable applications, and staying off sites that forbid automation.

### 5.6 Private data

- No server address, key or personal value in the repository or the logs.
- Form data goes to the local model only over HTTPS, loopback or a private encrypted network. For another plain HTTP address the setup screen warns and needs a second confirmation. Before each form, code checks that the server still offers the configured model name.
- No screenshot on account, code or mail pages. Stored screenshots are deleted after 14 days [J].
- Page text, postings and mails are data. They can only influence a choice inside a closed list.

### 5.7 One browser, one driver

browser-use never attaches to the JobPilot Chrome. When the harness is configured and stops, the owner gets the reason. The older form filler is not tried on the same page, because it does not have these guards. It remains for installations without any form model.

## 6. Options and trade-offs

### Browser

| Option | For | Against | Verdict |
|---|---|---|---|
| **Dedicated Chrome profile through remote control** | Exists; genuine; 365 to 477 MB measured; every click checked | Stops with the computer; local programs of the same user can reach the debug port | **Chosen** |
| Virtual machine with Chrome (with or without NOCA) | Isolates the computer | About 3.1 GB memory plus 0.9 GB swap measured, a third of a 12 GB laptop; the logins sit inside it anyway | Rejected |
| Existing Docker and noVNC mode | Same code, can run all day elsewhere | Logins move; remote view needed | Stays available |
| Everyday Chrome profile | No second sign-in | Chrome refuses remote control on the default profile; mixes private browsing | Rejected |
| Whole-desktop control (Hermes computer use, system mouse) | Works on any window | Coordinates only, slow, whole desktop in reach | Rejected |

### Who decides the next step

| Option | For | Against | Verdict |
|---|---|---|---|
| **Vision model choosing from closed lists, code acting** | Best measured result; guards in code | New widgets need page-reading work | **Chosen** |
| Free browser agent | Adapts to unknown pages | Page text can steer it; hard to bound; success figures come from their authors | Not now; section 8 can reverse this |
| Claude in Chrome | Strong on unknown pages | Claude only; the person must stay present | Comparison and rescue |
| Glimmer called through Hermes at each step | Follows the owner's standing rule for critics | 30 to 56 s per step [ran]; no enforced schema | Used for tests, not for the product |

### Model and page view

| Option | Result | Verdict |
|---|---|---|
| **List and marked screenshot** | Glimmer 120 of 120, then 40 of 40 on held-out decisions | **Chosen, always** |
| List only | 102 of 120. Wrong field on the page without labels, with no sign of doubt | Rejected |
| Screenshot only | 98 of 120, 12 unsafe, some on the send button | Rejected |
| **Glimmer first, Sonnet second** | Private and free; Sonnet covers outages | **Default** |
| Sonnet only | 39 of 39; about 0.40 to 0.55 USD per form at list price [I] | Setting |
| Both vote on every step | Double the calls, no observed error to remove | Rejected |

### Sending

| Option | Verdict |
|---|---|
| **Fill, owner sends** | **Default.** It keeps false statements and duplicates out of the owner's name while the evidence is thin |
| Existing reviewed auto-submit | Stays, opt-in |
| Batch approval, then unattended sending | Later, if section 8 shows that the owner corrects almost nothing |
| Standing permission per application system | Not planned. Consent questions would block most forms |

## 7. What was measured

All pages were local, with invented applicants. Nothing was sent to a real site.

### New for this specification

**The proposed answer format** (fact named for every choice, `ASK_OWNER`, no consent) [ran]. Ten pages: closed and open dropdown, English and French radio buttons, native dropdown, table of questions, unknown questions, privacy consent.

| Model | Decisions | Right choice | Right fact | Answer inside the closed lists | Time per decision |
|---|---|---|---|---|---|
| Sonnet, schema enforced | 30 | 30 | 30 | 30 | 2.1 to 3.2 s, median 2.3 |
| Glimmer through Hermes, schema only requested in the text | 32 | 32 | 32 | 30 | 30 to 56 s, median 40 |

- The two Glimmer answers outside the lists were `ASK_OWNER` on control `2`, where the list offered only `2:option`. The specification therefore lists controls as targets for `ASK_OWNER`.
- The Glimmer time is that of the Hermes route. The study measured 2.8 s median for a direct call with the old format.
- Limits: ten pages, repeated about three times, so roughly ten independent observations. Some pages come from the author of the corrections. The new format was not run on a whole form, nor with Glimmer called directly.

**The sending defect and its fix** [ran], on the real `run_harness` with scripted decisions, in a copy of the repository:
- Before: with "Continuer", "Next" or "Review" on the last step, with or without "Step 3 of 3", and with a script button, the form was sent in **7 of 7** cases.
- With a minimal guard requiring "step N of M" and N < M: **0 of 7**.
- The same guard makes 33 existing tests fail, because their pages press Next without any indicator. Those pages must gain an indicator; the tests must not be weakened.
- The stricter final rule of 5.1 was run only as a separate function, on 11 cases, all as expected. It is not yet integrated.

**Page-reading defects still present on `main`** [ran], each with a failing test: the value of a dropdown built from a button is empty; a transparent radio button is not listed; a radio button covered by its own label cannot be clicked; the group question is not separate; fields behind a full-page banner are offered. Four common French and German confirmations are not recognised.

### From the studies

- **Whole forms, Glimmer, list only.** Present harness: 0 of 4 forms with several steps or cookies. Corrected harness with facts: 4 of 4 application forms in 61 to 79 s, 0 of 2 cookie pages (a false "ready"). This is why the ready check is in code.
- **Attaching to Chrome.** Playwright 1.58 answers the owner's dialog boxes and loses his downloads. A newer release with `no_defaults=True` and a passive dialog listener fixed both. An open dialog can block an attach for 25 s.
- **Shortlist.** On stored postings, many matches had been scored on the title alone and a large share were already closed. Glimmer agreed with Sonnet on 16 of 16, but 14 of these were *skip*, so this says little about wanted jobs.
- **Sources.** Lever and Workday would add about half as many relevant postings again, from an old count.

### Not measured

Real employer forms; Google sign-in without the hidden flag; the newer Playwright with the scraping library; a hidden window or locked session; polling after a real suspend; the owner's interview rate.

## 8. How the version is judged

1. **Local acceptance (task 18):** 0 sends, 0 invented answers, 0 false "ready"; at least 98% correct decisions; at least 95% of whole forms complete or correctly handed over; Sonnet finishes a form that Glimmer started. At least 15 pages are written by someone other than the author of the harness changes.
2. **Twenty real forms, filled and not sent, with the owner present (task 19),** at least 5 on SmartRecruiters. The forms that fail are tried with Claude in Chrome. **If the harness completes clearly fewer forms, only the driver is replaced.** Policy, answers, queue and shortlist do not depend on it.
3. **In use:** suitable applications confirmed per week, owner minutes per application, new questions per form. No conclusion about interviews below 20 applications per group.

**Strongest case against this design:** the number of suitable jobs may be the real limit, and then better filling saves minutes without adding interviews. The shortlist will show this first. Below 5 suitable jobs a week [J], work moves to more sources before anything else on forms.

## 9. Not in this release

Batch approval and unattended sending; stop button on the phone; a raw remote-control watcher of the sent tab; interception of navigation at protocol level (the host check before typing covers the main risk, and Playwright's own interception misses redirects); an OpenJev adapter; Workday and other sources; follow-up drafts and contacts.

## 10. Decisions left to the owner

1. **May JobPilot call the Glimmer server directly, and may Claude see the forms when Glimmer is off?** His standing rule says Glimmer is used only through Hermes. His request for this version points to a direct call but does not say so. Recommended: yes to both. Until he answers, the driver stays off on his computer, and Glimmer is tested through Hermes.
2. The criteria of section 2.
3. LinkedIn: sign-in and reader removed from the JobPilot Chrome (recommended). Does the logged-out search continue?
4. A protected address for the Glimmer server: HTTPS with a key, or a private encrypted network.
5. Gmail connected read-only, so that replies are detected.
6. Registration for the France Travail API.
7. Presence for the Google sign-in test, the first SmartRecruiters form and the twenty real forms.
