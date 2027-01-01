"""Keep reusable facts separate from decisions that belong to the owner."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import timedelta

from sqlalchemy import delete, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.applier import POSSIBLY_SUBMITTED_STATUSES
from backend.applier.harness.form_model import Fact, _normal, owner_only, topics, yes_no
from backend.applier.harness.snapshot import match_option
from backend.models import AnswerWording, Application, Job, JobMatch, OpenQuestion, PrepareRequest, StoredAnswer, UserProfile
from backend.utils.time import naive_utc_now

#: The sources of an answer that no person gave: read from the papers, or chosen because it
#: keeps the application open.
INFERRED, DEFAULT = "inferred", "default"
GIVEN_BY_JOBPILOT = frozenset({INFERRED, DEFAULT})


class DuplicateAnswer(ValueError):
    """The same meaning and scope already have an answer."""


class AnswerConflict(ValueError):
    """The chosen meaning already holds another value, so the owner must say which is right."""


class QuestionNotOpen(ValueError):
    """Only an open question can be answered."""


def question_norm(question: str):
    return _normal(question).rstrip(" *:")


def options_hash(options: list[str]):
    texts = sorted(" ".join(option.split()) for option in options)
    return hashlib.sha256(json.dumps(texts, ensure_ascii=False).encode()).hexdigest()


def is_mirror(row):
    return row.source.startswith("fact:")


def expired(row):
    deadline = row.review_after
    if row.answer_class == "changes":
        limit = row.confirmed_at + timedelta(days=90)
        deadline = min(deadline, limit) if deadline else limit
    return deadline is not None and deadline <= naive_utc_now()


def row_fact(row):
    meaning = row.meaning + (f" ({row.language})" if row.language else "")
    return Fact(f"answer_{row.id}", meaning, row.value, row.source in GIVEN_BY_JOBPILOT)


def _scalar(value: str):
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if isinstance(value, (str, int, float)):
        return str(value)
    return None


async def _profile_facts(db: AsyncSession) -> list[Fact]:
    facts = []
    profile = await db.get(UserProfile, 1, populate_existing=True)
    if profile:
        names = profile.full_name.split()
        values = {"first_name": names[0] if names else "", "last_name": " ".join(names[1:])}
        values.update(
            {
                key: getattr(profile, key)
                for key in (
                    "full_name",
                    "email",
                    "phone",
                    "location",
                    "linkedin_url",
                    "driver_license",
                    "mobility",
                )
            }
        )
        for key, value in values.items():
            if value and value.strip():
                meaning = key.replace("_", " ")
                facts.append(Fact("profile_" + key, meaning, value))
        for key, value in (profile.additional_info or {}).items():
            if owner_only(key):
                continue
            if isinstance(value, list):
                parts = [_scalar(part) for part in value]
                known = [part for part in parts if part is not None]
                value = ", ".join(known) if len(known) == len(parts) else None
            else:
                value = _scalar(value)
            if value and value.strip():
                fact_id = "extra_" + hashlib.sha256(key.encode()).hexdigest()[:12]
                facts.append(Fact(fact_id, key, value))
    return facts


async def employers_applied_to(db: AsyncSession) -> list[str | None]:
    """The employer of each application that was sent, or may have been; None where none is known.

    A form whose own text says that it may have been sent counts, whatever its tracker entry says.
    """
    tracked = (select(Job.company).select_from(Application)
               .outerjoin(JobMatch, JobMatch.id == Application.job_match_id)
               .outerjoin(Job, Job.id == JobMatch.job_id)
               .where(Application.status.in_(POSSIBLY_SUBMITTED_STATUSES)))
    forms = (select(Job.company).select_from(PrepareRequest)
             .outerjoin(JobMatch, JobMatch.id == PrepareRequest.job_match_id)
             .outerjoin(Job, Job.id == JobMatch.job_id)
             .where(or_(PrepareRequest.reason.icontains("may have been s"),
                        PrepareRequest.reason.icontains("cannot be ruled out"))))
    return [*await db.scalars(tracked), *await db.scalars(forms)]


def _holds(row: StoredAnswer, company: str) -> bool:
    """Whether a kept answer of JobPilot may be used as it is. The owner's always may."""
    from backend.applier.harness.infer import still_allowed  # it reads this module's readers

    return row.source not in GIVEN_BY_JOBPILOT or still_allowed(
        row.meaning, row.value, company, willing=row.source == DEFAULT)


