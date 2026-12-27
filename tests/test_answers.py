from datetime import timedelta
from hashlib import sha256

import pytest
from sqlalchemy import delete, select

from backend import database
from backend.applier import answers
from backend.applier.harness.form_model import Fact, owner_only
from backend.models import AnswerWording, OpenQuestion, StoredAnswer, UserProfile
from backend.utils.time import naive_utc_now
from tests.factories import make_job, make_job_match


@pytest.fixture
async def db():
    async with database.AsyncSessionLocal() as session:
        yield session


async def stored(db, **kw):
    values = dict(meaning="Work permission", value="Yes", answer_class="fact", source="owner")
    values.update(kw)
    row = StoredAnswer(**values)
    db.add(row)
    await db.commit()
    return row


async def opened(db, question="Work permission?", options=None, kind="fact"):
    job = make_job(company="Fable Labs", url="https://example.test/job")
    db.add(job)
    await db.flush()
    match = make_job_match(job_id=job.id)
    db.add(match)
    await db.flush()
    row = OpenQuestion(job_match_id=match.id, question=question, options=options or [], kind=kind)
    db.add(row)
    await db.commit()
    return row


def as_fact(row):
    return Fact(f"answer_{row.id}", row.meaning, row.value)


async def test_same_words_other_options_is_new(db):
    fact = as_fact(await stored(db))
    await answers.approve(db, "Work permission: *", ["Yes", "No"], fact, " Yes ")
    assert await answers.is_known(db, "work permission", ["No", " Yes "], fact, "Yes")
    assert not await answers.is_known(db, "work permission", ["Yes", "Maybe"], fact, "Yes")
    assert not await answers.is_known(db, "work permission", ["yes", "No"], fact, "Yes")
    assert not await answers.is_known(db, "work permission", ["Yes", "No"], fact, "No")


async def test_changed_fact_value_is_new(db):
    row = await stored(db)
    fact = as_fact(row)
    await answers.approve(db, "Work?", [], fact, "Yes")
    row.value = "No"
    await db.commit()
    assert not await answers.is_known(db, "Work?", [], fact, "Yes")
    assert not await answers.is_known(db, "Work?", [], as_fact(row), "Yes")


async def test_company_answer_stays_with_company(db):
    row = await stored(db, answer_class="company", company="Fable Labs")
    assert await answers.load_facts(db, company=" fable  labs ") == [as_fact(row)]
    assert await answers.load_facts(db, company="Other Labs") == []
    assert await answers.load_facts(db, company="") == []
    row.company = None
    await db.commit()
    assert await answers.load_facts(db, company="") == []


async def test_company_row_beats_general(db):
    company = await stored(db, company="Fable Labs", answer_class="written", value="Specific")
    await stored(db, value="General")
    assert await answers.load_facts(db, company="Fable Labs") == [as_fact(company)]


@pytest.mark.parametrize("review_days", [None, -1, 200])
async def test_expired_answer_is_not_a_fact(db, review_days):
    row = await stored(
        db,
        answer_class="changes",
        confirmed_at=naive_utc_now() - timedelta(days=91),
        review_after=None if review_days is None else naive_utc_now() + timedelta(days=review_days),
    )
    assert await answers.load_facts(db, company="") == []
    assert not await answers.is_known(db, "Work?", [], as_fact(row), "Yes")


@pytest.mark.parametrize(
    "kind,question,meaning",
    [
        ("consent", "Contact permission", None),
        ("fact", "I agree to the privacy policy", None),
        ("fact", "Other details", "Health"),
    ],
)
async def test_consent_is_not_stored(db, kind, question, meaning):
    row = await opened(db, question, kind=kind)
    await answers.answer_open(db, row.id, "Yes", remember=True, meaning=meaning)
    assert row.status == "answered"
    assert list(await db.scalars(select(StoredAnswer))) == []
    assert list(await db.scalars(select(AnswerWording))) == []


