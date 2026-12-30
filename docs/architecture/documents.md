# Documents

**Audience:** anyone who changes CV or cover-letter generation, the edit rules, or the choice of the file that is uploaded to an employer.

This page says how a base LaTeX file becomes a PDF for one job, and which checks an edit and a file pass. Read it before you change `backend/latex/` or the document routes.

## What it is

The module copies the owner's base LaTeX CV or letter, asks the writing model for a few text edits, filters those edits, and compiles the result with Tectonic (a LaTeX compiler). It stores each result as a new version of a `TailoredDocument`. It also turns a PDF or Word CV into the LaTeX template at upload. It does not check that a model's new text is true, and it never writes to the base file during tailoring.

## What lives where

| File | What it holds | Rule it must keep |
|---|---|---|
| `backend/latex/pipeline.py` | `CVPipeline`, `LetterPipeline` | Work on a copy. A model failure leaves the base text |
| `backend/latex/applicator.py` | `CVApplicator`: applies CV edits | Replace only visible source text, at most three edits |
| `backend/latex/escaping.py` | Escaping and the structure check of one edit | A change that breaks the LaTeX structure is refused |
| `backend/latex/parser.py`, `backend/latex/injector.py` | Comment markers, used by the letter | A missing paragraph leaves the text as it is |
| `backend/latex/compiler.py` | `LaTeXCompiler`, the Tectonic subprocess | Time-limited; a failure raises |
| `backend/latex/letter_file.py` | The letter that the form driver wrote, as a one-page PDF | No value brings a command into the source |
| `backend/latex/artifacts.py` | Path resolution, hashes, selection checks | The selected document is the uploaded document |
| `backend/latex/regeneration.py` | Durable CV regeneration | A new row appears only with a valid PDF |
| `backend/latex/support_files.py` | Copy of class, style, image and font files | Top level of the template folder only |
| `backend/latex/cv_import.py` | PDF or DOCX to LaTeX | The result must compile |
| `backend/api/documents.py` | Document routes | Every letter or CV version is kept |

## How it works

### Tailoring in a batch

1. The batch finds the base CV: the profile path, else the first template by name (`backend/latex/artifacts.py#resolve_base_source`, called from `backend/scheduler/batch_runner.py#_resolve_cv_path`).
2. With tailoring off, or when the fit assessment says no change, `backend/latex/pipeline.py#CVPipeline.generate_base_cv` compiles the unchanged CV.
3. Otherwise `backend/latex/pipeline.py#CVPipeline.generate_tailored_cv` copies the CV and its support files.
4. With a fit assessment, `backend/llm/cv_modifier.py#CVModifier.modify_from_assessment` asks for edits. Without one, `backend/llm/job_analyzer.py#JobAnalyzer.analyze` builds a job context first, then `backend/llm/cv_modifier.py#CVModifier.modify` asks for edits. The job context is cached per job for one hour, at most 100 jobs.
5. `backend/latex/applicator.py#CVApplicator.apply` filters and applies the edits.
6. `backend/latex/compiler.py#LaTeXCompiler.compile` makes the PDF. The batch stores a row with the PDF hash and the diff (`backend/scheduler/batch_runner.py#BatchRunner._store_tailored_doc`).

```mermaid
flowchart TD
  A[base CV] --> B{tailoring wanted}
  B -- no --> E[compile]
  B -- yes --> C[model proposes edits]
  C -- model error --> E
  E -- edited CV does not compile --> B2[compile the base CV]
  C --> D[edit checks]
  D --> E
  E -- error --> F[no document]
  E --> G[TailoredDocument row]
```

### The safety gate on a CV edit

The gate is code. The prompt rules are only instructions to the model.

1. Only edits with confidence 0.7 or more count (`backend/llm/validators.py#CVReplacement.is_applicable`).
2. At most three edits, highest confidence first (`backend/llm/validators.py#CVModifierOutput.top_three`, `backend/latex/applicator.py#CVApplicator`).
3. The original text must be found outside comments and before the end of the document. The body is searched first, then the preamble. An exact match wins over a match that ignores whitespace differences (`backend/latex/applicator.py#_locate`).
4. Text under an Experience, Education, Formation or Certifications heading, or between the `JOBPILOT:EXPERIENCE` markers, is never matched (`backend/latex/applicator.py#_protected`). A heading that mixes one of these with another word, such as Skills and Experience, is protected too.
5. `backend/latex/escaping.py#fit_latex_edit` escapes new punctuation. It refuses an edit that adds a command the original text does not have, changes environments or comments, changes structural control symbols, or unbalances braces or table cells.

