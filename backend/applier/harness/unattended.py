"""What autopilot may accept, leave out and send without the owner.

Everything here is a list of what is allowed. A word, an answer or a sentence that is not known
leaves the form to the owner.
"""

import re

from .account_flow import OPT_IN_WORDS
from .form_model import (
    _AGREES,
    _COOKIE,
    _LEGAL,
    _MORE_THAN_COOKIES,
    Fact,
    _normal,
    _owner_control,
    _question,
    owner_only,
    plain_identity,
    statement,
    ticks_all,
)
from .snapshot import match_option

# ── Required terms ────────────────────────────────────────────────────────────

_NOTICE = re.compile(
    r"\bprivacy\b|\bterms\b|\bconditions of use\b|\bgeneral conditions\b|\bgdpr\b|"
    r"\brgpd\b|\bdsgvo\b|"
    r"\bdata (?:protection|processing|privacy)\b|\b(?:process\w*|collection|use) of (?:my |your )?"
    r"(?:personal )?(?:data|information)\b|\bpersonal data\b|"
    r"\bconfidentialite\b|\bconditions (?:generales|d'utilisation)\b|\bcgu\b|"
    r"\bprotection des donnees\b|\bdonnees (?:a caractere )?personnel(?:les)?\b|"
    r"\bmentions legales\b|"
    r"\bdatenschutz\w*\b|\bnutzungsbedingungen\b|\bagb\b|\bgeschaftsbedingungen\b|"
    r"\bpersonenbezogene\w*\s+daten\b"
)
_ACCEPTS = re.compile(
    r"\b(?:agree|accept|acknowledge|consent|understand|understood|read|reviewed|confirm|"
    r"accepte|accepter|acceptez|consens|consentez|reconnais|reconnaissez|lu|connaissance|autorise|confirme|"
    r"akzeptiere|akzeptieren|stimme|gelesen|kenntnis|einverstanden|willige)\b"
)
# Every other word stops it: "share", "partners", "years", "true" and "not" ask for more, or for
# something else, than the notice of this application.
_WORDS = frozenset(
    """
    i we you have has been be is are am the a an and or to of in with for by on at as this these
    that it its our your my their under read reviewed agree agreed accept accepted
    acknowledge consent understand understood confirm give hereby privacy policy policies notice
    notices terms conditions use service services general data personal
    protection processing process processed collection gdpr applicant applicants
    candidate candidates application applications recruitment recruiting hiring purpose purposes
    website site company accordance described regarding concerning required mandatory submit
    submitting send sending apply applying click clicking press pressing button form je j ai
    nous vous avez avons ete etre est sont soit soient le la les l un une de des du d a au aux
    et ou en dans pour par sur que qu ce cet cette ces ma mon mes votre vos notre nos leur lu
    pris prendre connaissance accepte accepter acceptez acceptes consens consentez reconnais
    reconnaissez comprends compris autorise confirme politique politiques confidentialite notice
    condition generales generale utilisation cgu donnees personnelles personnel caractere
    protection traitement traitees traiter rgpd mentions legales charte candidature
    candidatures candidat candidats recrutement cadre finalites fins conformement relative
    relatives concernant obligatoire requis societe entreprise service envoyant soumettant
    postulant validant cliquant transmettant deposant bouton formulaire ich wir sie haben habe
    hat bin wird werden der die das den dem des ein eine einer eines und oder zu zur zum im in
    mit fur von uber gemass damit hiermit dass meine meiner meinen ihre ihrer unsere unserer
    unseren gelesen akzeptiere akzeptieren stimme stimmen verstanden kenntnis genommen nehme
    einverstanden willige ein datenschutz nutzungsbedingungen agb allgemeinen allgemeine
    geschaftsbedingungen verarbeitung personenbezogenen personenbezogener personenbezogene daten
    bewerbung bewerbungsverfahren bewerbungsprozess bewerber rahmen zweck zwecke zwecken
    erforderlich pflichtfeld dsgvo absenden senden abschicken einreichen klicken klick
    """.split()
)
_COMPOUND = re.compile(
    r"datenschutz(?:erklarung|hinweise?n?|bestimmungen|richtlinien?|information(?:en)?)"
)
# These words are free only here: "any purpose" and "all statements" ask for more than a notice.
_PHRASES = re.compile(
    r"\b(?:privacy (?:statements?|information)|data protection information|personal information|"
    r"all (?:the )?terms|informations personnelles)\b"
)
# "Job" alone could be the conditions of the job.
_JOB_APPLICANT = re.compile(r"\bjob (?=(?:applicants?|candidates?|applications?)\b)")
_MORE_ASKED = re.compile(
    r"certif|attest|honou?r|honneur|declar|erklare|versicher|signature|unterschr|\bsign\b"
)