async def test_meaning_change_drops_wordings(db):
    row = await stored(db)
    await answers.approve(db, "Work?", [], as_fact(row), "Yes")
    await answers.save_answer(
        db, row=row, meaning="Visa sponsorship", value="Yes", answer_class="fact"
    )
    assert list(await db.scalars(select(AnswerWording))) == []


async def test_profile_approval_mirror_stays_hidden(db, test_app):
    db.add(UserProfile(id=1, full_name="Mira Fable", email="mira@example.test"))
    await db.commit()
    facts = await answers.load_facts(db, company="")
    fact = next(f for f in facts if f.id == "profile_first_name")
    assert fact.value == "Mira"
    await answers.approve(db, "First name", [], fact, "Mira")
    await answers.approve(db, "First name", [], fact, "Mira")
    assert await answers.is_known(db, "First name", [], fact, "Mira")
    mirrors = list(await db.scalars(select(StoredAnswer)))
    assert len(mirrors) == 1 and mirrors[0].value == ""
    assert mirrors[0].source == "fact:profile_first_name"
    assert await answers.load_facts(db, company="") == facts
    assert test_app.get("/api/answers").json() == []
    path = f"/api/answers/{mirrors[0].id}"
    assert test_app.delete(path).status_code == 404
    assert test_app.put(path, json={"meaning": "Name", "value": "X"}).status_code == 404


async def test_profile_and_extra_values(db):
    db.add(
        UserProfile(
            id=1,
            full_name="Mira Van Fable",
            email="mira@example.test",
            phone=" ",
            additional_info={
                "Languages": ["French", "German"],
                "Travel": True,
                "Years": 2,
                "Health": "private",
                "Nested": {"x": 1},
                "Empty": " ",
            },
        )
    )
    await db.commit()
    facts = {f.id: f for f in await answers.load_facts(db, company="")}
    assert facts["profile_last_name"].value == "Van Fable"
    assert "profile_phone" not in facts
    key = "extra_" + sha256(b"Languages").hexdigest()[:12]
    assert facts[key].value == "French, German"
    assert {f.value for f in facts.values()} >= {"Yes", "2"}
    assert not any(f.meaning in {"Health", "Nested", "Empty"} for f in facts.values())
    row = await stored(db, meaning="First name", value="Nilo")
    assert as_fact(row) in await answers.load_facts(db, company="")
    assert not any(f.id == "profile_first_name" for f in await answers.load_facts(db, company=""))


async def test_answered_question_is_asked_again(db):
    row = await opened(db)
    batch = [{"question": " Work permission? * ", "kind": "bad"}] * 2
    assert await answers.save_open(db, row.job_match_id, batch) == 0
    await answers.answer_open(db, row.id, "", remember=False, meaning=None)
    assert await answers.save_open(db, row.job_match_id, batch) == 1
    assert await answers.save_open(db, row.job_match_id, [{"question": " "}]) == 0


async def test_one_off_answer_not_stored(db):
    row = await opened(db)
    await answers.answer_open(db, row.id, "", remember=False, meaning=None)
    assert row.status == "answered"
    assert list(await db.scalars(select(StoredAnswer))) == []


async def test_option_outside_list(db):
    row = await opened(db, options=["Yes", "No"])
    with pytest.raises(ValueError):
        await answers.answer_open(db, row.id, "Maybe", remember=True, meaning=None)
    assert row.status == "open"
    await answers.answer_open(db, row.id, "yes", remember=True, meaning=None)
    answer = (await db.scalars(select(StoredAnswer))).one()
    assert answer.value == "Yes"
    assert await answers.is_known(db, row.question, row.options, as_fact(answer), "Yes")


async def test_reused_id_is_not_known(db):
    row = await stored(db)
    fact = as_fact(row)
    await answers.approve(db, "Work?", [], fact, "Yes")
    await db.execute(delete(StoredAnswer).where(StoredAnswer.id == row.id))
    await db.commit()
    await stored(db, id=row.id, meaning="Visa sponsorship")
    assert not await answers.is_known(db, "Work?", [], fact, "Yes")
    await answers.approve(db, "Work?", [], fact, "Yes")
    assert list(await db.scalars(select(AnswerWording))) == []


