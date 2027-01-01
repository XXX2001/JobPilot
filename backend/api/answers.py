"""Routes for stored answers and open form questions."""

from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Response
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, StringConstraints
from sqlalchemy import select

from backend.api.deps import DBSession
from backend.applier import answers
from backend.applier.harness.form_model import _normal
from backend.models import Job, JobMatch, OpenQuestion, StoredAnswer


class PrivateValidationRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def validated(request):
            try:
                return await handler(request)
            except RequestValidationError:
                # Validation errors otherwise include the submitted personal value.
                raise HTTPException(422, "Invalid request fields") from None

        return validated


router = APIRouter(
    prefix="/api/answers",
    tags=["answers"],
    redirect_slashes=False,
    route_class=PrivateValidationRoute,
)
ShortText = Annotated[str, StringConstraints(max_length=1000)]
AnswerText = Annotated[str, StringConstraints(max_length=20000)]
AnswerClass = Literal["fact", "changes", "company", "written"]


class AnswerInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    meaning: ShortText
    value: AnswerText
    answer_class: AnswerClass = "fact"
    language: Annotated[str, StringConstraints(max_length=100)] | None = None
    company: ShortText | None = None


class OpenInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    value: AnswerText = ""
    remember: bool = True
    meaning: ShortText | None = None
    answer_class: AnswerClass | None = None


def _output(row):
    return {
        **{
            key: getattr(row, key)
            for key in (
                "id",
                "meaning",
                "value",
                "answer_class",
                "language",
                "company",
                "source",
                "confirmed_at",
                "review_after",
            )
        },
        "expired": answers.expired(row),
    }


def _error(exc):
    if isinstance(exc, (answers.AnswerConflict, answers.DuplicateAnswer, answers.QuestionNotOpen)):
        return HTTPException(409, str(exc))
    return HTTPException(404 if isinstance(exc, LookupError) else 422, str(exc))


async def _row(db, answer_id):
    row = await db.get(StoredAnswer, answer_id)
    if row is None or answers.is_mirror(row):
        raise HTTPException(404, "Answer not found")
    return row


@router.get("")
async def list_answers(db: DBSession):
    rows = await db.scalars(select(StoredAnswer).order_by(StoredAnswer.id))
    return [_output(row) for row in rows if not answers.is_mirror(row) and row.value]


@router.post("", status_code=201)
async def create_answer(body: AnswerInput, db: DBSession):
    try:
        return _output(await answers.save_answer(db, **body.model_dump()))
    except ValueError as exc:
        raise _error(exc) from None


@router.get("/open")
async def list_open(db: DBSession):
    rows = await db.execute(
        select(OpenQuestion, Job.title, Job.company)
        .join(JobMatch, JobMatch.id == OpenQuestion.job_match_id)
        .join(Job, Job.id == JobMatch.job_id)
        .where(OpenQuestion.status == "open")
        .order_by(OpenQuestion.created_at, OpenQuestion.id)
    )
    return [
        {
            **{
                key: getattr(row, key)
                for key in ("id", "job_match_id", "question", "options", "kind", "created_at")
            },
            "title": title,
            "company": company,
        }
        for row, title, company in rows
    ]


@router.post("/open/{question_id}")
async def answer_question(question_id: int, body: OpenInput, db: DBSession):
    row = await db.get(OpenQuestion, question_id)
    remembered = bool(row and answers.can_remember(row, **body.model_dump()))
    try:
        await answers.answer_open(db, question_id, **body.model_dump())
    except (ValueError, LookupError) as exc:
        raise _error(exc) from None
    return {"remembered": remembered}


@router.get("/starter")
async def starter(db: DBSession):
    meanings = {
        _normal(row.meaning)
        for row in await db.scalars(select(StoredAnswer))
        # An answer for one company or one language leaves the question open for the others.
        if not answers.is_mirror(row) and not answers.expired(row)
        and not row.company and not row.language
    }
    return [
        {**entry, "answered": _normal(entry["meaning"]) in meanings} for entry in answers.STARTER
    ]


@router.put("/{answer_id}")
async def replace_answer(answer_id: int, body: AnswerInput, db: DBSession):
    row = await _row(db, answer_id)
    try:
        return _output(await answers.save_answer(db, row=row, **body.model_dump()))
    except ValueError as exc:
        raise _error(exc) from None


@router.delete("/{answer_id}", status_code=204)
async def delete_answer(answer_id: int, db: DBSession):
    await answers.remove(db, await _row(db, answer_id))
    return Response(status_code=204)