def notice_only(text: str, company: str = "") -> bool:
    """Whether a text does nothing but accept a privacy notice or terms."""
    text = _normal(text)
    if name := _normal(company).strip():
        text = re.sub(rf"(?<!\w){re.escape(name)}(?!\w)", " ", text)
    text = _PHRASES.sub("privacy", _JOB_APPLICANT.sub("", text))
    words = re.findall(r"\w+", text)
    return bool(
        _NOTICE.search(text) and _ACCEPTS.search(text)
        and all(word in _WORDS or _COMPOUND.fullmatch(word) for word in words)
        and owner_only(text) != "sensitive"
    )


def _words(action: dict) -> str:
    label = action.get("full_label") or action.get("label", "")
    question = _question(action)
    return " ".join(part for part in (question, label) if part).strip()


def _box(action: dict) -> bool:
    """A box of its own, not yet ticked, that does nothing else."""
    return (
        action.get("kind") == "click" and action.get("role") in {"checkbox", "switch"}
        and action.get("checked") == "false" and not action.get("submits")
        and (action.get("group_size") == 1 or statement(action)) and not ticks_all(action)
        and _owner_control(action) == "consent"
    )


# Beside a box, these say that it asks for more than a notice.
_MORE_BESIDE = re.compile(
    r"\b(?:shar(?:e|es|ing)|partners?|third part\w*|transfer\w*|also|includ\w*|contact(?:ed)?|"
    r"partag\w*|partenaires?|tiers|transmi\w*|egalement|inclu\w*|contacte\w*|"
    r"weitergabe|weitergegeben|partnern?|dritten?|ubermittl\w*|ebenfalls|auch|kontaktier\w*)\b"
)
# The visible labels, the text of the smallest box around, and what comes right after it.
_BESIDE = """node => {
    const e = window.__jobpilotHarness.nodes.get(node), field = 'input,select,textarea,button';
    const holds = n => n.nodeType === 1 && (n.matches(field) || n.querySelector(field));
    const labels = [...(e.labels || [])].map(l => l.innerText);
    let box = e.closest('label') || e;
    while (box.parentElement && box.parentElement !== document.body &&
           [...box.parentElement.querySelectorAll(field)].every(f => f === e || e.contains(f)))
        box = box.parentElement;
    const after = [];
    for (let n = box.nextSibling; n && !holds(n); n = n.nextSibling)
        after.push(n.nodeType === 3 ? n.data : n.innerText || '');
    const titles = [e, ...(e.labels || [])].map(l => l.title || '');
    return {labels: [...labels, ...titles, box.innerText || ''], after: after.join(' ')};
}"""


async def hides_more(frame, action: dict, company: str) -> bool:
    """Whether the page shows more at this box than the name it gives to a reader."""
    beside = await frame.evaluate(_BESIDE, action["node"])
    after = _normal(beside["after"])
    return bool(
        any(re.search(r"\w", text) and not notice_only(text, company)
            for text in beside["labels"])
        or OPT_IN_WORDS.search(after) or _MORE_ASKED.search(after) or _MORE_BESIDE.search(after)
    )