@pytest.mark.parametrize(
    "question,expected",
    [
        ("Why join us?", "company"),
        ("Pourquoi notre entreprise ?", "company"),
        ("Warum möchten Sie bei uns arbeiten?", "company"),
        ("Expected salary", "changes"),
        ("Préavis", "changes"),
        ("Frühester Eintrittstermin", "changes"),
        ("When can you start?", "changes"),
        ("What attracted you to the position?", "company"),
        ("Languages", "fact"),
    ],
)
async def test_answer_class_guess(db, question, expected):
    row = await opened(db, question)
    await answers.answer_open(db, row.id, "Example", remember=True, meaning=None)
    saved = (await db.scalars(select(StoredAnswer))).one()
    assert saved.answer_class == expected
    assert saved.company == ("Fable Labs" if expected == "company" else None)
    assert (saved.review_after is not None) == (expected == "changes")


def test_answer_http_statuses_and_duplicates(test_app):
    payload = {"meaning": "Languages", "value": "French", "answer_class": "fact"}
    result = test_app.post("/api/answers", json=payload)
    assert result.status_code == 201
    row_id = result.json()["id"]
    duplicate = {**payload, "meaning": " LANGUAGES "}
    assert test_app.post("/api/answers", json=duplicate).status_code == 409
    assert test_app.post("/api/answers", json={**payload, "meaning": "Health"}).status_code == 422
    assert test_app.post("/api/answers", json={**payload, "value": " "}).status_code == 422
    assert (
        test_app.post("/api/answers", json={**payload, "answer_class": "company"}).status_code
        == 422
    )
    assert test_app.post("/api/answers", json={**payload, "company": "Fable"}).status_code == 422
    assert test_app.put(f"/api/answers/{row_id}", json=payload).status_code == 200
    assert test_app.get("/api/answers").json()[0]["expired"] is False
    assert test_app.delete(f"/api/answers/{row_id}").status_code == 204
    assert test_app.delete(f"/api/answers/{row_id}").status_code == 404
    assert test_app.put(f"/api/answers/{row_id}", json=payload).status_code == 404
    assert test_app.post("/api/answers/open/999999", json={}).status_code == 404


async def test_open_http_remembered_is_truthful(db, test_app):
    row = await opened(db, "Health")
    response = test_app.get("/api/answers/open")
    assert response.status_code == 200
    assert response.json()[0]["company"] == "Fable Labs"
    path = f"/api/answers/open/{row.id}"
    assert test_app.post(path, json={"value": "private"}).json() == {"remembered": False}
    assert test_app.post(path, json={}).status_code == 409
    assert test_app.get("/api/answers/open").json() == []


def test_starter(test_app):
    entries = test_app.get("/api/answers/starter").json()
    assert len(entries) == 10
    assert all(not owner_only(e["question"]) and not owner_only(e["meaning"]) for e in entries)
    entry = entries[0]
    assert entry["answered"] is False
    assert (
        test_app.post(
            "/api/answers",
            json={
                "meaning": entry["meaning"],
                "value": "Yes",
                "answer_class": entry["answer_class"],
            },
        ).status_code
        == 201
    )
    assert test_app.get("/api/answers/starter").json()[0]["answered"] is True


@pytest.mark.parametrize("scope", [
    {"answer_class": "company", "company": "Fable Labs"},
    {"answer_class": "written", "language": "French"},
])
def test_answer_for_one_company_or_language_leaves_the_question_open(test_app, scope):
    entry = test_app.get("/api/answers/starter").json()[0]
    body = {"meaning": entry["meaning"], "value": "Yes", **scope}
    assert test_app.post("/api/answers", json=body).status_code == 201
    assert test_app.get("/api/answers/starter").json()[0]["answered"] is False


