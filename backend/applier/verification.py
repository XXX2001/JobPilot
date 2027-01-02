"""Destination evidence for a submission (W06 / F02).

A click, an HTTP success or an agent saying "done" is not proof that a site
accepted an application. Only the destination page can confirm it: a
confirmation message → ``confirmed``; validation errors → ``rejected``;
anything else (another step, an unreadable page) → ``unknown``, which callers
record as *needs verification* and never retry automatically.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, Literal

#: Works for Playwright ``page.evaluate`` and browser-use ``Page.evaluate``
#: (both take an arrow-function string; the JSON string survives both).
PROBE_JS = r"""() => {
    const visible = el => {
        if (!el.getClientRects().length) return false;
        for (let node = el; node; node = node.parentElement) {
            const style = getComputedStyle(node);
            if (style.display === 'none' || style.visibility === 'hidden' ||
                style.visibility === 'collapse' || Number(style.opacity) === 0) return false;
        }
        return true;
    };
    const action = /^(?:postuler(?: maintenant)?|(?:envoyer|valider|soumettre|transmettre|confirmer|déposer) (?:ma|votre|la) candidature|apply(?: now| for this job)?|(?:submit|send) (?:your |my )?application|bewerben|jetzt bewerben|bewerbung (?:absenden|senden|abschicken|einreichen))\s*[!.]?$/i;
    const fileForm = [...document.querySelectorAll('form')].some(
        form => visible(form) && form.querySelector('input[type="file"]') !== null
    );
    const fields = [...document.querySelectorAll('input, textarea')].filter(el =>
        visible(el) && !el.matches(':disabled') &&
        (el.tagName === 'TEXTAREA' || ['text', 'email', 'tel'].includes(el.type))
    );
    const apply = [...document.querySelectorAll('button, input[type="submit"], input[type="button"], a, [role="button"], [role="link"]')].some(el =>
        visible(el) && action.test((el.innerText || el.value || '').replace(/\s+/g, ' ').trim())
    );
    // A bare send button on the page means that something is still to be sent.
    const send = /^(?:envoyer|soumettre|transmettre|valider|absenden|senden|abschicken|einreichen|submit|send)\s*[!.]?$/i;
    const pending = [...document.querySelectorAll('button, input[type="submit"], input[type="button"], [role="button"]')].some(el =>
        visible(el) && send.test((el.innerText || el.value || '').replace(/\s+/g, ' ').trim())
    );
    return JSON.stringify({
        url: location.href,
        invalid: document.querySelectorAll('form :invalid, [aria-invalid="true"]').length,
        text: (document.body ? document.body.innerText : '').slice(0, 20000),
        form: Boolean(fileForm || fields.length > 2 || (fields.length && apply) || pending)
    });
}"""

# ponytail: phrase heuristics (EN/FR); per-site verifiers replace this when a
# supported flow has a stable receipt/application-id signal (W17 fixtures).
_CONFIRMED = re.compile(
    r"thank(s| you) for (your )?(applying|application|applicat)"
    r"|application (has been |was )?(successfully )?(received|submitted|sent|complete)"
    r"|we('ve| have) received your application"
    r"|successfully (applied|submitted)"
    r"|merci pour votre candidature"
    r"|candidature (a (bien )?été )?(bien )?(envoyée|reçue|transmise|enregistrée)",
    re.IGNORECASE,
)
_CONFIRMED_STRICT = re.compile(
    r"\b(?:nous\s+)?avons\s+bien\s+reçu\s+votre\s+candidature\b"
    r"|\bmerci\s+d['’]avoir\s+(?:postulé|candidaté)\b"
    r"|\bvotre\s+candidature\s+a\s+(?:bien\s+)?été\s+prise\s+en\s+compte\b"
    r"|\b(?:vielen\s+dank|danke)\s+für\s+(?:ihre|deine)\s+bewerbung\b",
    re.IGNORECASE,
)
# The page announces or quotes the sentence instead of saying it. Read before the
# wording only: "..., vous recevrez un e-mail" after it is what a real receipt says.
_STRICT_CONDITION = re.compile(
    r"\b(?:si|lorsque|dès\s+que|une\s+fois|après|quand|exemple|if|when|once|after|example|beispiel|"
    r"wenn|sobald|nachdem|falls|verrez|recevrez|affichera|sera|seront|wird|werden)\b",
    re.IGNORECASE,
)
_QUOTED = re.compile(r"[«„“\"]\s*$")
_DO_NOT_REPLY = re.compile(r"antworten\s+sie\s+(?:bitte\s+)?nicht\b", re.IGNORECASE)
_STRICT_ANNOUNCED = re.compile(
    r"^[\s»«\"“”'’]*(?:si|wenn|falls|s['’]affiche(?:ra)?|apparaît(?:ra)?|erscheint|wird)\b",
    re.IGNORECASE,
)
# The employer's page says that the job itself is gone. Every wording names the job, so that
# a missing page of another kind (a broken link, a site in maintenance) is not read as closed.
_JOB = r"(?:job|position|posting|vacancy|role|opening|offer|listing)"
_OFFRE = r"(?:offre|annonce|poste|candidature)"
_STELLE = r"(?:stelle|stellenanzeige|stellenausschreibung|position|ausschreibung)"
_CLOSED_POSTING = re.compile(
    rf"\b(?:this|the)\s+{_JOB}\s+(?:is|has\s+been|was)\s+(?:no\s+longer\s+(?:available|open|active|"
    rf"online|accepting\s+applications)|closed|filled|expired|removed|archived)\b"
    rf"|\b{_JOB}\s+(?:is\s+)?no\s+longer\s+(?:available|exists|open)\b"
    r"|\bno\s+longer\s+accepting\s+applications\b"
    rf"|\b(?:could\s*n[o']t|can\s*no?['t]*t|unable\s+to|did\s*n[o']t)\s+find\s+(?:this|that|the)\s+{_JOB}\b"
    rf"|\b(?:cette|l')\s*{_OFFRE}\s+(?:n'est\s+plus\s+(?:disponible|en\s+ligne|active|ouverte|"
    rf"d'actualité|accessible)|n'existe\s+(?:plus|pas)|a\s+été\s+(?:pourvue?|clôturée?|retirée?|"
    rf"supprimée?|archivée?)|est\s+(?:pourvue?|clôturée?|expirée?|fermée?|terminée?|archivée?))"
    rf"|\bce\s+poste\s+(?:a\s+été|est)\s+pourvu\b"
    rf"|\bn'avons\s+pas\s+(?:réussi\s+à\s+trouver|trouvé|pu\s+trouver)\s+(?:cette|l')\s*{_OFFRE}\b"
    rf"|\b{_OFFRE}\s+(?:introuvable|expirée?|clôturée?|pourvue?)\b"
    r"|\bn'accept(?:e|ons)\s+plus\s+de\s+candidatures?\b"
    rf"|\b(?:diese|die)\s+{_STELLE}\s+(?:ist|wurde)\s+(?:nicht\s+mehr\s+(?:verfügbar|online|aktiv|"
    rf"vakant|ausgeschrieben)|(?:bereits\s+)?besetzt|geschlossen|abgelaufen|deaktiviert)"
    rf"|\b{_STELLE}\s+(?:ist\s+)?nicht\s+mehr\s+verfügbar\b",
    re.IGNORECASE,
)


def closed_posting(text: str | None) -> str | None:
    """The sentence in which the page says that the job is no longer open, if it says so."""
    plain = (text or "").replace("’", "'")
    for line in plain.splitlines():
        line = " ".join(line.split())
        if len(line) <= 300 and _CLOSED_POSTING.search(line):
            return line
    return None


_INCOMPLETE = re.compile(
    r"\b(?:compléter|finaliser|terminer|remplir)\s+(?:votre|la|le)\s+(?:candidature|formulaire|dossier)\b"
    r"|\bbitte\s+(?:ergänzen|vervollständigen|ausfüllen|füllen)\b"
    r"|\b(?:unvollständig|incomplète|brouillon|entwurf)\b"
    r"|\b(?:confirmez|validez|vérifiez|complétez|finalisez|envoyez|cliquez)\b|\bdernière\s+étape\b"
    r"|\b(?:bestätigen|prüfen|überprüfen|klicken|vervollständigen|ergänzen)\s+sie\b"
    r"|\babzuschließen\b|\babschließen\b|\bletzter\s+schritt\b",
    re.IGNORECASE,
)
_STEP_OF = re.compile(
    r"\b(?:étape|etape|schritt|step)\s*(?:n°)?\s*(\d+)\s*(?:/|sur|von|of|de)\s*(\d+)\b", re.IGNORECASE
)
# "Check your e-mails for our answer" is what a real receipt says too.
_RECEIPT_ADVICE = re.compile(
    r"\bvérifiez\s+(?:régulièrement\s+)?(?:vos\s+(?:e-?mails|courriels|spams)|votre\s+(?:boîte|messagerie|dossier\s+spam))"
    r"|\b(?:über)?prüfen\s+sie\s+(?:bitte\s+)?(?:auch\s+)?(?:regelmäßig\s+)?ihren\s+(?:spam|posteingang)",
    re.IGNORECASE,
)


def _unfinished(window: str) -> bool:
    window = _RECEIPT_ADVICE.sub(" ", window)
    return bool(_INCOMPLETE.search(window)) or any(
        int(m[1]) < int(m[2]) for m in _STEP_OF.finditer(window)
    )


_REJECTED = re.compile(
    r"this field is required|(is|are) required\b|please (fill|complete|correct|enter)"
    r"|invalid (email|phone|value)|champ (est )?obligatoire|veuillez (remplir|corriger|saisir)",
    re.IGNORECASE,
)
# A failure word near a confirmation phrase ("not successfully submitted",
# "thank you for applying! An error occurred") makes the page contradictory.
_FAILURE = re.compile(
    r"\b(not|never|unable|unsuccessful|failed|failure|error|could ?n.t|cannot|try again)\b"
    r"|n.a pas|n.ont pas|n.avons\s+pas|n.est\s+pas|\bpas (été|encore)\b|échec|erreur|réessayer|impossible"
    r"|\b(?:nicht|fehler|fehlgeschlagen|leider)\b|déjà\s+postulé|bereits\s+beworben",
    re.IGNORECASE,
)
_CONFLICT_WINDOW = 80
_EVIDENCE_CHARS = 300


@dataclass(frozen=True)
class SubmissionCheck:
    outcome: Literal["confirmed", "rejected", "unknown"]
    evidence: str


def receipt_baseline(target: str, host: str, text: str) -> dict[str, str]:
    """Only keep the finite vocabulary compared by classify_page, never the filled page."""
    phrases = {" ".join(m.group().lower().replace("’", "'").split())
               for pattern in (_CONFIRMED, _CONFIRMED_STRICT) for m in pattern.finditer(text)}
    return {"target": target, "host": host, "phrases": "\n".join(sorted(phrases))}


def classify_page(
    *,
    text: str,
    invalid_count: int,
    url: str,
    before_url: str | None = None,
    before_text: str | None = None,
    apply_form: bool = False,
) -> SubmissionCheck:
    """Confirmation first. ``rejected`` (= nothing was submitted) only when
    the page did not navigate and still has invalid fields; everything else
    without a confirmation is ``unknown`` → needs verification, because a
    false "rejected" invites a duplicate submission.

    A confirmation phrase counts only when no failure word sits near it and
    it was not already on the page before the click (*before_text*)."""
    matches = list(_CONFIRMED.finditer(text))
    for m in matches:
        lead = re.split(r"[.!?;\n]", text[:m.start()])[-1]
        if _STRICT_CONDITION.search(lead) or _QUOTED.search(lead):
            return SubmissionCheck("unknown", f"conditional or quoted confirmation text @ {url}")
        window = text[max(0, m.start() - _CONFLICT_WINDOW) : m.end() + _CONFLICT_WINDOW]
        if f := _FAILURE.search(window):
            snippet = " ".join(window.split())
            return SubmissionCheck(
                "unknown", f"conflicting text ({f.group(0)!r}): {snippet} @ {url}"[:_EVIDENCE_CHARS]
            )
    if before_text is not None:
        before = before_text.lower()
        matches = [m for m in matches if m.group(0).lower() not in before]
        if not matches and _CONFIRMED.search(text):
            return SubmissionCheck(
                "unknown", f"confirmation text was already shown before submit @ {url}"
            )
    if matches:
        m = matches[0]
        start = max(0, m.start() - 80)
        snippet = " ".join(text[start : m.end() + 120].split())
        return SubmissionCheck("confirmed", f"{snippet} @ {url}"[:_EVIDENCE_CHARS])
    strict = list(_CONFIRMED_STRICT.finditer(text))
    if strict:
        before = " ".join((before_text or "").lower().replace("’", "'").split())
        for m in strict:
            window = text[max(0, m.start() - _CONFLICT_WINDOW) : m.end() + _CONFLICT_WINDOW]
            lead = re.split(r"[.!?;\n]", text[: m.start()])[-1]
            phrase = " ".join(m.group(0).lower().replace("’", "'").split())
            if invalid_count:
                reason = "form field validation failed"
            elif apply_form:
                reason = "application form is still visible"
            elif phrase in before:
                reason = "confirmation text was already shown before submit"
            elif _FAILURE.search(_DO_NOT_REPLY.sub(" ", window)):
                reason = "conflicting failure text near confirmation"
            elif _unfinished(text[max(0, m.start() - _CONFLICT_WINDOW) : m.end() + 200]):
                reason = "application still needs completion"
            elif _STRICT_CONDITION.search(lead) or _STRICT_ANNOUNCED.match(
                text[m.end() : m.end() + _CONFLICT_WINDOW]
            ):
                reason = "conditional or future confirmation text"
            elif _QUOTED.search(lead):
                reason = "the page quotes the confirmation text"
            else:
                continue
            return SubmissionCheck("unknown", f"{reason} @ {url}"[:_EVIDENCE_CHARS])
        snippet = " ".join(strict[0].group(0).split())
        return SubmissionCheck("confirmed", f"{snippet} @ {url}"[:_EVIDENCE_CHARS])
    if invalid_count > 0 and before_url is not None and url == before_url:
        return SubmissionCheck(
            "rejected", f"{invalid_count} form field(s) failed validation at {url}"
        )
    hint = f"; validation text {m.group(0)!r}" if (m := _REJECTED.search(text)) else ""
    return SubmissionCheck("unknown", f"no confirmation found at {url}{hint}"[:_EVIDENCE_CHARS])


async def page_text(page: Any) -> str | None:
    """Visible page text, or ``None`` if it cannot be read (used as *before_text*)."""
    try:
        raw = await page.evaluate(PROBE_JS)
        data = json.loads(raw) if isinstance(raw, str) else raw
        return str(data.get("text", ""))
    except Exception:  # noqa: BLE001 — no baseline is the old behaviour
        return None


async def verify_page(
    page: Any, *, before_url: str | None = None, before_text: str | None = None
) -> SubmissionCheck:
    """Inspect the current page; any failure to read it is ``unknown``, never confirmed."""
    try:
        raw = await page.evaluate(PROBE_JS)
        data = json.loads(raw) if isinstance(raw, str) else raw
        return classify_page(
            text=str(data.get("text", "")),
            invalid_count=int(data.get("invalid", 0)),
            url=str(data.get("url", "")),
            before_url=before_url,
            before_text=before_text,
            apply_form=bool(data.get("form", False)),
        )
    except Exception as exc:  # noqa: BLE001 — unreadable page = no evidence
        return SubmissionCheck("unknown", f"could not inspect the page: {exc}"[:_EVIDENCE_CHARS])