async def load_facts(db: AsyncSession, *, company: str) -> list[Fact]:
    """The profile and the stored answers that may be used for this company today."""
    facts = {_normal(fact.meaning): fact for fact in await _profile_facts(db)}
    rows = list(await db.scalars(select(StoredAnswer).order_by(StoredAnswer.id)))
    # Apply scoped rows last so they take precedence over general answers.
    for row in sorted(rows, key=lambda row: row.company is not None):
        if is_mirror(row) or expired(row) or owner_only(row.meaning) or not row.value.strip():
            continue
        if row.company is not None:
            if not _normal(row.company) or _normal(row.company) != _normal(company):
                continue
        elif row.answer_class == "company":
            continue
        if not _holds(row, company):
            continue
        fact = row_fact(row)
        facts[_normal(fact.meaning)] = fact
    return list(facts.values())


async def _fact_row(db: AsyncSession, fact: Fact, *, create=False):
    if fact.id.startswith("answer_"):
        try:
            row_id = int(fact.id.removeprefix("answer_"))
        except ValueError:
            return None
        row = await db.get(StoredAnswer, row_id, populate_existing=True)
        if row and not is_mirror(row) and row_fact(row) == fact:
            return row
    elif fact in await _profile_facts(db):
        row = await db.scalar(select(StoredAnswer).where(StoredAnswer.source == "fact:" + fact.id))
        if row is None and create:
            row = StoredAnswer(
                meaning=fact.meaning, value="", answer_class="fact", source="fact:" + fact.id
            )
            db.add(row)
            await db.flush()
        if row and row.meaning != fact.meaning and create:
            await db.execute(delete(AnswerWording).where(AnswerWording.answer_id == row.id))
            row.meaning = fact.meaning
        if row and row.meaning == fact.meaning:
            return row
    return None


async def is_known(
    db: AsyncSession, question: str, options: list[str], fact: Fact, option: str,
) -> bool:
    """Whether the owner approved this choice for the same words, options and fact value."""
    if owner_only(question) or owner_only(fact.meaning):
        return False
    row = await _fact_row(db, fact)
    if row is None or expired(row):
        return False
    wording = await db.scalar(
        select(AnswerWording).where(
            AnswerWording.answer_id == row.id,
            AnswerWording.question_norm == question_norm(question),
            AnswerWording.options_hash == options_hash(options),
        )
    )
    return bool(
        wording
        and wording.fact_value == fact.value
        and wording.chosen_option == " ".join(option.split())
    )


def of_one_employer(question: str, options: list[str], value: str, company: str) -> bool:
    return _guess_class(question, options, value, company) == "company"


async def keep_inferred(
    db: AsyncSession, question: str, value: str, *, source: str = INFERRED,
    company: str | None = None,
) -> Fact | None:
    """Store an answer that JobPilot gave itself; the owner can change it.

    With a *company* it is kept for that employer alone.

    The first answer stays until it expires, so that the same question gets the same answer. An
    answer of the owner, also an emptied one ("do not answer this"), is never replaced.
    """
    meaning = question.strip().rstrip(" *:")
    if any(_normal(fact.meaning) == _normal(meaning) for fact in await _profile_facts(db)):
        return None
    scoped = (company or "").strip() or None
    same = [r for r in await db.scalars(select(StoredAnswer))
            if not is_mirror(r) and _normal(r.meaning) == _normal(meaning)
            and (r.company is None or _scope(r.company) == _scope(scoped))]
    row = next((r for r in same if r.source in GIVEN_BY_JOBPILOT
                and _scope(r.company) == _scope(scoped)), None)
    if len(same) > (row is not None):
        return None
    if row is None or expired(row) or not _holds(row, company or ""):
        # It changes: a new CV can say more.
        row = await save_answer(
            db, meaning=meaning, value=value, answer_class="company" if scoped else "changes",
            company=scoped, row=row, source=source)
    return row_fact(row)