6. An edit that states a gap or a wish to learn ("motivated to develop X") is refused (`backend/latex/edit_checks.py#gap_statement`). A CV says what its owner has done; the gap is for the letter. The prompts no longer ask for such a phrase.
7. An edit in another language than the CV is refused (`backend/latex/edit_checks.py#other_language`). The modifier is told the CV's language (`backend/llm/cv_modifier.py#language_rule`).
8. Only for a CV that is attached without the owner reading it (`strict`, used by the prepare queue): an edit that adds a word, a short name or a number that the CV does not hold is refused (`backend/latex/edit_checks.py#new_terms`). Words are compared with the text that the CV shows and with the owner's additional context; the preamble and comments do not count. A number or a level such as "C1" must stand in the text that the edit replaces, or beside the same word elsewhere in the CV ("ISO 17025"). Such an edit can reorder, select and rephrase what the CV says. It cannot add a skill from the posting, and "4 years" cannot become "11 years".

A refused edit is skipped and logged by its length, never by its text, and its reason is kept (`refused` on `backend/latex/applicator.py#CVApplicator`). The others still apply. The answer schema names the section labels Profile, Skills and Additional Information; a heading of the CV itself, such as "Technical Skills", is mapped to one of them instead of rejecting the whole answer (`backend/llm/validators.py#CVReplacement.known_section`). The gate does not check that the matched text is in the labelled section.

When the edited CV does not compile, the pipeline compiles the unchanged CV instead (`backend/latex/pipeline.py#CVPipeline.generate_tailored_cv`). Whenever the result is the base CV unchanged, `note` of `backend/latex/pipeline.py#TailoredCV` says why: the model's answer was not valid, every edit was refused (with the reasons), or the edited CV did not compile.

The analysis reads up to 8,000 characters of the posting and 12,000 of the CV (`backend/llm/job_analyzer.py#DESCRIPTION_CHARS`); before, it read 2,000 and 3,000. A local model is sent the answer's JSON schema as the answer format, with a plain JSON object as the fallback for a server that refuses it (`backend/llm/providers/openai_compat.py#OpenAICompatClient.generate_json`).

### The cover letter

`backend/latex/pipeline.py#LetterPipeline.generate_tailored_letter` copies the letter template and reads the paragraph between the `LETTER:PARA` comment markers (`backend/latex/parser.py#LaTeXParser.extract_sections`). `backend/llm/cv_editor.py#CVEditor.edit_letter` rewrites it from the title, company and up to 6,000 characters of the description (`backend/llm/cv_editor.py#CVEditor`). An edit that does not pass `backend/latex/escaping.py#fit_latex_edit` keeps the original paragraph. `backend/latex/injector.py#LaTeXInjector.inject_letter_edit` then writes the paragraph and replaces the `{company_name}` placeholder, also when the model fails. The name written is the one the model returns, else the job's company.

The route `backend/api/documents.py#regenerate_letter` runs this inside the request and adds a new version. The "Write cover letter" button of a job page calls it, also for a first letter.

### A letter that the form driver wrote

