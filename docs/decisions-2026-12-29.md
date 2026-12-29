# Decisions of 2026-12-29 — Claude as the form model

What changed after the first live applications with Claude as the only form model, and why. How it works: [language models](architecture/llm.md), [form driver](architecture/form-driver.md).

| Decision | Why |
|---|---|
| Every model call is recorded: purpose, seconds, tokens, list price | Nothing said what Claude was used for or how much. A fix of the cost needs a number before and after |
| The record holds numbers and labels only | A prompt holds the CV and the form. The record must be safe to read and to keep |
| Claude gets a short system prompt of JobPilot | The system prompt of the coding assistant is about 4,200 tokens, sent with every call, and no call uses it |
| A form step gives its fixed instructions as the system prompt | They are the same at every step, and Claude then needs no other system prompt |
| The prompt cache is off for Claude | Each call is one request with its own prompt. The allowed targets of a step are part of the answer schema, the schema is part of the tools, and the tools open the cached part: nothing was ever read back, and writing to the cache costs twice the price of plain input |
| The answer schema of a step keeps its allowed values | With the cache off, a fixed schema saves nothing, and the allowed values hold the answer to what the page offers |
| The effort of Claude is not lowered | Measured: about 120 reasoning tokens a step at the default, about 100 at `low`. The gain is below the noise |
| LinkedIn's apply button is found by its name, not by its class | The class `jobs-apply-button` is gone from the posting page. The name is what the owner reads |
| A form in a native `<dialog>` counts as a dialog | LinkedIn's form has no `role="dialog"` |
| The ready check goes back to the top of the page at once, never with a drawn scroll | A page with `scroll-behavior: smooth` draws a plain scroll over half a second. The check read the page while it moved, took it for a page that changed, and the form never ended |
| A written letter ends with the applicant's name | The first live letter ended on "Kind regards," |
| The sentence about a missing requirement says what the applicant has, with its true length | The first live letter began it with "I do not have 2 to 3 years of experience". It was true and it was the worst way to say it |
| A change of the form-model mode keeps the plain-HTTP permission of the saved address | Going to Claude and back lost it, and the local server was then refused. The permission is for an address, and the address had not changed |
| Posting pages are read in the signed-in JobPilot Chrome, at a pace of their own | Signed out, the site refused 2 of 4 posting pages in one night, and a job without its text cannot be judged. Reasons and limits: [job discovery](architecture/job-discovery.md) |
| The site's apply button is written into the trace | A stop at that button left an empty trace |
| The screen says when autopilot starts the next form | The start of a day is drawn up to 45 minutes after the hour the owner set, and nothing said so |
| A form that asks for the cover letter as a file gets a letter that JobPilot writes | A real form with two required files, CV and letter, stopped at the letter. A letter document needs a letter template, and an owner who uploaded only a CV has none |
| The letter file is written by the writer of the text fields | One set of rules for every text that goes to an employer: only the CV and the profile, the language, the voice, the gap. One purpose in the usage record |
| A letter file may hold 2,400 characters; the writer is asked for 2,000 | The 1,000 characters of a typed text are for typing. One page holds about 3,200 characters at 11 points under the letterhead, so 2,400 leaves a quarter of the page for short lines |
| A letter that is too long or cut off gives no file; it is never shortened | A typed answer can end on an earlier sentence. A letter cut there has no closing, and the name would stand under a sentence of the body |
| The letter is typeset with a template of JobPilot, not of the owner | It must work for an owner who has no letter template, and its source must hold nothing that JobPilot did not write or escape |
| Every value in the letter's source is escaped character by character | Tectonic reads and writes any file that a command names, with or without `--untrusted`. Only a source without commands from the text is safe |
| A character that the font lacks stops the compile | The other choice is a letter with holes that nobody sees before the employer |
| The letter file counts as a written text | The owner reads the text in the report, and autopilot sends it only with "Send texts the form model wrote". The sentence of that option now names the letter file |
| A written letter goes only to a field that asks for a letter alone and takes a PDF: a known phrase, and beside it only words that say nothing | A letter in a field for a diploma, a resignation letter or a "cover page" is worse than an empty field. A list of words to refuse missed these; with a list of words to accept, an unknown word leaves the field to the owner. The rule for a letter that the owner gave is unchanged |
| An optional letter file stays empty | Many forms have an optional letter upload. Writing there would hold each of them for the owner, or send a letter nobody asked for, and cost a model call. The prompt lets the model pass by an optional text field, so that the driver writes optional letters today is not established |
| One try per form | A second call costs a model call and gives the owner two different letters to read |
| Among the words of a page, a share button passes with its network or e-mail and nothing else: "Share on LinkedIn", "Partager par e-mail", "Auf Xing teilen" | The first real one-page form was held by its share buttons. They post the job where the visitor says, and nothing of the applicant |
| "Share on:" is dropped only as a line of its own, and only on a page that has such a button | A line that ends in ":" runs into the next one, so the heading stood in front of the job title. With words after it on its line it is a sentence: "Share on: your application with our clients" was sent in a review of the first version of this rule |
| "Share with", "share by SMS", and any share sentence with another word stay held | "With" names who gets something, and a longer sentence can give data away. An allow list of whole buttons cannot be widened by a word |
| "Anything else you want to share", "les informations que vous souhaitez partager", "Informationen, die Sie teilen möchten" pass at the end of a sentence, with "with us" at most, and only when the sentence begins with a word of invitation or holds nothing else | It is the applicant who chooses what to tell the reader of the form. "... to share with our partners" names another reader, and "Our clients receive the information you wish to share" invites nobody: that sentence was sent in the same review |
| These three exceptions are for the words of a page only, of a form or of a sign-up page. A hidden field and the label of a list are judged without them | A hidden field named "share_on" with the value "linkedin" chooses something that the page does not show. A share button binds as little on a sign-up page as on a form |
| A pay range passes when it is alone on its line: two amounts with a currency, at least 1,000 each, the lower first, the higher at most three times the lower, with the period and "gross" at most | The posting's pay stood beside an icon, without the word "salary". Below 1,000 it may be a price or an hourly rate; a wider range is no pay. One amount, or any word beside the range, says too little about what the money is for |
| A range under or over a line with a word for money that is owed ("penalty", "fee", "caution", "vous devez", "Kaution") is read with that line | The name of a sum often stands in a block of its own. This is a list of words to refuse on top of a narrow rule, not a way to accept more |
| The range is judged on the whole line, before the line is cut into sentences | "45.000 € - 55.000 €" is cut at its points, and no sentence of it is a range |
| A picture that only the style sheet draws is decoration when it stands before the first field, outside every form, dialog, fieldset, group, `<details>`, alert and note, is nothing to press, names no field and is not placed out of the flow. A field must follow it | The banner of an employer's page held the form. The conditions of a form stand with the form or below it; a box in the head of the page that cannot be pressed is not where they are |
| "Before the first field" counts every field in the code, also a hidden one, and the roles `checkbox`, `switch`, `radio`, `slider` and `spinbutton`. A button is no field | A step that is hidden now stood before the banner. The menu of a page is made of buttons, and counting them would hold every page |
| The picture must also be drawn above the first field that is shown, and over no field and no form | A style sheet can move a box from the head of the code onto the form or under it without `absolute`: an offset, a transform, a negative margin, a reversed column, a shared grid cell. A banner in a column beside the form stays decoration |
| `<img>`, `<canvas>`, `<svg>`, `<video>` and `role="img"` hold the form wherever they stand | The page itself says that these are content. A style sheet says decoration, and that is only believed in the head of the page |
| A box placed with `absolute`, `fixed` or `sticky` is not decoration, nor is "::after" of a box around the form, nor a picture on `::before` or `::after` that is placed or moved by itself | Where it stands in the document does not say where it is drawn, and where a pseudo-element is drawn cannot be measured |
| No model reads a picture | Only what code reads on the page confirms a send |
| The country list of a phone widget passes when it stands alone with one phone field in a small box, JobPilot typed a stored number there, and the list shows the country of that number | The widget chose the country from the number that was typed. It adds nothing to the number. Every other value the site sets stays a hold |
| The list must be a list of countries: twenty entries or more, nine in ten of them two letters or a dialling code | The value "no" of a yes-or-no list reads as Norway |
| The country comes from the library `phonenumbers`, not from a table in the code | A table written by hand is wrong for countries that share a code, and goes out of date |
| A number stored without its country proves no country | "01 99 00 12 34" under a list set to Germany would be sent as a German number |
| The list must be called by the words of a phone or a country only, and its label may not hold a word of the list of conditions | "Country of the newsletter" beside a phone field is another question |
| The country of a phone widget counts as it was last seen | The widget shows "International" until the number is typed. A step that is gone cannot be read again at the end |
| A phone number beside a dialling code is right only under the code of its own country, and is typed there without the code | On a second real form the number of one country stood beside the code of another, and the field was read back as filled: the comparison ignored the "+". The number that would have been sent was wrong |
| In any phone field, the digits of the whole number without their "+" are not the number | That is what the real form held. A page shows its code in more ways than code can list, and this is wrong under every one of them: the page reads the digits as a number of its own country |
| After a code that stands there as text, the field holds the number as it is dialled at home, with or without the "0" in front. The whole number with its "+" is right only beside a hint: a code in a label, an `aria-label`, a `title` or an `alt` | Code and field are joined by the site. The whole number after a written code would be the code twice |
| A code with the digits of an area, as "+1 876", is the code of no country | Nothing says how the page joins it to the field. The field goes to the owner |
| A number stored without its country is not typed beside a code | "0470 12 34 56" is a valid number in more than one country. That the page shows a country does not make it the owner's |
| The code is looked for in the nearest box that shows one, up to six levels, not past another phone field or more than three other fields | A widget keeps its code beside the field, and a row may hold a field for the extension. Further away the code may belong to something else, and a wrong match would type half a number |
| The driver chooses the country in the page's own list, in code, and only the one entry that carries the code and the country. Then the page is read again | The model's click on the button of the widget is skipped, because an unknown control on a form is never clicked, and that rule stays. An open list offers the model only the entries on the screen and a search field for which it has no fact |
| The driver opens only a `<select>` or a button that says that it opens a list, never a link or a button that can send the form, never on a sign-up page, and once for a field | This click passes none of the guards of a click by the model. "Verify +33" beside a phone field is a button of another kind. A widget that puts its country back would be chosen again and again until the run ends |
| A list that stays open is closed by its own button. The Escape key is pressed only outside a dialog | Escape closes a form that stands in a dialog |
| When the country cannot be chosen, nothing is typed, and the owner reads the code on the page and the stored number | A wrong number must never be sent; a field left empty costs a click |
| The same question is asked after typing, before an advance button is pressed, in the ready check, before the review or the send, and for a correction of the owner | A widget may change its country after the number is in. Before an advance the field loses the focus first, as it does in the press: a step that is gone cannot be read again |
| A choice of JobPilot that the page draws again is still that choice, when the old control is gone and exactly one control of the same document has its role, its name and its words and shows the choice | A real multi-step form replaced the element of a radio a moment after the click. The accepted question came back as an open question and as a value filled by the site, so the form could never be ready |
| A box drawn again without the choice, or with another link than the one accepted, is a new question for the owner | The acceptance was given for the words and the links that were read |
| The sender's place and date stand a free line under the employer in a written letter | Directly under the employer's name, the sender's city read as the employer's address |
| The country list is pressed like every other control: brought into view at once, hit-tested, pressed at its coordinates. No wait for the page to draw a frame | On a real form the browser's own click waited for a still element and gave up after 2 s, and the list stayed open over the form. A window behind another one draws no frames |
| A country list that the driver opened and could not use is closed again | It stood over the form for the rest of the run |
| What autopilot accepts in the owner's name is a line of the trace (`accept`) | The trace of a real form had no line for it, and the cause of a question that came back could not be read from it |
| A box is pressed once, by what it says and where its links lead. When the page draws it again unticked, it is the owner's | A page that put the box back was pressed again at every look |
| A form stays in its own tab. The tab that a press of JobPilot opened within ten seconds is closed and its address is opened in the form's tab | A job page opened the employer's form in a new tab. The press was repeated, two tabs stayed open in the owner's window, and the run stopped with "two steps without effect". In one tab, every rule for arriving on a page holds as before |
| A tab that JobPilot's press did not open is left alone | The owner may open one from the form, for example the privacy policy |
| After a send, the page is read again every half second for up to 20 s until it confirms | A real one-page form sent in the background and went to its "success" address after the single look. A sent application was recorded as "check the site" |
| A job that the employer's page calls closed ends as "no longer open" and gets the shortlist verdict `closed`; it needs the model's reading (no form) and a sentence found by code that names the job | A portal led to the employer's page of a job that was gone. The request said "the form model stopped, try again" and the job stayed in "Apply first". A model's reading alone would close live jobs on any odd page |
| Where a form has no file input, JobPilot presses the page's own upload button for a document at hand (one button, on a form, once), and a list of stored files is settled only when the uploaded file is the chosen one | On the CV step of a job board's own form the adapted CV never went in: the step offers stored files and a button, the form model asked the owner which file to take, and the site's own file would have been sent. "Télécharger" is not an upload word here: it also names a download |
| A link to another page is pressed as a link also when the page gives it the role of a button | Autopilot picked a job by itself and stopped after nine seconds at "Apply": the control was `<a href role="button">`, and only the role was read. A `<button>` and a link with a script of its own stay the owner's: they may send a stored profile at once |

## Measurements

One form step, with a screenshot, on a prompt of the size of a real step. List price of Claude Sonnet, 2026-12-29.

| How Claude is called | Tokens read | List price | Seconds |
|---|---|---|---|
| As before: assistant's system prompt, cache on | 11,000 (all written to the cache, none read back) | 0.047 USD | 3.5 |
| Instructions as system prompt, fixed schema, cache on | 7,770 (1,560 read back) | 0.027 USD | 3.4 |
| Instructions as system prompt, cache off | 7,760 | 0.018 USD | 3.3 |

A real LinkedIn form of three pages after the change: 7 calls, 4,200 to 6,000 tokens read and 215 to 670 written per call, 2.5 to 6.3 s per call, 0.09 USD in all.

A real one-page form on an employer's site, from the adapted CV to "ready": 1 job analysis and 1 CV edit (about 10 s and 5,400 tokens read each), 9 form steps, 1 letter (4,976 tokens read), 65 s of work, about 0.19 USD.

## Known limits

The measurements are from one day and one form. The list price is not a bill: a Claude plan is not charged per call, and how a plan counts cached tokens is not established.