async def remove(db: AsyncSession, row) -> None:
    """Delete an answer. An inferred one leaves an empty mark, or it would come back."""
    if row.source in GIVEN_BY_JOBPILOT:
        row.value, row.source = "", "owner"
    else:
        await db.delete(row)
    await db.commit()


async def _approve(db: AsyncSession, question: str, options: list[str], fact: Fact, option: str):
    """Remember a choice the owner has seen. A question only he may answer is never kept."""
    if owner_only(question) or owner_only(fact.meaning):
        return
    row = await _fact_row(db, fact, create=True)
    if row is None:
        return
    norm, hashed = question_norm(question), options_hash(options)
    wording = await db.scalar(
        select(AnswerWording).where(
            AnswerWording.answer_id == row.id,
            AnswerWording.question_norm == norm,
            AnswerWording.options_hash == hashed,
        )
    )
    if wording is None:
        wording = AnswerWording(answer_id=row.id, question_norm=norm, options_hash=hashed)
        db.add(wording)
    wording.chosen_option = " ".join(option.split())
    wording.fact_value = fact.value
    wording.approved_at = naive_utc_now()


async def approve(
    db: AsyncSession, question: str, options: list[str], fact: Fact, option: str,
) -> None:
    await _approve(db, question, options, fact, option)
    await db.commit()


async def save_open(db: AsyncSession, match_id: int, questions) -> int:
    rows = await db.scalars(
        select(OpenQuestion).where(
            OpenQuestion.job_match_id == match_id, OpenQuestion.status == "open"
        )
    )
    seen = {(question_norm(row.question), options_hash(row.options)): row for row in rows}
    count = 0
    for item in questions:
        question = item.get("question", "").strip()
        options = item.get("options") or []
        key = (question_norm(question), options_hash(options))
        if not question:
            continue
        kind = owner_only(question) or item.get("kind")
        if key in seen:
            # The page around a control can show later that its question is a private one.
            if seen[key].kind == "fact" and kind in {"consent", "sensitive"}:
                seen[key].kind = kind
            continue
        seen[key] = OpenQuestion(
            job_match_id=match_id,
            question=question,
            options=options,
            kind=kind if kind in {"fact", "consent", "sensitive"} else "fact",
        )
        db.add(seen[key])
        count += 1
    await db.commit()
    return count


def _scope(value: str | None):
    return _normal(value or "")


async def _save_answer(
    db: AsyncSession,
    *,
    meaning: str,
    value: str,
    answer_class="fact",
    language=None,
    company: str | None = None,
    row=None,
    source="owner",
):
    meaning = meaning.strip()
    language = language.strip() or None if language is not None else None
    company = company.strip() or None if company is not None else None
    if not meaning or not value.strip():
        raise ValueError("Meaning and value are required")
    if owner_only(meaning):
        raise ValueError("This answer must stay with the owner")
    if answer_class not in {"fact", "changes", "company", "written"}:
        raise ValueError("Invalid answer class")
    if answer_class == "company" and not company:
        raise ValueError("A company answer needs a company")
    if company and answer_class not in {"company", "written"}:
        raise ValueError("Only company or written answers may have a company")
    if row is not None and is_mirror(row):
        raise LookupError("Answer not found")
    scope = (_normal(meaning), _scope(language), _scope(company))
    for other in await db.scalars(select(StoredAnswer)):
        if not is_mirror(other) and (row is None or other.id != row.id):
            if (_normal(other.meaning), _scope(other.language), _scope(other.company)) == scope:
                if not other.value:  # The mark of a deleted answer: the owner gives one again.
                    row = row or other
                    continue
                raise DuplicateAnswer("An answer with this meaning and scope already exists")
    if row is None:
        row = StoredAnswer(source=source)
        db.add(row)
    elif (row.meaning, row.company, row.answer_class, row.language) != (
        meaning,
        company,
        answer_class,
        language,
    ):
        await db.execute(delete(AnswerWording).where(AnswerWording.answer_id == row.id))
    if row.source in GIVEN_BY_JOBPILOT:
        row.source = source  # Seen and saved by the owner, it is the owner's answer.
    row.meaning, row.value, row.answer_class = meaning, value, answer_class
    row.language, row.company = language, company
    row.confirmed_at = naive_utc_now()
    row.review_after = row.confirmed_at + timedelta(days=90) if answer_class == "changes" else None
    await db.flush()
    return row