A form can ask for the cover letter as a file when the application has no letter document ([form driver](form-driver.md#a-letter-asked-as-a-file)). `backend/latex/letter_file.py#make_letter_file` then typesets the text that the form's writing model wrote. It uses a template of its own (`_TEMPLATE` in that file), not the owner's letter template:

- the sender block: name, town, phone and e-mail address of the stored profile;
- the employer's name, and under it the place and the date in the language of the letter (`backend/latex/letter_file.py#letter_date`; a language the word lists do not know gets the ISO date);
- the text as it was written: greeting, paragraphs, closing. When its last two lines do not hold a part of the applicant's name, the name is added as the last line (`backend/latex/letter_file.py#signed`).

**Every value is data.** The text, the name, the contact details and the employer's name go through `backend/latex/letter_file.py#tex_text`. It escapes each of the ten characters that LaTeX gives a meaning to (`backend/latex/escaping.py#escape_latex`), so no value can hold a command, open a group, start a comment or spell a backslash as `^^5c`. It drops control characters and marks that show nothing, writes a no-break space as LaTeX does, and lets a run of more than 30 characters without a space break anywhere. In the sender block and in the narrow box of the employer a run of more than 14 characters may break, so a long name stays inside the margins. Each line starts with an empty group, so a first `[` or `*` is not read as an option. The template is filled in one pass, so a value that holds the name of a template part stays text.

This matters because Tectonic does not protect the files of the machine. Measured with Tectonic 0.15.0: it never runs a program (`\write18` is off), but a command in the source reads any file with `\input` and writes any file with `\openout`, with or without `--untrusted`. The letter is compiled with `--untrusted` (`backend/latex/compiler.py#LaTeXCompiler.compile`), which keeps program execution off whatever other options say; the escaping is what keeps files safe.

**One page, every character shown.** The template sets `\tracinglostchars=3`: a character that the font does not hold stops the compile instead of leaving a hole. The default font is Latin Modern, which is part of Tectonic's format. When the text does not compile in it, the font files found in `backend/latex/letter_file.py#WIDE_FONTS` are tried in turn (DejaVu Serif, FreeSerif, Liberation Serif, Times New Roman): these hold Greek and Cyrillic letters. One character that none of them holds, in the text or in a name, gives no file; Tectonic's message does not name the cause, so the reason says "did not compile (often a character no font here shows)". The text is set at 11 points, and at 10 points when 11 gives two pages. The result must be a valid PDF of exactly one page.

Measured with this template: one A4 page holds about 3,200 characters in five paragraphs at 11 points in Latin Modern, and 2,800 in DejaVu Serif. The longest text is 2,400 characters (`backend/latex/letter_file.py#LETTER_CHARS`); the writer is asked for 2,000. A longer text is not shortened, because a cut letter has no closing: it gives no file. Neither does a text that stops in the middle of a sentence (`backend/latex/letter_file.py#whole`), which is what a model does at its token limit. A compile takes about half a second.

**The file.** It is compiled in a hidden folder inside the attempt's folder, then copied with `backend/latex/artifacts.py#pin_for_attempt` to `data/attempts/<attempt>/` as a read-only file. The employer sees its name: `Lettre_de_motivation_<First>_<Last>.pdf` for a letter in French, `Cover_letter_<First>_<Last>.pdf` for any other language, in ASCII letters, digits and hyphens (`backend/latex/artifacts.py#letter_file_name`). The build folder is removed. The letter is not a `TailoredDocument`: it belongs to one attempt, and its text is kept with the request.

When no file can be made, `backend/latex/letter_file.py#LetterError` says why in words that hold no part of the text: no text, too long, cut off, did not compile, needs 2 pages, not a valid PDF, took too long, Tectonic could not be run. Nothing is left in the folder.

### Regeneration of a CV

A regeneration is a row in a small job table, so it survives a restart. The row moves `queued`, `running`, then `succeeded` or `failed`.

1. `backend/api/documents.py#regenerate_documents` calls `backend/latex/regeneration.py#request_cv_regeneration`, which saves a `DocumentOperation` before the answer. An active operation for the match is returned again. Without `force`, an unchanged and still valid result is reused.
2. `backend/latex/regeneration.py#schedule` runs it on a task with its own database session.
3. `backend/latex/regeneration.py#run_operation` claims the row, runs the CV pipeline into a folder of its own, and adds the document and the success state in one commit. When the PDF is the base CV unchanged, the operation succeeds and its `error` field says "not adapted:" with the reason.
4. After a restart, `backend/latex/regeneration.py#resume_pending` puts running rows back to queued and runs them.

### The CV of a prepared form

Before the prepare queue fills a form, `backend/applier/tailor.py#choose_cv` decides which CV goes along:

1. With "Adapt the CV to each job" off (`cv_tailoring_enabled` of the search settings, on by default), the base CV.
2. When the match already has a valid adapted CV, that one, but only when every stored edit passes the strict gate against today's base CV and the page count is that of the base CV (`backend/applier/tailor.py#_passes_strict`). A CV that a batch made passed the lighter gate, so it is checked again here.
3. Otherwise it runs `backend/latex/pipeline.py#CVPipeline.generate_tailored_cv` with a strict gate. With a form model the edits are written by the same models as the form, in the same order: the local model first, then Claude (`backend/llm/chain.py#WritingChain`, with a token limit and low reasoning for the local model). Without a form model, the app's writing model writes them.
4. The adapted CV is stored as a new `TailoredDocument` and attached only when at least one edit passed the gate, the PDF compiled and is valid, and it has as many pages as the base CV.
5. In every other case the base CV is attached.

The request says which one in `cv_note`: "adapted CV attached: 2 edits by <model>", or "base CV attached:" with the reason (switched off, the model failed, every edit was refused and why, another page count). The queue then passes that choice to `_select_documents` as an explicit one, with the newest valid letter. A failure in any step means the base CV; it never stops the form.

Measured with a local 30B model on an invented one-page CV: 9 seconds for the analysis and the edits, two edits, none refused.

### Which file is uploaded

`backend/api/applications.py#_select_documents` picks the files of an application. With an explicit choice it takes exactly that choice. In that case a cover letter is attached only when it is named too. Without a choice it takes the newest valid CV and letter, and the base CV when no tailored CV is valid. The prepare queue names its choice (see above); when no base CV is known it gives none. Each tailored file passes `backend/latex/artifacts.py#validate_document`: same match, same type, a PDF that opens with at least one page, and the recorded SHA-256 hash. The base CV is compiled once per source content (`backend/latex/artifacts.py#ensure_base_cv_pdf`). The upload uses a read-only copy made for that attempt (`backend/latex/artifacts.py#pin_for_attempt`). The copy of the CV is named `CV_<First>_<Last>_<Company>.pdf` from the owner's name and the job's company in ASCII letters (`backend/latex/artifacts.py#cv_file_name`), because the site shows the file name to the employer. The company part is left out when the company gives no letters or digits. A name that an earlier attempt folder holds gets a number (`_2`, `_3`), because a job site keeps each file it gets. Without a usable name of the owner the copy keeps the name of its source. The CV and the letter of one attempt are in one folder, `data/attempts/<attempt>/`, which also holds the trace of the form. A letter that the form driver wrote for a file field is made in that folder directly and is no selection: see [A letter that the form driver wrote](#a-letter-that-the-form-driver-wrote).

### Upload of a base CV

`backend/api/settings.py#upload_cv` accepts LaTeX source or class files and PDF or DOCX files, each of at most 5 MB. For PDF and DOCX, `backend/latex/cv_import.py#extract_text` reads the text and `backend/latex/cv_import.py#convert_to_latex` asks the writing model to fill the bundled template. `backend/api/settings.py#_compile_check` compiles that converted result before it is saved; an uploaded LaTeX file is not compiled at upload. A class file is stored beside the templates and does not become the base CV. Scanned images give too little text and are refused. How to write your own template: [custom-templates.md](../custom-templates.md).

### Where files are stored

All paths are under the data folder. The database keeps the paths, not the files.

| Folder | Content |
|---|---|
| templates/ | Base CV, letter and support files |
| cvs/ *match and title* / *run id* | Batch CVs: cv.tex, cv.pdf, support files |
| cvs/ *match and title* / op*N* | Regenerated CVs |
| cvs/base/ *source hash* | The compiled base CV |
| letters/ *match and title* / *random id* | Cover letters: letter.tex, letter.pdf |
| attempts/ *random id* | The pinned copy of each upload, the letter written for a form, the trace of the form |

## Interfaces

- Routes under `/api/documents`: list, template check, compile test, PDF of a CV or letter, diff of the newest CV, CV regeneration and its state, letter regeneration. See [api-routes.md](../reference/generated/api-routes.md).
- `backend/api/documents.py#compile_test` compiles the base CV in a temporary folder. A compile error is a normal answer with `ok` false.
- Calls: the writing model ([llm.md](llm.md)) and the Tectonic program, searched on PATH and then in the project's bin folder.
- Tables: `tailored_documents` and `document_operations`, see [db-tables.md](../reference/generated/db-tables.md) and [data-model.md](data-model.md).

## Rules

- The base file is never changed by tailoring. `backend/latex/pipeline.py#CVPipeline.generate_tailored_cv`; `tests/test_latex_pipeline.py#test_cv_pipeline_does_not_modify_original` (runs without an edit model, so it covers the copy only, and needs Tectonic).
- A model error gives the base CV, not a failure. `backend/latex/pipeline.py#CVPipeline`; `tests/test_latex_pipeline.py#test_cv_pipeline_modifier_failure_falls_back`.
- An edit adds no new LaTeX command. `backend/latex/escaping.py#fit_latex_edit`; `tests/test_cv_applicator.py#test_applicator_rejects_new_latex_commands`.
- Only visible text changes. `backend/latex/applicator.py#_locate`; `tests/test_cv_applicator.py#test_only_visible_body_match_changes`.
- A changed or missing file is never uploaded. `backend/latex/artifacts.py#validate_document`; `tests/test_document_selection.py#test_modified_or_removed_artifact_fails_before_submission`.
- LaTeX source is never uploaded as a PDF. `backend/api/applications.py#_select_documents`; `tests/test_document_selection.py#test_legacy_request_never_passes_tex_source_as_pdf`.
- An edit never states a gap or a wish to learn, and is never in another language than the CV. `backend/latex/applicator.py#CVApplicator.apply`; `tests/test_form_writing.py#test_an_edit_never_states_a_gap_or_a_wish_to_learn`, `tests/test_form_writing.py#test_an_edit_in_another_language_is_refused`.
- A CV that nobody reads before it is attached gets no word or number that the CV does not hold. `backend/latex/edit_checks.py#new_terms`; `tests/test_form_writing.py#test_a_strict_applicator_refuses_what_the_cv_does_not_hold`.
- An adapted CV with another page count is not attached. `backend/applier/tailor.py#choose_cv`; `tests/test_tailor.py#test_an_adapted_cv_with_another_page_count_is_not_attached`.
- A refused edit means the base CV and its reason on the request. `tests/test_tailor.py#test_a_refused_edit_means_the_base_cv_and_its_reason`.
- No value brings a command into a written letter. `backend/latex/letter_file.py#tex_text`; `tests/test_letter_file.py#test_no_value_brings_a_command_into_the_source`, `tests/test_letter_file.py#test_hostile_text_is_a_harmless_page_that_shows_it` (the second needs Tectonic).
- A written letter is never shortened. `backend/latex/letter_file.py#make_letter_file`; `tests/test_letter_file.py#test_a_text_that_is_too_long_or_cut_off_is_no_letter_and_is_not_shortened`.
- A long name stays inside the margins. `backend/latex/letter_file.py#tex_text`; `tests/test_letter_file.py#test_a_long_name_stays_inside_the_margins` (needs Tectonic and pdftotext).
- A written letter is one valid page or no file. `backend/latex/letter_file.py#make_letter_file`; `tests/test_letter_file.py#test_no_file_and_a_reason`, `tests/test_letter_file.py#test_the_longest_text_fits_one_page_and_a_much_longer_one_is_refused`.
- A character that no font here shows gives no file, not a hole. `tests/test_letter_file.py#test_greek_letters_are_shown_or_no_file_is_made`, `tests/test_letter_file.py#test_no_font_shows_it_then_no_file`.
- The name of a written letter is plain ASCII. `backend/latex/artifacts.py#letter_file_name`; `tests/test_letter_file.py#test_the_file_name_is_plain_and_says_what_the_file_is`.
- A regeneration that changed nothing says "not adapted". `backend/latex/regeneration.py#run_operation`; `tests/test_tailor.py#test_regeneration_says_when_the_cv_was_not_adapted`.
- A failed regeneration keeps the previous version. `backend/latex/regeneration.py#run_operation`; `tests/test_document_regeneration.py#test_failed_regeneration_keeps_the_previous_pdf`.
- One active regeneration per match. `backend/models/operation.py#DocumentOperation`; `tests/test_document_regeneration.py#test_duplicate_request_returns_the_active_operation`.

## Settings

| Name | Effect |
|---|---|
| `TECTONIC_TIMEOUT_SECONDS` | Time limit of one compile |
| `LLM_PROVIDER` and related | The writing model, see [llm.md](llm.md) |
| `JOBPILOT_DATA_DIR` | Root of the folders above |

The tailoring switch, the base CV path and the base letter path are stored in the database, not in the environment. Values and defaults: [config-vars.md](../reference/generated/config-vars.md).

## Tests

`tests/test_latex_pipeline.py`, `tests/test_latex_parser.py`, `tests/test_latex_escaping.py`, `tests/test_cv_applicator.py`, `tests/test_cv_modifier.py`, `tests/test_job_analyzer.py`, `tests/test_job_context.py`, `tests/test_letter_injection.py`, `tests/test_document_selection.py`, `tests/test_document_regeneration.py`, `tests/test_documents_letter_regenerate.py`, `tests/test_compile_test_endpoint.py`, `tests/test_settings_cv_upload.py`, `tests/test_template_support_files.py`, `tests/test_form_writing.py`, `tests/test_tailor.py`, `tests/test_letter_file.py`.

Models are faked. Several pipeline tests skip when Tectonic is not installed, and one applicator test also needs pdftotext. The tests of the written letter run Tectonic with `--only-cached` (`tests/latex_offline.py#offline_tectonic`), so they send no request; they skip when Tectonic is missing or has not cached the files of the letter template. The CI workflow installs no Tectonic, so there these tests skip: CI checks the source of a letter (no value brings a command into it) and the driver with a stand-in page, not a compiled page. The compiled checks (a hostile text reads no file, one page, the fonts, the margins) run on a machine with Tectonic.

## Known limits

- The checks on an edit look at words, not at meaning (`backend/latex/edit_checks.py`). The gap check knows a list of wordings in English, French, German and Spanish. The language check needs a few common words to tell a language, so a single foreign word in a list of skills passes unless it has an accented letter in an English CV. The strict check compares word beginnings with the CV: a false claim made only of the CV's own words ("head of laboratory" when both words stand under Experience) passes, and a harmless new word is refused.
- The strict check applies only to the prepare queue. A batch and a regeneration can still add one skill that the model judges backed by the experience; their result has a diff that the owner can read.
- The page count compares the adapted PDF with the compiled base CV. It does not look at what moved inside a page.
- The gate does not check whether new text is true. It knows a protected section by its heading only (`section`, `cvsection`, `rSection`); text under a custom heading command is not protected.
- Regeneration reuses a result without looking at the profile: a change of the additional context needs `force` (`backend/latex/regeneration.py#_input_version`).
- Regeneration does not use the stored fit assessment and does not read the tailoring switch.
- An earlier adapted CV is checked again from its stored diff. What the diff does not hold (a change that an older version made without recording it) is not seen.
- The only code found that creates a letter document (`TailoredDocument`) is the regeneration route. The Letters page offers it for matches that already have a letter. A letter that the form driver writes for a file field is a file of its attempt only.
- A written letter in Greek or Cyrillic letters needs one of the fonts of `backend/latex/letter_file.py#WIDE_FONTS` on the machine. The Linux paths were tried with DejaVu Serif; the macOS and Windows paths are not established. Other scripts (Chinese, Arabic, emoji) give no file.
- TeX's usual typography applies to a written letter: `--` is shown as a dash, `<<` as a guillemet and a straight apostrophe as a curly one. A straight double quote stays straight.
- Which files Tectonic has to fetch for the first written letter on a new machine is not established. On the machine of the tests its cache held them all.
- A letter has no review diff and no durable operation.
- Pinned upload copies are never deleted.
- Whether Tectonic needs the network for a template is not established.

## Related

[llm.md](llm.md), [data-model.md](data-model.md), [custom-templates.md](../custom-templates.md), [applying.md](../applying.md).
