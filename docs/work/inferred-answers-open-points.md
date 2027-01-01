# Inferred answers: open points

The owner decided that JobPilot may send an inferred fact after another agent has criticized it, and that the
decision is saved ([direction](../direction.md#what-the-owner-has-decided)). This is not built: a new factual
question with no stored fact holds the form (`backend/applier/harness/unattended.py#unproven`). The design below
is a proposal, not a decision.

## Proposed design

1. The form model proposes an answer and names its evidence: lines of the CV or stored facts.
2. A second agent with a fresh context, preferably another model, gets the question, the answer, the evidence and
   all stored facts, and tries to refute the answer.
3. If it cannot, the answer is saved as a stored answer marked as inferred, with evidence, critic, model and date.
   Later forms give the same answer.
4. If it can, or no critic answers, the question stays open as today.
5. An answer of the user replaces an inferred one, never the reverse. The user can see and correct inferred
   answers in Settings, and nothing waits for that.

The table of stored answers (`backend/models/assist.py#StoredAnswer`) has no column for evidence or critic, so
this needs a migration.

## To confirm with the owner

- Whether right to work, diplomas, licences, health, criminal record and consent stay out of inference unless the
  CV or a stored fact states them. A false answer of this kind can end a contract.
