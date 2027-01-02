# Direction

**Audience:** everyone who changes JobPilot, person or agent. Read this page first.

It holds what the owner of the project decided, what is still open, and the fixed rules that hold a finished form. Nothing outside the first list is a decision of the owner. A decision record in `docs/decisions-*.md` tells why the code is as it is; when it names a rule that is not on this page, that rule was not necessarily asked for by the owner.

State: 2027-01-02. Change this page only when the owner decides something, or when a rule in the code changes.

## What the owner has decided

Newest first, in short. The exact words stay with the owner. Reasons and what is built: [decisions of 2026-12-31 and 2027-01-01](decisions-2027-01-01.md#decided-by-the-owner).

- 2 January — At Send every queued form ends automatically, including hand picks and older open forms. A possible submission stays blocked unless a receipt confirms it. Completed and repaired forms take priority.
- 1 January: nothing waits for the owner.
- 1 January: JobPilot applies to all jobs that the decision model recommends, Maybe included. In the code these are the shortlist's "apply" and "maybe".
- 1 January: a search starts only when no job is left in the queue.
- 1 January: the way into a new site is learnt at the first visit and remembered.
- 1 January: JobPilot keeps track of the sent applications.
- 1 January: the models are Claude Sonnet and the decision model.
- 31 December to 1 January: search runs in the same signed-in Chrome as reading and forms. "Discovery is always logged out" is withdrawn.
- 31 December to 1 January: one general search algorithm with saved site maps.
- 31 December to 1 January: a stable loop of search and send, and one clear automation level.
- 31 December to 1 January: Muse is for coding only. This replaces "Claude Sonnet is the substitute of the local model".
- 31 December to 1 January: fewer automated tests and more live trials. Nothing that is already built is removed.
- 31 December: JobPilot may send an inferred fact that the owner never confirmed, but only after another agent has criticized it. The decision is saved, so that later answers agree with it.
- 31 December: fewer corrections and pull requests. Each fix is investigated for completeness and correctness first.
- 31 December: the owner asked why the signed-in profile does not read the LinkedIn jobs itself, about every two days.
- 30 December: nothing should need the owner. Full sends everything, if the form is about the job. A model checks that the form is normal.
- 30 December: what is not in the CV is inferred from the persona.

This is what was asked for, not what is built. What is built is on the [architecture pages](architecture/README.md).

## Open questions

Not decided. Do not record an answer as the owner's, and do not change the behaviour, until the owner gives one.

- **Q1 (open).** At the level Send with every option on (`Full`), when the model says that a form is normal and a fixed rule holds it, which one wins? The rules are listed below. A held form that JobPilot picked is not sent; one that you started waits for you.
- **Q2 (open).** Is "Nothing hides that the browser is automated" ([browser](browser.md)) withdrawn? An AI wrote it. No message of the owner that makes it was found. Do not cite it as a decision of the owner.

## The fixed rules at the send

`backend/applier/harness/runner.py#check_send` holds the reasons not to send a finished form. One is the [judgement of the form model](architecture/prepare-queue-and-autopilot.md#what-autopilot-adds). Two cannot fire at Full: the permission for the site's profile and the one for written texts are on there. The others stand below in three groups. The grouping belongs to this page, not to the code.

**A. Sending would bind the applicant**

1. A new account accepted terms that are more than a notice.
2. A sentence on the page says that sending accepts something more than a notice.
3. The site sends a document or profile that it holds itself.
4. Other text stands after the site's own notice.

**B. What the form says may be wrong**

5. An answer has no stored fact that proves it.
6. A question was left open.
7. The page filled something in that JobPilot did not.
8. The page shows another answer than the one given.
9. The page ticked a box again that JobPilot had unticked.

**C. JobPilot could not read the page with certainty**

10. The words on the button do not clearly say "send".
11. A part of the page could not be read.
12. An earlier step could not be read.
13. A picture has no text description.
14. The form stands partly on a job site and partly elsewhere.
15. You pressed a key or the mouse in the form while JobPilot filled it.

Why they exist: until 28 December a person reviewed each form. Commit `437991a` let JobPilot send with no review, and these rules took the place of the review. A sent application cannot be recalled. Most later changes in `backend/applier/harness/unattended.py` came from a false hold seen live, or from a page that a critic built. They are recorded in the decision records of [28](decisions-2026-12-28.md), [29](decisions-2026-12-29.md) and [30 December](decisions-2026-12-30.md).

**Proposal for Q1, not decided:** A stays with code. For B and C, a second model that sees the page may release the hold, and its reason is stored with the application.