def required_terms(action: dict, company: str) -> str | None:
    """The words of a required box that only accepts the notice or terms, else None."""
    around = action.get("full_nearby") or action.get("nearby", "")
    if (
        _box(action) and action.get("required") and notice_only(_words(action), company)
        and not OPT_IN_WORDS.search(_words(action))
        # What stands around the box may ask for more than its label says.
        and not OPT_IN_WORDS.search(around) and not _MORE_ASKED.search(_normal(around))
    ):
        return _words(action)
    return None


def optional_offer(action: dict) -> str | None:
    """The words of an optional box for news or a talent pool: it stays empty."""
    if _box(action) and not action.get("required") and OPT_IN_WORDS.search(_words(action)) and (
        owner_only(_words(action)) != "sensitive"
    ):
        return _words(action)
    return None


# ── What sending itself accepts ───────────────────────────────────────────────

_BY_SENDING = re.compile(
    r"\b(?:submission|l'envoi|absenden|by\s+(?:\w+\s+){0,2}(?:submitting|sending|applying|clicking|pressing|continuing|proceeding|"
    r"completing|providing|using|selecting|tapping)|"
    r"(?:when|if|once|before)\s+you\s+(?:submit|send|apply|click|press)|"
    r"(?:submitting|sending|clicking|pressing|applying)\s+(?:\w+\s+){0,5}(?:means|constitutes|implies|"
    r"confirms|indicates)|"
    r"en\s+(?:envoyant|soumettant|postulant|validant|cliquant|transmettant|deposant|appuyant|continuant)|"
    r"(?:mit|durch)\s+(?:\w+\s+){0,4}(?:absend\w*|send\w*|klick\w*|abschick\w*|einreich\w*|anklick\w*|"
    r"ubermitt\w*|bewerbung|bestatig\w*))\b"
)
_YOU_AGREE = re.compile(
    r"\b(?:you|vous)\s+(?:\w+\s+){0,3}(?:agree|accept|consent|acknowledge|authori[sz]e|certify|declare|"
    r"acceptez|consentez|autorisez|reconnaissez|certifiez|declarez|attestez)\b|"
    r"\b(?:akzeptieren|stimmen|willigen|erklaren|bestatigen)\s+sie\b"
)


# "By sending you ..." is an agreement whatever follows. "When you apply, we ..." is mostly not.
_BY_DOING = re.compile(
    r"\bby\s+(?:\w+\s+){0,2}(?:submitting|sending|applying|clicking|pressing|continuing|"
    r"proceeding|completing)\b|"
    r"\ben\s+(?:envoyant|soumettant|postulant|validant|cliquant|transmettant|deposant|appuyant|"
    r"continuant)\b|"
    r"\b(?:mit|durch)\s+(?:\w+\s+){0,4}(?:absend|send|klick|abschick|einreich|anklick|ubermitt)\w*|"
    r"\b(?:application|submission|candidature|bewerbung|envoi|absenden)\b(?:\s+[\w']+){0,6}?\s+"
    r"(?:constitutes?|means|implies|vaut|emporte|implique|gilt)\b"
)
_I_DECLARE = re.compile(
    r"\b(?:i|we|je|nous|ich|wir)\s+(?:(?!am\b)\w+\s+)?" + _AGREES + r"\w*|"
    r"\bj'\s*(?:accepte|atteste|autorise|ai\s+lu)\b|\bi\s+have\s+read\b|"
    r"\bje\s+(?:consens|soussigne)|\bsur\s+l'honneur\b|\bexactitude\b|\bwahrheitsgemass|"
    r"\b(?:true|accurate|correct)\s*(?:,|and)\s*(?:true|complete|accurate|correct)\b"
)


def _sentences(text: str) -> list[str]:
    return [part.strip() for part in re.split(r"[.!?;]", _normal(text)) if part.strip()]


def _agreement(sentence: str) -> bool:
    if _COOKIE.search(sentence) and not _MORE_THAN_COOKIES.search(sentence):
        return False
    if _BY_DOING.search(sentence) or _I_DECLARE.search(sentence):
        return True
    return bool(_YOU_AGREE.search(sentence) or _BY_SENDING.search(sentence) and (
        re.search(_AGREES, sentence) or _LEGAL.search(sentence)
        or OPT_IN_WORDS.search(sentence)))


