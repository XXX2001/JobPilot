"""What the tests of the form driver share: a run with harmless defaults and a scripted model."""

import json
from copy import deepcopy
from unittest.mock import AsyncMock

from backend.applier.harness import agent
from backend.applier.harness.account_flow import AccountFlow
from backend.applier.harness.form_model import Fact, ModelChain

PROFILE = (
    "Ada Byron Lovelace", "ada@example.com", "0123456789", "Paris", "https://example.com/ada")
PROFILE_FACTS = {
    "first_name": "Ada", "last_name": "Byron Lovelace", "full_name": PROFILE[0],
    "email": PROFILE[1], "phone": PROFILE[2], "location": PROFILE[3],
    "linkedin_url": PROFILE[4],
}


def setup(**given) -> agent.Setup:
    """The setup of a run that knows nothing of the applicant and asks no model."""
    if "chain" not in given:
        silent = AsyncMock(model="silent")
        silent.complete_json.side_effect = AssertionError("no model is asked here")
        given["chain"] = ModelChain([silent], max_calls=40)
    if given.get("account_flow") is None:
        given["account_flow"] = AccountFlow(password=None, email="", company="")
    return agent.Setup(**given)


class Chain:
    """A stand-in for the model chain itself, for answers that the real one would refuse."""

    model, position, raised, calls = "unsafe", 0, (), 0

    def no_effect(self):
        pass


def worker(page, **given) -> agent._Run:
    return agent._Run(page, setup(**given))


def step(operation, label=None, **kwargs):
    return {"operation": operation, "label": label, **kwargs}


class ScriptedClient:
    """A form model that answers by a script; it never uses the network.

    A step names its control by the label of the page; *steps* may also choose by the page.
    With `maybe`, a control that the driver does not offer is passed over. *slots* says which fact
    a text field gets: "leave_empty" leaves it to the owner, "needs_written_answer" has the text
    written.
    """

    model = "scripted"

    def __init__(self, steps, *, slots=None, before=None):
        self.steps = steps if callable(steps) else iter(steps)
        self.slots = {"First Name": "first_name", "Last Name": "last_name", "Email": "email",
                      "Full Name": "full_name", "Phone": "phone", "Location": "location",
                      **(slots or {})}
        self.before = before
        self.requests, self.not_offered = [], []

    @property
    def goals(self):
        return [request["goal"] for request in self.requests]

    @property
    def pages(self):
        return [request["page"] for request in self.requests]

    async def complete_json(self, text, schema, image=None, timeout=45):
        page = json.loads(text.split("<page_data>", 1)[1].split("</page_data>", 1)[0])
        request = dict(goal=text.split("\n\nGoal: ", 1)[1].split("\n", 1)[0], page=page,
                       text=text)
        self.requests.append(deepcopy(request))
        scripted = self.steps(page) if callable(self.steps) else next(
            self.steps, step("DONE"))
        if isinstance(scripted, Exception):
            raise scripted
        answer = await self.answer(scripted, page)
        while scripted.get("maybe") and answer["target"] == "none":
            scripted = next(self.steps)
            answer = await self.answer(scripted, page)
        if self.before:
            await self.before(request)
        return answer

    async def answer(self, scripted, page):
        operation, label = scripted["operation"], scripted["label"]
        answer = dict(operation=operation, target="none", value_source="none",
                      page_kind=scripted.get("page_kind", "application_form"))
        if label is None:
            return answer
        name, _, option = label.partition(" \u2192 ")
        element = next(
            (e for wanted in (name, name.removeprefix("Open ")) for e in page["elements"]
             if e["label"] == wanted and operation in e["operations"]), None)
        if element is None:  # The model is not offered it: it has nothing else to do.
            self.not_offered.append(label)
            return answer | {"operation": "DONE"}
        answer["target"] = element["index"]
        if option:
            answer["target"] = next(
                o["index"] for o in element["options"] if o["label"].endswith(option))
        if operation == "TYPE_TEXT":
            slot = self.slots[name]
            if slot == "leave_empty":
                answer.update(operation="ASK_OWNER", value_source="needs_owner")
            else:
                answer["value_source"] = (
                    "written_answer" if slot == "needs_written_answer" else slot)
        answer["value_source"] = scripted.get("fact", answer["value_source"])
        return answer


async def run(page, client, **kwargs):
    """A run for the applicant of PROFILE with *client* as its only form model."""
    return await agent.run_harness(page, setup(
        goal=agent.build_goal("Engineer", "Example", *PROFILE), job_id=42,
        facts=[Fact(key, key.replace("_", " "), value) for key, value in PROFILE_FACTS.items()]
        + kwargs.pop("facts", []),
        chain=ModelChain([client], max_calls=200, clean=(
            kwargs["account_flow"].clean if kwargs.get("account_flow") else lambda text: text)),
        **kwargs))
