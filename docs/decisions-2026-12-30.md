# Decisions of 2026-12-30 — usual questions, live runs, checks

What changed and why. The send-check and live-run decisions of the same day are at the end of [2026-12-29](decisions-2026-12-29.md). How it works: [applying](applying.md), [form driver](architecture/form-driver.md).

| Decision | Why |
|---|---|
| Usual questions are answered from stored answers in any known wording, in English, French and German | The send check wants a stored answer to use the words of the question, so the same question in other words held the form |
| Only a whole known wording counts, and only when a stored answer settles it by itself | A guess from part of a sentence can answer another question |
| Years of experience with a skill come from one stored list, and a skill counts only under its own name | Job boards ask this for any tool, so no list of single answers is complete. "Excel VBA" is not "Excel" |
| A stored nationality answers a plain question for it and for EU citizenship, and autopilot sends it | The owner stored that answer. This narrows the rule of [2026-12-28](decisions-2026-12-28.md) that nationality is never sent without a look; every other identity question keeps it |
| The legend of a choice group heads its choices only, unless it names another person | The question of one group was read as a heading of the fields after it |
| A LinkedIn link that leads back to LinkedIn ends the run | The form there would be another job's |
| While no file chooser came after an upload button, no other upload button is pressed | A chooser that opens late must get the document of its own button |
| CI runs the full suite once per change, in ten shards, one test at a time on each | Many tests race against limits of a fraction of a second, and two workers on one runner made some fail |
| Before a push, `tools/check.sh` runs what the change touches; tests marked `serial` run alone | The full suite takes close to an hour |
| A ticked offer below the fold is brought into view and unticked (`backend/applier/harness/agent.py#_Run`) | Live: the send button in the foot of LinkedIn's dialog is always in sight, so the model chose it before it had scrolled. Only the ready check read as far as "Follow <company>", and the form went to the owner over that box |
| The foot of a dialog that holds the form is part of the form | Live: the send button there was taken for one beside the form, and a stored file was named as the step that follows |
| A step bar with a counter on every step is read as one counter, only when it is whole: steps 1 to N once each, in order, exactly one current (`backend/applier/harness/send_guard.py#_numbered_bar`) | Live, a job system: "current step 1 of 6", "step 2 of 6" and so on contradict each other when read one by one, and "Next" went to the owner on the first page |
| A drop area that says only "Drop file here" is named by the nearest box around it that says more, as long as that box holds no other field (`backend/applier/harness/agent.py#_upload_hint`) | Live: the sentence that asks for the CV stood two boxes above the input, so the CV was not attached |
| The hidden file input that LinkedIn keeps under the page body counts as the tool of the upload button in the dialog, not as a field of the page behind it (`backend/applier/harness/agent.py#_Run.answer_chooser`) | Live: each upload of a CV made the last check read the whole page as the form, so a complete form was held over the menus and the footer |
| LinkedIn's own "Resume uploaded successfully" after its notice, and its help link about sharing the profile behind the dialog, hold no form. Only these exact words, only on its own page | Live: both held a complete form. Any other sentence in these places still holds it |
| An "Apply" button of no form that has an address of the same site in its own `href` is opened by that address, as an "Apply" link is (`backend/applier/harness/agent.py#_Run.follow_link`) | Live, a job system: the button opens a menu, so a press leads to no form, and the run stopped there |
| The card of the signed-in profile (exact name of the applicant and two short lines) over the first fields of LinkedIn's form is no title of another person (`backend/applier/harness/unattended.py#_without_name_card`) | Live: the headline of the profile was read as another subject, and the country of the phone number was held on every form |
| A stored phone number with its "+" code proves the country list that the site chose beside it, and the reason of a held answer quotes the text that made it doubtful | Live: no stored answer says "Greece (+30)", so it could never pass, and the reason did not tell why |