async def save_answer(db: AsyncSession, **values):
    row = await _save_answer(db, **values)
    await db.commit()
    return row


# Wide on purpose: a general answer kept for one company is only asked again, while a text
# written for one company must never reach another.
_COMPANY = re.compile(
    r"\b(?:(?<!the )us|our|here|why|motivat\w*|attract\w*|the (?:position|role|job)|"
    r"this (?:employer|company|role|position|job)|"
    r"your (?:company|team|organi[sz]ation)|hear about|"
    r"nous|notre|nos|ici|pourquoi|(?:chez|pour|avec) vous|"
    r"votre (?:entreprise|societe|groupe|equipe)|"
    r"(?:cet?|cette) (?:employeur|entreprise|societe|poste|offre)|entendu parler|"
    r"uns|unser\w*|hier|warum|weshalb|(?:diese\w*|ihr\w*) (?:unternehmen|firma|stelle|team|gruppe)|"
    r"(?:the|this|your|our) (?:firm|group|organi[sz]ation|business|employer|company|team)|"
    r"ce groupe|cette organisation|"
    r"refer(?:red|ral|rer|ence number)?|coopt\w*|parraine\w*|recommande\w*|empfohlen|empfehlung\w*|"
    r"appl(?:y|ied|ication)|candidat\w*|postul\w*|bewerb\w*|beworben|"
    r"(?:previously|formerly|ever|already|before)\b.*\b(?:work\w*|employ\w*)|"
    r"(?:worked|employed)\b.*\b(?:previously|before|formerly)|"
    r"deja (?:ete )?(?:travaill\w*|employe\w*)|(?:schon|bereits|fruher)\b.*\b(?:gearbeitet|beschaftigt)|"
    r"relatives?|relations?|family|friends?|famille|proches?|parente?|conjoint\w*|"
    r"verwandt\w*|angehorige\w*|familie\w*)\b"
)
_CHANGES = re.compile(
    r"\b(?:salary|compensation|notice period|availability|available|start date|relocat\w*|"
    r"when (?:can|could|would|will|are) you|how soon|quand|wann|"
    r"years of (?:professional )?experience|work(?:ing)? arrangement|remote|hybrid|on.site|"
    r"salaire|remuneration|pretentions|preavis|disponibilite|disponible|"
    r"date de debut|prise de poste|"
    r"demenag\w*|mobilite|annees? d'experience|mode de travail|teletravail|presentiel|hybride|"
    r"gehalt\w*|kundigungsfrist|verfugbarkeit|verfugbar|eintritt\w*|startdatum|"
    r"umzug\w*|umziehen|berufserfahrung|arbeitsmodell|arbeitsweise|homeoffice)\b"
)


def _names(company: str | None, text: str):
    company = _scope(company)
    return bool(company and re.search(r"(?<!\w)" + re.escape(company) + r"(?!\w)", _normal(text)))


def _guess_class(question: str, options: list[str], value: str, company: str | None):
    text = _normal(question)
    if _names(company, question) or _names(company, value) or _COMPANY.search(text):
        return "company"
    if _CHANGES.search(text):
        return "changes"
    # Asking a yes/no question again costs little; a wrong "Yes" to another employer does not.
    if (yes_no(value) or options and all(map(yes_no, filter(str.strip, options)))) and not (
        topics(text)
    ):
        return "company"
    # A long text was probably written for this application, whatever the question's words.
    return "company" if not options and len(value.split()) > 8 else "fact"


_YES_NO = {"yes": True, "oui": True, "ja": True, "no": False, "non": False, "nein": False}


def _same_value(old, new):
    if match_option([old], new) is not None:
        return True
    before, after = (_YES_NO.get(_normal(v).strip(" .!")) for v in (old, new))
    return before is not None and before == after


def can_remember(row, value: str, *, remember: bool, meaning: str, answer_class=None):
    """Consent and private matters are never kept, even when only the typed text shows them.

    Naming the class is the owner's own decision to keep a text such as "medical robots".
    """
    private_text = (
        answer_class is None and not row.options and owner_only(value or "") == "sensitive"
    )
    return bool(
        remember
        and not private_text
        and row.kind not in {"consent", "sensitive"}
        and not owner_only(row.question)
        and not owner_only(meaning or row.question)
    )


