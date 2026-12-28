# Open after the third safety round (2026-12-28)

These points stay open after the commit "fix(harness): close open review findings and known misses". One critic pass ran on the changes and on the commits d0151ce and 3ac4ce7. Its valid findings are fixed. No second pass ran, so the fixes to its findings have tests but no independent review.

## What autopilot can still send wrongly

- A sentence about another person that stands above a neutral heading ("Whom should we call?" and then "Contact"), or in the box of another field.
- A summary that lists all questions first and all values after them, or that words a question differently from the form.
- A value that a script changes after its field has left the page, when no later step shows it.
- Words in a picture that is narrower than 150 pixels, in several small pictures side by side, or in a background picture behind a box with text. A wrong description of a picture is not detected.
- A sentence or a summary inside a shadow root other than the field's own.

## Mail and accounts

- A window that a verification page opens after its tab was closed is not seen. Frames of that page are not checked.
- A redirect from HTTPS to plain HTTP on the same site is not refused.
- A verification mail that an employer sends from a domain that is neither its site nor its application system now goes to the owner, also when the mail names the company.

## Form driver

- With `INPUT_PACE` at 0, something that takes the focus and is gone again before the check leaves no trace.
- A required mark by class is seen for four words only (`required`, `mandatory`, `obligatoire`, `pflicht`).
- "Read more" is pressed only as a button with one of a few labels, at most 3 times.

## Harmless pages that the new holds stop

Measured on the 59 fixture pages that have fields (27 in `tests/fixtures/acceptance`, 3 in `tests/fixtures/sites`, 29 in `tests/fixtures/harness`), with every field taken as answered from a fact and no job title known:

- Pictures: 0 pages.
- Summary rows: 0 pages.
- Sentence rule: 5 acceptance pages and 6 harness pages more than before, 0 site pages. Causes: the job title and city as a plain text inside the form, one line of the posting between the heading and the form, a field's own help text, a note that asks to check prefilled answers, a search field in the page header, and three account or sign-in pages.

The rate on real sites is not known.

## Not reviewed by the critic

- The catch at pace 0, the text of the stored open question, the required mark by class and the second check of the active hours. Each has a test.
- The Chrome, launcher and site-entry parts of d0151ce, and 3ac4ce7 outside the sentence, summary and account paths.

## For the merge

- `docs/reference/generated/module-map.md` holds line counts and must be generated again (`tools/gen_reference.py`). Until then `tests/test_docs.py#test_generated_reference_is_current` fails.
- The note about a model judgement that confirms a send, in the group "Documents, models and Gmail" of `code-notes-2026-12-28.md`, is fixed in `backend/applier/harness/runner.py#_submit`. Delete it there.
- Notes marked "Needs:" in the two groups of this round name the files of other groups.
- `disable_security=True` and `--no-sandbox` of the older browser agent are unchanged: no test here runs that agent.
