# Forms that end, texts and trace: open points

Left open by the change that ends filled forms, lets the local model write, and traces each step. Shipped behaviour is in [Form driver](../architecture/form-driver.md), [Prepare queue and autopilot](../architecture/prepare-queue-and-autopilot.md) and [Documents](../architecture/documents.md).

## For the owner to decide

- **A "want" label on a job in "Maybe".** Autopilot picks jobs from "Apply first" only (`backend/applier/autopilot.py#_wanted`). The label is used for the shortlist's report, not for picking. The dashboard therefore says "prepare the Maybe jobs you want yourself". Letting a label make autopilot pick and send a job would widen what autopilot sends, so it was not changed.
- **A ready form after the no-progress stop.** Such a form goes to the owner, also with autopilot on, because the model never said it was done. If real forms show that the stop fires mostly on complete forms, code's own ready check could be trusted there.

## Not established

- The fixture `tests/fixtures/harness/one_page_optional_links.html` copies the structure of one real form. Whether the real form now ends was not tested against the site.
- With the local model the fixture needed no fallback to Claude: steps, the letter and the CV edits all came from the local model. One fixture and one invented CV are a small sample.
- The neutral voice is only an instruction; code checks nothing. Several test letters of the local model used a gendered form ("prêt") until the prompt's sentence about the gap was reworded. The last letter did not.
- The language rule reads levels with word lists. A profile that states levels in a table, or in words the lists do not know, gives no level, and the text is then written in the language of the question.

## Known gaps in code

Found by the critic pass of this change and not closed:

- A letter that JobPilot writes is not checked against the CV by code. "Only what the CV and the profile hold" rests on the prompt. The strict word check of a CV edit would refuse most letters, so another check is needed (for example a second model call that lists every claim and its line in the CV).
- A CV edit made only of the CV's own words can still state something false ("head of laboratory").
- The trace keeps the name of a control that repeats a value JobPilot does not hold.
- A required field that the page marks only by colour or by a background picture is read as optional.
- After the no-progress stop, a form in several steps always goes to the owner: code does not press "Next" for a model that stopped answering.
- The strict check on a CV edit applies to the prepare queue only; a batch and a regeneration keep the lighter gate, with a diff for the owner.
- Attempt folders (`data/attempts/`) with the pinned documents and the trace are never deleted.
- The trace is written for forms started by the prepare queue and by the apply routes alike, but only the prepare queue has a screen for it.