# A sentence that runs on over the next line, as a link in a block of its own makes it do.
_RUNS_ON = re.compile(
    r"(?<=[,:(])\s*\n\s*|\s*\n\s*(?=[^\W\d_A-ZÀ-ÖØ-Þ]|[,(])|"
    r"(?<=\b(?:to|of|by)\b)\s*\n\s*|(?<=\b(?:and|our|the|les|nos|und|die|der|des)\b)\s*\n\s*"
)


def _lines(text: str) -> list[str]:
    return [" ".join(line.split()) for line in _RUNS_ON.sub(" ", text).splitlines()]


def accepted_by_sending(texts: list[str], boxes: list[str] | tuple = ()) -> list[str]:
    """The sentences of a page that make sending the form an agreement, or declare something.

    *boxes*: the words of the boxes already dealt with. They stand on the page as well.
    """
    # Only as a text of their own: "... and marketing" after them is another agreement.
    known = [re.compile(re.escape(" ".join(box.split())) + r"(?=\s*(?:$|[.;!?*A-ZÀ-ÖØ-Þ]))")
             for box in boxes if box.strip()]
    found: list[str] = []
    for text in texts:
        for line in _lines(text):
            for box in known:
                line = box.sub(". ", line)
            found += [s for s in _sentences(line) if _agreement(s) and s not in found]
    return found


def conditions(texts: list[str]) -> list[str]:
    """The lines of a step that say something about sending, as they stand there."""
    return [line for text in texts for line in _lines(text) if accepted_by_sending([line])]


# ── What the page shows ───────────────────────────────────────────────────────

# All the words of a frame, not only those on the screen, and the values nobody was shown: a
# date or a slider, which the page reader does not list, and a ticked box that it did not find.
READ_PAGE = r"""() => {
    const c = window.__jobpilotHarness, words = [], values = [];
    const listed = e => {
        if (!c) return true;
        const at = c.anchor(e);
        if (c.visible(at) && at.getBoundingClientRect().width > 2) return true;
        const around = e.closest(
            '[role=checkbox],[role=radio],[role=switch],[role=option],button,label');
        return !!around && c.visible(around);
    };
    const named = e => [...(e.labels || [])].map(l => l.innerText.trim()).join(' ') ||
        e.ariaLabel || e.name || e.id || 'a hidden choice';
    const read = root => {
        for (const e of root.querySelectorAll('*')) {
            if (e.shadowRoot) {
                for (const n of e.shadowRoot.childNodes)
                    words.push(n.nodeType === 3 ? n.data :
                        n.nodeType === 1 && n.checkVisibility() ? n.innerText || '' : '');
                read(e.shadowRoot);
            }
            if (e.tagName === 'INPUT' && !e.matches(':disabled')) {
                if (['checkbox', 'radio'].includes(e.type) ? e.checked && !listed(e) :
                    e.value && ['date', 'month', 'week', 'time', 'datetime-local', 'range']
                        .includes(e.type) && e.checkVisibility()) values.push(named(e));
            }
            if (!e.checkVisibility()) continue;
            if (e.title) words.push(e.title);
            if (e.tagName === 'DETAILS' && !e.open) words.push(e.textContent);
            for (const side of ['::before', '::after']) {
                const text = getComputedStyle(e, side).content;
                if (/^".*\w{3}/.test(text)) words.push(text.slice(1, -1));
            }
        }
    };
    if (document.body) { words.push(document.body.innerText); read(document.body); }
    return {words: words.join('\n'), values};
}"""


async def read_page(page) -> tuple[list[str], list[str]]:
    """The words of every frame, and the names of the values nobody was shown."""
    frames = [await frame.evaluate(READ_PAGE) for frame in page.frames]
    return [f["words"] for f in frames], [name for f in frames for name in f["values"]]