async def test_option_text_is_canonical_and_duplicate_options_are_new(db):
    row = await opened(db, options=["  Yes  ", "No"])
    await answers.answer_open(db, row.id, "yes", remember=True, meaning=None)
    saved = (await db.scalars(select(StoredAnswer))).one()
    assert saved.value == "  Yes  "
    assert not await answers.is_known(db, row.question, ["Yes", "Yes", "No"], as_fact(saved), "Yes")


async def test_answer_from_a_form_leaves_language_variants_alone(db):
    kw = dict(meaning="Motivation", answer_class="written", company="Fable Labs")
    french = await stored(db, value="Bonjour", language="fr", **kw)
    item = await opened(db, "Why join us?")
    await answers.answer_open(db, item.id, "New", remember=True, meaning="Motivation")
    await db.refresh(french)
    assert french.value == "Bonjour"
    assert "New" in [f.value for f in await answers.load_facts(db, company="Fable Labs")]


@pytest.mark.parametrize(
    "question,expected",
    [
        ("Avez-vous déjà travaillé pour nous ?", "company"),
        ("Comment avez-vous connu notre société ?", "company"),
        ("Kennen Sie jemanden hier?", "company"),
        ("Preferred working arrangement", "changes"),
        ("Mode de travail souhaité", "changes"),
        ("Date de prise de poste", "changes"),
        ("Années d’expérience professionnelle", "changes"),
        ("Arbeitsweise", "changes"),
    ],
)
async def test_class_guess_other_wordings(db, question, expected):
    question = await opened(db, question)
    await answers.answer_open(db, question.id, "Example", remember=True, meaning=None)
    row = (await db.scalars(select(StoredAnswer))).one()
    assert row.answer_class == expected


async def test_approval_is_replaced_and_expiry_is_checked(db):
    row = await stored(db)
    await answers.approve(db, "Work?", ["Yes", "No"], as_fact(row), "Yes")
    await answers.approve(db, "Work?", ["No", "Yes"], as_fact(row), "No")
    assert len(list(await db.scalars(select(AnswerWording)))) == 1
    assert await answers.is_known(db, "Work?", ["Yes", "No"], as_fact(row), "No")
    row.review_after = naive_utc_now() - timedelta(seconds=1)
    await db.commit()
    assert not await answers.is_known(db, "Work?", ["Yes", "No"], as_fact(row), "No")
    assert await answers.load_facts(db, company="") == []


async def test_answer_open_rolls_back_if_approval_fails(db, monkeypatch):
    question = await opened(db)
    question_id = question.id

    async def fail(*args):
        raise RuntimeError("Approval failed")

    monkeypatch.setattr(answers, "_approve", fail)
    with pytest.raises(RuntimeError):
        await answers.answer_open(db, question_id, "Yes", remember=True, meaning=None)
    async with database.AsyncSessionLocal() as other:
        assert (await other.get(OpenQuestion, question_id)).status == "open"
        assert list(await other.scalars(select(StoredAnswer))) == []


def test_error_text_does_not_echo_submitted_value(test_app):
    private_value = "invented-private-value" * 1001
    response = test_app.post("/api/answers", json={"meaning": "Languages", "value": private_value})
    assert response.status_code == 422
    assert "invented-private-value" not in response.text


@pytest.mark.parametrize(
    "meaning, value, question, options, chosen",
    [
        ("Needs visa sponsorship", "No", "Can you work without sponsorship?", ["Yes", "No"], "Yes"),
        ("Expected salary", "60000", "Salary range?", ["65000", "75000"], "75000"),
        ("Notice period", "1 month", "Longer than two weeks?", ["Yes", "No"], "Yes"),
    ],
)
async def test_other_question_never_overwrites_a_fact(
    db, test_app, meaning, value, question, options, chosen
):
    row = await stored(db, meaning=meaning, value=value)
    item = await opened(db, question, options)
    path = f"/api/answers/open/{item.id}"
    body = {"value": chosen, "meaning": meaning}
    assert test_app.post(path, json=body).status_code == 409
    await db.refresh(row)
    await db.refresh(item)
    assert row.value == value and item.status == "open"
    assert not await answers.is_known(db, question, options, as_fact(row), chosen)
    # Under its own meaning, the same answer is kept beside the first one.
    assert test_app.post(path, json={"value": chosen}).status_code == 200
    values = {f.meaning: f.value for f in await answers.load_facts(db, company="Fable Labs")}
    assert values[meaning] == value and values[question] == chosen


