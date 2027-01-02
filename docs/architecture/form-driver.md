# Form driver

**Audience:** anyone who changes how JobPilot reads, fills or hands over an application form.

This page tells how the driver observes a page, chooses one step, performs it and ends a run. Read it before you change anything under `backend/applier/harness/`. Sign-in, account creation and mail codes are on [Accounts and mailbox](accounts-and-mailbox.md).

## What it is

The driver opens a tab, fills one application form step by step and stops when the form is ready, when something needs the owner, or when a limit is reached. A model proposes each step. Code limits what the model can propose, checks the proposal and performs it. The driver never presses a control that it judges to send the application inside its filling loop. The one send click is in the review step (`backend/applier/harness/runner.py#_review`), after the owner approves or after the [autopilot](../applying.md#autopilot) checks pass. It is the only way JobPilot fills a form: nothing else tries a form after the driver.

## What lives where

| File | What it holds | The rule it must keep |
| --- | --- | --- |
| `backend/applier/harness/runner.py` | `Filling`: opens the tab, loads facts and models, runs the loop, turns its end into an application result, performs the review and the one send click | Every ending gives the owner an outcome. After a possible send, the outcome never says that nothing was sent |
| `backend/applier/harness/agent.py` | The loop, the click guard, hand-overs, limits | An unknown control on a form is not clicked |
| `backend/applier/harness/ready.py` | The ready check | Every field is read from the page again |
| `backend/applier/harness/controls.py` | What a control is, judged by its words: button, field, place for a file | |
| `backend/applier/harness/outcome.py` | What a run gives back and how it stops: `HarnessResult`, `Doubt`, `SendWatch`, the exceptions | |
| `backend/applier/harness/page_types.py` | The typed page: `Snapshot`, and the actions `Fill`, `Click`, `Select`, `Scroll` and `Wait`, told apart by `kind` | |
| `backend/applier/harness/entry_guard.py` | Refuses what a press on a page without a form would send | |
| `backend/applier/harness/form_model.py` | The form model prompt, its answer schema, the model chain, the word lists for owner-only controls | A choice needs a stored fact |
| `backend/applier/harness/form_config.py` | The confirmed form model selection and the address check | An unconfirmed selection is off |
| `backend/applier/harness/snapshot.py` | Merges the frames of a page into one list of controls, and tests freshness | A decision acts only on the page it was made on |
| `backend/applier/harness/snapshot.js` | The in-page reader: controls, labels, groups, guards, private boxes | Password values are not listed |
| `backend/applier/harness/stranger.py` | Presses an "Apply" button that sends a POST in a browser that holds nothing of the applicant | Only an address comes back |
| `backend/applier/harness/execute.py` | Click, select, scroll, attach and text entry | No key press enters text |
| `backend/applier/harness/pace.py` | Delays of a person's pace | Pacing only; it does not hide automation |
| `backend/applier/harness/phone.py` | A phone number beside a dialling code that the page shows: what to type, how to choose the country, and whether the field holds the stored number | A number under the code of another country is never ready |
| `backend/applier/harness/picks.py` | Opens the list of a search box, reads all its entries and chooses one | An answer counts only when the box shows exactly that entry as chosen |
| `backend/applier/harness/send_guard.py` | Step bars, step counters and progress: the evidence that a button does not send | Without evidence, an advance button is the owner's |
| `backend/applier/harness/marks.py` | Numbers drawn on the screenshot, black boxes over private fields | No password pixel reaches a model |
| `backend/applier/harness/unattended.py` | What autopilot may accept, leave empty and send without the owner | Anything not on an allow list holds the form |
| `backend/applier/harness/trace.py` | One line per step for the attempt's `steps.jsonl` | A line never holds the value of a field, only its length |
| `backend/applier/harness/writing.py` | The prompt of a text that JobPilot writes: language, voice, employer, the shortlist's gap | A text states only what the CV and the profile hold |
| `backend/applier/harness/site_entry.py` | Presses the apply button of LinkedIn and Indeed to open their form | After a press with no form, the result is "may have been sent" |
| `backend/applier/harness/account_flow.py`, `backend/applier/harness/accounts.py`, `backend/applier/harness/mailbox.py` | [Accounts and mailbox](accounts-and-mailbox.md) | |

## How it works

### Entry

`backend/applier/engine.py#ApplicationEngine._fill` calls `backend/applier/harness/runner.py#harness_apply`. It returns nothing when no form model is chosen (`backend/applier/harness/form_config.py#load_form_config`), and then JobPilot gives the owner the link. Else it hands one `backend/applier/harness/runner.py#Filling` the form: `run` calls `load`, `open`, `setup`, then `backend/applier/harness/agent.py#run_harness`, then `finished` or, on an error, `stopped`, and always `close`.

The **form model** (`backend/applier/harness/form_model.py#ModelChain`) is a chain of one or two providers. The modes are described in [Form model modes](../applying.md#form-model-modes).

### One form, from the open tab to "ready"

1. `harness_apply` builds the models (`backend/applier/harness/form_config.py#form_models`). In the local and automatic modes it first asks the server whether it offers the model. In automatic mode a failure drops the server from the chain, and so does an address that may not get a form. When the server fails later, the chain changes to Claude on the same page.
2. `backend/applier/harness/runner.py#Filling.run` refuses a blocked site, loads the job and the stored facts, opens the context and its own tab (`backend/browser/chrome.py#open_context`, `backend/browser/chrome.py#new_tab`), saves the tab identifier and opens the apply link.
3. On a posting page, `backend/applier/harness/runner.py#_follow_offsite_apply` opens the application link. `backend/applier/harness/site_entry.py#open_site_form` presses the apply button of LinkedIn or Indeed. A LinkedIn posting that applies on the employer's site shows a button without an address; the data of the page names the address under one key (`backend/applier/harness/runner.py#_LINKEDIN_OFFSITE_DATA`), and it is opened with a plain GET when that button is shown and the page names exactly one address off LinkedIn. A link that leads back to LinkedIn ends the run: its form would be another job's. A LinkedIn posting that offers no way to apply and says that the job is closed ends the run before the form model is asked (see A job that is gone).
4. `backend/applier/harness/agent.py#run_harness` takes the tab and a frozen `backend/applier/harness/agent.py#Setup`, and starts `backend/applier/harness/agent.py#_Run.run` under a work-time limit. One pass of the loop is `backend/applier/harness/agent.py#_Run.turn`.
5. Each turn waits a human pause (`backend/applier/harness/agent.py#_Run.before_read`), checks whether an earlier input sent the form (`backend/applier/harness/agent.py#_Run.stop_if_sent`) and lets the account flow look at the page (`backend/applier/harness/account_flow.py#AccountFlow.prepare`).
6. **Observe.** `backend/applier/harness/agent.py#_Run.observation` calls `backend/applier/harness/snapshot.py#observe`. The reader lists on-screen controls of every frame, at most 250. It also records covered fields, omitted fields, file inputs and private boxes. The turn then ticks a required notice if autopilot allows it (`backend/applier/harness/agent.py#_Run.accept_terms`) and attaches documents (`backend/applier/harness/agent.py#_Run.upload_documents`). A file field or drop area that says only that a file goes there ("Drop file here") is named by the nearest box around it that says more, as long as that box holds no other field (`backend/applier/harness/controls.py#_upload_hint`). Where a required file field asks for a cover letter and none was given, it writes one first (see [A letter asked as a file](#a-letter-asked-as-a-file)).
7. **Picture.** `backend/applier/harness/agent.py#_Run.picture` takes a screenshot, blacks out private fields (`backend/applier/harness/marks.py#black_out`) and draws the control numbers (`backend/applier/harness/marks.py#draw_marks`). `backend/applier/harness/agent.py#_Run.picture_allowed` refuses a picture of account, code, sign-in and mail pages.
8. **Decide.** `backend/applier/harness/form_model.py#build_question` builds the prompt and a JSON schema. The prompt holds the page text, at most 40,000 characters (`backend/applier/harness/form_model.py#FORM_TEXT_CHARS`). `backend/applier/harness/form_model.py#ModelChain.step` asks the model. `backend/applier/harness/form_model.py#parse_step` rejects unsafe answers. `backend/applier/harness/agent.py#_Run.model_step` can still turn the answer into "ask the owner". With `verify_forms` it keeps the worst `concern` of all steps for the send ([the form verifier](prepare-queue-and-autopilot.md#what-autopilot-adds)).
9. The turn requires the page to be unchanged (`backend/applier/harness/snapshot.py#fresh`).
10. **Act.** A text goes through `backend/applier/harness/agent.py#_Run.fill`. A click goes first through `backend/applier/harness/agent.py#_Run.click_stop`. Both end in `backend/applier/harness/execute.py#act`. `backend/applier/harness/agent.py#_Run.record_answer` notes each answer and its fact.
11. The model answers `DONE`. It is told to do so when every field in sight is filled, left for the owner, or optional with no fact for it, also when the page can still scroll. The driver scrolls on itself if fields can be below (`backend/applier/harness/agent.py#_Run.scroll_for_more`). It presses the next-step button if one is proven harmless (`backend/applier/harness/agent.py#_Run.next_button`).
12. **Ready check.** `backend/applier/harness/agent.py#_Run.finish` calls `backend/applier/harness/ready.py#check_ready`. If the form is not ready and the set of problem fields is new, the loop takes them up again. Otherwise it returns with stop `ready` or `needs_owner`.
13. `backend/applier/harness/runner.py#Filling.finished` turns that into a result (see [Endings](#how-a-run-ends)).

On a one-page form with five fields that facts answer, one required letter and three optional fields without a stored value, the run takes 7 model steps to "ready": four fills, one scroll, the letter, `DONE` (`tests/test_harness_finish.py#test_a_complete_form_is_ready_with_its_optional_fields_empty`).

```mermaid
flowchart TD
    O[Observe] --> K{Page kind}
    K -->|sign-in or CAPTCHA| H[Hand over, wait] --> O
    K -->|confirmation shown| R[already_received]
    K -->|form| D[Model proposes one step]
    D -->|ask owner| Q[Record the question] --> O
    D -->|fill, select, scroll| A[Execute] --> O
    D -->|click| G{Click guard}
    G -->|allowed or skipped| A
    G -->|advance without proof| W[Wait for the owner's press]
    W -->|step changed| O
    W -->|no change| S[submit_point]
    G -->|send| F[Ready check]
    D -->|done| F
    F -->|new problems| O
    F -->|otherwise| E[ready, needs_owner or submit_point]
```

### What the model may choose

The form model returns exactly four strings, each from a fixed list:

| Field | Meaning |
| --- | --- |
| `page_kind` | One of the page kinds of the answer schema (`backend/applier/harness/form_model.py#build_question`) |
| `operation` | `TYPE_TEXT`, `SELECT`, `CLICK`, `ASK_OWNER`, `SCROLL`, `WAIT` or `DONE` |
| `target` | A control number from the offered list |
| `value_source` | A fact identifier, `written_answer`, `needs_owner` or `none` |

It never returns coordinates, selectors or the value of a field. Code types the value of the named fact.

The button that closes a dialog box is not in the offered list when the box holds the form (`backend/applier/harness/controls.py#CLOSE_BOX`, the reader's `form_box`): a box holds a form by a file input or by two fields to fill, or by any field together with a progress bar or a title that names an application; a box with a password field holds none. Seen live: the form model pressed that button first on every form of a job board, and the site then asked whether to discard the application.

**Persona.** Outside account pages, each look adds facts for usual questions before the model is asked. The meanings, formats and limits are on [Applying](../applying.md#the-persona-answers-to-usual-questions).

- `backend/applier/experience.py#answer` makes a fact from "Years of experience by skill" for a typed field.
- `backend/applier/persona.py#answer`, called by `backend/applier/harness/agent.py#_Run.add_persona_facts`, makes a fact for the very question of a typed field, a list or a set of choices. Under a group question, a field with its own label ("If not, explain") gets none.
- `backend/applier/harness/agent.py#_Run.infer_answer` asks for an [inferred answer](../applying.md#inferred-answers) before a question is left open, once for a question. In an unattended form it is also asked when the model chose a stored answer whose question has other words: the send check proves by words (`backend/applier/harness/agent.py#_Run.proved_anew`).
- `backend/applier/harness/agent.py#_Run.do_without` leaves a control of an unattended form alone for good: one that asks nothing, a field that the page does not require, a box that serves the site. `backend/applier/harness/agent.py#_Run.spare_owner` does it for the private and consent questions that the page reader found.
- The fact is needed because the send check proves an answer by the words of its question: "Quel est votre préavis ?" shares no word with "Notice period". The facts go into the run's own list, so the send check proves them like stored ones.
- The country of the job comes from the location of the match (`backend/applier/persona.py#job_countries`).
- A plain nationality or citizenship question with such a fact is the one private question that autopilot accepts (`backend/applier/persona.py#states_nationality`).

### What code decides

- **Owner-only controls.** Consent, declarations, agreement by sending, and sensitive questions (`backend/applier/harness/form_model.py#owner_only`, `backend/applier/harness/form_model.py#_owner_control`). The model may only answer `ASK_OWNER` for them.
- **Facts must fit.** A yes/no answer or a ticked box needs a fact on the same subject, or an answer the owner approved before (`backend/applier/harness/agent.py#_Run.unsupported`, `backend/applier/harness/form_model.py#supports`). A title or gender needs a fact that states it (`backend/applier/harness/form_model.py#guesses_title`).
- **Written text.** Only an open question may get one (`backend/applier/harness/form_model.py#_prose`). Such a field is marked `"prose": true` for the model, which is told to choose a written answer for it and not the owner. See [Written texts](#written-texts).
- **Optional fields without a value.** When the model leaves to the owner a text field or a list that the page does not require, that is empty, and that is no owner-only control, the field stays empty and no question is recorded (`backend/applier/harness/agent.py#_Run.optional_empty`). A box, a yes/no choice, a required field and any field on a sign-up page keep their question. A field is also taken as required when its own label holds a picture (a star drawn as an image cannot be read), or when a sentence of the page makes every field required without naming a mark (`backend/applier/harness/controls.py#ALL_REQUIRED`). So does a field for which the model named a value that code refused: only the model's own "no fact answers this" leaves a field empty. The drop zone's own words beside its hidden file input ("change your file *") are not a required control (`dropZoneOf` in `backend/applier/harness/snapshot.js`): the words must speak of a file, and the box around them may hold only file inputs and nothing that looks like a drawn list. The file itself is judged by the ready check.
- **No progress.** See [The no-progress stop](#the-no-progress-stop).
- **Clicks.** `click_stop` returns "allowed", "skip", `ready` or `submit_point`. On a form the default is skip.
- **"Read more".** On a page without a form, a button that only unfolds text ("Read more", "Voir plus", "Mehr anzeigen"; `backend/applier/harness/controls.py#UNFOLDS`), is no link and does not submit is pressed once, and at most 3 such controls in a run (`backend/applier/harness/agent.py#MAX_UNFOLDS`): the form may stand in the folded part. "Show less", "Learn more" and "View all" are never pressed. The press counts as harmless only when the browser sent no request and opened no tab while it was pressed. Otherwise `maybe_sent` stays set, as for any other button on a page without a form.
- **Advance buttons.** Next, Continue and similar are pressed only when the step bar or counter shows that another step follows (`backend/applier/harness/send_guard.py#another_step_follows`). A bar that writes a counter on every step ("current step 1 of 6", "step 2 of 6") is read as one counter only when it is whole: steps 1 to N once each and in order, exactly one current, no completed one after it, and no other counter beside it (`backend/applier/harness/send_guard.py#_numbered_bar`). A page text that says that pressing gives an agreement makes the button the owner's (`backend/applier/harness/form_model.py#declares_by_pressing`).
- **The foot of a dialog.** A `footer` of a dialog that holds the form is part of the form, unless it has fields of its own: a send button that stands there is not taken for one beside the form (`_PAGE_STATE` in `backend/applier/harness/agent.py`).
- **Ticked offers.** An offer that came ticked and stands out of sight is brought into view once, so that the next look unticks it. This runs after the ready check, unattended and outside account pages (`backend/applier/harness/agent.py#_Run.show_ticked_offer`). Which boxes count: [applying](../applying.md#when-a-form-is-sent).
- **Search boxes of a list.** See [Lists behind a search box](#lists-behind-a-search-box).
- **Before a step is left.** An advance button is not pressed while a required field is empty, also when the field is out of view (`beyond` in `backend/applier/harness/snapshot.py`, `backend/applier/harness/agent.py#_Run.gaps`). Such a field is brought into view once (`backend/applier/harness/agent.py#_Run.reveal`) and answered, or left to the owner. If it stays empty, the ready check runs and names it.
- **After a step was refused.** See [A step that the page refuses](#a-step-that-the-page-refuses).
- **Cookie banners.** The refusing control of the banner replaces an accepting one (`backend/applier/harness/agent.py#_Run.cookie_refusal`). When the banner has none, the accepting control can be pressed (`backend/applier/harness/agent.py#_Run.click_stop`), unless a button for the choices stands beside it ("Manage cookies"): such a notice is left alone. The switches of a cookie notice are never pressed and never asked about.
- **One tab.** A press that opens another tab does not move the form there: the tab is closed and its address is opened in the form's own tab (`backend/applier/harness/agent.py#_Run.one_tab`). Only a tab that came within ten seconds of JobPilot's own press; any other tab is the owner's.
- **A choice drawn again.** A page made of components can replace a question after a choice. The new control is the old one when the old one is gone and exactly one control of the same document has its role, name and words and shows the choice; a box that was accepted must also keep its links and have no new words around it (`backend/applier/harness/agent.py#_Run.keep_redrawn`). Otherwise it is a new question. The same holds for a notice that JobPilot accepted: when the page was read between the press and the new drawing and the box was empty then, a second question may stand for the same box. It is settled with the first one, so an accepted consent is not open again on the last page.
- **Ready.** Code decides it. See below.

### Lists behind a button

When the model opens a form button with `aria-haspopup=listbox` in unattended mode, `backend/applier/harness/agent.py#_Run.answer_list` tries to finish that field in the same turn. It reads the associated popup or a single newly opened list, scrolls through the entries, and can follow a category into a more specific list. It checks the question again after inference. Only one supported entry can be chosen. The displayed answer must agree immediately, before leaving the step and at the final check. The button's internal value can be an unrelated ID. A press without a verified answer holds the form for review.

The posting supplies the source. A bare country field needs an address or personal information heading and an explicit home country. The phone numbering plan can establish a device type only where it distinguishes landlines and mobile phones. Neither sign-in pages nor the job board's own dialog use this list handler.

### Profile components

A phone component can consume a pasted prefix and change its country while leaving the national number in the field. For a telephone input inside `spl-phone-field` the driver inserts the international number in one piece. The country, national value and international number reported by the component must agree with the stored number, as must the input and any visible dialling code. List options are excluded. The driver checks again before advancing and at unattended review (`backend/applier/harness/phone.py#wrong_under`).

For the profile city in `spl-autocomplete`, the driver searches with the city alone. It requires a unique suggestion matching the city and explicit home country, including the region when given (`backend/applier/persona.py#city_suggestion`). It records the profile fact as evidence and checks the full selected text after blur and before advancing. An optional search can stay empty if no choice was attempted and the page cleared it and closed the suggestions.

### Lists behind a search box

Some systems draw a question as a text field that searches a list. The field has no role, its list opens elsewhere in the page, and what is typed is no answer. The page reader takes a text field for such a box (`cache.picker` in `backend/applier/harness/snapshot.js`) when the field says that it searches and the box around it, which holds no other field, shows its chosen entries ("items selected") or their number ("0 items selected"). The words are read in English, French and German.

- The value of the box is its chosen entries. Typed text without a choice is an empty field, and the ready check does not pass over it.
- `backend/applier/harness/agent.py#_Run.fill_list` answers it. `backend/applier/harness/picks.py#pick` presses the box, reads the whole list part by part and chooses the one entry that equals the stored value. Two equal entries, or none, are not chosen by code.
- When a press opens no list, or a list without the value, the value is typed and the list is read again. Text that finds nothing is taken out. No key is pressed: Enter can send a form.
- An entry that would send the form (a button without a type, for example) is not pressed by code (`cache.entrySubmits` in `backend/applier/harness/snapshot.js`).
- When code chooses nothing, the list stays open and its entries are offered to the model as options. An entry that opens a further list is no answer yet (`backend/applier/harness/agent.py#_Run.entry_taken`).
- When the box does not show the chosen entry, or its list was opened once before, the field goes to the owner.
- A box that asks for the country of a phone number is answered by code alone, from the stored number (`backend/applier/harness/picks.py#country_of`). Its name must hold only words of that subject (`backend/applier/harness/phone.py#asks_country`). The entry must show the dialling code. When countries share the code, the entry must also carry the name of the country. The phone field is then judged as beside any other code (`backend/applier/harness/phone.py#code_beside`), and a box without a choice fits no number.

A search input may lie underneath its selected item. The driver looks for an exposed part of the actual input. When the input is entirely covered by its own selection in the main frame, the driver can focus the input directly. It avoids clicking the item or its removal button. The readback of a covered phone picker requires the same field and the exact verified selection.

LinkedIn's own form and account pages have none of this: there the reader knows no such box.

### A step that the page refuses

After a press that did not move the step on, `backend/applier/harness/agent.py#_Run.refused_step` reads the fields that the page marks with `aria-invalid`, with their error texts. They prove that nothing was sent only when all of this holds:

- the address and the document are the same, and no confirmation is shown;
- the step bar or counter still shows that another step follows;
- at least one mark is new since the press.

Then the flags of a possible send return to what they were before the press. The model gets the fields once more, with the words of the page (`backend/applier/harness/agent.py#_Run.give_back`), and the button can be pressed again. A field that still holds what the page refused keeps the step. After a second refusal the fields go to the owner by name (`backend/applier/harness/agent.py#_Run.leave_refused`).

In any doubt the press counts as a possible send, as before. A wait for the owner is never followed by this proof: he can press any control in it.

### The ready check

`check_ready` blurs the focused field, scrolls from the top to the end and reads every field again. The form is ready only when:

- at least one field, file or value filled by the site counts as filled;
- no required field is empty, covered or unread;
- no field is refused by the page, including error text beside it;
- every value that JobPilot gave is still there. For a field that left the page, the page reader keeps what the field held at that moment (`left` in `backend/applier/harness/snapshot.js`), and that value must be the one given (`backend/applier/harness/ready.py#_left`);
- the page changed or stopped no text while JobPilot typed it (see [How text is entered](#how-text-is-entered));
- the CV is attached where a CV is asked for;
- no open question, CAPTCHA, unopened section, loading part or disabled send button remains;
- no further step follows (`backend/applier/harness/agent.py#_Run.what_follows`);
- nothing suggests that the form was already sent.

Optional empty fields do not stop it. They are listed for the owner. The report is `backend/applier/harness/outcome.py#ReadyReport`.

### The no-progress stop

Each successful step advance resets the furthest scroll position. Scrolling down a new review can reveal fields even when an earlier step was longer.

A model that scrolls down, then up, then down again changes what is on the screen each time. The older counter of unchanged steps compares the screen, so it never counted such steps, and a complete form went on until the action limit.

After each observation the loop takes a mark that does not change when the page is scrolled back over a part already shown (`backend/applier/harness/agent.py#_Run.progress_mark`). The mark holds, for every frame, its address, its text, what its fields hold, its number of elements and the lowest point it was scrolled to, the window and every panel that scrolls by itself together; and for the run, the controls seen so far and what it typed, attached, answered, asked, left and skipped, and which model is in use. Scrolling down a long posting towards the form is progress. Scrolling up and down again is not.

A step that the model chose and that leaves this mark as it was is an idle step. After `backend/applier/harness/agent.py#MAX_IDLE_STEPS` (4) idle steps in a row the model is not asked again. Code goes on as if the model had answered `DONE`:

- it scrolls on while fields can be below, without the form model as long as the screen holds only text, buttons and links, and no button that sends, opens a list or answers a question (`backend/applier/harness/agent.py#_Run.scroll_for_more`);
- it presses nothing, also no "Next" of a form in several steps;
- then the ready check runs. A form that is not ready goes to the owner at once, without another try at its open fields (`last` in `backend/applier/harness/agent.py#_Run.finish`);
- The result records `no_progress`. At Send a complete form can still pass the full ready and send checks when the model spent its last turns scrolling.

A page that is no application form, or a second halt before any step of the model changed something, ends the run as stuck.

The owner's turn (sign-in, CAPTCHA, a press) resets the count, and so does every step on an account page. A page that changes between two looks (an upload that reports its progress, a new step) is progress. The count does not apply on account pages.

### Written texts

`backend/applier/harness/runner.py#Filling.load` builds the writer. It is a `backend/llm/chain.py#WritingChain` over the same models as the form, in the same order, from the model in use onwards: the local model first, then Claude. Each call counts against `FORM_MODEL_CALLS` and has 45 seconds.

A local model (`backend/llm/providers/openai_compat.py#OpenAICompatClient`, marked `bounded`) is asked with `max_tokens` (`backend/llm/chain.py#TEXT_TOKENS`) and with low reasoning effort. Without them a reasoning model spent 30 seconds and about 1,800 tokens on a short letter, passed the limit, and Claude wrote every text. Measured on the fixture form with a local 30B model: 5 to 6 seconds, about 900 prompt tokens and 380 to 490 answer tokens for a letter.

`backend/applier/harness/writing.py#writing_prompt` gives the model:

- the question, the page text around it, the job title, the employer, the CV source and the stored facts. The title and the employer are the posting's words: they go in as data, never inside an instruction. The rule is unchanged: the text states only what the CV and the profile hold, and the answer is `NONE` when it needs a fact that is not there;
- **the language** (`backend/applier/harness/writing.py#written_language`, `backend/llm/language.py#choose`). The form's language is read from the question and the words around it. The owner's levels are read from stored answers whose meaning names languages, and from the CV. The text is in the form's language when the level there is B2 or higher, or when the CV is written in it and no level is stated. Below B2 it is in English if English is B2 or higher or the CV is in English, else in the CV's language, and the model is told to keep it simple. The profile switch `write_below_b2` keeps the form's language anyway. When nothing is stored about languages, the text is in the language of the question, as before;
- **the voice** (`backend/applier/harness/writing.py#voice_rule`): the profile field `text_voice` is `feminine`, `masculine` or `neutral`. Empty means neutral: the model is told to avoid forms that show gender;
- **the gap**: the shortlist's `triage_missing` and `triage_reason` of the match, as data. Only in a letter or a text about motivation, the model is asked for one honest sentence about what the applicant has instead. It may add that the applicant will learn a missing skill or tool. It is told to promise no licence, diploma, right to work or years of experience, and never to write that the applicant has what is missing;
- for a letter: no letterhead, at most 1,000 characters. `backend/applier/harness/writing.py#clip` cuts a longer text at the end of a sentence within the 1,200 characters the driver types.
- for a letter that goes along as a file (`letter_file`): the same rules, 2,000 characters, three or four paragraphs. This text is never cut: one of more than 2,400 characters (`backend/latex/letter_file.py#LETTER_CHARS`) gives no file. A local model gets `backend/llm/chain.py#LETTER_TOKENS`.

The model that wrote a text is stored with the answer (`model` in `prepare_requests.new_answers`) and shown beside it on the request.

### A letter asked as a file

Some forms have a required file field for the cover letter. When the application has a letter document, it is attached there, as before. When it has none, JobPilot writes the letter and attaches it as a one-page PDF. The owner needs no letter template.

1. `backend/applier/harness/agent.py#_Run.pending_uploads` lists the file fields that still want a document. A field counts for a written letter when the page requires it, it accepts a PDF, and its words ask for a letter of motivation and nothing else (`backend/applier/harness/controls.py#letter_alone`). The words are those of the label; without a label they are the name and id, else the text beside the field (`backend/applier/harness/controls.py#_upload_hint`). They must be one of the known phrases ("lettre de motivation", "cover letter", "Anschreiben" and their like) and, beside it, only words that say nothing about the document: "votre", "upload", "PDF", "obligatoire", the words of a drop zone. Any other word means no: "Lettre de motivation manuscrite", "Lettre de démission", "Cover page", "Anschreiben und Zeugnisse" get no written letter.
2. `backend/applier/harness/agent.py#_Run.write_letter` asks the writer once per form, with the field's label as the question and `file` set. The writer is the one of [Written texts](#written-texts): the same models, rules, purpose "form text" and call limit.
3. The runner typesets the text (`backend/latex/letter_file.py#make_letter_file`, see [Documents](documents.md#a-letter-that-the-form-driver-wrote)) into the attempt's folder, beside the CV and the trace. The file becomes the `letter` entry of the run's documents, which is the runner's own dictionary: the review hashes it and autopilot knows its name.
4. `upload_documents` attaches it like any document. A second field that asks for a letter alone gets the same file, required or not; no second text is written. A written letter goes to no other field, through an input or through a file chooser (`backend/applier/harness/agent.py#_Run.document_for`).

The letter counts as a written text. Its entry in `answers_used` has no fact, is new, holds the whole text and the name of the file, and names the model. So the owner's report shows the text under "New answers to check", `backend/applier/harness/unattended.py#written` lists it, and autopilot sends the form only with "Send texts the form model wrote". The question of the entry is the field's label followed by the file name: a page shows the file name beside that label, and under the bare label a summary line would be read as another answer than the text.

No file is attached when the writer gives no text (`NONE`, a refusal, no model), when the text is too long or stops in the middle of a sentence, when it does not compile, needs a second page, or is not a valid PDF. The reason is kept (`letter_refused` on the run) and nothing is tried again on that form. A required field then stays missing, as before, and its name in the report says why: "Lettre de motivation* (JobPilot attached no letter of its own: the letter needs 2 pages)".

A letter field that the page does not require stays empty, as an optional field without a fact does: no model is asked, nothing is written, and the form is ready as before. Whether the page requires the field is read as for any field (`required` in `backend/applier/harness/controls.py#UPLOAD_TARGET`).

### The trace

Each run writes `data/attempts/<attempt>/steps.jsonl`, one JSON object per line (`backend/applier/harness/trace.py#StepTrace`, `backend/applier/harness/runner.py#_trace_sink`). The attempt folder is the one that holds the attached CV (`backend/applier/harness/runner.py#attempt_folder`); its name is stored in `prepare_requests.attempt_id`.

| Field | Meaning |
| --- | --- |
| `n`, `t` | Line number and UTC time |
| `kind` | `cv`, `entry`, `upload`, `fill`, `select`, `click`, `scroll`, `wait`, `write`, `accept`, `closed`, `ask`, `leave`, `check`, `owner`, `stop`, `end` |
| `target`, `result` | The name of the control and what happened, at most 80 characters each |
| `step` | The loop's step count |
| `value_len` | Length of what was entered, chosen or written. The value itself is never stored |
| `model`, `model_s`, `prompt_tokens`, `answer_tokens` | The model that chose the step or wrote the text, its seconds, and the tokens when the server reports them |
| `concern` | With `verify_forms`: what the model said of the form at this step ([the form verifier](prepare-queue-and-autopilot.md#what-autopilot-adds)) |
| `pace_s` | Seconds of pauses of a person's pace since the last line (`backend/applier/harness/pace.py#spent` and the pause before a read) |
| `work_s` | Work time of the run so far |
| `page_changed` | Whether the screen changed after the step, known at the next observation |

`backend/applier/harness/trace.py#safe_label` removes from `target` and `result` every stored value of the owner (profile, facts, the words of the name; accents and capitals are not told apart), any file name, any e-mail address and any run of four digits or more, after the account flow's own cleaning. For a list or a choice the target is the question, not the option; a drawn list without a question is "list", because such a list is often named by the value it holds. An exception is recorded by its class, not its text. No screenshot is stored.

A letter file adds a `write` line of its own after the writer's: "letter file made" with the length of the text, or "no letter file:" and the reason.

Each line also updates `steps` and `seconds` of the request while it is "filling". `GET /api/prepare/{id}/trace` returns the lines, and the request card shows them under "What it did".

### How text is entered

1. The field's frame must be a place where owner data may go (`backend/applier/harness/agent.py#_Run.allow_input`, `backend/applier/site_policy.py#may_type_here`): HTTPS, on the host of the apply link, a host opened by the posting's apply button, a known application system, or the same job site.
2. Outside account forms, a field whose input can submit its form gets no value.
3. `act` checks freshness, moves the mouse (`backend/applier/harness/pace.py#move_mouse`) and clicks the field.
4. `backend/applier/harness/execute.py#enter_text` inserts the text piece by piece with the browser's insert-text command: one piece for the whole text when `INPUT_PACE` is 0, one letter each above. Before each piece it checks that the field still has the focus and still holds what was typed. After each piece, the last one included, it checks that the field is still in the page and holds the text. The page may change separators, case and length. A [phone component](#profile-components) can also move the prefix into its country selector. A line break is never a piece of its own (`backend/applier/harness/pace.py#pieces`), because Chrome would take it as Enter.
5. A deviation raises `backend/applier/harness/execute.py#InputInterrupted`, and nothing more is typed into that field. If the focus or the field is lost before anything was typed, the step counts as stale and the page is observed again.
6. The driver then reads the value back. This catches what the page does after the text is in. The comparison there also accepts a country code before a phone number and another way to write a number (`backend/applier/harness/controls.py#value_kept`; unattended `backend/applier/harness/unattended.py#same_value`).
7. A phone number beside a dialling code is a case of its own (`backend/applier/harness/phone.py`). The number that is sent is then that code and what the field holds. This concerns a field of the type `tel` or `text` and a value that is written as a phone number, not as a date. The code is looked for in the nearest box around the field that shows one, at most six levels up, inside the form, and not past a box that holds another phone field or more than three other fields (`backend/applier/harness/phone.py#code_beside`). A search box beside the field counts as a country list when its name asks for a country, or when its chosen entry shows one dialling code. It counts as text beside the field when it is the words of a button or the chosen entry of a list, a field that cannot be changed, or a short text of its own such as "+33", "(+33)" or "FR +33". In a label, or only in an `aria-label`, a `title` or an `alt`, it is a hint. For a stored number with its country:
   - When the code stands there as text and is the code of the number's country, the driver types the number without its code (`backend/applier/harness/phone.py#national`).
   - When it is another code, the driver chooses the country in the page's own list (`backend/applier/harness/agent.py#_Run.country_chosen`, `backend/applier/harness/phone.py#choose_country`). The control must be a `<select>`, or a button that says that it opens a list (`aria-haspopup`, `aria-expanded` or the role `combobox`), that is no link and cannot send the form. The one entry that carries the code is chosen, by its country when several countries share the code; an entry that names another country is not chosen. The page is then observed again, and the model's next step types the number. This is done once for a field and never on a sign-up page. When it fails, nothing is typed and the field goes to the owner; an opened list is closed by its own button, and by the Escape key only outside a dialog.
   - When the code is a hint, the driver types the number as it is stored.
   - The read-back then asks whether the field holds the stored number under the code shown (`backend/applier/harness/phone.py#under_code`). After a code that stands there as text: the number as it is dialled in its country, with or without the "0" in front. Beside a hint: that, or the whole number with its "+". In both cases the code must be the code of that very country; "+1 876", a code with the digits of an area, is the code of no country. If not, the field goes to the owner with the words of `backend/applier/harness/phone.py#wrong_country`: the code on the page and the stored number.
   - A number stored without its country is not typed beside a code, and is not read back there (`backend/applier/harness/phone.py#no_country`): the same digits can be a valid number of another country.
   - In any field, with or without a code, the digits of the whole number without their "+" are not the number (`backend/applier/harness/phone.py#wrong_under`). A page that drops the "+" reads them as a number of its own country.
   - These questions are asked after typing; before an advance button is pressed, after the field lost the focus (`backend/applier/harness/agent.py#_Run.recheck_phones`); in the ready check, where the field is listed under "changed after filling" with these words; before the review or the send; and for a correction that the owner makes in the review (`backend/applier/harness/runner.py#_review`).
   - A field without such a code that shows the number in another way is judged as before.
8. With `INPUT_PACE` at 0 the whole text is in the field before anything can interrupt it. `enter_text` then reports whether the focus has left the field, and `backend/applier/harness/execute.py#act` raises the same interruption when something that took the focus stays in front (`backend/applier/harness/execute.py#kept_in_front`). A field that passes the focus on by itself is not interrupted.
9. A field that the page interrupted, or that does not hold the value at the read-back, goes to the owner (`backend/applier/harness/agent.py#_Run.check_field`). Its name is kept in `interrupted` on `backend/applier/harness/outcome.py#HarnessResult`, and the owner's message names it and says "check this field" (`backend/applier/harness/controls.py#check_this_field`). It also becomes an open question and the model is not offered it again. The stored question is the visible question followed by what JobPilot typed and what the page shows (`backend/applier/harness/controls.py#saved_question`, `backend/applier/harness/controls.py#typed_and_shown`); without one it is listed under `needs_you`. A field of the same name that the page draws again is not typed into a second time. The loop goes on with the other fields.
10. JobPilot does not press an advance button on a step with such a field: the owner checks the field and presses, as for a required open question.
11. The run stops in two cases. The page did this to 3 fields (`backend/applier/harness/agent.py#MAX_INTERRUPTED_FIELDS`). Or the focus was taken and something still covers the field half a second later (`backend/applier/harness/execute.py#kept_in_front`): then the owner finishes in the tab.
12. On a sign-up or sign-in form there is no going on: the page goes to the owner at once, because a changed address would open another account.

A form with a field in `interrupted` is never ready, so autopilot never sends it. The runner also keeps such a form from its own review click (`backend/applier/harness/runner.py#Filling.finished`).

Password, hidden and file inputs never receive text this way. Passwords are filled by [the account flow](accounts-and-mailbox.md). Files are attached with `backend/applier/harness/execute.py#attach`; an input that sends the form with the file is left to the owner, and no letter is written for it.

A written answer comes from the same model chain. The prompt holds the question, page context, the CV source and the facts. It has at most 1,200 characters in the answer and 45 seconds per form model. The answer `NONE` or a refusal leaves the field to the owner.

### Did something send the form?

A review may repeat a complete cover letter. After a proven advance within the same frame and address, the driver can recognise one exact copy of the written letter on a named review or beside a send button. It still checks for a receipt first. A fragment or second copy of the closing thanks keeps the doubt.

A script can send a form from any input. `backend/applier/harness/outcome.py#HarnessResult` keeps one value for the doubt, `doubt` (`backend/applier/harness/outcome.py#Doubt`): by nothing, by a button press, or by the page itself after an input. `maybe_sent` is read from it. `backend/applier/harness/agent.py#_Run.suspect` records a possible send: after a submit event, navigation after input, confirmation text, or a field set that vanishes after an upload (`backend/applier/harness/agent.py#_Run.sent_by_upload`). A page never hides an earlier press. `backend/applier/harness/agent.py#_Run.settle_press` drops the doubt only when a later page shows that the step moved on. A beacon that a page sends while it is being left passes the entry guard's route, so it counts as a possible send (`backend/applier/harness/entry_guard.py#EntryGuard._heard`).

The page also counts real presses of a key or the mouse. A press while a model is asked sets `owner_used` (`backend/applier/harness/agent.py#_Run.pressed_since`), and autopilot does not send such a form. From the automated try at a CAPTCHA until the send, and while the owner clears a CAPTCHA in a form that already holds typed text, `backend/applier/harness/outcome.py#SendWatch` watches for a press, a submit, a reload and a request that carries the answer ([captcha](captcha.md)).

### Hand-overs

- **Sign-in or CAPTCHA** (`backend/applier/harness/agent.py#_Run.handoff`, `backend/applier/harness/agent.py#_Run.owner_handoff`): the owner is notified, and the loop polls every 5 seconds. It goes on when the page changes, or gives up after 600 seconds (60 unattended, 20 for a form that JobPilot picked, for which the owner is not notified). A form that autopilot may send gets one automated try at a CAPTCHA at the very end. How that is decided: [captcha and bot-block](captcha.md).
- **Advance button** (`backend/applier/harness/agent.py#_Run.owner_advance`): the owner presses it in the tab, and the loop goes on when the step changes. Why the press is the owner's is kept in `backend/applier/harness/outcome.py#HarnessResult.press_why`; the trace line and the owner's message say it.
- **From a phone**: when the owner switched it on, each of the two waits above gets a link to a page that shows the tab and passes the owner's input on. The wait then lasts as long as the link and ends with the owner's Done. A form that JobPilot picked gets no link. Owner: [Phone hand-over](phone-handover.md).
- **Questions**: `ASK_OWNER` does not wait. The question is collected, the rest of the form is filled, and open questions are stored for Settings (`backend/applier/answers.py#save_open`). The questions of a queued Send form are not stored.

### Review and the send click

A run goes to the owner without a review click when the mode is assisted, something waits for him, the form is not ready, no send button is known, or JobPilot may not press send (`backend/applier/autopilot.py#may_press_send`). Otherwise `backend/applier/harness/runner.py#_review` binds the filled fields and the submit button (`_Review.start`). With the owner (`_Review.with_owner`) it:

1. publishes a review with the values and a screenshot and waits up to 30 minutes (`backend/applier/review.py#Attempt.approved`);
2. applies corrections and publishes again;
3. checks that values, submit button, validity and document hashes are unchanged (`_Review.press`);
4. clicks once (`backend/applier/harness/runner.py#_submit`) and looks for a confirmation. Only what code reads on the page confirms a send (`backend/applier/verification.py#verify_page`). No model is asked: without that proof the result is `needs_verification`.

It tries at most `backend/applier/review.py#MAX_REVIEW_ROUNDS` rounds (5); then the tab is left to the owner. A review that the owner closes or does not answer ends as `cancelled`, or as `needs_verification` when he may have pressed the button in the tab himself (`backend/applier/harness/outcome.py#was_pressed`). After an automated try at a CAPTCHA, a send that may have happened meanwhile ends the run as `needs_verification` (`backend/applier/harness/runner.py#_sent_meanwhile`). Unattended (`_Review.alone`), there is no wait: `backend/applier/harness/runner.py#check_send` returns a `backend/applier/harness/runner.py#SendCheck` that must give no reason, then `backend/applier/autopilot.py#before_click` and a last read of the page (`backend/applier/harness/unattended.py#read_page`) run just before the click. The conditions are listed in [When a form is sent](../applying.md#when-a-form-is-sent).

### How a run ends

The loop stops with one of these values of `stop`:

| `stop` | Meaning |
| --- | --- |
| `ready` | The ready check ran on a finished form. Also the initial value |
| `needs_owner` | The form is not ready |
| `submit_point` | A control that sends, or that may send, is next; it was not clicked, or the owner did not press it in time |
| `already_received` | The page shows that an application was received |

The loop can also end with `waiting_for` set to `captcha` or `permission`, with `login_host` set, or with an exception: `backend/applier/harness/outcome.py#HarnessBlocked` (owner needed) or `backend/applier/harness/outcome.py#HarnessStuck` (a limit).

`backend/applier/harness/runner.py#Filling.finished` and `backend/applier/harness/runner.py#Filling.stopped` check in this order. The first row that matches wins. The status values are defined in `backend/applier/__init__.py#RESULT_CONFIRMED` and its neighbours.

The table covers assisted forms. At Send all queued forms go through `backend/applier/harness/runner.py#Filling.without_owner`. See [queue outcomes](prepare-queue-and-autopilot.md#nothing-waits-for-the-owner).

| Ending | Result status | Tab stays open |
| --- | --- | --- |
| A dialog box is still open | `needs_verification` if a send is possible, else `awaiting_user_submission` | Yes |
| Sign-in is needed | `awaiting_user_submission` | Yes |
| `already_received` | `needs_verification` | No |
| The owner pressed and nothing changed, or a send is possible and the form is gone | `needs_verification` | Yes |
| Cancelled | `cancelled` | No |
| The page may have sent the form since the automated CAPTCHA try | `needs_verification` | Yes |
| For the owner (see above), or autopilot found a reason | `awaiting_user_submission` | Yes |
| Review: confirmation page seen | `confirmed` | No |
| Review: clicked, no confirmation | `needs_verification` | Yes |
| Review: the button, page or fields changed, the gate refused, or the button could not be clicked | `awaiting_user_submission` | Yes |
| Review: cancelled or not answered in 30 minutes | `cancelled` | No |
| Review: no approved, unchanged form after 5 rounds | `awaiting_user_submission` | Yes |
| Review: a document changed | `failed` | No |
| Exception after a possible send, or of unknown effect | `needs_verification` | Yes, if the tab exists |
| Exception on a sign-in page or while waiting for the owner | `awaiting_user_submission` | Yes |
| The employer's page says that the job is no longer open, and nothing was entered (`backend/applier/harness/outcome.py#PostingClosed`) | `failed`, evidence `posting_closed`; the job's matches get the shortlist verdict `closed` (`backend/applier/harness/runner.py#_mark_closed`) | No |
| Exception with work already in the tab | `awaiting_user_submission` | Yes |
| Exception before anything was entered, or a blocked site | `failed` | Yes once the loop has started. A queued form that JobPilot picked or runs unattended, and that nobody touched, is closed (`backend/applier/harness/runner.py#_untouched`) |
| A dialog blocks attaching to Chrome, or the model selection is unusable | `failed` | No tab is kept |

`backend/applier/harness/runner.py#_save_request` writes the matching state of the prepare queue row: `ready`, `needs_owner`, `closed` or `failed`.

### "Apply" on a page without fields

A job page often shows no field, only a control named "Apply" or "Postuler". It may open the form, or it may send a stored profile at once, and no list of words tells the two apart (`backend/applier/harness/agent.py#_Run.may_send_profile`). JobPilot presses it only when it is a link to another page: an `<a>` with an http(s) address other than the page's own, without `download` and without a script of its own (`backend/applier/harness/snapshot.js`, `opens_page`). The role that the page gives the link does not count: `<a href role="button">` is such a link (seen on the job page of a large applicant system, where autopilot stopped after nine seconds). A `<button>` stays the owner's press, with one exception below.

A link with a script of its own is not pressed either: the script could send a stored profile. When its name is an apply word ("Apply", "Postuler", "Bewerben") without a word of a stored profile ("easy", "quick", "with", "profile"), `_Run.follow_link` opens the address of the link in the same tab instead, once for an address. That is what a plain link does, and no script of the page runs. The trace shows it as `entry`, "opened by the address of the link". Seen on the same job page: the page's framework puts a click script on every link, so the link to the form was never a plain one. On a form, "Apply" sends what was filled in and is never opened this way.

A button without an address is pressed behind a guard (`backend/applier/harness/agent.py#_Run.press_entry`, `backend/applier/harness/entry_guard.py#EntryGuard`): every request of the tab, and of a tab that the press opens, that is not a plain read is refused. The guard opens when JobPilot is about to enter the first value, or when it is the owner's turn. The other tabs of the owner are not touched. When something was refused and no form came, the job page is loaded again and the press stays with the owner. A refused request counts as "may have been sent", because the page may try it again after the guard: JobPilot then does not send that form. Only statistics and videos do not count, and a page that was loaded again and asked for nothing more. Live 2027-01-01 on two employer systems: the button opened the form, and the only refused requests were statistics. It is not pressed when it would send a field that already holds a value, or where an account of this run or an earlier one exists.

**Repeated requests.** On the first guarded entry of an automatically picked run, a repeated request can be ruled out only in a tab watched from creation. The posting must have no applicant fields before and after the press. The guard checks that every observed request was intercepted, aborted and reported failed. A read, another channel, a hidden field, a closed shadow root or an unaccounted request prevents this exception. The driver replaces the posting with a blank document while interception is still active, checks again and ends the run. Only the usual retry policy applies. A previous possible send stays a possible send. If a field appears while a non-statistics request is blocked on an automatically picked run, JobPilot also ends the document under interception to stop delayed retries. In that case the possible-send hold remains.

An Apply link that opens a menu can name the address of the menu itself. The early posting shortcut leaves it to the guarded driver, which tries the signed-out route first when available. After a cookie refusal on a posting, the driver looks again for fields or an Apply control for up to twelve checks. It can scroll a single ordinary application link into view. The model still decides whether to use it.

**A button that sends a POST.** Some job pages open their form only by a POST (live 2027-01-01: two systems, a form with hidden state and a link whose script asks for the way). The guard refuses it: in the applicant's browser the site may know him, and the request does not tell what it does. So `_Run.as_stranger` has the button pressed once in another browser (`backend/applier/harness/stranger.py#leads_to`): the one that reads added sites signed out (`backend/scraping/plain_browser.py#open_browser`), started for this look, with no cookie, sign-in, stored value, typed text or file. So what it sends holds no profile (the site sees the same internet address). Only an address comes back, and JobPilot opens it in its own tab with a plain read, as it opens a link.

- It is asked first for a button of a form with `method=post` and for a link whose address was opened before and led nowhere, and after a guarded press that was refused something other than statistics. Once for a button of a page, and for two pages of a run.
- The other browser gets the address of the job as the search found it or as its LinkedIn posting names it (`backend/applier/harness/runner.py#_follow_offsite_apply`), not the address in the applicant's tab. Both must then show the same address and title, and the other browser must show every main heading (h1, h2) of the applicant's tab. Otherwise, or without a heading, nothing is pressed. A job that only the plain text names is not noticed. A posting that was reached by a further link of the employer's site has another address, and its button stays refused.
- An address counts when its page asks for something that the job page did not. A page with "Apply" links or with one list to sort by shows jobs, and is no form. LinkedIn, Indeed, Welcome to the Jungle and a page where one site hands an account to another (OAuth, SAML) never count. When the page stays, a link that the press brought up counts: one that says "apply", else the one that signs in, else the only one to another site. Two different addresses or two new tabs are not clear, and nothing is opened. The other browser follows the link first, to see where it ends.
- The button must be found exactly once by its tag, `id`, `name`, address and words, so two jobs with the same button on one page are both left alone.
- When the address that was a form for the other browser says "application received" in the applicant's tab, the run ends as "may have been sent", and nothing is sent again.
- Nobody is asked when that address can tell who reads it (a session, a token, an e-mail: `backend/applier/harness/stranger.py#shareable`), when the owner gave the address (`backend/applier/harness/runner.py#_found_by_search`), or after a sign-in of this run. The parts that only count advertisements are taken off, and the rest stays as written.
- A form that the POST shows under the same address cannot be handed over. That button stays refused.

The screen may end above the button. When the form model then says that it is done, `_Run.show_entry` brings an "Apply" button that sends a POST into view, once for a page. Not a link, not one below a heading such as "Similar jobs", and not one of more than two.

Not pressed in the applicant's tab: a name with a word of a stored profile, a site where JobPilot has an account on record, LinkedIn, Indeed and Welcome to the Jungle, and a site with a service worker. Not seen by the guard: a shared worker, a WebSocket that was open before, a site that sends by a plain read, and a page without a form that sends only after JobPilot has left it.

The same holds for a `<button>` that stands in no form and names, in its own `href`, another http(s) address of the same origin (`addressOf` in `backend/applier/harness/snapshot.js`): the button is not pressed, its address is opened.

### What the site has around the form

A header, menu, search area or footer outside a form, a sign-in box (a form with one password, at most one name and nothing else to fill in) and the site's job search (key words and a search button, with no other button, file or address) are not the application (`around` in `backend/applier/harness/snapshot.js`). They are no sign of a form, never asked about and never filled. A job search counts also when it stands in one form with the "Apply" button. A toggle that is a link, such as "Add to my selection", is no field. So "Apply" on such a posting counts as the way to the form, and it is pressed once with sending cut off. When no form comes, the reason says that none was reached, where, and the last button (`backend/applier/harness/agent.py#_Run.no_form`).

### What the site lays over the form

The page reader marks a control `layer` when it stands in a dialog, or in a box fixed over the page, that holds no text field, list, radio or file input (`backend/applier/harness/snapshot.js`). In such a box the form model may press a refusal in many wordings, also "Je refuse", "Non merci" or "Continuer sans accepter" (`backend/applier/harness/form_model.py#refuses`). All of this must hold: the site says there that it uses cookies or follows the visitor, and every other sentence is about the same thing (it may say that its campaigns are about recruitment); the accessible name and the visible words refuse and say nothing else ("Refuse and subscribe" is another act); the same box also offers to accept or to choose; and the button sends nothing and opens no page. "We work at night." with "I refuse" and "OK" is a question to the applicant, and is left to the usual rules, also when a line about cookies stands below it. One button is pressed twice at most; a notice that stays is left alone.

When the model asks for "Accept all", the plainest refusal of the same notice is pressed instead (`backend/applier/harness/agent.py#_Run.cookie_refusal`). Where only settings or a paid way stand beside it, nothing is pressed.

### Several ways into a form

Some sites first ask how to apply: sign in, a CV from the device, the profile of a partner, or by hand.

- **By hand** goes first, when the page has a sign-in box, no other field, and exactly one way that says "apply" and "by hand" or "as a guest" (`backend/applier/harness/agent.py#_Run.by_hand`). It is pressed behind the entry guard.
- **A CV from the device** is given by the normal upload code where there is no way by hand.
- **The way of a partner** (LinkedIn, Indeed, Xing, Google, Facebook, Apple) is never pressed on an employer's page or an application system, neither by the form model nor as an upload button; on a button that takes a file, a partner's name alone is enough (`backend/applier/harness/agent.py#_Run.partners_way`).

### One file for each upload field

Common upload libraries throw their file input away after each file and put an empty one in its place, sometimes without its name or label. Other pages load themselves again. So JobPilot does not try to recognise an input: it counts (`backend/applier/harness/agent.py#Asked`). As many fields as asked for the document at the first look at a step of the form, so many files go in (`backend/applier/harness/agent.py#_Run.still_asking`):

- **Which input:** first one without the file named beside it, then one whose name had no file yet, then one that stood there before the upload.
- **One more field** counts when it has another name of its own (numbers left out) and the file is not named beside it. "Replace CV" with the file beside it is the same field. A field that the site filled by itself counts no more.
- **On the next step** the count starts again: a field there gets the file, unless it is named beside it.
- **When all have their file** and an input is still empty, the page gets 8 s to name the file or to refuse it, and 32 s while it says that the file is under way. When it does neither, the file goes in once more, and then no more.
- **The limit:** a form gets the same document 10 times at most.

The ready check counts the document as present when a line of the page names it that did not stand there before the upload (`backend/applier/harness/agent.py#_Run.upload_shown`, `backend/applier/harness/controls.py#lines_naming`). A shortened name ("robin_m..."), one in capitals, in a text box or inside a component counts too; "Uploading ..." does not. The same lines are read for a refusal.

### A document through the page's upload button

Some forms hold no file input: a button opens the file chooser, and the step lists the files that the site stores (seen on the CV step of a job board's own form). `backend/applier/harness/agent.py#_Run.upload_by_button` presses that button by code, as `upload_documents` fills a file input by code. All of these must hold: the page is a form by its fields; the document (CV or letter) is at hand and not attached yet; exactly one button names it, with a short name that starts with an upload word and without a word of the other document; the button does not send. It is pressed once. The file chooser is answered by `backend/applier/harness/agent.py#_Run.answer_chooser`, as for a press of the form model. A chooser counts its input as work on that part of the page. There is one exception: after this press, in a dialog of a job site read live, an input that stands directly under the page body, in no form and not visible, is the tool of the button and is not counted. When no chooser comes in time, JobPilot presses no other upload button in this run, and a chooser that opens late gets the same document. After a chooser, JobPilot waits up to 8 s for the page to show the file: on the own page of a job site that was read live by a new entry of the list of stored files, elsewhere by the file's name shown once more.

`_Run.keep_own_files` settles the list of stored files: when exactly one file of the list is chosen and it is the file that JobPilot uploaded, the list is no question for the form model, the chosen file is not a value "filled by the site", and the ready check reads the choice back like any choice of JobPilot. When the page keeps another file chosen, nothing is claimed: the site's choice stays a value for the owner. A letter is never written for a button (see Known limits).

The button counts as pressed only when the press happened: a page that changed before it, also during the human pause, gets the press at the next look (seen live: an offer was being unticked, the press was refused, and the CV never went in).

The page reader lists a control only where it can be pressed. A long list of stored files stands in a scrolling box, and the button may be under its visible part (seen live: seven stored files, the form model pressed "Next", and the CV of the job never went in). So when no upload button is listed for a document, `upload_by_button` looks for it in the page itself at every look, since the step of the files may come late in the form (`_REVEAL_UPLOAD`: the same words, exactly one button), and scrolls it into view; the next look lists it and the press goes the usual way. The limit of two scrolls for a document counts only scrolls that never brought the button into view. For the same reason `keep_own_files` reads the list of stored files in the page (`_STORED_FILES`), not from what is on screen.

The form model is not offered the entries of a list of stored files (a radio button, button or link named by a file name), so that it does not choose an old file (`backend/applier/harness/agent.py#_Run.others_file`). This holds when a CV is at hand and either JobPilot's upload is shown or the tab is on a job site whose form stands in a dialog. One entry stays offered: a choice or button that bears the name of the uploaded file, while no file of JobPilot is chosen.

### A job that is gone

A portal or a job board can lead to the employer's page of a job that was closed since. The loop ends as `PostingClosed` when two readings agree and this run entered nothing: the form model sees no application form (page kind `error`, or `DONE` outside a form), and code finds on the page a sentence that says that the job itself is gone (`backend/applier/verification.py#closed_posting`, French, English and German). Every wording names the job, so "page not found" or a site in maintenance is not read as closed and stops as before. On a LinkedIn posting code alone decides, before the form model is asked: the page shows no button to apply (nor a disabled one), no sign of an earlier application and no sign-in, and LinkedIn's own closing line stands alone, outside lists and side columns (`backend/applier/harness/runner.py#_follow_offsite_apply`; seen live: the form model scrolled such a posting fifteen times). The request says what the page says, the tab is closed, and the job leaves "Apply first" and "Maybe" as when the monitor finds its posting closed.

### Limits

| Limit | Value | Where |
| --- | --- | --- |
| Actions per form | `HARNESS_MAX_ACTIONS` | `backend/applier/harness/agent.py#_Run.check_limits` |
| Work time | `FORM_WORK_SECONDS`; owner time and pauses do not count | `backend/applier/harness/agent.py#_Run.off_clock` |
| Form model calls | `FORM_MODEL_CALLS`, 10 kept for the last steps | `backend/applier/harness/form_model.py#ModelChain.step` |
| Scrolls to complete a form | 20 | `backend/applier/harness/agent.py#MAX_COMPLETION_SCROLLS` |
| Stale decisions in a row | 3 | `backend/applier/harness/agent.py#_Run.run` |
| Steps without effect in a row | 3 | `backend/applier/harness/agent.py#_Run.run` |
| Steps in a row that change neither the page nor the run | 4, then the ready check and the owner | `backend/applier/harness/agent.py#MAX_IDLE_STEPS` |
| Fields where the page changed or stopped the text | 3 | `backend/applier/harness/agent.py#MAX_INTERRUPTED_FIELDS` |

The model chain moves to the next provider after a call failure or timeout (45 s; 120 s for the last model of the chain), two invalid answers, or two steps without effect. It never goes back. A field that the page interrupted or refused is not counted as a step without effect.

## Interfaces

- Offers `harness_apply` to the application engine, and `form_driver_enabled` to the prepare queue.
- Calls the answers store, the autopilot gate, the site policy, the browser module, the LLM providers, confirmation checking (`backend/applier/verification.py#verify_page`), the WebSocket manager and the phone alert.
- Routes are in [API routes](../reference/generated/api-routes.md). Tables are in [database tables](../reference/generated/db-tables.md). Files are in the [module map](../reference/generated/module-map.md).

## Rules

| Rule | Anchor | Test |
| --- | --- | --- |
| A control that sends is not clicked by the loop | `backend/applier/harness/agent.py#_Run.click_stop` | `tests/test_harness_agent.py#test_fills_greenhouse_and_stops_at_submit_point_without_clicking` |
| An advance button without step evidence is the owner's | `backend/applier/harness/send_guard.py#another_step_follows` | `tests/test_harness_send_guard.py#test_advance_on_last_step_never_sends` |
| An approved form is clicked once and must be confirmed | `backend/applier/harness/runner.py#_submit` | `tests/test_harness_runner.py#test_an_approval_clicks_submit_once_and_verifies` |
| After a possible send, the outcome never says that nothing was sent | `backend/applier/harness/runner.py#Filling.outcome` | `tests/test_harness_runner.py#test_a_step_that_may_have_sent_is_verified`, `tests/test_harness_runner.py#test_a_cancel_does_not_hide_a_possible_send` |
| A stale page is observed again, not acted on | `backend/applier/harness/snapshot.py#fresh` | `tests/test_harness_agent.py#test_stale_page_reobserves_without_typing` |
| Text never goes to another field | `backend/applier/harness/execute.py#enter_text` | `tests/test_harness_pace.py#test_a_focus_taken_by_the_page_never_sends_text_to_another_field` |
| A field that the page interrupted goes to the owner, and the other fields are filled | `backend/applier/harness/agent.py#_Run.check_field` | `tests/test_harness_facts.py#test_a_field_the_page_rewrites_goes_to_the_owner_and_the_run_goes_on` |
| The third such field stops the run | `backend/applier/harness/agent.py#MAX_INTERRUPTED_FIELDS` | `tests/test_harness_facts.py#test_the_third_field_the_page_rewrites_stops_the_run` |
| Something that takes the focus and stays in front is the owner's turn, at every pace | `backend/applier/harness/execute.py#kept_in_front` | `tests/test_harness_facts.py#test_a_layer_that_takes_the_focus_and_stays_is_the_owners_turn`, `tests/test_harness_facts.py#test_at_once_a_notice_that_takes_the_focus_and_goes_changes_nothing` |
| Only what code reads on the page confirms a send; no model is asked | `backend/applier/harness/runner.py#_submit` | `tests/test_harness_runner.py#test_after_the_click_only_a_receipt_on_the_page_confirms` |
| A form behind "Read more" is opened; a press that reaches a server leaves the doubt | `backend/applier/harness/agent.py#_Run.click_stop` | `tests/test_harness_ready.py#test_a_form_behind_read_more_is_opened_and_filled`, `tests/test_harness_ready.py#test_read_more_that_sends_something_leaves_the_doubt` |
| A required mark that is only a class is seen | `backend/applier/harness/snapshot.js#classMarked` | `tests/test_harness_snapshot.py#test_required_by_a_class_that_only_a_style_sheet_shows` |
| A link inside a label or a question whose name for a screen reader is its address ("Open https://…") is named by the words it shows. Any other name stays. A choice lists the links of its words and of the title before its group, with their addresses and what each says to a screen reader only (`links`, 21 at most) | `backend/applier/harness/snapshot.js#linksOf` | `tests/test_harness_snapshot.py#test_a_link_named_by_its_address_is_read_by_the_words_it_shows`, `tests/test_harness_snapshot.py#test_the_links_of_a_question_include_those_of_its_title_and_stop_at_21` |
| A radio button that carries the name of its question is named by the words beside it. The name is the question when the title before the group repeats it, or when another answer has the same name. A mark on that title makes the question required | `backend/applier/harness/snapshot.js#titleBefore` | `tests/test_harness_snapshot.py#test_a_question_that_names_its_answers_is_read_as_the_page_shows_it`, `tests/test_harness_snapshot.py#test_only_a_name_that_is_the_question_gives_way_to_the_words_beside` |
| A value that a script changes as its step leaves the page is not read as kept | `backend/applier/harness/ready.py#_left` | `tests/test_autopilot_holds.py#test_a_value_changed_as_its_step_left_the_page_is_not_sent` |
| Text that the page adds is judged alike at once and letter by letter | `backend/applier/harness/execute.py#enter_text` | `tests/test_harness_pace.py#test_text_the_page_adds_is_judged_alike_at_once_and_letter_by_letter` |
| JobPilot does not press on from a step with such a field | `backend/applier/harness/agent.py#_Run.check_field` | `tests/test_harness_facts.py#test_jobpilot_does_not_press_on_from_a_step_with_a_field_the_page_changed` |
| A field that the page draws again is typed once and counted once | `backend/applier/harness/agent.py#_Run.check_field` | `tests/test_harness_facts.py#test_a_field_the_page_draws_again_is_typed_once_and_counted_once` |
| A sign-up field that the page changes opens no account | `backend/applier/harness/agent.py#_Run.check_field` | `tests/test_site_forms.py#test_a_sign_up_field_the_page_changes_is_the_owners_and_no_account_is_opened` |
| A form with such a field is never ready and never sent | `backend/applier/harness/ready.py#check_ready` | `tests/test_harness_ready.py#test_a_form_with_a_field_the_page_changed_is_never_ready`, `tests/test_autopilot_send.py#test_a_field_the_page_rewrites_holds_the_form_and_the_rest_is_filled` |
| Password inputs are not observed | `backend/applier/harness/snapshot.js#secretName` | `tests/test_harness_snapshot.py#test_password_inputs_never_observed` |
| Consent is always the owner's | `backend/applier/harness/form_model.py#_owner_control` | `tests/test_form_model.py#test_consent_is_always_owner` |
| A page with nothing filled is not ready | `backend/applier/harness/ready.py#check_ready` | `tests/test_harness_ready.py#test_nothing_filled_is_not_ready` |
| The password is removed from everything sent to a model or returned | `backend/applier/harness/account_flow.py#AccountFlow.clean` | `tests/test_harness_account_flow.py#test_page_echo_cannot_leak_into_requests_or_result` |
| A local model address is checked before a form goes there | `backend/applier/harness/form_config.py#address_problem` | `tests/test_api_form_model.py#test_address_table` |
| Redirects of the local model server are not followed | `backend/applier/harness/form_config.py#form_models` | `tests/test_api_form_model.py#test_redirect_is_not_followed_and_address_is_not_logged` |
| A complete form with empty optional fields is ready, within a few steps of the last useful one | `backend/applier/harness/agent.py#_Run.optional_empty` | `tests/test_harness_finish.py#test_a_complete_form_is_ready_with_its_optional_fields_empty`, `tests/test_harness_finish.py#test_optional_fields_that_the_model_leaves_to_the_owner_do_not_block` |
| A required empty field is never ready, also after the no-progress stop | `backend/applier/harness/ready.py#check_ready` | `tests/test_harness_finish.py#test_a_required_empty_field_is_never_ready` |
| Four steps that change nothing end the run and give the form to the owner | `backend/applier/harness/agent.py#MAX_IDLE_STEPS` | `tests/test_harness_finish.py#test_scrolling_up_and_down_stops_after_four_steps_and_goes_to_the_owner` |
| A page that goes on between two looks is not a stop | `backend/applier/harness/agent.py#_Run.progress_mark` | `tests/test_harness_finish.py#test_waiting_on_a_page_that_goes_on_is_not_a_stop` |
| The trace holds no value of a field | `backend/applier/harness/trace.py#safe_label` | `tests/test_harness_finish.py#test_the_trace_names_each_step_and_holds_no_value` |
| A local model writes with a token limit and low reasoning; the chain names who wrote | `backend/llm/chain.py#WritingChain` | `tests/test_form_writing.py#test_the_chain_asks_the_local_model_first_and_names_who_wrote` |
| The shortlist's gap reaches the writer as data, for one honest sentence | `backend/applier/harness/writing.py#writing_prompt` | `tests/test_form_writing.py#test_the_gap_is_data_for_one_honest_sentence_never_a_claim` |
| Text typed in the search box of a list is no answer | `backend/applier/harness/picks.py#pick` | `tests/test_search_lists.py#test_the_reader_tells_a_chosen_entry_from_typed_text`, `tests/test_search_lists.py#test_a_choice_that_the_box_does_not_show_is_the_owners` |
| A step is not left with an empty required field, also out of view | `backend/applier/harness/agent.py#_Run.gaps` | `tests/test_search_lists.py#test_a_required_field_out_of_view_is_answered_before_next`, `tests/test_search_lists.py#test_next_is_not_pressed_over_a_field_that_stays_empty` |
| Fields that the page refuses are answered once more, then go to the owner by name | `backend/applier/harness/agent.py#_Run.give_back` | `tests/test_search_lists.py#test_what_the_page_refuses_is_answered_once_more`, `tests/test_search_lists.py#test_a_second_refusal_goes_to_the_owner_by_the_name_of_the_field` |
| Without proof of a refusal a press counts as a possible send | `backend/applier/harness/agent.py#_Run.refused_step` | `tests/test_search_lists.py#test_in_doubt_the_press_may_have_sent_the_form`, `tests/test_search_lists.py#test_a_mark_from_before_the_press_does_not_prove_a_refusal` |
| The country in a search box is the one of the stored number, or the field goes to the owner | `backend/applier/harness/picks.py#country_of` | `tests/test_search_lists.py#test_the_country_is_chosen_from_the_stored_number`, `tests/test_search_lists.py#test_a_country_that_is_not_in_the_list_is_the_owners` |
| Pause stops autopilot before the click | `backend/applier/autopilot.py#before_click` | `tests/test_autopilot_send.py#test_pause_between_filling_and_the_click_stops_it` |
| A required letter file is written, attached once and reported as a written text | `backend/applier/harness/agent.py#_Run.write_letter` | `tests/test_harness_letter_file.py#test_a_required_letter_file_is_written_attached_and_reported` |
| A written letter goes only where a letter alone is asked, in a field that takes a PDF | `backend/applier/harness/controls.py#letter_alone` | `tests/test_harness_letter_file.py#test_which_upload_gets_a_written_letter`, `tests/test_harness_letter_file.py#test_the_written_letter_goes_only_where_a_letter_is_asked`, `tests/test_harness_letter_file.py#test_a_written_letter_is_given_to_no_other_field_whatever_asks` |
| A letter document that was given is attached and none is written | `backend/applier/harness/agent.py#_Run.writes_letter` | `tests/test_harness_letter_file.py#test_a_letter_the_owner_gave_is_attached_and_none_is_written` |
| An optional letter file stays empty and changes nothing for autopilot | `backend/applier/harness/agent.py#_Run.writes_letter` | `tests/test_harness_letter_file.py#test_an_optional_letter_file_stays_empty_like_an_optional_field`, `tests/test_letter_file_autopilot.py#test_an_optional_letter_file_changes_nothing_for_autopilot` |
| A letter that is too long or cut off is not shortened and not attached | `backend/latex/letter_file.py#make_letter_file` | `tests/test_harness_letter_file.py#test_a_text_that_is_too_long_or_cut_off_is_not_shortened_and_not_attached` |
| Without a text or a valid one-page file nothing is attached, and the owner gets the reason | `backend/applier/harness/agent.py#_Run.write_letter` | `tests/test_harness_letter_file.py#test_no_text_from_the_writer_leaves_the_upload_to_the_owner`, `tests/test_harness_letter_file.py#test_a_letter_that_is_no_valid_page_is_not_attached` |
| Autopilot sends a written letter file only with the permission for texts | `backend/applier/harness/unattended.py#written` | `tests/test_letter_file_autopilot.py#test_a_written_letter_file_waits_without_the_permission`, `tests/test_letter_file_autopilot.py#test_a_written_letter_file_is_sent_with_the_permission` |
| The trace holds the length of a letter, never its text | `backend/applier/harness/agent.py#_Run.write_letter` | `tests/test_harness_letter_file.py#test_the_trace_names_the_letter_and_holds_no_part_of_it` |
| A notice over the page is refused in any wording, and nothing else of it is pressed | `backend/applier/harness/form_model.py#refuses` | `tests/test_any_site.py#test_a_notice_over_the_page_is_refused_whatever_its_words`, `tests/test_any_site.py#test_other_buttons_of_a_notice_with_a_choice_are_not_pressed` |
| The way by hand goes first, the way of a partner never | `backend/applier/harness/agent.py#_Run.by_hand`, `backend/applier/harness/agent.py#_Run.partners_way` | `tests/test_any_site.py#test_a_page_of_ways_is_filled_by_hand_where_it_offers_that`, `tests/test_any_site.py#test_the_way_of_a_partner_is_never_taken` |

## Settings

Names only; values and defaults are in [config variables](../reference/generated/config-vars.md).

- `FORM_MODEL_API_KEY`: optional key of the local form model. Address and model name are stored in the database by Settings. The card offers the model ids that the server reports, and saving tests the server's model (`backend/api/form_model.py#put_form_model`): local mode refuses a failing one, automatic mode saves it and warns on the card and the dashboard.
- `HARNESS_MAX_ACTIONS`, `FORM_WORK_SECONDS`, `FORM_MODEL_CALLS`: the limits above.
- `INPUT_PACE`: scales all delays; 0 removes them. Delays of one tab use at most 40 % of `FORM_WORK_SECONDS`.
- `NTFY_URL`: phone alerts on hand-overs.
- `JOBPILOT_AUTO_SUBMIT_ENABLED`, `JOBPILOT_AUTOPILOT`: whether JobPilot may press send.

## Tests

The tests use local Chromium, invented pages and scripted model answers. None contacts a real site or provider.

| File | Covers |
| --- | --- |
| `tests/test_harness_agent.py` | The loop, hand-overs, limits, the click guard |
| `tests/test_harness_ready.py` | Ready check and hand-overs |
| `tests/test_harness_facts.py` | The form model chain on local pages |
| `tests/test_harness_finish.py` | A filled form ends: optional fields, the no-progress stop, the trace, on `tests/fixtures/harness/one_page_optional_links.html` |
| `tests/test_search_lists.py` | A step with search boxes, empty required fields and refusals, on `tests/fixtures/harness/search_lists.html` |
| `tests/test_form_writing.py` | The writing chain, the language and voice of a text, the gap, the checks on a CV edit |
| `tests/test_harness_letter_file.py`, `tests/test_letter_file_autopilot.py` | A letter asked as a file: which field, written once, reported, refused; from the queue to the click, on `tests/fixtures/harness/letter_upload.html` |
| `tests/test_harness_runner.py` | Results, review, send |
| `tests/test_fewer_stops.py` | The entry guard and inferred answers |
| `tests/test_stranger.py` | An "Apply" button that sends a POST |
| `tests/test_nothing_waits.py` | A picked form ends sent or not sent; the retry; forms left open before |
| `tests/test_harness_send_guard.py` | Step evidence and the owner's press |
| `tests/test_harness_snapshot.py` | Reader and executor |
| `tests/test_harness_pace.py` | Text entry and pacing |
| `tests/test_form_model.py`, `tests/test_marks.py` | Word rules, schema, screenshot marks |
| `tests/test_site_forms.py` | LinkedIn, Indeed and Welcome to the Jungle on local copies |
| `tests/test_autopilot_send.py`, `tests/test_autopilot_holds.py`, `tests/test_autopilot_answers.py` | Unattended send and what it holds |
| `tests/test_acceptance_pages.py` | The acceptance forms |

`scripts/diagnostics/form_acceptance.py` runs the driver on invented forms served locally.

## Known limits

- The send check reads the main document only (`backend/applier/harness/runner.py#_submit`). A form in a frame that answers inside its frame is recorded `needs_verification`.
- When JobPilot pressed a button to go on, you did not press, and the last read of the page fails, the owner message can ask you to press it without the warning that the form may already be sent (`backend/applier/harness/agent.py#_Run.owner_advance`, `backend/applier/harness/runner.py#_owner_message`). Look for a confirmation before you press.
- The guards read wording. The word lists cover English, French and German, with a few words of other languages for send buttons.
- The tests run on invented pages. How well the driver does on real employer sites is not established.
- A required mark that exists only as a CSS class is seen when a class token of the field, of its label or of a box that holds this field alone is `required`, `mandatory`, `obligatoire` or `pflicht(feld)`. Other class names, and a mark drawn by a rule on some other attribute, are not seen.
- With `INPUT_PACE` at 0 a text goes in as one piece. Something that takes the focus during it and is gone again before the check leaves no trace.
- A page that changes a value at a later moment (for example when the field loses the focus) is judged by the read-back, which accepts more than the check while typing: a country code before a phone number, another way to write a number, text around the value.
- The count of 3 fields covers the whole run, not one step.
- A dialling code beside a phone field is not seen when it is written without its "+" ("FR (33)", "0033"), drawn by the style sheet, shown as a flag alone, part of a longer text, or more than six levels away. The field is then judged as a plain one: the digits of the whole number without their "+" still go to the owner, but a field that keeps the whole number with its "+" beside such a code counts as filled.
- Except behind a search box, a list of countries whose entries are not in the page until it is scrolled is not searched, and countries that share a code are told apart only by an attribute of the entry (`data-country-code`, a two-letter value, the end of its `id`): otherwise the field goes to the owner. The button of such a widget is still an unknown control for the model: a click on it is skipped, and only the driver opens it, to choose the country of a stored number.
- A code that the page changes in the very press of an advance button, and not when the field loses the focus, is not seen on a step that then leaves the page.
- How a real search box of a list reacts to Enter is not established. JobPilot presses no key there, so a list that is only searched with Enter shows its first entries, or goes to the owner.
- A page that marks fields as wrong at the press and still moves on after the wait of `backend/applier/harness/agent.py#_Run.advanced` is read as a refusal. Its step bar must show a following step all the same.
- When two refused fields depend on each other (a start and an end date) and only one is corrected, the step goes to the owner.
- A required field that is parked outside the page, where no scrolling reaches it, does not keep the step.
- A box that the page replaces by a new field after a choice loses its answer for JobPilot, and goes to the owner.
- A box that takes several entries gets one. A box that already shows another entry is not changed, except for the country of a phone number.
- A list whose end is not reached after 150 parts is not chosen from by code.
- An empty required file field does not keep JobPilot from pressing on. The ready check sees it.
- A clock or counter that changes the page faster than the model answers makes every decision stale. Three in a row end the run.
- Fields in a closed shadow root are not read. Autopilot holds a page that shows one.
- The no-progress stop counts steps that the model chose. A page that changes on its own at every look (a clock) is never idle; the stale-decision limit covers that case.
- The language of a form and the owner's levels are read with word lists for seven languages (`backend/llm/language.py`). A level counts only on the same line as the name of its language. A form with too few common words has no detected language, and the text is then written in the language of the question.
- A control whose name repeats a value that JobPilot does not hold (a value the site filled in itself, a greeting with a name from the site's account) keeps that name in the trace.
- Whether a field is required is read from the page: an attribute, a star, a hint, an error text. A required field marked in another way (a colour, a background picture) is read as optional. Then a model that finds no fact for it leaves it empty, and the site's own check refuses the form.
- The neutral voice is an instruction to the model. Code does not check the text for gendered forms.
- "Only what the CV and the profile hold" is an instruction to the model for a written text. Code does not check a letter against the CV. Autopilot sends a written text only with its option "Send texts the form model wrote".
- A letter is written only for a file input that the page reader lists. A page that asks for the letter through a button and a file chooser, with no input in the page, gets none: the chooser is answered with a document that exists, as before.
- Which file field wants a letter is read from words, in English, French and German. A letter field whose label holds a word that the list does not know ("Lettre de motivation pour ce poste", "Motivation") gets no written letter and goes to the owner. In another language no letter is written.
- A text is taken as cut off when its last line is longer than 80 characters and ends without a mark. A text cut at the end of a sentence is not noticed.
- How a real model answers the prompt of a letter file is not established: the tests use scripted texts. The writer has the 45 seconds of any text; whether a local model writes 2,000 characters in that time is not measured.
- A site that keeps the uploaded letter as a draft shows it again on a later run. That run wrote no text, so its report holds none; the page is then held only if it shows the file name (`backend/applier/harness/unattended.py#kept_by_the_site`). Not reproduced.
- A form with a text field and a required file field for the letter gets two texts from two calls: the model writes the field, code writes the file.
- After the owner solves a CAPTCHA, the wait ends only when the page changes or the challenge disappears.
- `backend/applier/harness/send_guard.py` is named for the send guard but holds only the step evidence; the click guard itself is `click_stop` in the loop.

## Related

- [Accounts and mailbox](accounts-and-mailbox.md)
- [Phone hand-over](phone-handover.md)
- [Auto, assisted and manual apply](../applying.md)
- [The JobPilot Chrome](../browser.md)
- Decisions: [2026-12-27](../decisions-2026-12-27.md), [2026-12-28](../decisions-2026-12-28.md), [sites](../decisions-2026-12-28-sites.md)


### Reading labels and choices

A visible label without an associated field can name the only field in its row when it precedes the field. Explicit accessible names take precedence. This also identifies a resume upload when the widget only says “Choose File”.

A search field covered by its selected item can open its own prompt icon. The popup may be detached from the field. Its widget ID ties it to the input. The driver scrolls through virtual rows, finds the chosen row again and can press an option with one embedded radio or checkbox. The chosen value must appear on the field. A late dial-code correction can release a blocked, still empty number on the same field. An interrupted write stays blocked.

City aliases are scoped by the explicit country. A search with no results can try one alternative spelling. Only a unique suggestion matching the city, country and any supplied region can be selected. The selected label is read back in full.
