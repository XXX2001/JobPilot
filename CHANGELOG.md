# Changelog

All notable changes to JobPilot are documented here. Format loosely follows [Keep a Changelog](https://keepachangelog.com/); version 1.0.0 is the first release. The entries below it are grouped by change, with the date the merge landed on `main`.

---

## 1.0.11 — 2027-01-02

- **A complete form is no longer held by the job's own advertisement.** Where the posting stands on the page of the form,
  its duties, benefits and company history are recognised as the advertisement that JobPilot already has. What an
  advertisement takes from the applicant (a fee, a subscription, passing on the CV, a talent pool) still holds the form.
- **Names of links in the site's menu and footer no longer hold a form.**
- **A second look.** When a form is complete and only the words of the page hold it (a line, a heading over a field, a
  logo without a description), Claude Sonnet reads these items and says whether sending binds the applicant to anything.
  The same holds for an unusual name of the send button, a hidden value and a form of which the model was unsure.
  Only a clear "harmless" lets an item pass. Answers without proof, unread pages and CAPTCHAs never get a second look.
- The hidden key of a form and the words "No file selected" are no longer taken for an answer or a stored document.
- **A form that failed by a fault that is repaired since is tried again once per repair**, not once in all.
- Among equally good jobs, those with the job site's own form are picked first.
- An adapted CV that is older than the base CV is made anew.

---

## 1.0.10 — 2027-01-02

- **The duties of a job no longer hold its form when they stand in one text with line breaks.** The posting is now
  remembered line by line. The same words inside the form still hold it.
- **A list whose entries come late from the server is answered.** JobPilot waited 1.5 seconds after the press and then
  gave the question up. It now waits up to 6 seconds.
- Forms that were held by these, or by the declaration repaired in 1.0.9, are tried again first.

---

## 1.0.9 — 2027-01-02

- **A declaration of having read "the conditions of your application" is ticked** when the settings allow such boxes. Any
  other condition, fact or offer in the same text still holds the form.
- **Markup inside a field's name is removed.** One site names its salary field with raw HTML. This hid the star and the
  question, so the stored answer was not given. "... pour ce poste" is known as the same question.

---

## 1.0.8 — 2027-01-02

- **Pay and duties of the posting no longer hold a complete form on a page that draws itself anew.** 1.0.3 knew them only
  above the "Apply" button, and only in the same element. One live page has the button at the top, redraws everything
  when the form opens, and shows the pay beside an icon. Checked there. The same line on the form still holds.

---

## 1.0.7 — 2027-01-02

- **A chat window that opens over a posting is closed.** It covered the "Apply" link, so JobPilot scrolled for six
  minutes and never reached the form. Only a button that names the chat is pressed, once for a page. Checked on a live
  page: with the chat closed, the link is read and its form opens.
- **"Continuer sans accepter" on a cookie banner is pressed also when the fields are still empty.** JobPilot took
  "Continuer" for the next step of the form and held it. The banner stayed in front of the fields, and nothing was filled.

---

## 1.0.6 — 2027-01-02

- **No form waits for the owner at the Send level**, also not a job that they queued themselves. Each form ends as sent,
  not sent with its reason, or possibly sent. Older open forms are settled the same way.
- **A complete form that a repaired fault held is tried again first**, then repaired and answered ones, new jobs, and
  passing failures. A job whose form may have been sent is never tried again.
- **A doubt is settled by proof only:** a new confirmation on the page, LinkedIn's own list of applications, or the
  employer's e-mail. A missing entry proves nothing.
- The country of an address that the site took from the job is set to the applicant's own. City names are found in other
  languages ("Athènes"). A phone country that is chosen late clears the earlier finding.
- New columns on `prepare_requests` (migration `x03_form_outcomes`).

---

## 1.0.5 — 2027-01-02

- **A label that is tied to no field names the one field of its row.** Simple forms showed JobPilot only their example
  texts ("John") and "No file selected", so the CV was not attached. Checked on a live page.
- **A consent box that the page only draws counts as a field.** After "Next", such a step looked empty, and JobPilot
  believed that the application might have been sent. The job was lost. LinkedIn draws its boxes this way.
- **A bare "J'accepte" is ticked again when the whole text beside it declares having read the employer's own notice.**
  1.0.3 had stopped this. Any other text beside the box still holds the form.

---

## 1.0.4 — 2027-01-02

- **The country of a phone number can be chosen where each row of the list holds a radio button.** 1.0.2 refused to press
  such a row. Checked on a live page: the old code could not change the country, the new one did, both ways.

---

## 1.0.3 — 2027-01-02

- **The text of the posting is no longer read as an agreement.** Salary, duties and deadlines that stood on the page
  before the form opened do not hold a complete form. The same words beside the send button still do.
- **One-page forms:** the phone number with its country, the city with suggestions, and a cookie banner that covers
  the fields.
- **"Do you agree to tell us ...?" about something personal is declined.** The personal question itself stays empty.
- **"Have you worked for this group?"** is answered with no when the CV shows no such employer and a second look agrees.
- **A required "I accept" box** is ticked only when the page says what it accepts and your settings allow it.
- After a cookie banner is refused, JobPilot looks for the "Apply" button again.
- A first press with sending cut off no longer counts as a possible send when every request is proven stopped.

---

## 1.0.2 — 2027-01-02

What still stopped complete or nearly complete forms on the first day:

- **Your own "Thank you for your consideration" is no longer taken for a receipt.** A review page repeats the cover
  letter, and its last line looked like the confirmation of an application that was already sent.
- **A list behind a button is one field.** JobPilot opens it, reads all its entries, chooses, and checks what the page
  shows, in one turn. Before, the open list hid the fields below it.
- **The country code and the phone number belong together**, also where the chosen country lies over its search field.
- **The country of your address comes from your profile**, not from the job, and only under a heading of an address.
- On a review page JobPilot no longer goes back through an "Edit" button, and it says more exactly why it holds a form.

---

## 1.0.1 — 2027-01-02

Three forms of the first day ended "not sent" although the forms themselves were in order. What held them falsely:

- **LinkedIn's notice may name the system behind the form.** "Application powered by" and one word, then the notice
  word for word. Anything more still holds the form.
- **The e-mail address of your LinkedIn account may go with a form of LinkedIn itself**, when it is the only one that
  LinkedIn offers there, your name stands in that form, and nothing over the field speaks of somebody else. The application says which address was sent. Any other address holds the form.
- **"Your title: Laboratory Technician" on LinkedIn's form is a job, not "Ms".** Another form of address still holds it.
- **LinkedIn's counter of notifications under the "Next" button** is no longer read together with the e-mail field above
  that button.
- **"Have you worked for NAME?" gets its "no" when the posting calls the employer "NAME ANIMAL HEALTH"**, if your
  papers name it nowhere. "NAME Logistics" is another company, and a name that is an ordinary word gets no answer.
- **An upload that only says "No file selected, Choose File" is named by the words around it**, when those are "Resume"
  or "CV" and nothing else.
- **A page with thousands of empty lines is read at once.** A list of countries made of web components leaves them in
  the text, and one pattern of JobPilot needed half an hour for it. Nothing else was served meanwhile.
- **One form can no longer stop the whole program.** Work that holds the program for more than 30 seconds is now ended where it
  stands, the log names the place, and only that form ends.
- **A box "I accept" that stays open tells what the page says beside it**, so that the reason can be read.

---

## 1.0.0 — 2027-01-02

The first release with a version number. The entries below tell how it was built.

**What JobPilot does.** It searches job sites and the sites you add by their address, reads and sorts the postings,
adapts your CV to a job where that is needed and passes its checks, and fills the application form in its own Chrome.
At the level **Send** it sends the form itself and asks nothing: a form it picked ends sent, not sent with a reason, or
not confirmed (it may have been sent; never tried again). Today and the Tracker list what was sent. You choose the models; the owner runs it with
Claude Sonnet and a small decision model.

**The daily routine.** From the level Find on, each board is searched again once a day. Where JobPilot picks the jobs,
it first finishes the jobs already found, and within the active hours applies to those in "Apply first", then
"Worth a look":
by default at most 10 sent and 30 forms started a day, and a second try for some failed forms. It keeps the computer
awake meanwhile (GNOME, the screen stays on), and waits when no model answers or the network is not back.

**Limits.** It runs only while the computer is on and JobPilot runs. It never makes up an answer on your right to
work, nationality, health, criminal record or pay. LinkedIn and Indeed prohibit automation: their public pages are searched
signed out, and use of your sign-in there is off until you switch it on. A sent application cannot be recalled.

**Not proven.** Few real applications have been sent. Account creation, second tries, the newest rules for forms and
the opening of a form behind an "Apply" button have not run on a live form. What was seen live is in
[status](docs/status.md).

---

## A calmer look — 2027-01-02

- **Every screen has a new look:** larger text, cards without borders, one sentence on top that says what matters now,
  and rows that open for their detail. Dark until you choose light. On a phone the five screens are tabs at the bottom.
- **Today says what was sent, what was stopped and why, and what comes next.** What works is folded; what is broken shows.
- **Three words for a form or an application, the same on every screen:** sent, not sent, not confirmed. A form that may
  have been sent is never listed as not sent, and has **Sent** and **Not sent** to press.
- **CVs and letters are listed by job title and employer**, no longer by a number.
- **Errors are sentences**, and a list that could not be read no longer looks like an empty one.
- **Moved:** the reason, the labels, Skip and the link of a job are in its opened row; "Preview today's matches" is under
  the three dots on Jobs; long explanations and technical details are folded. Nothing that you could do is gone.
- **Removed:** jokes, emoji, and figures that said the same thing twice.

## A day without you — 2027-01-02

- **The computer stays awake during the active hours** while JobPilot picks and sends by itself and the limits of the
  day are not reached, also in the wait between two forms. At night it may sleep. The screen stays on meanwhile, because
  a power saver that runs as root saw only that kind of hold.
- **What a search round left over waits for the next day's jobs too.** Two searches of yesterday could run beside jobs
  that were still to be applied to. A round has one day, also one of "Scan for Jobs". The status line says what the
  rest waits for.
- **A form model that is silent for hours costs one form, not one each half hour.** JobPilot first asks it one small
  question, and the job keeps its try.
- **After a sleep no form starts before the network is back** (Linux).

## Forms behind a button that sends — 2027-01-01

- **An "Apply" button that opens its form only by sending a request is pressed.** JobPilot still refuses that request in
  your browser, where the site may know you. It presses the button once in a second browser that holds nothing of yours,
  after a check that both show the same job, and opens the address where that led. Seen on France Travail and on a common French application system.
- **Fixed:** "Add to my selection" beside a posting was taken for an empty required field, a job search that shares a form
  with "Apply" for the application, and a cookie notice that speaks of recruitment was left open.
- **An "Apply" button below the screen is brought into view** before a run ends without a form.
- **Still yours:** an employer who only gives an e-mail address, and a form that the site shows under the same address.

## Forms on any site — 2027-01-01

- **A notice about cookies or tracking is refused in many more words** ("Je refuse", "Non merci"). A notice that only
  offers "Accept" and "Manage" is left alone, and its switches are no questions.
- **A page that asks how you want to apply:** JobPilot takes "Apply manually", else your CV from the device. It never
  takes the way of LinkedIn, Indeed, Google and alike on an employer's site.

## Nothing waits for you — 2027-01-01

- **A form that JobPilot picked ends sent, or not sent with a reason.** Its tab is closed at once, and no question or
  alert goes to you. A job that was not sent is tried once more after a day or an update. One that may have been sent is
  never tried again. Forms that you started keep their tab.
- **JobPilot answers what you stored no answer for:** yes to nights, travel, mobility and an early start; no to a licence,
  a registration, an earlier job or a relative in the company that your CV and answers do not show (to nothing outside
  this short list); your languages only at the level that is asked for; and any fact that
  they or the posting state. A second look tries to refute each answer. All are listed in Settings, Answers.
- **Never made up:** work permit, nationality, age, health, criminal record, pay and private matters. "Prefer not to say" is
  chosen where the form offers it.
- **An answer of yours is a limit.** With a notice period stored, JobPilot does not say that you can start at once, and
  with "only within Lyon" stored it does not say that you are mobile.
- **Left alone:** stay signed in, newsletters, tracking, "I have a preferred name", save this job, optional documents.
- **Fixed:** a privacy notice that speaks of its "content", terms accepted "by applying" in a box without a mark, and
  the country of a phone number behind a plain button that shows only a code.
- **Accounts on employer sites work on more pages:** a hidden box for robots made JobPilot miss the account page of a
  common application system, so no account was ever opened there. It also follows "Sign in with e-mail", and signs in
  after a sign-up that ends on the sign-in page.
- **Fixed:** a consent that JobPilot had accepted was open again on the last page of a form, which was then not sent.
  The last page is also read to its end at once, not with one look of the form model per screen.
- **The sign-in box and the job search of a site are no longer taken for the form.** "Stay signed in" is not asked.
- **Picked forms that were left open before are closed.** Their jobs get a second try only where the record of the form
  proves that no sending button was pressed and the tab shows no confirmation. A tab that you use is left alone.
- **Second tries wait for new jobs** and are at most ten a day. A model that stops answering costs a job no try.
- **A sign-up whose end JobPilot did not see is not made twice**, and one that also took your name or a file and led to
  no form counts as possibly sent.

## A first visit to your own sites — 2027-01-01

- **Adding a site takes one address.** Its names come from the address, and a company name can be added.
- **Add any company site by its address, also a plain home page.** JobPilot visits it once, signed out, finds the list
  of jobs, learns how to search it and how to read it, and keeps that. Every later visit needs no model.
- **Settings, Custom sites** shows for each site whether it is known, since when, what the last visit found and what
  went wrong, with a button to learn it again. When the jobs are on another host, you are asked once.
- **A feed of the search is used where the site names one** and it begins with the newest job.
- **Known sites are searched with the job boards**, in the same daily round, after the jobs already found are done, and
  their postings are read. Adding a site starts its one visit and nothing else, also at level Off.
- **A site that can only be searched for one place** says so under its name.
- A site that JobPilot could not learn is still searched by the browser agent when you press **Scan for Jobs**.
- **The search words of the first visit are typed into the search box of the site**, one search, signed out. Later
  visits open the address that this search led to.

## Job sites as data — 2027-01-01

- **A job board is now one entry of data:** how its search is written as an address, and how its pages are read. One
  algorithm searches and reads them all.
- **Indeed and Welcome to the Jungle can be searched in the JobPilot Chrome** like LinkedIn (`CHROME_SEARCH_SITES`).
  Nothing is switched on by this change, and neither has been tried live.
- **A page that JobPilot cannot read is shown to the model once**, which writes a new map or says that it is a notice.
  A notice stops the site at once. The model no longer gets the parts of a signed-in page with your name and messages.
- **Fixed:** a site that searched another country than yours no longer fills the queue with jobs marked as yours.
- **Fixed:** "Paris (On-site)" and "Paris" are one place, so one job found twice is one job. Stored jobs are updated.
- **Fixed:** a posting waits up to 30 minutes until its title was judged, which saves pages on jobs that are rejected.
- **Fixed:** countries written with three letters ("FRA") are understood.
- **Public job feeds take turns.** One request every 2 to 5 seconds per host, and a refusal stops every feed of that
  host for as long as it asks. They also wait until the jobs already found are done.
- **Custom sites are visited one after the other**, and a site that refuses gets no second attempt.

## One file for each upload field — 2027-01-01

- **Fixed:** a site that puts a new, empty upload field in place of the old one after each file got the same CV again
  and again, until the form stopped (57 times on one form). Each field now gets its document once, and once more only
  when the page neither shows nor refuses it. An older file of the same name on the page no longer counts as the new one.

## What was sent — 2027-01-01

- **The Tracker opens on "Sent":** every application that reached an employer, newest first, with the time, the posting,
  how the sending is known and the latest reply. A second group, "Maybe sent", holds what JobPilot cannot tell, with
  **Sent** and **Not sent**. Counts for today, the last seven days, in all, and replies. The board is the next tab.
- **"Heard back" and "Add note" on the board work again:** the server refused both.
- **The CSV export** also holds how each sending is known (`confirmation_source`, `confirmation_evidence`).

## Apply first, then search — 2027-01-01

- **No search starts before the jobs already found are done:** read, judged and applied to. The search still starts once
  a day at most. What JobPilot cannot do by itself holds nothing back: forms left to you, and sites that
  refuse. Your own click on the search button searches at once.
- **JobPilot also applies to the jobs in "Maybe"**, after those in "Apply first". Only a job that the model rejected is
  left out.

## One stop for your LinkedIn account — 2027-01-01

- **Forms and the page reader share one stop.** When LinkedIn refuses a page, asks for a check or asks to sign in,
  JobPilot opens nothing there for 24 hours, whichever of the two met it. The jobs keep their place in the queue, and
  the page says why they wait.
- **A LinkedIn form that meets such a page ends before anything is filled.**
- **A new page layout stops only the reader**, not the applications.
- **Fixed:** a CAPTCHA on an employer's site paused the LinkedIn jobs when LinkedIn had led there. It pauses the
  employer's site.

## A simpler backend — 2027-01-01

- **One path fills a form**, one path stores a found job, and one reader knows LinkedIn's job cards. Second
  implementations are gone, and states that were strings or flags are types.
- **Removed:** the older form fillers and the decision-model driver. Without a form model JobPilot fills nothing, keeps
  the job and says so. Settings that nothing read are gone too, and addresses that no page called.
- **Fixed:** a form that hides after its last value was typed, and a form that you sent in its tab during the review
  and then cancelled, no longer count as "not sent".
- **Fixed:** `data/logs/jobpilot.log` ended a moment after each start. It now keeps every line of JobPilot, and of
  libraries only the warnings.
- **Lint rules for generated code**, strict types in most of the backend, and a check that every test checks something.

## Fewer stops — 2027-01-01

- **An "Apply" button that only opens the form is pressed by JobPilot**, on sites where you have no account. Until the
  form is there, the browser refuses every request of that tab that could send something.
- **Inferred answers:** a question without a stored answer is answered from the CV, checked by a second look, and kept.
- **Fixed:** the list of years by skill could be typed into a field as it stands.
- **Waiting forms stop the queue for one hour at most**, not three.
- **Fixed:** a message that a job page sends while JobPilot leaves it counts as a possible send.
- **Fixed:** the search in the JobPilot Chrome got no turn while forms stopped for you one after the other. A form left
  to you keeps the Chrome free of searches for 3 minutes, not 15.

## An architecture model in the repository — 2027-01-01

- **`docs/c4/` holds a LikeC4 model** of the system, with the code line behind each arrow and a check of those lines.

## A daily loop — 2027-01-01

- **The search repeats every day by itself** (`SEARCH_REPEAT_HOURS`), and a form that stopped early is tried once
  more when nobody used it.
- **One level of automation:** Off, Find, Prepare or Send.
- **Every job of a board search is kept.** A small decision model may reject a clearly wrong title, and the form
  model judges the rest.
- **LinkedIn can be searched in the signed-in Chrome**, for France and Greece (`CHROME_SEARCH_SITES`, off by
  default). The way into a results page is saved after the first visit.
- **One automated try at a reCAPTCHA** on a form that autopilot may send, when nothing else is missing. The page is
  watched until the click, so that nothing is sent twice.
- **Fixed:** the CAPTCHA solver could wait for ever and stop the whole app.

## Simpler screens — 2027-01-01

- **Five screens in the menu instead of eight:** Today, Jobs, Applications (tracker, inbox, statistics),
  Documents (CV, letters) and Settings. Every old address still works.
- **Today starts with the loop:** new jobs, sent today out of the limit, what waits for you and why, and
  the automation level.
- **Settings has four groups instead of eleven tabs.** Old `?tab=` links open the right section.
- **A flat look** in dark and light: one font, one green accent, no decorative animation, and no request to a font
  service.

## Adzuna removed — 2026-12-28

- The Adzuna job source, its keys and `POST /api/jobs/search` are gone. Old `ADZUNA_*` lines in `.env` are ignored.

## Sites and accounts — 2026-12-28

- **`./jobpilot setup`** opens the sign-in pages of Google, LinkedIn, Indeed and Welcome to the Jungle
  in JobPilot's own Chrome and says where a session is present. You sign in by hand, once.
- **`./jobpilot start --chrome-profile PATH --sites LIST --autopilot`.** The first two are remembered.
- **One switch per site** in Settings, Sites, now also for Welcome to the Jungle. LinkedIn and Indeed
  prohibit automation and may restrict your account.
- **Forms are filled at a person's pace** (`INPUT_PACE`). Text is inserted, not typed with keys, so
  a page that moves the focus cannot make JobPilot press a button. A field that the page changes
  while it is filled stops the run and is named.
- **One account per employer site.** Settings can generate the shared password.
- **Emailed codes** are read from the mailbox of your own address, spam included. A code shown in
  the list of unread mail is used without opening the mail. Otherwise JobPilot opens it, only when
  the site or its application system sent it, and it becomes read. When a Google sign-in is missing
  you are told at once.
- **One lasting Chrome.** A run starts it when needed, its tabs open behind yours, a crash no longer
  blocks it, and a site you are signed out of is paused instead of failing for each job.

## Queue screens — 2026-12-28

Open JobPilot, tick the jobs worth applying to, press Prepare, and come back to filled forms.

- **The queue shows the judgement first.** "Apply first", "Worth a look" and "Probably not", in the
  same order as Today, each job with the reason, a quotation and what is missing. Jobs JobPilot
  would skip stay in view until you have marked 15 good matches and it skipped none of them. Press
  Yes or No at "Good match?" to correct it; Today follows your answer too. Skip, and an answer that
  moves a job, can be undone. A job found by two searches is one row. Closed postings and jobs you
  refused are behind a link.
- **Prepare takes the ticked jobs.** A LinkedIn or Indeed job asks for the employer's link when you
  tick it. A job that cannot be prepared says why, and one press prepares the others.
- **"Waiting for you" lists what each form needs:** the questions it left open, the new answers to
  check, a sign-in or a CAPTCHA. The known answers are folded. An answer you save there is stored
  for the next forms. Consent and sensitive questions are named, to be answered in the tab only.
- **"Sent" and "Not sent" are always your click,** in the queue and in the tracker, also for old
  applications. When you come back to JobPilot it reads the waiting tabs once and marks an
  application as sent only when the site confirms it. After "Not sent", or when a form stopped, one
  press prepares the job again, with the same link or another one.
- **The filled answers of a form are deleted** soon after it leaves the list.
- **The queue says why it waits,** with the time of the next form on your clock.
- New keys on the queue: `x` ticks the focused job, `p` prepares the ticked ones. "Review & Apply"
  takes the ticked jobs, or all of them when none is ticked.
- The menu becomes a row of icons on a phone. The tracker loads every application, not the last 50.
- A new match on Today goes to "Apply first", where a reload shows it, and not by its score alone.
- Errors in the queue and the tracker are sentences, no longer raw data.
- A JobPilot Chrome that crashed no longer keeps a new one from starting until JobPilot restarts.
- The form model screen says that your stored CV, with your contact details, is sent when a form asks
  an open question.

## Prepare queue (backend) — 2026-12-28

Pick several jobs and JobPilot fills their forms one after the other, in its own Chrome. Each filled
form stays open for you to check and send.

- **You always press Send.** Nothing starts for a job you did not pick, and never two forms at once.
- **At most three filled forms wait for you.** Between two forms JobPilot waits 8 to 12 minutes on
  the same site and 90 seconds otherwise. A site that asks for a CAPTCHA or refuses the page is left
  alone for 15 minutes, then 30, up to a day. All of this, and the daily limit, is read from the
  database, so a restart does not shorten it. `APPLY_MIN_GAP_SECONDS` is no longer used.
- **No second form for the same job.** While an application may have been sent, or its filled form
  can still be sent, no new attempt starts, also through a second listing with the same application link. "Apply"
  follows the same rules, and tells you when the next form can start.
- **"Not sent" gives the job back** after JobPilot has closed the old tab. If the tab cannot be
  closed, it says so; if it seems to show a confirmation, or is not known, it asks you to look first. A tab you closed is no proof of anything:
  JobPilot asks.
- **When the form model or Chrome does not answer, the picked jobs keep their place** instead of
  failing one after the other.
- **After a restart in the middle of a form, that form is not started again.** It is listed as
  interrupted.
- **LinkedIn and Indeed jobs ask for the employer's link** unless you switched the site on.
- **Phone alerts name no site and no employer.** One summary a day ("3 forms ready, 2 questions");
  sign-ins and CAPTCHAs at once.

## Form model, third part: ready check, settings, acceptance — 2026-12-27

Specification: [`docs/superpowers/specs/2026-12-27-form-model-design.md`](docs/superpowers/specs/2026-12-27-form-model-design.md).
"Apply" now uses the form model chosen in Settings. The queue that prepares several forms is not
built yet.

- **"Ready" is decided by code.** JobPilot scrolls through the form and calls it ready only when no
  required field is empty, no field is refused, every value is still there, the CV is attached and
  no question is open. Required dates, months and sliders count too, also when only an asterisk
  marks them. An error message, a closed section with fields, or a part that is still loading stops
  it. Otherwise you get the list of what is missing.
- **More required fields are recognised:** other star signs, a star beside the label, "(required)",
  "(obligatoire)", "(Pflichtfeld)", an icon or a word for screen readers in the label, a note that all fields are required, and lists drawn by the page
  that JobPilot cannot read. A required list still on its first entry is asked, unless one of your
  answers says the same. Fields left out of a very long page, and a send button that is still
  disabled, stop "ready" too.
- **Refusals written as plain text count.** An error that appears beside a field, or beside the CV
  ("Only PDF files are accepted"), is reported with its words.
- **An early step is never called ready.** The step counter and the step bar are read first, whatever
  the button is called, also "Part 1 of 3", a bare "2/4", and a step list or progress bar without markup for screen
  readers. A page whose only button is unknown is not called ready
  either. JobPilot goes on to the next step when the step bar proves that one follows,
  and otherwise names the button for you to press. "Save and next", "Next: Experience", "Nächster
  Schritt" and "Passer à la suite" are recognised. A counter of the recruitment ("application, call,
  meeting") is not taken for one of the form.
- **When a press may have sent the application, nothing is called ready.** A language list or a
  newsletter box left on the page no longer counts as the form. The doubt ends only when the page
  shows the next part of the form: a survey on a thank-you page is not one.
  A page that thanks you, or drops the form, right after the CV went in counts as such a press.
- **On a page without a form, JobPilot follows links only.** Any other button, such as "Candidature
  express" or "Postuler", may send a stored profile: JobPilot tells you which one to press and goes on
  after it. "Read more" is passed over.
- **Optional fields left empty, and values the site filled in itself, are listed for you.**
- **Your work stays in the tab.** When a model stops, or a limit is reached, the tab stays open and
  the message says why, what was filled and what is missing. A "Next" that the step bar proved
  harmless no longer makes JobPilot say that the application may have been sent.
- **Step bars.** A step bar beside the form, in a navigation element or with a marked current step,
  is accepted as proof. A bar that is at its end contradicts "step 1 of 4".
- **Cookie notices are refused when they offer it,** also those that speak only of partners and
  personalised advertising. A box that ticks all others is never ticked, and every declaration in
  a list is shown to you separately.
- **Pages are read better.** Transparent radio buttons without labels, file inputs without a name,
  German names for CV and cover letter, and two lists that share one identifier.
- **A title is never guessed.** "Madame" or "Mr" is chosen only from an answer that states it, not
  from your first name. Otherwise the question goes to you.
- **A press that shows no reaction is never repeated.** When a step looks the same after "Next",
  JobPilot asks you to look at the tab first and does not press again by itself. A running clock or an
  error text in the step line is not progress.
- **A box in a list is ticked only when one of your answers proves its own words.** Other boxes,
  signature fields, permissions such as "Do you authorise us to contact..." and a "Next" that means "I
  agree", however it is worded, are yours. A visa question, or whether you need a work permit, is answered only
  from a visa answer; "May we..." is always yours.
- **A value the page changed is noticed:** 3.5 turned into 35, or another country code before your
  phone number. The same number in another format is accepted.
- **CAPTCHA** goes to you even when the page also has text fields. Your waiting time does not count
  as working time. Personal data is not typed on an unknown host: the message says what you can do.
- **Settings** have new tabs: form model (with what is sent, before you confirm), criteria, and
  answers. The setup wizard asks for the first two. LinkedIn and Indeed show whether they are on.
  A mistyped server address is reported as such.
- **Acceptance test.** `scripts/diagnostics/form_acceptance.py` runs the driver on 25 invented forms
  in English, French and German and judges it by what a local server received.

## Form model, second part: form filling, shortlist, service — 2026-12-27

Specification: [`docs/superpowers/specs/2026-12-27-form-model-design.md`](docs/superpowers/specs/2026-12-27-form-model-design.md).

- **The form model chooses from closed lists.** At each step it selects a field, one of your facts
  and an option that exist. Code types the value. When the first model does not answer, the second
  continues on the same page. Questions without a fact are collected for you.
- **"Yes" and "No" need a fact about that question.** Otherwise the question goes to you. Answers
  in new words are marked as new for your review.
- **Nothing is sent by a side effect.** Fields, uploads and choices whose script sends the form are
  left to you, as are "Quick apply", "Send now? Yes/No", a typed signature and a "Next" that means
  "I agree". If a page sends by a hidden script, JobPilot stops, keeps the tab open and asks you to
  check; it does not try again. The same holds when you pressed the button and the page did not react.
- **More questions stay with you:** data storage and sharing, being contacted again, chronic
  illness, adapted workplace, criminal record, in English, French and German. Links that accept
  terms, and banners that mix cookies with other terms, are included.
- **Sites.** LinkedIn, Indeed and Welcome to the Jungle are opened by you, not by JobPilot, also
  when a short or company link leads there. LinkedIn and Indeed can be enabled in `SIGNED_IN_SITES`.
- **The reason is shown** when the form model stops. The tab stays open, and no older form filler
  runs after it. A dialog box you left open is not closed.
- **Stored answers.** Your answers can be reused. An answer about one employer is not given to
  another; when this is unclear, JobPilot asks again.
- **Shortlist.** New postings are read in full and sorted into apply, maybe and skip, with a quote
  from the posting. A posting published again under a new number, renamed, or whose text appears
  later is judged again. Missing requirements, or a salary that is not stated, give "maybe".
- **What is sent.** Settings say what each choice sends to a model, the shortlist included. The
  CV's heading, comments, addresses, links and dates are removed as far as they can be recognised.
- **Phone alerts name no job and no employer**, and hold no link.
- **Service.** `./jobpilot install-service` starts JobPilot with the session, and a timer
  reports when it does not answer. `stop` also stops that timer. The computer stays awake only while
  postings are read.
- **Sources.** Server faults, sign-in pages and French, German or generic "are you human" pages
  count as blocked. A board that has moved no longer marks its jobs as closed.

## Form model, first part: safety, page reading, sources, mail — 2026-12-27

Specification: [`docs/superpowers/specs/2026-12-27-form-model-design.md`](docs/superpowers/specs/2026-12-27-form-model-design.md).
The new form model is built and tested, but not yet used to fill forms.

- **A "Next" button no longer sends an application.** JobPilot presses Next, Continue or Review
  only when the form's own step bar shows that another part of the form follows. Otherwise it asks
  you to press it and continues afterwards. It never presses twice on a slow page. A button that
  submits the form is not pressed because of a label such as "Save resume" or "Accept", and
  "Accept" is pressed only on a cookie banner.
- **Pages are read better.** Styled radio buttons and checkboxes, dropdowns built from buttons,
  group questions and long country lists are found. Fields hidden behind a banner are not offered.
  Passwords shown as text and verification codes are kept out of the element list.
- **Consent and private questions stay with you** (health, disability, origin, criminal record,
  declarations, terms). A checkbox standing alone is treated as a declaration unless its meaning
  is known and harmless.
- **JobPilot Chrome.** Attaching no longer answers your dialog boxes or moves your downloads. The
  flags and packages that hid automation are removed. A site that refuses the plain request is
  reported as blocked and is not tried again with another browser. LinkedIn sign-in is offered
  only when `SIGNED_IN_SITES` contains `linkedin`; it is empty by default.
- **Lever** job boards can be added as a source, global and EU.
- **Confirmations** in French and German are recognised, except when the page still asks for
  something ("confirm your address", "step 3 of 4", a visible send button).
- **Mail.** French invitations and offers are recognised. One alert per check, without any private
  detail, is sent when a mail about an application brings an invitation or an offer.
- New database tables and settings (`.env.example`). An interrupted database upgrade can be run
  again. Private addresses were removed from the documentation.

## Bug fixes: job content, applying, mail — 2026-12-27

Plan: [`docs/superpowers/plans/2026-11-28-bug-fixes.md`](docs/superpowers/plans/2026-11-28-bug-fixes.md).

- **Job descriptions keep their requirements.** The prompt sanitizer deleted lines such as
  "Operating system: Linux required."; it now keeps them, logs suspicious ones, and removes only
  prompt syntax, invisible characters and text hidden in the page. To repair stored descriptions,
  press **Settings → Monitor → Refetch job descriptions** once: scores are updated, without
  notifications.
- **CV and letter edits are valid LaTeX.** A `%` no longer cuts the rest of the line, existing
  escapes, commands and `{company_name}` survive, and an edit that would break a table, a comment
  or an environment is skipped. Fonts (`.ttf`, `.otf`) beside a template are copied.
- **The employer's application link wins** over a LinkedIn, Indeed, Glassdoor, Adzuna or Google
  link, in the monitor and in the batch.
- **Applying.** A submit button that could not be clicked leads to a new review instead of locking
  the application, provided the form is still there unchanged. Every error during or after the
  click, and any change of the page before it, stays `needs_verification`. Fields inside scrolling
  panels, modals and embedded frames are found, and scrolling no longer alters a number that was
  just typed.
- **Queue shortcuts work** (j, k, a, m, s, Enter and the review keys). They pause during a scan, a
  confirmation or the help window.
- **Gmail.** The first sync saves its position, an expired position triggers a backfill, and a
  failed download is retried without fetching everything again. French rejections are recognised;
  conditional wording in acknowledgements is not taken for one.
- **Response rate** counts only applications that were sent. The minimum salary field says that it
  applies to Adzuna searches only.
- CI builds the frontend before the backend tests, so the queue shortcut tests run there.

## Native launcher and optional Docker setup — 2026-11-15

- Added `./jobpilot start`, `stop`, `status` and `logs`: prerequisite checks,
  loopback backend startup with a health wait, reuse of JobPilot's Chrome, and
  process identity checks before stopping the backend. `stop --chrome` also closes
  Chrome while keeping its profile and logins.
- Added an optional Docker setup with supervised Chrome, a password-protected
  noVNC view, and loopback-only app/view ports. It runs non-root with dropped
  capabilities, no new privileges, a read-only root and sandboxed Chrome under a
  seccomp profile; sandbox failure stops startup and an unavailable Chrome never
  triggers a fallback browser. API writers and opt-in Claude Code / Codex login
  mounts are documented alongside Docker Engine 28+, monthly rebuilds and private
  remote access through SSH or Tailscale.

## Job-site Google sign-in — 2026-11-15

- The application harness prefers Google on isolated job-site sign-in pages when
  the JobPilot Chrome has a Google session and the profile email is set. Code
  handles popup and same-tab flows, selects the exact profile email, and records
  successful sign-ins in Settings with method `google`.
- Google password, identity/2-step verification and captcha screens stop automatic
  sign-in without typing. A failed Google attempt falls back to the site's password
  form when available, otherwise the owner sees **Sign-in needed on &lt;host&gt;**.
  Application fields and prior application work keep the existing submit guard.
- Routed browser fixtures cover Google account choice, consent and challenges.
  The FANUC/SuccessFactors live check remains for the owner to run.

## OpenJev harness integration — 2026-11-15

- Optional System One harness runs first for ASSISTED and AUTO, including multi-step
  sites, in the JobPilot Chrome. ASSISTED leaves its tab open for the owner.
- Stored LinkedIn/additional answers and the base CV feed profile filling and optional
  writing. Generated and unanswered fields are listed; login/CAPTCHA hand-offs use
  WebSocket and optional ntfy notices.
- AUTO shares Tier 1's review publishing and waiting, corrects harness node keys,
  rechecks approved values and documents, and clicks the recorded submit once.
  Cross-origin review fields are read-only; uncertain submissions never retry.
  The existing AUTO feature flag stays off by default.

## monitor-discovery (discovery monitor + gazetteer scoring) 2026-11-14

Not yet merged to `main` (branch `feat/monitor-discovery`). Spec: `docs/superpowers/specs/2026-11-14-monitor-redesign.md`, phases 1 and 2.

Owner's walkthrough: [`docs/getting-started-monitor.md`](docs/getting-started-monitor.md).

- **Discovery monitor.** With `MONITOR_ENABLED=true` an APScheduler tick (`MONITOR_TICK_SECONDS`, default 30 s) polls the due sources, at most `MONITOR_MAX_CONCURRENCY` (8) at a time, through deterministic HTTP adapters — Greenhouse, Ashby, SmartRecruiters (conditional GET, 60 s), Indeed (GraphQL, 7 min), LinkedIn guest search (5 min) — logged out, with no LLM. New jobs are stored once (`(source, external_id)` identity, `dedup_hash` across sources), scored, matched once and announced by a `new_match` WebSocket frame (live on the Today page) and an optional ntfy POST (`NTFY_URL`; title `New match <score>`, click-through to the posting), sent in the background so a slow ntfy never holds up a poll. The first successful poll of a source seeds it silently; for Indeed and LinkedIn, postings older than the seed are matched but not announced. Failed sources back off (interval × 2^fails, up to 6 h); an authentication failure disables the source and sends one "Source disabled" push.
- **One match per posting.** A job has one match, ever (a rejected one is not matched again). A posting reposted under another company name with the same title, city and description is matched once. Retitled postings are followed instead of stored twice.
- **Monitor API, Settings tab and watchlist.** `GET /api/monitor/status`, `POST /api/monitor/sources`, `POST /api/monitor/sources/{id}/pause|resume`; **Settings → Monitor** lists every source with its interval, last/next poll, jobs seen, median lag and health, with pause/resume. `scripts/import_watchlist.py --ats greenhouse|ashby|smartrecruiters --csv <file>` polls each board of a company CSV once and adds it as a source when one of its jobs is in the owner's locations (optionally `--title-regex`).
- **Gazetteer scoring.** `JobMatcher` now scores with a curated bilingual skill list (`backend/matching/data/skills.txt`): hard filters (location, excluded keywords and companies), criticality-weighted coverage of the posting's skills by the CV, and a title factor. About 2 ms per job, no network. The score no longer includes recency, salary or experience. A posting naming few skills is damped, so two matching skills no longer reach 80.
- **Title-only (provisional) scores.** A card without a usable description (SmartRecruiters, LinkedIn cards not read) is scored on its title: 50 when a search keyword is in the title, 40 when a CV skill is, otherwise 0. The batch no longer pre-generates CVs for description-less cards.
- **Fit engine on the same extraction; embedding stack removed.** `FitAssessment` keeps its shape. `EMBEDDING_*` settings are ignored.
- **Stale scores are recomputed.** Each match records the CV, keywords and skill-list version it was scored on; `new` matches are rescored at startup and after a CV or settings save.
- **Review fixes to the scorer.** A search keyword that became a skill is always covered; a keyword matches a title through its aliases ("Robotique"); a description naming fewer than two skills is scored on its title; a non-technical title gets no score floor; without a CV only the keyword skills are scored. The country filter knows every ISO 3166-1 country, reads ISO codes ("US - New York") and places major cities (`backend/matching/data/countries.txt`, `cities.txt`). Matches record `provisional` and `location_unverified` (migration `m04`): the queue lists title-only matches after the others of the same day and the notification names both. After a CV or settings save, stored jobs without a match (last 30 days) are scored again.
- **Owner skill files.** `$DATA/my_skills.txt` (same format as the bundled list) replaces the skills read from the CV; `$DATA/skills.txt` replaces the bundled vocabulary. `GET`/`PUT /api/settings/skills` reads and replaces the former and rescores stored matches. Example: `scripts/defaults/my_skills.example.txt`.
- **Apply-engine safety.** After the submit click no outcome releases the job for a second attempt (it becomes "needs verification"); the in-flight guard is keyed on the job, not the match; reservations left `pending` by a crash are moved to "needs verification" at startup; the browser agent only accepts confirmation text that appeared after its click and runs under `APPLY_TIER2_MAX_STEPS` (25) and `APPLY_TIER2_TIMEOUT_SECONDS` (300); an empty field mapping never reaches the submit button; the form prompt lists the real form fields.
- **JobPilot Chrome.** `backend/browser/chrome.py` starts one genuine Google Chrome (`google-chrome` on the PATH) on a dedicated profile, `$DATA/jobpilot-chrome`, and attaches to it over CDP; it refuses the owner's default profile. The owner logs into job sites by hand in that window, once. `POST /api/browser/open` starts it and opens the LinkedIn and Indeed login pages not yet signed in; `GET /api/browser/status` reports whether it runs and whether LinkedIn holds a session. The setup wizard (Analytics page) gains step 4, **Accounts**, with both buttons and a reminder not to sign the window into Google.
- **LinkedIn job pages read in the JobPilot Chrome.** Discovery stays logged out. Each newly matched LinkedIn card is opened once in a new tab of the logged-in JobPilot Chrome to read its description and apply method (`easy_apply`, `external`, `closed`), then rescored. Capped at 5 pages per poll and 80 per day (in memory), 6–18 s apart; not on a seeding poll. A closed posting, or one the description puts under the threshold, stays in the queue but is not pushed. Without a usable Chrome (not running, logged out, login wall) the cards stay title-only. The ntfy title names `title only`, `location unverified` and `Easy Apply`.
- **Tests never poll for real.** `tests/conftest.py` forces `MONITOR_ENABLED=false` and an empty `NTFY_URL`, whatever the local `.env` says.
- **One window.** `start.py` opens the app in the JobPilot Chrome (default browser as fallback), `POST /api/browser/show-app` does the same on request, and the Today page shows a readiness strip (logins, sources, AI provider, CV).
- **Applying through the JobPilot Chrome.** The form filler and the browser agent attach to it and work in their own tab; a captcha wait is also pushed to the phone; no cookie file is written while attached. Automatic applications on one site are spaced by `APPLY_MIN_GAP_SECONDS`.
- **Removed.** Stored-password auto-login, the password-saving route (now `410 Gone`) and the Credentials settings tab: logging in is done by hand in the JobPilot Chrome.
- **Not covered by this entry.** No real application has been run end to end through the JobPilot Chrome yet. Not built: Welcome to the Jungle as a monitor source, Lever / Teamtailor / Personio adapters. Automatic final submission stays off by default (`JOBPILOT_AUTO_SUBMIT_ENABLED=false`).
- **Evaluation.** `tests/test_scoring_ranking.py` (12 adversarial postings: every `good` outranks every `bad`) and `scripts/diagnostics/score_report.py` (read-only score report on a database). Measured numbers and known weak spots are in [`docs/matching.md`](docs/matching.md#7-evaluation).

---

## production-readiness (Docker + Windows install) 2026-06-18

Makes JobPilot easy to install and run for Docker and Windows users, and hardens the container for production.

- **Provider-aware config, no forced Google key.** `GOOGLE_API_KEY`/`ADZUNA_*` are no longer unconditionally required — a local OpenAI-compatible model boots with zero cloud keys. `Settings.validate_runtime_config()` checks only the credentials the *chosen* providers need and the app fail-fasts at startup with a clear, actionable message (`tests/test_config_validation.py`).
- **Interactive setup.** `scripts/setup.sh` / `scripts/setup.ps1` pick a provider (local / Gemini / OpenAI / Anthropic), write a valid `.env`, and generate a persistent `CREDENTIAL_KEY`. The full `install.{sh,ps1}` installers now delegate their `.env` step to these.
- **CREDENTIAL_KEY persistence fix.** Documented + warned: in a container the key can't be auto-persisted, so it must live in `.env` (the setup script ensures this) or saved credentials break on restart.
- **Docker hardening.** `shm_size: 1gb` (fixes Chromium crashes), `host.docker.internal` mapping so a model on the host is reachable, json-file log rotation (`10m`×3), and a longer healthcheck `start_period` for first-boot migrations.
- **Docs.** README is now Docker-first for all platforms (incl. Windows/macOS via Docker Desktop), provider-agnostic, with a provider table and troubleshooting for the local-model-from-Docker networking gotcha. Documents the **Docker Compose v2** requirement (the `docker compose` subcommand) with a one-line plugin install for Linux servers stuck on v1, plus the `docker-compose` (v1) fallback.
- **Verified end-to-end.** `docker compose build` succeeds and the container boots **healthy** with a local-model config and zero cloud keys — migrations run, provider validation passes, `/api/health` returns `ok`.

---

## multi-provider-llm (finish) 2026-06-18

Completes the provider-agnostic LLM abstraction designed in [`docs/superpowers/specs/2026-06-01-multi-provider-llm-design.md`](docs/superpowers/specs/2026-06-01-multi-provider-llm-design.md) and planned in [`docs/superpowers/plans/2026-06-01-multi-provider-llm.md`](docs/superpowers/plans/2026-06-01-multi-provider-llm.md). Generation, embeddings, and the browser agent each select a provider (Gemini / OpenAI-compatible incl. DeepSeek + local Ollama/LM Studio / Anthropic) via `.env`, applied on restart.

- **Protocols + factory.** `backend/llm/base.py` defines `LLMClient`/`EmbeddingClient` Protocols and provider-neutral exceptions (`LLMRateLimitError`/`LLMJSONError`/`LLMCallFailed`, with `Gemini*` aliases kept for back-compat). `backend/llm/factory.py` exposes `make_llm_client` / `make_embedding_client` / `make_browser_llm`, each keyed off the matching `*_PROVIDER` setting and defaulting to today's Gemini behaviour.
- **Native adapters.** `providers/openai_compat.py` (generation + embeddings, configurable `base_url`) and `providers/anthropic_client.py` (generation). `GeminiClient` was conformed to the Protocols.
- **No hard-coded Gemini anywhere.** Beyond the planned consumers (CV editor/modifier, job analyzer, embedder, both appliers), the abstraction was extended so the scraper tier (`AdaptiveScraper` → `make_browser_llm`, `ScraplingFetcher` → injected `LLMClient`) and the apply form-filler (`PlaywrightFormFiller` → `make_llm_client`) no longer instantiate `GeminiClient`/`ChatGoogle` directly. The vestigial `api_key`/`model` plumbing through `ApplicationEngine`/`AutoApplyStrategy`/`AssistedApplyStrategy` was removed.
- **Embedding dimension guard.** `cosine_similarity` returns `0.0` on length mismatch, so switching embedding providers (e.g. Gemini 768 vs OpenAI 1536) can never crash a fit run.
- Deps: `openai`, `anthropic`. Config + `.env.example` document every `LLM_*` / `EMBEDDING_*` / `BROWSER_LLM_*` key (incl. a local-Ollama example). Tests: `tests/test_llm_*.py` (adapters + factory + wiring).

---

## fix-sprint (finish) 2026-05-30

Closes the three fix-sprint tracks that were started but never landed on `main` (see [`docs/reports/2026-05-30-dev-consolidation.md`](docs/reports/2026-05-30-dev-consolidation.md) "Still NOT done"). Designed in [`docs/superpowers/specs/2026-05-30-finish-inflight-sprint-design.md`](docs/superpowers/specs/2026-05-30-finish-inflight-sprint-design.md) and executed lot-by-lot with two-stage review. The follow-on tracks (T1b, T4b, T7b, T2b) remain deferred.

### T2a — Schema enforcement + Alembic unification

- **Foreign keys are now real.** `PRAGMA foreign_keys=ON` is set on every connection (`backend/database.py`), and `ForeignKey` constraints are declared on the previously-bare relational columns (`applications.job_match_id`, `application_events.application_id`, `jobs.source_id`, `job_matches.job_id`, `tailored_documents.job_match_id`) with documented `ondelete` semantics.
- **Alembic is the single source of truth.** A catch-up migration (`e5a65a3427cf`) brings the chain in sync with the models (Gmail tables, drifted columns, FK constraints) and drops the dead `search_settings.batch_time`. `init_db()` now runs `alembic upgrade head` — stamping pre-Alembic DBs to `e3a1f2b8c9d7` first so existing installs upgrade cleanly — and the ad-hoc `_migrate_add_columns()` runtime migrator is gone. The migration is idempotent (existence-guarded) and nulls dangling `SET NULL` references before adding constraints.
- **Centralized UTC helper.** New `backend/utils/time.py` exposes `utc_now()` (aware) and `naive_utc_now()` (naive), replacing ~11 duplicated `_now()`/`_utc_now()` definitions. The two flavours are intentionally distinct (models store naive UTC).
- Tests: `tests/test_db_integrity.py` (FK rejection + cascade + dead-column gone), `tests/test_migrations.py` (`upgrade head` clean + `compare_metadata == []`), `tests/test_time_helper.py`.

### T3 — Silent-failure elimination

Ten swallowed/hidden failures turned observable, proven by `tests/test_silent_failures.py` (16→0 failing):

- `LaTeXCompiler` honours `TECTONIC_TIMEOUT_SECONDS` (kills + reaps the hung process, raises `LaTeXCompileTimeout`).
- `GeminiClient` installs a per-request `HttpOptions(timeout=GEMINI_TIMEOUT_SECONDS)`; non-429 failures raise the new `GeminiCallFailed` instead of masquerading as a rate-limit.
- `PlaywrightFormFiller` logs fill/upload failures at `WARNING` with the selector (no more silent `debug`).
- `GmailSync._is_gmail_dedup_violation` narrows the swallowed `IntegrityError` to the dedup UNIQUE only — FK violations (now enforced) re-raise.
- WS logs unknown message types at `WARNING`; the Gmail OAuth callback redirects to `/settings?gmail_error=invalid_state` instead of a bare 400; `ScraplingFetcher._clean_html` warns + counts content-selector misses; `LaTeXInjector` escapes `{company_name}` against LaTeX injection.
- `ApplicationEngine` gains a pending-review cache (`record_pending_review`/`get_pending_review`, purged on confirm/cancel) plus `GET /api/applications/{id}/review-state` (wiring the broadcast site to populate it is deferred).
- Bonus: `alembic/env.py` no longer sets `disable_existing_loggers=True`, which had been silently muting every app logger on each migration.

### T4a items 4 & 5 — Applier FSM browser lifecycle

- `ApplyContext.browser` is now actually populated: the Tier-2 strategies expose `self._active_browser` (reset per call) and `ApplicationEngine._dispatch` copies it onto the context (even on mid-flight exception/cancel).
- Browser cleanup is centralized in the FSM terminals via `_close_browser`: `FAILED`/`CANCELLED` always close; `APPLIED` and `REMOTE_SUBMITTED_LOCAL_FAILED` close mode-aware (auto closes, **assisted-success leaves the browser open** for manual submission); a `BaseException` safety net in `apply()` covers `CancelledError`. The redundant `browser.stop()` calls scattered across `auto_apply.py` (4) and `assisted_apply.py` (1) are removed; `form_filler.py`/`captcha_handler.py` Playwright teardown is untouched.
- Tests: `tests/test_apply_state.py` extended with browser-lifecycle coverage for every terminal.

Suite after the sprint: 484 passed, 5 skipped; `pyright backend/` at baseline.

## fix-sprint 2026-05-24

Sprint kicked off the day after the 2026-05-23 deep-dive (see [`docs/reports/2026-05-23-codebase-deep-dive/INDEX.md`](docs/reports/2026-05-23-codebase-deep-dive/INDEX.md)) flagged that three items in [`docs/reports/2026-05-23-improvements/INDEX.md`](docs/reports/2026-05-23-improvements/INDEX.md) were "claimed shipped" but only the foundation had landed. Each item below was verified against current code, regression-tested, then fixed.

### T1a — Re-open claimed-shipped

- **PG-PRE (CV upload):** `frontend/src/lib/api.ts` was hardcoding `Content-Type: application/json` for every request and spreading caller headers _after_ it; FormData uploads went out as JSON with a multipart body and no boundary. Fixed by detecting `body instanceof FormData` and omitting `Content-Type` so the browser sets `multipart/form-data; boundary=...` itself.
- **PG-1 (Follow-up freshness anchor):** `backend/applier/follow_up.scan_overdue` read `applied_at` only — the `last_correspondence_at` column written by `POST /api/correspondence/link` was ignored. A recruiter reply 1 day ago would still trigger a 7-day-stale `follow_up_due`. Fixed by using `MAX(applied_at, last_correspondence_at) <= cutoff` as the per-row freshness anchor; falls back to `applied_at` when the correspondence column is NULL.
- **Lifespan singleton-init (deep-dive CRIT):** `backend/main.py` lifespan was demoting singleton-init failures to `logger.warning(...)`, letting the app boot half-broken (no `apply_engine`, no `batch_runner`). Replaced with `logger.exception(...)` + `raise` — startup now fails fast with the original traceback so the operator sees the failure immediately.
- **PATCH /api/applications/{id} status validation (deep-dive HIGH-2):** `UpdateApplicationRequest.status` was `Optional[str]` while `CreateApplicationRequest.status` used a `Literal[...]`. A PATCH with `{"status": "ANYTHING"}` succeeded and corrupted the lifecycle FSM. Both requests now share a module-level `ApplicationStatus = Literal[...]` alias; the two endpoints can no longer drift.

Tests: +6 new regression tests across `tests/test_follow_up.py`, `tests/test_main_lifespan.py` (new file), `tests/test_api_routes.py`, and `tests/test_settings_cv_upload.py`. Pins both the contract (multipart accepted, JSON rejected on the CV-upload route) and the bug behaviour (recent correspondence suppresses follow-up).

### T9 — Ops + dead-code purge

Grab-bag deep-dive cleanup that does not warrant its own sprint slot.

- **Dead code removed.** `backend/latex/validator.py` (zero imports, offline-only heuristic that nothing called); `LaTeXInjector.inject_summary_edit` / `inject_experience_edits` (referenced `CVSummaryEdit` / `CVExperienceEdit` types that were never exported); `backend/latex/pipeline.py::generate_diff` (depended on the same undefined types); five never-called dependency getters in `backend/api/deps.py` (`get_session_manager`, `get_apply_engine`, `get_cv_pipeline`, `get_scraping_orchestrator`, `get_batch_runner`) — the `DBSession` alias stays. Each was re-grepped against current `main` immediately before deletion. `tests/test_latex_parser.py::test_inject_summary_round_trip` removed alongside the methods.
- **Healthcheck enrichment (deep-dive CRIT-OPS-8).** `GET /api/health` already pings the DB; T9 confirms the response includes `tectonic` (binary present?) and `gemini_key_set` (configured?) booleans. Overall status stays conservative — only DB failure flips the HTTP code to 503 — so existing orchestrator probes don't see spurious 503s on hosts without Tectonic.
- **`start.py` honours `JOBPILOT_HOST` / `JOBPILOT_PORT` (deep-dive CRIT-OPS-7).** Previously hard-coded `127.0.0.1:8000`; now reads the same env vars that `backend/config.py` already consumes. When `HOST=0.0.0.0` the auto-opened browser tab still points at `http://127.0.0.1:<port>` so the launcher behaviour is unchanged on a default install.
- **`scripts/backup_db.py` (deep-dive CRIT-OPS-4).** New CLI that takes a hot online snapshot via SQLite `VACUUM INTO` — safe to run while the server is live, output defaults to `data/backups/jobpilot-<UTC>.db`. Documented in README → "Backup & restore".
- **`CREDENTIAL_KEY` rotation docs (deep-dive CRIT-OPS-2).** New `docs/architecture.md` § "Credentials & encryption" covering protected scope, loss = data loss, the (currently manual) rotation procedure, and the password-manager-not-the-same-bucket backup recommendation. `.env.example` carries a one-paragraph warning pointing at the same section.
- **`LEGACY_APPLIED_ALIASES` deprecation path.** Marked the alias frozenset as deprecated in the package docstring + added `warn_if_legacy_status()` for read-side filters to opt into a `DeprecationWarning`. Companion data-migration script `scripts/migrate_legacy_applied.py` rewrites every `Application.status IN ('manual', 'assisted')` row to `'applied'`. Once production DBs are migrated the alias path can be deleted.
- **Tectonic version drift (deep-dive CRIT-OPS-15).** `scripts/download_tectonic.py` now pins the same `TECTONIC_VERSION` (default `0.15.0`) as the `Dockerfile`'s ARG and points the releases-API URL at that tag rather than `/latest`. Override via `TECTONIC_VERSION=` env var if a one-off upgrade is needed.

No new dependencies. No schema changes. No coordination with T2a (left `backend/database.py` and `backend/main.py:172-173` untouched per the wave plan), no coordination with T3 (left `backend/api/ws.py`, `backend/llm/gemini_client.py`, `backend/latex/compiler.py` untouched).

---

## 2026-05-23 — Gmail Phase 1 sprint (gm-1 .. gm-12)

**Scope.** Read-only Gmail integration shipped as 12 PR-style commits on `gm-phase-1`. Designed at [`docs/reports/2026-05-22-audit/03-gmail-integration-design.md`](docs/reports/2026-05-22-audit/03-gmail-integration-design.md); plan at [`docs/superpowers/plans/2026-05-23-gmail-phase-1.md`](docs/superpowers/plans/2026-05-23-gmail-phase-1.md). Resolved open questions: single account, polling-only (Pub/Sub deferred to Phase 2), heuristic-only classifier (LLM tiers deferred), reuse `ConnectionManager.register_handler`.

**Outcomes.**
- **Tests:** 401 passed / 0 failed / 7 skipped (was 357/0/7 at sprint start — +44 new tests across 10 new gm-* test files plus the integration smoke).
- **Pyright (basic mode):** no regression on the new files (all 0/0); pre-existing `Field(env=...)` deprecation warnings remain.
- **Frontend:** svelte-check 0 errors, 1 pre-existing a11y warning (not from gm-*).
- **New dependency:** `apscheduler>=3.10` (the first real `AsyncIOScheduler.start()` in the repo). OAuth + Gmail REST go through raw `httpx` — no `google-auth` / `google-api-python-client`.

**Ships.**
- OAuth 2.0 flow with `gmail.readonly` scope; refresh tokens Fernet-encrypted at rest with `CREDENTIAL_KEY` (mirrors `SiteCredential`). CSRF state via stdlib HMAC-SHA256 — no extra dep.
- Three new tables (`gmail_credentials`, `gmail_messages`, `application_correspondence`) + `applications.last_correspondence_at` column. Phase 2 enrichment columns declared now so the schema doesn't migrate twice.
- Polling sync every 5 min via APScheduler; first-run back-fill of `newer_than:30d category:primary`, then `users.history.list` delta sync. Per-account `asyncio.Lock` + per-process `Semaphore(10)`.
- Heuristic classifier (`ats_ack` / `recruiter_question` / `interview_invite` / `rejection` / `offer` / `noise` / `unknown`) with confidence capped at 0.85 so the Phase 2 LLM can override.
- REST: `GET /api/gmail/{oauth/start, oauth/callback, status}`, `POST /api/gmail/{sync, disconnect}`, `GET/POST/DELETE /api/correspondence/{...}`.
- WS: two new variants (`gmail_sync_status`, `gmail_message_received`) in the discriminated `WSMessage` union; broadcast helpers in [`backend/api/ws.py`](backend/api/ws.py).
- Frontend: Gmail Connect card in Settings → Integrations tab, dedicated `/inbox` page with searchable Link-to-Application modal, Linked-emails tab on `/jobs/[id]` (with client-side `job_match_id → application_id` lookup), generic toast store wired to `gmail_message_received` events.

**Known follow-ups (not blocking ship).**
- `backend/gmail/auth.py` and `backend/gmail/sync.py` use name-bound `from backend.config import settings` rather than the `_config.settings` indirection used by [`backend/api/gmail_auth.py`](backend/api/gmail_auth.py); reassigning `cfg.settings` in tests doesn't propagate. Worked around in `tests/test_gmail_smoke.py`; harmonise in Phase 2.
- `/api/gmail/status` returns `select(GmailCredential).limit(1)` with no scoping — fine for single-account Phase 1; needs `?email=` or per-user scoping when multi-account ships.
- `/jobs/[id]` Linked-emails tab degrades to "No application yet" when the user has >200 applications and is viewing an old one outside the API's hard `limit=200`. Phase 2 should switch to a direct `GET /api/applications/by-match/{match_id}` endpoint.
- Pre-existing `Field(default, env=...)` Pydantic V2 deprecation warnings now also appear on the new Gmail config fields (matched the file's existing style intentionally).

**Not in scope (deferred).**
- LLM classifier tiers (Flash-Lite + Pro escalation) — Phase 2.
- Auto-link via `ApplicationMatcher` (company+role+temporal scoring) — Phase 2.
- Application status FSM driven by inbound classification — Phase 2.
- Pub/Sub push pipeline + `users.watch` renewer — Phase 2.
- Gmail draft + auto-adapt CV regeneration — Phase 3.

---

## 2026-05-23 — NX sprint (nx-1, nx-2)

**Scope.** Two PRs covering the remaining improvement items from the 2026-05-23 report's Top-10 list that don't need new infrastructure: an apply-flow finite-state-machine extract (nx-1) and a "Today" dashboard replacing the queue-as-home (nx-2). Gmail Phase 1 is owned by the product owner separately; the `scan_overdue` periodic trigger remains deferred (no scheduler in current architecture).

**Outcomes.**
- **Tests:** 362 passed / 0 failed / 7 skipped (was 341/0/7 at sprint start — +21 new tests)
- **Pyright (basic mode):** 39 errors / 8 warnings — backend errors *improved by one* (the `union-attr` ignore on `browser.stop()` is gone after typing `ApplyContext.browser: Optional[BrowserSession]`); the +1 warning is the same `reportUnsupportedDunderAll` pattern that already covers the other `api/__init__.py` entries (now extended to `"today"`).
- **Frontend:** 0 TS errors, 0 svelte-check errors, 1 pre-existing a11y warning unchanged.

### nx-1 — Apply-flow FSM extract

[`backend/applier/state.py`](backend/applier/state.py), [`backend/applier/recorder.py`](backend/applier/recorder.py), [`backend/applier/engine.py`](backend/applier/engine.py), [`tests/test_apply_state.py`](tests/test_apply_state.py)
- New `Statechart` driver in `backend/applier/state.py` — plain Python dataclasses + an async `run(ctx) -> (status, method, message)` driver. No third-party FSM library.
- 10 states: `Reserved → CaptchaCheck → Filling → AwaitingConfirm → Submitting → Recording → {Applied | Cancelled | Failed | RemoteSubmittedLocalFailed}`. The four middle states are wired as pass-through hooks today (the strategy internals still do the actual work); they exist for observability and future per-state interception.
- New `backend/applier/recorder.py` — `ApplicationRecorder` collaborator extracted from `engine.py`, consolidating `_record_application` + `release_reserved_slot` in one place.
- Compensation paths preserved exactly: `Cancelled` → release slot; `Failed` → release + close browser; `RemoteSubmittedLocalFailed` → record `ApplicationEvent(event_type="db_write_failed")`. The RSLF condition was broadened to fire on any exception from the recorder after a successful remote-submit (not just `ApplicationRecordError`).
- 16 new tests in `tests/test_apply_state.py` covering driver semantics, every terminal path, idempotent compensation, and a 3-test pipeline walk through every middle state.
- **Deferred to a follow-up:** full collapse of `auto_apply.py` / `assisted_apply.py` (currently 439 + 287 LOC of 80% duplication) into thin "build state graph + run" orchestrators. The blocker is the existing tests in `test_apply_engine.py` that reference strategy internals — needs a coordinated test-and-strategy rewrite, not part of this sprint.
- Merge commit `b12c43f` (`Merge nx-1-apply-flow-fsm`).

### nx-2 — Today dashboard

[`backend/api/today.py`](backend/api/today.py), [`backend/models/user.py`](backend/models/user.py), [`alembic/versions/e3a1f2b8c9d7_add_last_dashboard_seen_at_to_userprofile.py`](alembic/versions/e3a1f2b8c9d7_add_last_dashboard_seen_at_to_userprofile.py), [`frontend/src/routes/+page.svelte`](frontend/src/routes/+page.svelte), [`frontend/src/routes/queue/+page.svelte`](frontend/src/routes/queue/+page.svelte), [`frontend/src/lib/components/{NewMatchesFeed,BlockedActionsStrip,WeekStats}.svelte`](frontend/src/lib/components/), [`tests/test_today.py`](tests/test_today.py)
- New `GET /api/today` returning `TodayOut` with three sections: `new_matches`, `blocked_actions`, `week_stats`. Single DB transaction reads `UserProfile.last_dashboard_seen_at`, computes all counts, then commits the new timestamp — no race between two fast calls.
- **New matches** grouped High-confidence (≥80) / Worth reviewing (60-79) / Skipped automatically (<60). "Since last visit" = since `last_dashboard_seen_at`, falling back to "last 24 h" on first load.
- **Blocked actions** narrowly defined: (a) sites with `SiteCredential` rows that lack a valid session per `BrowserSessionManager`, (b) applications in `pending`/`awaiting_submit`, (c) `JobMatch.status='selected'` matches >24 h old with no `Application` row.
- **Week stats**: applications submitted (7-day rolling), daily-limit usage today, response rate placeholder (`"— (requires Gmail integration)"` until Gmail Phase 1 lands).
- The existing queue view moves to `/queue` (pure relocation; behavior identical). Layout nav gets a "Queue" link; the Today page has a "Classic queue →" link.
- New Alembic migration `e3a1f2b8c9d7` adds nullable `UserProfile.last_dashboard_seen_at: DateTime` column.
- 5 new tests cover status, response shape, empty-state per section, and the response-rate placeholder string.
- Merge commit `3415256` (`Merge nx-2-today-dashboard`).

---

## 2026-05-23 — Quick-wins sprint (qw-1 .. qw-7)

**Scope.** 7 PRs landed in one sprint, each designed to ship in a day or less. The sprint targeted the top-7 forward-looking improvements from the 2026-05-23 improvements report: two dead-code deletions, two backend behaviour gaps (CV upload bytes + upsert safety), two user-facing features (daily-limit meter + follow-up reminders), one data-portability feature (CSV export), and one ergonomics win (global hotkeys). Every PR was self-contained with its own tests and frontend wire-up; no stacking dependencies between PRs.

**Outcomes.**
- **Tests:** 341 passed / 0 failed / 7 skipped (was 315/0/7 at sprint start)
- **Pyright (basic mode):** 40 errors / 7 warnings — baseline unchanged; no new type errors introduced
- **Frontend:** 0 TS errors, 0 svelte-check errors, 1 pre-existing a11y warning at [`frontend/src/routes/settings/+page.svelte:718`](frontend/src/routes/settings/+page.svelte#L718)

### qw-1 — Delete dead utils (retry.py + source_health.py)

[`backend/utils/retry.py`](backend/utils/retry.py), [`backend/utils/source_health.py`](backend/utils/source_health.py)
- Deleted 150 LOC that had zero importers anywhere in the codebase. Confirmed via AST-level import scan before deletion.
- Merge commit `382de74` (`Merge qw-1-delete-dead-utils`).

### qw-2 — CV upload actually POSTs bytes (FE-12 fix)

[`backend/api/settings.py`](backend/api/settings.py), [`frontend/src/routes/cv/+page.svelte`](frontend/src/routes/cv/+page.svelte), [`frontend/src/lib/components/SetupWizard.svelte`](frontend/src/lib/components/SetupWizard.svelte), [`tests/test_settings_cv_upload.py`](tests/test_settings_cv_upload.py)
- Added `POST /api/settings/profile/cv-upload` multipart endpoint that validates extensions (`.tex` / `.cls`), enforces a 1 MB size cap, and writes atomically: bytes go to a `<dest>.tmp` sibling, the DB commits, then `Path.rename` swaps the file into place. On any exception the `.tmp` is unlinked.
- `UserProfile.base_cv_path` stores the path **relative** to `jobpilot_data_dir` (e.g. `templates/cv.tex`); `_resolve_cv_path` in `batch_runner.py` handles both relative (new rows) and absolute (legacy rows) values.
- 13 new tests cover the happy path, `.cls` acceptance, filename sanitisation, path-traversal rejection (`..`, `/`), oversize rejection (1 MB + 1 byte → 413), wrong-extension rejection (`.pdf`/`.docx` → 415), and rollback-on-commit-failure.
- Frontend upload button (and the wizard variant) now send real `FormData` bytes instead of the previous no-op (FE-12 placebo resolved).
- Merge commit `bf5ee6b` (`Merge qw-2-cv-upload-bytes`).

### qw-3 — `_upsert_singleton` helper for settings endpoints

[`backend/api/settings.py`](backend/api/settings.py)
- Extracted a single `_upsert_singleton(model_cls, body, defaults)` helper used by both `PUT /api/settings/profile` and `PUT /api/settings/search`. Uses `exclude_unset=True` so only explicitly-provided fields overwrite existing values.
- Each `PUT` route shrank from ~50 LOC to ~10 LOC; the F-Q4 bug class (silent field drop on fresh row) is structurally prevented.
- Merge commit `9e06394` (`Merge qw-3-settings-upsert-helper`).

### qw-4 — Daily-limit budget meter

[`backend/api/applications.py`](backend/api/applications.py), [`backend/applier/daily_limit.py`](backend/applier/daily_limit.py), [`frontend/src/lib/stores/dailyLimit.ts`](frontend/src/lib/stores/dailyLimit.ts), [`frontend/src/routes/+layout.svelte`](frontend/src/routes/+layout.svelte)
- Added `GET /api/applications/limit-status` returning `{used, limit, resets_at}` by reading the same `COUNTABLE_STATUSES` counter as `DailyLimitGuard` (with UTC date arithmetic — `datetime.now(timezone.utc).date()`, not local `date.today()`). `COUNTABLE_STATUSES` promoted from module-private to public export.
- New ref-counted writable store at `frontend/src/lib/stores/dailyLimit.ts` polls every 60 s and refreshes immediately on receipt of an `apply_result` WebSocket message. Pill ("7 / 10 today") was added to `+layout.svelte` under the WS-status block; colour shifts gray ≤ 6 → amber 7-8 → red 9-10.
- 3 new endpoint tests (fresh / mid-day / at-cap).
- Merge commit `b94aecc` (`Merge qw-4-daily-limit-meter`).

### qw-5 — Follow-up reminders

[`backend/applier/follow_up.py`](backend/applier/follow_up.py), [`backend/api/applications.py`](backend/api/applications.py), [`frontend/src/routes/tracker/+page.svelte`](frontend/src/routes/tracker/+page.svelte)
- `follow_up.scan_overdue()` finds `applied` rows older than 7 days with no existing `follow_up_due` event; inserts the event idempotently; opens its own `AsyncSessionLocal` session so it never commits inside a borrowed session.
- Scanner is called lazily at app startup and at the start of each batch run.
- `GET /api/applications?needs_follow_up=true` filter added via a NOT EXISTS anti-join; the Tracker gained a "Needs follow-up" tab with a badge showing the count.
- Merge commit `a2cec1d` (`Merge qw-5-follow-up-reminders`).

### qw-6 — Application portfolio CSV export

[`backend/api/applications_export.py`](backend/api/applications_export.py), [`frontend/src/routes/tracker/+page.svelte`](frontend/src/routes/tracker/+page.svelte), [`tests/test_applications_export.py`](tests/test_applications_export.py)
- `GET /api/applications/export?format=csv` streams all applications via Python's `csv` stdlib (no pandas) as a `StreamingResponse`. 13 columns in spec order; ISO 8601 timestamps with explicit `+00:00` UTC offset; filename is `jobpilot-applications-YYYYMMDD.csv` (UTC date).
- 3 new tests cover happy path (header + columns + ISO date validation), populated DB with a joined event row, and 400 on unknown format (e.g. `?format=json`).
- Tracker page gained a plain `<a href download>` button — no JS needed.
- Merge commit `9c4bb88` (`Merge qw-6-applications-export-csv`).

### qw-7 — Global hotkeys + HotkeyHelp modal

[`frontend/src/lib/utils/hotkeys.ts`](frontend/src/lib/utils/hotkeys.ts), [`frontend/src/lib/components/HotkeyHelp.svelte`](frontend/src/lib/components/HotkeyHelp.svelte), [`frontend/src/routes/+layout.svelte`](frontend/src/routes/+layout.svelte), [`frontend/src/routes/+page.svelte`](frontend/src/routes/+page.svelte), [`frontend/src/lib/components/CVReviewPanel.svelte`](frontend/src/lib/components/CVReviewPanel.svelte)
- New module-level dispatcher with `register(routeId, bindings, options) → handle` / `deregister(handle)` API. Single `<svelte:window onkeydown>` in the root layout delegates to the dispatcher; per-route bindings only fire when `$page.route.id` matches. Input-focus guard skips events when focus is inside `<input>`, `<textarea>`, `<select>`, or `[contenteditable]` — except `Esc`, which blurs the active field.
- Queue navigation (`+page.svelte`): `j`/`k` move card focus, `a`/`m`/`s` set Auto/Manual/Skip on the focused card, `Enter` opens detail, `Esc` clears card focus.
- CV review (`CVReviewPanel.svelte`): `1` skip, `2` use base CV, `3` approve, `←`/`→` navigate; all guarded by `panelPhase === 'review'`.
- `?` opens the `HotkeyHelp` modal globally with focus-trap; help modal lists all active bindings grouped by section.
- Merge commit `39b177c` (`Merge qw-7-global-hotkeys`).

---

## 2026-05-22 — Pre-ship hardening sprint (PRs 0–10)

**Scope.** 12 stacked PRs landed in one sprint covering type-checking, security, DB foundations, test isolation, apply-flow correctness, concurrency & LLM cost, API contract, frontend wire-up, observability, naming, and post-review cleanup.

**Outcomes.**
- **Tests:** 315 passed / 7 skipped (was 191 / 9 at sprint start)
- **Pyright (basic mode):** 40 errors / 7 warnings — all pre-existing third-party-SDK or fallback-shim artifacts; documented and triaged
- **Frontend:** 0 TS errors, 0 svelte-check errors, 1 pre-existing a11y warning at [`frontend/src/routes/settings/+page.svelte:718`](frontend/src/routes/settings/+page.svelte#L718)
- **Deploy readiness:** Dockerfile + docker-compose.yml + real `/health` (DB ping + Tectonic flag) + JSON structured logs

Full audit trail in [`docs/reports/2026-05-22-audit/POST-SPRINT-VERIFICATION.md`](docs/reports/2026-05-22-audit/POST-SPRINT-VERIFICATION.md).

### PR-0 — Enable Pyright (basic mode)

[`pyrightconfig.json`](pyrightconfig.json)
- Turn type-checking on for `backend/`. Baseline = 65 errors / 7 warnings; reduced to 40/7 by sprint end.
- Frontend already had `svelte-check` + `tsc --noEmit` enforced; backend now matches.

### PR-1 — Honesty pass: activate Embedder/FitEngine, drop dead APScheduler

[`backend/main.py`](backend/main.py), [`backend/scheduler/morning_batch.py`](backend/scheduler/morning_batch.py)
- **Activated the CV-skip path.** `Embedder` and `FitEngine` were defined but never injected. The entire gap-driven CV-modification short-circuit was dead code. One-line fix in lifespan unlocks 30–50% fewer LLM calls per batch (verified empirically in [`docs/reports/2026-05-22-audit/01-llm-token-efficiency.md`](docs/reports/2026-05-22-audit/01-llm-token-efficiency.md)).
- **Removed dead APScheduler scaffolding.** `AsyncIOScheduler` was imported but `.start()` was never called — the "morning batch" was triggered only via the API. The aspirational cron path was cut and documented in [`docs/archive/modules-2026-11/scheduler.md`](docs/archive/modules-2026-11/scheduler.md).

### PR-2 — Security hardening

[`backend/main.py`](backend/main.py), [`backend/config.py`](backend/config.py), [`backend/scraping/`](backend/scraping/), [`.env.example`](.env.example)
- **CORS lockdown.** Replaced `allow_origins=["*"]` with `JOBPILOT_ALLOWED_ORIGINS` env-driven allowlist (default = `http://localhost:5173,http://127.0.0.1:5173`).
- **SecretStr migration.** `GOOGLE_API_KEY`, `ADZUNA_APP_KEY`, and `CREDENTIAL_KEY` now use Pydantic `SecretStr` — they no longer print in `repr()` or get logged accidentally.
- **No-exception-leak middleware.** Unhandled exceptions return a sanitized `{"error": "internal_server_error"}` instead of the framework's default traceback.
- Documented `JOBPILOT_ALLOWED_ORIGINS` in [`.env.example`](.env.example), [`docker-compose.yml`](docker-compose.yml), [`README.md`](README.md).

### PR-3 — Test foundation: DB isolation + coverage tooling

[`tests/conftest.py`](tests/conftest.py), [`pyproject.toml`](pyproject.toml)
- **Tests no longer share `data/jobpilot.db` with production.** Added `autouse` fixture that redirects `jobpilot_data_dir` to `tmp_path` for every test. Two earlier sprint bugs (status drift, daily-limit race) were silently passing because the test DB was the production DB.
- **`pytest-cov` integration.** `pyproject.toml` carries `branch = true`, source = `backend`, with `pragma: no cover`, `if TYPE_CHECKING:`, `if __name__ == .__main__.:`, `raise NotImplementedError` exclusions.

### PR-4 — DB foundations: indexes, N+1 fix, daily-limit race, status drift

[`alembic/versions/41441908fc29_add_initial_indexes.py`](alembic/versions/41441908fc29_add_initial_indexes.py), [`backend/applier/daily_limit.py`](backend/applier/daily_limit.py), [`backend/api/queue.py`](backend/api/queue.py)
- **Indexes** on `JobMatch.job_id`, `Application.job_match_id`, `Application.created_at`, `JobMatch.status`. List views drop from full-scan to indexed lookup.
- **N+1 fix in `GET /api/queue`.** Joined `JobMatch + Job` in one query instead of per-row lazy load (was 21 round-trips for 20 jobs).
- **Daily-limit race fix.** Replaced read-then-write with an atomic `INSERT … ON CONFLICT DO UPDATE … RETURNING count` so two concurrent `POST /apply` calls can no longer both pass the cap. New `tests/test_daily_limit.py` includes a 50-coroutine concurrent-reservation test.
- **Status-drift fix.** `ApplicationEngine` was writing `"manual"` but `GET /api/queue` filtered for `"applied"|"assisted"`. Unified vocabulary in [`backend/applier/__init__.py`](backend/applier/__init__.py) constants.

### PR-5 — Apply-flow correctness: EH-01/02/03 + HTTP-level tests

[`backend/applier/engine.py`](backend/applier/engine.py), [`backend/api/applications.py`](backend/api/applications.py), [`tests/test_apply_http.py`](tests/test_apply_http.py)
- **EH-01** — `POST /apply` no longer races. The daily-limit reservation is now released on every exception path (was leaked in 2 of 3 failure modes).
- **EH-02** — `ApplicantInfo` validation now guards against `None` profile fields. Previously `profile.phone = None` would cause `ValidationError` mid-request.
- **EH-03** — "Remote-submitted-but-DB-write-failed" is now compensated via an explicit `ApplicationEvent(event_type="db_write_failed")` instead of silently being lost.
- **289 LOC of HTTP-level tests** (`test_apply_http.py`) — the hot path went from zero coverage to fully exercised.

### PR-6 — Concurrency + LLM cost unlock

[`backend/llm/gemini_client.py`](backend/llm/gemini_client.py), [`backend/scheduler/morning_batch.py`](backend/scheduler/morning_batch.py), [`backend/llm/prompts.py`](backend/llm/prompts.py)
- **PC-01 lock fix.** `GeminiClient._wait_for_rate_limit` held `asyncio.Lock` across `await asyncio.sleep` — serialising every LLM call and defeating the `Semaphore(CONCURRENCY_GEMINI)`. Released the lock before sleeping; concurrent fits now actually parallelise.
- **Prompt reorder for cache hits.** Moved invariant blocks (CV + rules) to the *prefix* of every Gemini prompt. Unlocks Gemini's free implicit caching with no API changes.
- **Fit-gather.** Replaced sequential `for match in matches: await assess(match)` with bounded `asyncio.gather`. Batch wall-time dropped proportionally to `CONCURRENCY_GEMINI`.
- **192 LOC of prompt tests** (`tests/test_prompts.py`) lock the cache-friendly prefix structure in place.

### PR-7a — API contract: `response_model` on every JSON route + typed WS broadcaster

[`backend/api/`](backend/api/), [`backend/api/ws_models.py`](backend/api/ws_models.py), [`backend/api/ws.py`](backend/api/ws.py)
- **18 routes gained `response_model=`**, unlocking usable OpenAPI codegen.
- **`WSMessage` discriminated union** — every WebSocket frame now validates against a single `Annotated[Union[...], Field(discriminator="type")]`. The broadcaster was previously sending raw dicts.
- **Three error envelopes collapsed into one** (`{"error": code, "detail": msg}`).
- **178 LOC of WS broadcaster tests** (`tests/test_ws_broadcaster.py`).

### PR-7b — Frontend wire-up: typed `WSMessage` union + typed `send()`

[`frontend/src/lib/types/ws.ts`](frontend/src/lib/types/ws.ts), [`frontend/src/lib/`](frontend/src/lib/)
- **`frontend/src/lib/types/ws.ts`** — discriminated TS union mirroring the backend's `WSMessage`. The websocket client's `onMessage` is now exhaustively type-checked.
- **Typed `send(msg: ClientMessage)`** — outgoing WS frames likewise checked at the call site.
- FE-side bugs documented (not fixed) — see [`docs/reports/2026-05-22-audit/04-frontend-audit.md`](docs/reports/2026-05-22-audit/04-frontend-audit.md) for the open list (CV upload doesn't post bytes; queue mode isn't persisted; etc.).

### PR-8 — Observability + deploy readiness

[`backend/main.py`](backend/main.py), [`backend/utils/logging.py`](backend/utils/logging.py), [`Dockerfile`](Dockerfile), [`docker-compose.yml`](docker-compose.yml)
- **JSON structured logs** with `RotatingFileHandler` at `data/logs/jobpilot.log` (10 MB × 5 backups). `JOBPILOT_LOG_LEVEL` env var is now actually honored.
- **Real `/health`** — pings the DB, reports Tectonic availability, returns `tectonic_hint` if missing.
- **Dockerfile + docker-compose.yml** — first deployable artifact. Multi-stage build; non-root user; healthcheck wired to `/api/health`.

### PR-9 — Naming sweep: `morning_batch` → `batch_runner`

[`backend/scheduler/batch_runner.py`](backend/scheduler/batch_runner.py), [`tests/test_batch_runner.py`](tests/test_batch_runner.py), [`docs/archive/modules-2026-11/scheduler.md`](docs/archive/modules-2026-11/scheduler.md)
- Renamed `morning_batch.py` → `batch_runner.py`, `MorningBatchRunner` → `BatchRunner` to reflect that the runner is triggered on-demand (not cron-scheduled).
- All tests, docs, and module map updated in lock-step.

### PR-10 — Review cleanups: 4 bugs fixed + 8 simplifications

[`backend/api/`](backend/api/), [`backend/applier/`](backend/applier/), [`backend/models/`](backend/models/)
- **Bug fix:** `PUT /api/settings/profile` silently dropped optional fields (phone, location, etc.) when creating a fresh profile row.
- **Bug fix:** `ApplicantInfo.phone: str` rejected `None` from a NULL DB column; chained `or ""` to guarantee non-None.
- **Bug fix:** `engine.py` logger used `%d` for `app.id` which is `None` under mocked DBs — the JSON formatter then raised `TypeError`, the broad `except Exception` turned it into a spurious `ApplicationRecordError`. Switched to `%s`.
- **Bug fix:** `SkillGap.criticality` was typed `str` on the frontend but `float` on the backend — broadcast contract was inconsistent. Aligned to `float`/`number`.
- **`datetime.utcnow()` migration** to `_utc_now()` helper using `datetime.now(timezone.utc).replace(tzinfo=None)` — silences the 3.12 deprecation warning while preserving naive-UTC compatibility with SQLite TIMESTAMP columns.
- **Friendly startup error.** `backend/config.py` now catches `ValidationError` at startup and prints a curated "missing env vars" list instead of a 30-line stack trace.

### Post-sprint follow-ups (not in any individual PR)

[`docs/reports/2026-05-22-audit/`](docs/reports/2026-05-22-audit/), [`docs/file-map.md`](docs/file-map.md), [`docs/architecture.md`](docs/architecture.md)
- **Documentation overhaul** — 8 deep-audit reports + post-sprint verification + standards spec + module-by-module file map.
- **Test scaffolding fixes** — `tests/test_session_manager.py` rewritten to match the dual-layout `BrowserSessionManager` API (drops stale `BrowserConfig` patches); `tests/test_scraping.py` `MockAdzuna.search()` signature extended to mirror the production kwargs. Pytest went 306/6/7 → 315/0/7.

---

## Pre-2026-05-22 (legacy history)

Earlier commits (`723a90c Deslopify` and older) predate the standards/audit sprints and are not individually documented here. Use `git log --first-parent main` for the full history.

---

## How to read this changelog

- Each entry is one merge commit on `main`. Use `git log --first-parent main` to see them in order.
- File references use `[path](relative/url)` so they're clickable in GitHub/VS Code.
- Effort tags (S/M/L) match the [audit reports](docs/reports/) convention.
- For a forward-looking improvement roadmap, see [`docs/reports/2026-05-23-improvements/INDEX.md`](docs/reports/2026-05-23-improvements/INDEX.md).