async def test_same_answer_in_another_language_uses_the_fact(db):
    row = await stored(db, meaning="Willing to relocate")
    item = await opened(db, "Etes-vous mobile ?", ["Oui", "Non"])
    await answers.answer_open(db, item.id, "Oui", remember=True, meaning="Willing to relocate")
    await db.refresh(row)
    assert row.value == "Yes"
    assert await answers.is_known(db, item.question, item.options, as_fact(row), "Oui")


async def test_same_question_replaces_its_own_answer(db):
    row = await stored(db, meaning="Expected salary", value="60000", answer_class="changes")
    await answers.approve(db, "Salary?", [], as_fact(row), "60000")
    item = await opened(db, "Expected salary *")
    await answers.answer_open(db, item.id, "75000", remember=True, meaning=None)
    await db.refresh(row)
    assert row.value == "75000"
    assert not await answers.is_known(db, "Salary?", [], as_fact(row), "60000")


@pytest.mark.parametrize(
    "question, value, existing",
    [
        ("Why do you want to work for us?", "I like your robots", False),
        ("Tell me about yourself", "I admire Fable Labs", False),
        ("Why join us?", "I love Fable Labs", True),
    ],
)
async def test_text_for_one_company_never_reaches_another(db, question, value, existing):
    if existing:
        await stored(db, meaning="Motivation", value="I like robots", answer_class="written")
    item = await opened(db, question)
    meaning = "Motivation" if existing else None
    await answers.answer_open(db, item.id, value, remember=True, meaning=meaning)
    assert value in [f.value for f in await answers.load_facts(db, company="Fable Labs")]
    others = [f.value for f in await answers.load_facts(db, company="Other Labs")]
    assert others == (["I like robots"] if existing else [])


async def test_repeated_question_can_become_sensitive(db):
    row = await opened(db, "Additional information")
    again = [{"question": "Additional information", "options": [], "kind": "sensitive"}]
    assert await answers.save_open(db, row.job_match_id, again) == 0
    await answers.answer_open(db, row.id, "private", remember=True, meaning=None)
    assert list(await db.scalars(select(StoredAnswer))) == []


async def test_changed_profile_value_is_new(db):
    profile = UserProfile(id=1, full_name="Mira Fable", email="mira@example.test")
    db.add(profile)
    await db.commit()
    fact = next(f for f in await answers.load_facts(db, company="") if f.meaning == "first name")
    await answers.approve(db, "First name", [], fact, "Mira")
    assert await answers.is_known(db, "First name", [], fact, "Mira")
    profile.full_name = "Nilo Fable"
    await db.commit()
    assert not await answers.is_known(db, "First name", [], fact, "Mira")


async def test_written_text_about_one_company_is_scoped_to_it(db):
    item = await opened(db, "Why join us?")
    await answers.answer_open(
        db, item.id, "I like you", remember=True, meaning=None, answer_class="written"
    )
    row = (await db.scalars(select(StoredAnswer))).one()
    assert (row.answer_class, row.company) == ("written", "Fable Labs")
    assert await answers.load_facts(db, company="Other Labs") == []


async def test_private_or_long_text_under_an_ordinary_question(db, test_app):
    item = await opened(db, "Additional information")
    body = {"value": "I have a disability and need wheelchair access"}
    path = f"/api/answers/open/{item.id}"
    assert test_app.post(path, json=body).json() == {"remembered": False}
    assert list(await db.scalars(select(StoredAnswer))) == []
    item = await opened(db, "Anything else?")
    long_text = "I have followed the work of this team for years and like it"
    await answers.answer_open(db, item.id, long_text, remember=True, meaning=None)
    assert await answers.load_facts(db, company="Other Labs") == []