# ── The button ────────────────────────────────────────────────────────────────

# A button that also joins, accepts or saves something has another word.
_BUTTON = frozenset(
    """
    submit send apply application applications my your the this now form job position role to for
    online here complete completed and
    envoyer envoie soumettre postuler postulez je postule candidature ma mon votre la le cette ce a
    offre poste maintenant transmettre deposer formulaire en ligne
    absenden abschicken einreichen senden bewerben bewerbung jetzt meine ihre die das formular
    hier auf diese stelle
    """.split()
)


def only_sends(label: str) -> bool:
    words = re.findall(r"\w+", _normal(label))
    return bool(words) and all(word in _BUTTON for word in words)


# ── Where an answer comes from ────────────────────────────────────────────────

# "us" is missing on purpose: it can be a country.
_FILLER = frozenset(
    """
    the a an of to in for is are do does did you your yours have has what which please my i we our
    at on by with be this that and or enter select choose indicate give tell
    votre vos quel quelle quels quelles est es sont le la les l un une de des du d a au aux en vous
    avez etes veuillez indiquer saisir et ou pour
    ihr ihre ihren ihrer sie der die das den dem ein eine ist sind haben hat bitte wie welche
    welcher welches und oder fur zu im mit
    """.split()
)
_YES = {"yes", "oui", "ja"}
_NO = {"no", "non", "nein"}


# The mark of a required field. "Visa required?" is a question of its own.
_MARK = re.compile(
    r"\(\s*(?:required|mandatory|optional|obligatoire|requis|optionnel|facultatif|erforderlich|"
    r"pflichtfeld)\s*\)|(?<=\*)\s*(?:required|obligatoire|requis|erforderlich|pflichtfeld)\s*$"
)


def _content(text: str) -> frozenset[str]:
    """The words that carry the meaning. "Not", "without" and "current" stay, and so does C++."""
    words = re.findall(r"[^\W_][^\W_+#]*[+#]*", _MARK.sub(" ", _normal(text)))
    return frozenset(
        word.removesuffix("s") if len(word) > 3 else word for word in words if word not in _FILLER
    )


def _truth(text: str) -> bool | None:
    word = _normal(text).strip(" .!")
    return True if word in _YES else False if word in _NO else None


def proven(question: str, value: str, fact: Fact) -> bool:
    """Whether a fact gives this very answer to this very question, without any judgement.

    The form model matched them. Here its choice counts only when the words agree as well: the
    value is the value of the fact, and the question names the same thing, no more and no less.
    """
    if plain_identity(question, fact):
        return _normal(value) == _normal(fact.value)
    asked, known = _content(question), _content(fact.meaning)
    if not asked or asked != known:
        return False
    said, stored = _truth(value), _truth(fact.value)
    if said is not None or stored is not None:
        return said == stored
    return match_option([value], fact.value) == 0


def unproven(result, facts) -> list[str]:
    """The questions whose answer the owner has not given in these words."""
    by_id = {fact.id: fact for fact in facts}
    found = []
    for entry in result.answers_used:
        if not entry.get("new") or entry.get("fact_id") is None:
            continue  # approved before, or a text: that has its own permission
        fact = by_id.get(entry["fact_id"])
        if fact is None or not proven(entry["question"], entry["value"], fact):
            found.append(entry["question"])
    for said in result.site_filled:
        # "Label: value", as the page came. A country chosen by the site is an answer too.
        if not any(
            said.casefold().endswith(f": {fact.value}".casefold())
            and proven(said[: -len(fact.value) - 2], fact.value, fact) for fact in facts
        ):
            found.append(said.rsplit(": ", 1)[0])
    return list(dict.fromkeys(found))


def written(result) -> list[str]:
    return [entry["question"] for entry in result.answers_used if entry.get("fact_id") is None]


__all__ = ["accepted_by_sending", "conditions", "hides_more", "notice_only", "only_sends",
           "optional_offer", "proven", "read_page", "required_terms", "unproven", "written"]