async def answer_open(
    db: AsyncSession, question_id, value: str, *, remember: bool, meaning: str, answer_class=None,
) -> None:
    try:
        question = await db.get(OpenQuestion, question_id)
        if question is None:
            raise LookupError("Question not found")
        if question.status != "open":
            raise QuestionNotOpen("Question is no longer open")
        if can_remember(
            question, value, remember=remember, meaning=meaning, answer_class=answer_class
        ):
            value = value.strip()
            if not value:
                raise ValueError("A remembered answer needs a value")
            if question.options:
                index = match_option(question.options, value)
                if index is None:
                    raise ValueError("Choose one of the offered options")
                value = question.options[index]
            meaning = meaning or question.question.strip().rstrip(" *:")
            company = await db.scalar(
                select(Job.company).join(JobMatch).where(JobMatch.id == question.job_match_id)
            )
            # Texts in a named language are changed in the list of answers, not from a form.
            rows = [
                r
                for r in await db.scalars(select(StoredAnswer).order_by(StoredAnswer.id))
                if not is_mirror(r) and not r.language and r.value
                and _normal(r.meaning) == _normal(meaning)
            ]
            own = next(
                (r for r in rows if r.company and _scope(r.company) == _scope(company)), None
            )
            general = next((r for r in rows if not r.company), None)
            guess = _guess_class(question.question, question.options, value, company)
            if answer_class is None and own is None and general is not None:
                # A choice such as "Need a visa to work for us? No" may still use a general fact.
                about_company = guess == "company" and not question.options
                if about_company or _names(company, value):
                    general = None
            existing = own or general
            chosen_class = answer_class or (existing.answer_class if existing else guess)
            if answer_class is None:
                row = existing
            elif chosen_class == "company" or chosen_class == "written" and guess == "company":
                row = own
            else:
                row = own if chosen_class == "written" and own else general
            scoped = {"company", "written"} if guess == "company" else {"company"}
            scope = row.company if row else (company if chosen_class in scoped else None)
            if row is not None and _same_value(row.value, value):
                stored_value = row.value
            elif row is None or question_norm(row.meaning) == question_norm(question.question):
                stored_value = value
            else:
                # "Can you work without a visa? Yes" may agree with "Needs a visa: No". Only the
                # owner knows whether the fact has changed, so nothing is overwritten here.
                raise AnswerConflict(
                    "This meaning already has another value. Change that answer first, "
                    "or give this question its own meaning"
                )
            row = await _save_answer(
                db,
                row=row,
                meaning=row.meaning if row else meaning,
                value=stored_value,
                answer_class=chosen_class,
                company=scope,
                source="form",
            )
            await _approve(db, question.question, question.options, row_fact(row), value)
        question.status = "answered"
        await db.commit()
    except Exception:
        await db.rollback()
        raise


STARTER = [
    {"meaning": meaning, "question": question, "answer_class": answer_class, "options": options}
    for meaning, question, answer_class, options in [
        (
            "Authorised to work in the EU",
            "Are you authorised to work in the EU?",
            "fact",
            ["Yes", "No"],
        ),
        (
            "Needs visa sponsorship in the EU",
            "Do you need visa sponsorship in the EU?",
            "fact",
            ["Yes", "No"],
        ),
        ("Notice period", "What is your notice period?", "changes", []),
        ("Earliest start date", "What is your earliest start date?", "changes", []),
        (
            "Expected yearly gross salary",
            "What is your expected yearly gross salary?",
            "changes",
            [],
        ),
        ("Languages and levels", "Which languages do you speak, and at which levels?", "fact", []),
        ("Willing to relocate", "Are you willing to relocate?", "changes", ["Yes", "No"]),
        ("Regions accepted", "Which regions would you work in?", "changes", []),
        (
            "Years of professional experience",
            "How many years of professional experience do you have?",
            "changes",
            [],
        ),
        (
            "Preferred work arrangement",
            "What is your preferred work arrangement?",
            "changes",
            ["On-site", "Hybrid", "Remote"],
        ),
    ]
]
