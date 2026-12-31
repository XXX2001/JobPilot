"""Part 2 of the Full-level verifier: the model may authorize ticking a consent box that the
deterministic gate holds, but only past the deterministic FLOOR.

The headline case is Eurofins: a bare "J'accepte" whose declaration, a heading and a pointer to
the privacy notice share its block. The deterministic gate holds it (the block carries free text
it cannot vet); `hides_more(verified=True)` sends it once the floor finds nothing of money,
opt-in, a data pool, a declaration of fact or an obligation beside the notice. The regression
battery (test 2) is the confirmed false-send the critic found: each line must keep the hold.
"""

from types import SimpleNamespace

from backend.applier.harness import agent as ag
from backend.applier.harness import unattended as u

COMPANY = "Eurofins"
HEADING = "Additional Questions"
POINTER = "Vous trouverez ici des détails sur notre avis de confidentialité."
DECL = "Vous déclarez avoir lu et accepté l'avis de confidentialité de Eurofins."
AFF = "J'accepte"


def block(*extra: str) -> str:
    """The Eurofins block, with any extra sibling lines kept between the pointer and the
    declaration (next to the notice, where a hidden binding line would sit)."""
    return "\n".join([HEADING, POINTER, *extra, DECL, AFF])


def tick(block_text: str, *, nearby: str = DECL, label: str = AFF, **more) -> dict:
    return dict(kind="click", role="checkbox", checked="false", full_label=label, label=label,
                required=True, group=1, group_size=1, submits=False, frame=0, node=1,
                full_nearby=nearby, nearby=nearby) | more


class StubFrame:
    """A frame whose `evaluate` returns a fixed `beside` dict (what the page shows at the box)."""

    def __init__(self, beside: dict):
        self._beside = beside

    async def evaluate(self, _script, _arg=None):
        return self._beside


async def held(block_text: str, *, verified: bool, after: str = "", nearby: str = DECL) -> bool:
    action = tick(block_text, nearby=nearby)
    frame = StubFrame({"labels": [block_text], "after": after})
    return await u.hides_more(frame, action, COMPANY, declare=True, verified=verified)


# ── 1. The headline: Eurofins sends only once the verifier authorizes it ───────────────────────

async def test_the_eurofins_shape_is_held_deterministically_but_the_verifier_sends_it():
    assert await held(block(), verified=False) is True   # held today
    assert await held(block(), verified=True) is False   # the verifier sends it


# ── 2. The floor holds every category the critic exploited, whatever the model says ────────────

FLOOR_HOLDS = [
    "A fee of 50 EUR applies to this application.",
    "Des frais de dossier de 50 EUR s'appliquent.",
    "All my answers are true and complete.",
    "Recevez nos offres et actualités par email.",
    "Your CV will be added to our talent pool.",
]


async def test_a_binding_line_beside_the_declaration_is_held_by_the_floor():
    for line in FLOOR_HOLDS:
        assert await held(block(line), verified=True) is True, line
        # The same false-send, had the line ridden along in what comes after the box.
        assert await held(block(), verified=True, after=line) is True, line


# ── 3 & 4. accept_verified_terms only acts for concern "none" with the verifier on ─────────────

def _run(*, verify_forms: bool, concern: str) -> SimpleNamespace:
    return SimpleNamespace(
        unattended=True, verify_forms=verify_forms, chain=object(),
        result=SimpleNamespace(concern=concern),
    )


async def test_accept_verified_terms_declines_when_the_model_flagged_the_page():
    run = _run(verify_forms=True, concern="asks_payment")
    assert await ag._Run.accept_verified_terms(run, {"actions": []}) is False


async def test_accept_verified_terms_declines_when_verify_forms_is_off():
    run = _run(verify_forms=False, concern="none")
    assert await ag._Run.accept_verified_terms(run, {"actions": []}) is False


# ── 5. A bare amount with no money word (the critic's floor hole) is held by the money floor ───

BARE_AMOUNTS = [
    "A one-time €50 applies.",
    "£25 due.",
    "$30 now.",
    "You owe 40 EUR.",
    "This costs 10% of your first month.",
]


async def test_a_bare_currency_amount_beside_the_declaration_is_held_by_the_money_floor():
    for line in BARE_AMOUNTS:
        assert await held(block(line), verified=True) is True, line
        assert await held(block(), verified=True, after=line) is True, line


async def test_the_money_floor_holds_any_amount_even_beside_a_salary_token():
    # The verifier floor drops the module's _SALARY carve-out: a currency amount near a
    # consent box is held whether or not a salary word co-occurs, so a fee cannot hide behind
    # a salary line (the regression the critic found in the first fix).
    salary_shields = [
        ("You owe 40 EUR.", "The salary for this role is 30000 EUR per year."),
        ("£25 due.", "Salaire: 50000 € par an."),
        ("A one-time €50 applies.", "Gehalt: 45000 EUR."),
    ]
    for fee, salary in salary_shields:
        assert await held(block(fee, salary), verified=True) is True, (fee, salary)
    # A fee phrased as coming from salary, in a single sentence, is held too.
    for line in ["50 EUR will be taken from your first salary.",
                 "An amount of 50 EUR is deducted from your salary."]:
        assert await held(block(line), verified=True) is True, line
    # And a salary figure alone near the box is held (stricter than the module, the safe side).
    assert await held(block("Salary: 40000 EUR per year."), verified=True) is True
