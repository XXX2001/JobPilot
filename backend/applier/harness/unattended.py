"""What autopilot may accept, leave out and send without the owner.

A form that waits for the owner without need is accepted; one that is sent without him is not.
So any word of the page about money, news, sharing, checks or agreement holds the form, unless it
belongs to a required notice that he allowed.
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
import weakref
from collections import Counter
from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, cast
from urllib.parse import parse_qs, unquote, urlsplit

import phonenumbers
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Frame, Page
from tld import get_fld

from backend.applier import site_policy
from backend.applier.site_policy import own_page, unwrap_linkedin_redirect

from .account_flow import OPT_IN_WORDS
from .controls import _HOLDS_NONE
from .execute import worked_outside
from .form_model import (
    _AGREES,
    _FOUND_JOB,
    _LEGAL,
    _YES_NO,
    Fact,
    _normal,
    _owner_control,
    _question,
    declines_disclosure,
    owner_only,
    plain_identity,
    statement,
    ticks_all,
    withholds,
)
from .page_types import Control, Link
from .phone import abroad, under_code
from .snapshot import match_option

if TYPE_CHECKING:
    from .outcome import Answer, HarnessResult, Titles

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
# The same notice in the words of a small form: "I agree that my data is used by the company
# to process my application". The whole sentence must be this one: the applicant's own data,
# used or processed, by nobody or by the employer, for this one application, and then the end.
# No word of it is free elsewhere, so nothing can be joined to it: another purpose, another
# party, a duration.
_DATA_EN = r"my (?:personal )?data"
_DATA_FR = r"mes donnees(?: personnelles| a caractere personnel)?"
_DATA_DE = r"(?:meine|meiner) (?:personenbezogenen? )?daten"
_FOR_EN = (
    r"(?:to process|in order to process|for|for the processing of|for the purposes? of|"
    r"for the purposes? of processing|in the context of) (?:my|this|the) (?:job )?application"
)
_FOR_FR = (
    r"(?:pour traiter|afin de traiter|pour le traitement de|dans le cadre de|aux fins de|"
    r"aux fins du traitement de|pour) (?:ma|cette|la) candidature"
)
_FOR_DE = (
    r"(?:zur bearbeitung|fur die bearbeitung|zum zwecke? der bearbeitung|fur|im rahmen) "
    r"(?:meiner|dieser|der|meine|diese|die) bewerbung"
)


def _for_application(company: str) -> re.Pattern[str]:
    name = rf"|{re.escape(company)}" if company else ""
    en = rf"(?:the company|the employer{name})"
    fr = rf"(?:l'entreprise|la societe|l'employeur{name})"
    de = rf"(?:das unternehmen|den arbeitgeber{name})"
    forms = (
        # English
        rf"i (?:hereby )?(?:agree|accept|consent|acknowledge|understand)(?: that| to)? "
        rf"(?:{_DATA_EN} (?:is|are|will be|may be|can be|being) (?:used|processed)(?: by {en})?"
        rf"|{en} (?:uses|processes|will use|will process|may use|may process) {_DATA_EN}"
        rf"|the (?:use|processing) of {_DATA_EN}(?: by {en})?) {_FOR_EN}",
        # French
        rf"(?:j'accepte|j'autorise|je consens a ce) que "
        rf"(?:{_DATA_FR} soient (?:utilisees|traitees)(?: par {fr})?"
        rf"|{fr} (?:utilise|traite) {_DATA_FR}) {_FOR_FR}",
        rf"(?:(?:j'accepte|j'autorise) (?:l'utilisation|le traitement)"
        rf"|je consens (?:a l'utilisation|au traitement)) de {_DATA_FR}"
        rf"(?: par {fr})? {_FOR_FR}",
        rf"j'autorise {fr} a (?:utiliser|traiter) {_DATA_FR} {_FOR_FR}",
        # German
        rf"(?:ich bin (?:damit )?einverstanden|ich stimme zu|ich willige ein),? dass {_DATA_DE}"
        rf"(?: (?:durch {de}|vom unternehmen|vom arbeitgeber))? {_FOR_DE} "
        rf"(?:verwendet|verarbeitet|genutzt) werden",
        rf"ich bin mit der (?:verarbeitung|verwendung|nutzung) {_DATA_DE}"
        rf"(?: durch {de})? {_FOR_DE} einverstanden",
        rf"ich stimme der (?:verarbeitung|verwendung|nutzung) {_DATA_DE}"
        rf"(?: durch {de})? {_FOR_DE} zu",
    )
    return re.compile(rf"\W*(?:{'|'.join(forms)})\W*")


_ACCEPTS = re.compile(
    r"\b(?:agree|accept|acknowledge|consent|understand|understood|read|reviewed|"
    r"accepte|accepter|acceptez|consens|consentez|reconnais|reconnaissez|lu|connaissance|autorise|"
    r"akzeptiere|akzeptieren|stimme|stimmen|gelesen|kenntnis|einverstanden|willige)\b"
)
# "I confirm the personal data in this application" is a declaration: the notice must be about
# what is done with the data.
_OWN_DATA = re.compile(
    r"\bpersonal data\b|\bdonnees (?:a caractere )?personnel(?:les)?\b|"
    r"\bpersonenbezogene\w*\s+daten\b"
)
_HANDLING = re.compile(
    r"\b(?:process(?:ing|ed)?|collection|use|protection|privacy|policy|policies|notices?|terms|"
    r"gdpr|traitement|traite\w*|utilisation|politiques?|confidentialite|rgpd|charte|mentions|"
    r"verarbeit\w*|datenschutz\w*|dsgvo|agb|nutzungsbedingungen)\b"
)
# Every other word stops it: "share", "partners", "years", "true" and "not" ask for more, or for
# something else, than the notice of this application.
_WORDS = frozenset(
    """
    i we you have has been be is are am the a an and or to of in with for by on at as this these
    that it its our your my their under read reviewed agree agreed accept accepted
    acknowledge consent understand understood confirm give hereby privacy policy policies notice
    notices content contents part terms conditions use service services general data personal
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
    postulant validant cliquant transmettant deposant bouton formulaire cochant case ci dessous ich wir sie haben habe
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
# The same acceptance as a question. Its words are free only in these forms: "accord de
# confidentialité" is a contract, and "do you" or "sind Sie" before anything else asks a fact.
_ASKS = (
    (re.compile(r"\betes[- ]vous d'accord avec\b"), "vous acceptez"),
    (re.compile(r"\bdo you (?=(?:agree|accept|consent)\b)"), "you "),
    (re.compile(r"\bsind sie (?=.*\beinverstanden\b)"), "sie "),
)


# What a notice is called, right before "of NAME" and right after "NAME" or "NAME's".
_NOUN_BEFORE = (
    r"(?:terms(?:\s+and\s+conditions)?(?:\s+of\s+(?:use|service))?|conditions(?:\s+of\s+use)?|"
    r"polic(?:y|ies)|notices?|statement|cgu|conditions\s+g[ée]n[ée]rales(?:\s+d['’]utilisation)?|"
    r"conditions\s+d['’]utilisation|confidentialit[ée]|protection\s+des\s+donn[ée]es|"
    r"mentions\s+l[ée]gales|charte|agb|nutzungsbedingungen|gesch[äa]ftsbedingungen|"
    r"datenschutz\w*)"
)
_NOUN_AFTER = (
    r"(?:terms|conditions|(?:privacy|data\s+protection)\s+(?:policy|notice|statement)|cgu|agb|"
    r"nutzungsbedingungen|datenschutz\w*)\b"
)


def _named(text: str, names: Iterable[str]) -> str:
    """The text without the *names*, where each says whose notice it is.

    "the Terms of NAME", "les CGU de NAME", "d'NAME", "die AGB von NAME", "NAME's Terms" and
    "the NAME Terms", with a capital letter. Anywhere else the word may be what is asked, or
    who else receives the data: "the Sale of my data", "data used by NAME", "the purposes of
    NAME", "NAME's services".
    """
    for name in names:
        word = re.escape(name)
        text = re.sub(
            rf"(?<![\w.@/-])(?:({_NOUN_BEFORE}\s+(?:(?:of|de|du|von)\s+|d['’]))({word})"
            rf"(?![\w@/-]|\.\w)(?=(?:\s+(\S))?)|({word})(?:['’]s)?(?=[\s-]+{_NOUN_AFTER}))",
            # "Example Hiring" after "of" is another name, or another matter.
            lambda found: (found.group(1) or "") + " "
            if (found.group(2) or found.group(4))[0].isupper()
            and not (found.group(3) or "").isupper() else found.group(),
            text, flags=re.IGNORECASE)
    return text


def notice_only(text: str, company: str = "", names: Sequence[str] = ()) -> bool:
    """Whether a text does nothing but accept a privacy notice or terms.

    *names*: who runs the pages that the text links to. The notice or terms are theirs, so their
    name may stand in it like the employer's.
    """
    text = _normal(_named(text, names))
    name = _normal(company).strip()
    if _for_application(name).fullmatch(text):
        return owner_only(text) != "sensitive"
    if name:
        text = re.sub(rf"(?<!\w){re.escape(name)}(?!\w)", " ", text)
    for form, plain in _ASKS:
        text = form.sub(plain, text)
    text = _PHRASES.sub("privacy", _JOB_APPLICANT.sub("", text))
    words = re.findall(r"\w+", text)
    return bool(
        _NOTICE.search(text) and _ACCEPTS.search(text)
        and (not _OWN_DATA.search(text) or _HANDLING.search(text))
        and all(word in _WORDS or _COMPOUND.fullmatch(word) for word in words)
        and owner_only(text) != "sensitive"
    )


# A heading names a matter. With one of these words it would carry on into the box under it.
_CARRIES_ON = frozenset("et and und ou or oder pour for fur par by durch avec with mit".split())


def _plain_heading(text: str) -> bool:
    """A heading over a box that says nothing of its own: "Data protection"."""
    words = re.findall(r"\w+", _normal(text))
    return bool(words) and all(word in _WORDS and word not in _CARRIES_ON for word in words)


def _words(action: Control) -> str:
    label = action.get("full_label") or action.get("label", "")
    question = _question(action)
    return " ".join(part for part in (question, label) if part).strip()


def _box(action: Control, roles: frozenset[str] = frozenset({"checkbox", "switch"})) -> bool:
    """A box of its own, not yet ticked, that does nothing else."""
    return (
        action.get("kind") == "click" and action.get("role") in roles
        and action.get("checked") == "false" and not action.get("submits")
        and (action.get("group_size") == 1 or statement(action)) and not ticks_all(action)
        and _owner_control(action) == "consent"
    )


# The one answer of a question that asks for an acceptance: a plain yes in the three languages
# of the forms, or the acceptance in the first person. "OK", "Accept all" and "I confirm" are
# not in it: they are said of cookies, of several boxes and of facts.
_AFFIRMS = re.compile(r"\W*(?:oui|yes|ja|j'accepte|i agree|ich stimme zu)\W*")


def only_affirms(text: str) -> bool:
    """Whether a text says "I accept" and not what."""
    return bool(_AFFIRMS.fullmatch(_normal(text)))


def _only_yes(action: Control) -> bool:
    """A question with one answer, a plain yes: a box whose words are the question."""
    label = action.get("full_label") or action.get("label", "")
    return (
        _box(action, frozenset({"radio", "checkbox", "switch"}))
        and action.get("group_size") == 1 and bool(_question(action))
        and bool(_AFFIRMS.fullmatch(_normal(label)))
    )


# ── The pages that the words of a box link to ─────────────────────────────────

_ADDRESS = re.compile(r"\bhttps?://[^\s<>\"']+")


def _target(href: str) -> str:
    """Where a link leads, without what follows the path. LinkedIn wraps the links that leave it."""
    try:
        url = urlsplit(href)
        host = (url.hostname or "").lower()
        if (host == "linkedin.com" or host.endswith(".linkedin.com")) and re.fullmatch(
                r"/(?:safety/go|redir/redirect)/?", url.path):
            if len(parse_qs(url.query).get("url") or ()) != 1:
                return ""  # Nobody can say which of two targets the wrapper follows.
            url = urlsplit(unwrap_linkedin_redirect(href) or href)
        if url.scheme not in {"http", "https"} or not url.hostname:
            return ""
        # A parameter of the path (";jsessionid=…") belongs to the visit, like the query.
        return f"{url.scheme}://{url.hostname.lower()}{url.path.split(';', 1)[0]}"[:200]
    except ValueError:
        return ""


def _site(address: str) -> str:
    return get_fld(address, fail_silently=True) or ""


_MAX_LINKS = 20  # the page reader lists one more, so that a longer list is seen


def _links(action: Control) -> list[tuple[str, str]]:
    """(the words of a link, where it leads) for each link in the words of a box."""
    return list(dict.fromkeys(
        (" ".join(link.get("text", "").split()), _target(link.get("href", "")))
        for link in action.get("links") or ()
    ))


# Beside "terms", these say what the terms are about, or deny: they are not who wrote them.
_NOT_A_NAME = frozenset(
    """
    employment work working job hire hiring engagement contract sale sales business trade
    payment reference appointment placement internship arbitration assignment exclusivity
    representation offer probation salary bonus referral special additional commercial loan
    freelance overtime noncompete future other all any group clients not never without
    emploi embauche travail contrat vente paiement stage mission pas sans
    arbeit vertrag verkauf anstellung zahlung probezeit zusatz praktikum kunden konzern nicht
    kein keine ohne
    """.split()
)


def linked_names(action: Control) -> tuple[str, ...]:
    """Who runs the pages that the words of a box link to: "example" for app.example.com.

    The address says it, not the page: a name that no link leads to stays a word like any other.
    A name that a word list of this module knows is a word, not a name: "partners", "sale".
    """
    if len(action.get("links") or ()) > _MAX_LINKS:
        return ()
    names = (_site(target).split(".", 1)[0] for _, target in _links(action))
    return tuple(dict.fromkeys(
        name for name in names
        if name and name not in _WORDS and name not in _NOT_A_NAME and name not in _YES_NO
        and not (OPT_IN_WORDS.search(name) or _MORE_ASKED.search(name)
                 or _MORE_BESIDE.search(name) or owner_only(name) or _says_more(name))
    ))


# What the name of a link for a reader, or its tooltip, may say besides the words of the notice.
_OPENS = frozenset(
    """
    open opens opening link external view see pdf new window tab
    ouvrir ouvre ouverture s lien externe voir consulter lire nouvelle nouvel fenetre onglet
    offnen offnet geoffnet wird sich externer ansehen neuen neuem neues einem fenster
    """.split()
)


def _link_says_more(link: Link, company: str = "", names: Sequence[str] = ()) -> bool:
    """Whether a link tells a reader more than the words it shows and its own address.

    Its name for a reader, its tooltip and its description stand in no label. Each may hold
    the address of the page it leads to, the words the link shows, the words of a notice and
    what is said of a link that opens ("Open https://…", "opens in a new window").
    """
    shown = set(re.findall(r"\w+", _normal(link.get("text", ""))))
    site = _site(_target(link.get("href", "")))
    for said in link.get("said") or ():
        if any(not site or _site(address) != site for address in _ADDRESS.findall(said)):
            return True  # It names another place than the one it leads to.
        text = _normal(_named(_ADDRESS.sub(" ", said), names))
        if name := _normal(company).strip():
            text = re.sub(rf"(?<!\w){re.escape(name)}(?!\w)", " ", text)
        if not all(word in shown or word in _WORDS or word in _OPENS or _COMPOUND.fullmatch(word)
                   for word in re.findall(r"\w+", text)):
            return True
    return False


def _two_places(action: Control) -> bool:
    """Whether the same words of a link lead to two sites: one is shown, the other is read."""
    sites: dict[str, set[str]] = {}
    for text, target in _links(action):
        if text:
            sites.setdefault(text, set()).add(_site(target))
    return any(len(found) > 1 for found in sites.values())


def _unshown(action: Control) -> bool:
    """Whether a link shows words that the words of the box do not hold."""
    def bare(text: str):
        return re.sub(r"\s+", "", _normal(text))

    words = bare(_words(action))
    return any(bare(text) not in words for text, _ in _links(action))


def kept_words(action: Control, words: str) -> str:
    """The words of an accepted box with the pages they link to, as the application keeps them."""
    links = [f"{text}: {target}" if text else target for text, target in _links(action) if target]
    return f"{words} ({', '.join(dict.fromkeys(links))})" if links else words


def page_texts(action: Control) -> list[str]:
    """The texts of a box as they stand on the page: its words, its question alone, and its
    statement alone when it stands under a heading.

    For the one answer of a question, the pair "question, new line, answer" instead: a page
    may show "I agree" on a line of its own under the question, and "I agree" anywhere else
    is another agreement.
    """
    label = action.get("full_label") or action.get("label", "")
    question = _question(action)
    alone = f"{question}\n{label}" if _only_yes(action) else label if question else ""
    return [text for text in dict.fromkeys((_words(action), question, alone)) if text.strip()]


# Beside a box, these say that it asks for more than a notice.
_MORE_BESIDE = re.compile(
    r"\b(?:shar(?:e|es|ing)|partners?|third part\w*|transfer\w*|also|includ\w*|contact(?:ed)?|"
    r"partag\w*|partenaires?|tiers|transmi\w*|egalement|inclu\w*|contacte\w*|"
    r"weitergabe|weitergegeben|partnern?|dritten?|ubermittl\w*|ebenfalls|auch|kontaktier\w*)\b"
)
# The visible labels, the text of the smallest box around, and what comes right after it.
# For the one "yes" of a question (*yes*), the box is its group. Its words are then also those
# of the title before the group, of what names and describes the answer, their tooltips and
# what a style sheet draws there; and the next control after the group may be another answer.
_BESIDE = """([node, yes]) => {
    const e = window.__jobpilotHarness.nodes.get(node), field = 'input,select,textarea,button';
    const control = field + ',[role=button],[role=radio],[role=checkbox],[role=switch],' +
        '[role=option],[role=listbox],[role=combobox],[contenteditable]';
    const root = e.getRootNode(), byId = id => id && root.getElementById ?
        root.getElementById(id) : null;
    const refs = (n, attr) => (n.getAttribute(attr) || '').split(/\\s+/).map(byId).filter(Boolean);
    const holds = n => n.nodeType === 1 && (n.matches(field) || n.querySelector(field));
    const labels = [...(e.labels || [])].map(l => l.innerText);
    const group = yes ? e.closest('fieldset,[role=group],[role=radiogroup]') : null;
    let box = group || e.closest('label') || e;
    while (!group && box.parentElement && box.parentElement !== document.body &&
           [...box.parentElement.querySelectorAll(field)].every(f => f === e || e.contains(f)))
        box = box.parentElement;
    // What comes right after: up to the next field, and for a group also after each box
    // around it that holds no other field.
    const after = [];
    for (let level = box; ; level = level.parentElement) {
        for (let n = level.nextSibling; n && !holds(n); n = n.nextSibling)
            after.push(n.nodeType === 3 ? n.data : n.innerText || '');
        const up = level.parentElement;
        if (!group || !up || up === document.body ||
            ![...up.querySelectorAll(field)].every(f => box.contains(f))) break;
    }
    const titles = [e, ...(e.labels || [])].map(l => l.title || '');
    const shown = [...labels, ...titles, box.innerText || ''];
    if (!yes) return {labels: shown, after: after.join(' ')};
    const named = refs(e, 'aria-labelledby');
    let title = group && group.previousSibling;
    while (title && (title.nodeType === 8 || title.nodeType === 3 && !title.data.trim()))
        title = title.previousSibling;
    const heading = title && title.nodeType === 1 && !holds(title) ? title : null;
    const before = heading ? heading.innerText || '' :
        title && title.nodeType === 3 ? title.data : '';
    const parts = [box, ...named, ...refs(e, 'aria-describedby'), ...(e.labels || []), ...(heading ? [heading] : [])]
        .flatMap(n => [n, ...n.querySelectorAll('*')]);
    const drawn = parts.flatMap(n => ['::before', '::after'].map(
        side => getComputedStyle(n, side).content))
        .filter(text => !['none', 'normal'].includes(text) && /\\p{L}{2}|[0-9€$£]/u.test(text));
    // A link is judged with its address: see the links of the action.
    const tips = parts.filter(n => !n.matches('a[href]')).flatMap(n => [
        n.title || '', n.getAttribute('aria-label') || '', n.getAttribute('aria-description') || '',
        n.getAttribute('alt') || '']);
    const described = refs(e, 'aria-describedby').map(n => n.textContent);
    const others = [...(group || box.parentElement || box).querySelectorAll(
        group ? control : 'input[type=radio],input[type=checkbox],[role=radio],[role=checkbox],' +
        '[role=switch]')].filter(c => c !== e && c.type !== 'hidden').length;
    const following = [...root.querySelectorAll(control)].find(c => c.type !== 'hidden' &&
        !box.contains(c) && (box.compareDocumentPosition(c) & Node.DOCUMENT_POSITION_FOLLOWING));
    let next = null;
    if (following) {
        const range = document.createRange();
        range.setStartAfter(box); range.setEndBefore(following);
        const said = n => [n.getAttribute('aria-label') || '', n.title || '', n.alt || '',
            ...refs(n, 'aria-labelledby').map(r => r.textContent)];
        let own = following.tagName === 'SELECT' ? [...following.options].map(o => o.label) :
            [following.innerText || '', ...[...(following.labels || [])].map(l => l.innerText),
             ...said(following), ...[...following.querySelectorAll('[aria-label],[title],[alt]')]
                .flatMap(said),
             ['button', 'submit', 'image'].includes(following.type) ? following.value || '' : ''];
        for (let p = following.parentElement, up = 0; p && up < 3 && !own.some(t => t.trim());
             p = p.parentElement, up++) own = [p.innerText || ''];
        next = {between: range.toString(), own, answer: following.matches(
            'input[type=radio],select,[role=radio],[role=option],[role=listbox],[role=combobox]')};
    }
    return {labels: [...shown, ...named.map(n => n.innerText || ''), ...tips, ...described,
                     ...drawn, before],
            after: after.join(' '), others, next};
}"""

# A line that says only that an answer is needed asks for nothing.
_NEEDED = re.compile(
    r"\W*(?:(?:this |ce )?(?:field |champ )?(?:is |est )?(?:required|mandatory|obligatoire|requis)|"
    r"pflichtfeld|erforderlich|please make a selection|veuillez effectuer une selection|"
    r"bitte treffen sie eine auswahl)\W*"
)
# After a lone "yes" with nothing between: a control that says no, or puts the answer off.
_DECLINES = re.compile(
    r"\b(?:no|non|nein|not|pas|nicht|kein\w*|refus\w*|declin\w*|disagree|ablehn\w*|lehne|skip|"
    r"ignor\w*|passer|later|plus tard|spater|uberspringen)\b"
)
_JOINS = frozenset({"ou", "or", "oder"})


async def hides_more(
    frame: Frame, action: Control, company: str, *, declare: bool = False, verified: bool = False
) -> bool:
    """Whether the page shows more at this box than the name it gives to a reader."""
    yes = _only_yes(action)
    beside = await frame.evaluate(_BESIDE, [action["node"], yes])
    after = _normal(beside["after"])
    names = linked_names(action)
    label = action.get("full_label") or action.get("label", "")

    def _clear(text: str):
        return notice_only(text, company, names) or (
            declare and declares_notice(text, company, names))

    def bare(text: str):
        return re.sub(r"[\s*]+", "", _normal(text))

    asked = bare(_question(action))

    def more(text: str):
        lines = [line for line in text.splitlines() if not _NEEDED.fullmatch(_normal(line))]
        text = "\n".join(lines)
        if not re.search(r"\w", text):
            return False
        if not yes:
            if _clear(text):
                return False
            # Under a heading that says nothing of its own ("Data protection"), the box may
            # be the whole notice. What comes after its words is never left out.
            at = next((n for n, line in enumerate(lines) if bare(line) == bare(label)), 0)
            return not (at and _plain_heading(" ".join(lines[:at]))
                        and _clear("\n".join(lines[at:])))
        # The plain yes stands beside its question, on a line of its own. Each other line is
        # judged without the question: its words would hide a declaration ("I confirm the
        # personal data in this application"). With the answer, a title may be the acceptance
        # itself ("Privacy policy", "I agree").
        rest = "\n".join(line for line in lines if bare(line) != asked
                         and not _AFFIRMS.fullmatch(_normal(line)))
        return bool(re.search(r"\w", rest)) and not any(
            _clear(words)
            for words in (rest, f"{_named(rest, names)} {label}"))

    following = beside.get("next") if yes else None
    if following and any(
            word not in _JOINS for word in re.findall(r"\w+", _normal(following["between"]))):
        following = None  # It has a question of its own.
    around = action.get("full_nearby") or action.get("nearby", "")
    held = bool(
        any(more(text) for text in beside["labels"])
        or OPT_IN_WORDS.search(after)
        or (_MORE_ASKED.search(after)
            and not (declare and declares_notice(after, company, names)))
        or _MORE_BESIDE.search(after)
        # A "yes" is the one answer only when nothing else can be chosen in its group, nothing
        # is said right after it, and no other answer follows it without a question of its own:
        # a choice of the same kind, or anything that says no.
        or yes and (
            beside["others"] or more(beside["after"])
            or following and (following["answer"] or any(
                _normal(text).strip(" .!*") in _YES_NO or _DECLINES.search(_normal(text))
                for text in following["own"]))
        )
    )
    # The model (the verifier) may authorize ticking a box the deterministic gate would hold,
    # but only when the block around it, stripped of the declaration and the affirmation, carries
    # nothing of money, opt-in, a data pool, a declaration of fact or an obligation. That floor
    # (`_residual_is_clean`) is deterministic and the model can never override it. `verified`
    # only ever turns a hold into a send, never the other way, and does nothing by default (the
    # deterministic pass passes verified=False, so behaviour there is unchanged).
    if held and verified and _residual_is_clean(
            beside, after, around, label, company, names, declare):
        return False
    return held


def _residual_is_clean(beside, after, around, label: str, company: str, names, declare):
    """Whether the block at a box is clean once the declaration and the affirmation are removed.

    The deterministic FLOOR under `hides_more`'s `verified` branch: the model may authorize a
    tick, but never past this. It strips, LINE BY LINE (never a multi-line blob, so a line beside
    the declaration cannot hide behind it), only the blank lines, the affirmation ("J'accepte")
    and the clean notice/declaration the owner allowed; every other line stays. A fee, a
    newsletter, a talent pool or "my answers are true" is not the declaration, so it survives and
    the module's own detectors (`_VOCABULARY`, `OPT_IN_WORDS`, and the money floor `_AMOUNT`/`_PART_OF`) catch it. These are
    the categories that must never slip through, whatever the model judges.
    """
    def clear(text: str):
        return notice_only(text, company, names) or (
            declare and declares_notice(text, company, names))

    kept: list[str] = []
    for text in (*beside["labels"], after, around):
        for line in (text or "").splitlines():
            plain = _normal(line)
            # A clean line is blank, the affirmation, the notice/declaration alone, or (as in
            # `more`) a title whose acceptance is the label. None of these can clear a line that
            # carries money/opt-in/fact/obligation words: `notice_only` whitelists every word and
            # `declares_notice` needs a declaration of a notice, so such a line always survives.
            if (not plain.strip() or bool(_AFFIRMS.fullmatch(plain.strip(" .!*")))
                    or clear(line) or clear(f"{_named(line, names)} {label}")):
                continue
            kept.append(plain)
    residual = "\n".join(kept)
    # The verifier floor is deliberately STRICTER than the module's send-gate money floor: it
    # holds on ANY currency amount (_AMOUNT: a symbol or ISO code with digits, which no spelled-
    # out money word covers, so _VOCABULARY misses it) or share of pay (_PART_OF), with NO
    # _SALARY carve-out. A salary figure in a consent box's own block is rare, and holding it
    # for the owner is the safe side; dropping the carve-out also closes a fee that hides behind
    # a salary token (a fee "taken from your salary", or a fee line sharing the block with a
    # salary line), which a per-sentence _SALARY exception would still leak.
    return not (_VOCABULARY.search(residual) or OPT_IN_WORDS.search(residual)
                or _PART_OF.search(residual) or _AMOUNT.search(residual))


# "I/you declare (having) read and accepted <notice>": the only thing declared is the reading
# and accepting of a privacy notice or terms, which is the same act as ticking the notice (seen
# live 2026-12-30: "Vous déclarez avoir lu et accepté l'avis de confidentialité"). A declaration
# of a FACT ("my answers are true", "I have no criminal record", a disability) is not this: its
# words are not a notice's, so it still waits for the owner.
_DECLARE = re.compile(
    r"\b(?:i|we|you)\s+(?:hereby\s+)?declare[ds]?\b|\bje\s+declare\b|"
    r"\bnous\s+declarons\b|\bvous\s+declare[rz]\b|\bich\s+erklare\b|"
    # "Vous attestez avoir pris connaissance des ... conditions de votre candidature" (live
    # 2027-01-02). Of a fact ("j'atteste être majeur") the words that follow still hold it.
    r"\bj'atteste\b|\bvous\s+attestez\b"
)
_HAVING = re.compile(
    r"\b(?:avoir|d'avoir|that\s+i\s+have|to\s+have|que\s+j'ai|dass\s+ich|i\s+have|you\s+have)\b"
)


def declares_notice(text: str, company: str = "", names: Sequence[str] = ()) -> bool:
    """Whether a text does nothing but declare, in the owner's name, having accepted a notice."""
    stripped = _normal(text)
    if not _DECLARE.search(stripped):
        return False
    stripped = _HAVING.sub(" ", _DECLARE.sub(" ", stripped))
    stripped = re.sub(r"\b(?:avis|hinweis)\b", "notice", stripped)
    stripped = re.sub(r"\bconnaissance des (?:donnees necessaires et )?conditions de "
                      r"(?:votre|ma|la|cette) candidature\b", "connaissance des conditions generales", stripped)
    return notice_only("i accept " + stripped, company, names)


def required_terms(
    action: Control, company: str, *, declare: bool = False, accept: bool = True
) -> str | None:
    """The words of a required box that only accepts the notice or terms, else None.

    A required question whose one answer is a plain yes is such a box: its words are the
    question. With two answers, or another one, it is a question for the owner.
    """
    around = action.get("full_nearby") or action.get("nearby", "")
    names = linked_names(action)
    judged = [_words(action)] if _box(action) else []
    if judged and _plain_heading(_question(action)):
        # Under a heading that says nothing of its own ("Data protection"), the box alone.
        judged.append(action.get("full_label") or action.get("label", ""))
    if _only_yes(action):
        # The question, or a title with the acceptance as its one answer. A name ends with
        # the question: the answer is no part of it.
        label = action.get("full_label") or action.get("label", "")
        judged = [_question(action), f"{_named(_question(action), names)} {label}"]
        for _, target in _links(action):
            path = re.sub(r"[\W_]+", " ", _normal(unquote(urlsplit(target).path)))
            if not target or OPT_IN_WORDS.search(path) or _COSTS.search(path):
                return None  # A link can contradict its title.

    def _ok(text: str) -> bool:
        return (accept and notice_only(text, company, names)) or (
            declare and declares_notice(text, company, names))

    # A bare "J'accepte" beside its statement (live 2026-12-30 and 2027-01-02 on
    # LinkedIn). What stands near may be about anything: it authorises only when the whole of it
    # is the declaration, and `hides_more` still judges all that the page shows at the box.
    beside = ""
    if not _only_yes(action) and only_affirms(action.get("full_label") or action.get("label", "")):
        if not _box(action) or _question(action) or not (declare and declares_notice(around, company, names)):
            return None
        # Without the heading above it: as the line stands on the page, so it is recognised there.
        spoken = around.split()
        beside = next((" ".join(spoken[at:]) for at in range(min(len(spoken), 8), -1, -1)
                       if (not at or _plain_heading(" ".join(spoken[:at])))
                       and declares_notice(" ".join(spoken[at:]), company, names)), "")
        judged = [beside]

    # The "declare" verb trips _MORE_ASKED on the statement; that is the accepted declaration.
    more_around = bool(_MORE_ASKED.search(_normal(around))) and not (
        declare and declares_notice(around, company, names))
    if (
        action.get("required")
        and any(_ok(text) for text in judged)
        and len(action.get("links") or ()) <= _MAX_LINKS
        and not _two_places(action) and not _unshown(action)
        and not any(_link_says_more(link, company, names) for link in action.get("links") or ())
        and not OPT_IN_WORDS.search(_words(action))
        # What stands around the box may ask for more than its label says.
        and not OPT_IN_WORDS.search(around) and not more_around
    ):
        return beside or _words(action)
    return None


# LinkedIn's box to follow the company's page.
_FOLLOW = re.compile(r"\W*(?:follow|suivre|.*\bfolgen)\b")


# An empty "I do not want the newsletter" orders it, and a label may say more than its offer.
_REFUSES = re.compile(
    r"\b(?:not|no|never|without|unless|except|opt(?:ing)?[ -]?out|unsubscri\w*|stop|refuse|object|"
    r"n|ne|pas|sans|sauf|jamais|refuse[rz]?|oppose|desabonn\w*|desinscri\w*|"
    r"nicht|keine?[nrms]?|nie|ohne|abmelden|abbestell\w*|widersprech\w*)\b|n't\b"
)
_EVERYONE = re.compile(
    r"\b(?:applicants?|apply|applying|candidats?|postul\w*|bewerber\w*|all|tous|toutes|alle)\b")
_FROM_PARTNERS = re.compile(
    r"\boffres (?:de (?:nos |vos )?)?partenaires\b|\boffers from (?:our )?partners\b|"
    r"\bpartner offers\b"
)


# The box says itself that it comes with the application: without it there is none.
_BY_APPLYING = re.compile(
    r"\b(?:by (?:applying|submitting|sending)|en (?:postulant|soumettant|envoyant|deposant|"
    r"validant)|mit (?:der |meiner |dem )?(?:bewerbung|absenden|einreichen))\b")
# These serve the site and not the application, whatever the box is called: never ticked.
_FOR_THE_SITE = re.compile(
    r"\bcookies?\b|\btraceurs?\b|\badvertis\w*|\bpublicit\w*|\bwerbung\b|\btracking\b|"
    r"\bouverture des e-?mails?\b|\bopen(?:ing|s)?\b.{0,20}\be-?mails?\b|"
    r"\b(?:stay|keep me|remain) (?:signed|logged) in\b|\bremember me\b|\brester connecte\w*|"
    r"\bse souvenir de moi\b|\bangemeldet bleiben\b|\bpreferred name\b|"
    r"\b(?:save|sauvegarder|enregistrer|ajouter) (?:this|the|cette|l') ?(?:job|offer|offre)\b")


def comes_with_applying(action: Control) -> bool:
    return bool(_BY_APPLYING.search(_normal(_words(action))))


def for_the_site(action: Control) -> bool:
    words = _words(action)
    return bool(_FOR_THE_SITE.search(_normal(words)) or OPT_IN_WORDS.search(words))


def withheld(entry: Answer) -> bool:
    """A private question that got the site's own "I prefer not to say"."""
    return (entry.get("fact_id") or "").startswith("withheld_") and (
        withholds(entry["value"]) or declines_disclosure(entry["question"], entry["value"]))


def _only_offers(words: str) -> bool:
    """Whether a label offers news, a talent pool or a page to follow, in one sentence, no more."""
    text = _normal(words)
    said = _sentences(_FROM_PARTNERS.sub(" ", text))
    return bool(
        (OPT_IN_WORDS.search(words) or _FOLLOW.match(text)) and len(said) <= 1
        and not _REFUSES.search(text) and not _EVERYONE.search(text)
        and not any(_COSTS.search(s) or _AMOUNT.search(s) for s in said)
        and owner_only(words) != "sensitive"
    )


def optional_offer(action: Control) -> str | None:
    """The words of an optional box for news, a talent pool or a page to follow: it stays empty."""
    words = _words(action)
    if _box(action) and not action.get("required") and _only_offers(words):
        return _words(action)
    return None


# What JobPilot unticks, it must be sure of. The box says that it adds something ...
_ADDS = re.compile(
    r"\W*(?:yes,? |oui,? |ja,? )?(?:please |i (?:would like|want|wish|agree) to |"
    r"je (?:souhaite|veux|desire|accepte de) |j'accepte de |ich mochte |bitte )?"
    r"(?:follow|subscribe|sign me up|send me|keep me (?:informed|updated|posted)|receive|"
    r"add me|join|notify me|e-?mail me|suivre|m'abonner|abonnez-moi|recevoir|"
    r"tenez-moi inform\w*|ajoutez-moi|rejoindre|inscrivez-moi)\b|"
    r".*\b(?:folgen|abonnieren|erhalten|beitreten)\W*$")
# ... and what it adds is news, alerts or a page to follow, not rules or an undertaking ...
_OFFERED = re.compile(
    r"\b(?:newsletters?|(?:job )?alerts?|alertes?|marketing|promotion\w*|offers?|offres?|news|"
    r"actualites?|company updates|page|stay up to date|rester inform\w*|"
    r"talent (?:pool|community|network)|vivier|similar jobs|emplois similaires|"
    r"angebote|neuigkeiten|stellenangebote|jobalarm|talentpool|unternehmensseite|auf dem "
    r"laufenden)\b")
# ... and not less of it, nor its end: unticking such a box enrols the owner ...
_LESS = re.compile(
    r"\b(?:opt (?:me |us )?out|turn(?:ing)? off|switch(?:ing)? off|exclude\w*|disabl\w+|paus\w+|"
    r"declin\w+|remov\w+|hid(?:e|ing)|deactivat\w+|mut(?:e|ing)|cancel\w*|block\w*|"
    r"fewer|less|only|limit\w*|reduc\w+|essential\w*|suppress\w*|"
    r"desactiv\w+|arret\w+|retir\w+|exclu\w+|masqu\w+|supprim\w+|annul\w+|bloqu\w+|"
    r"moins|seulement|uniquement|redui\w+|"
    r"deaktivier\w+|ausschlie\w+|pausier\w+|entfern\w+|ablehn\w+|verberg\w+|ausblend\w+|"
    r"stumm\w*|kundig\w+|sperr\w+|weniger|nur|reduzier\w+|einschrank\w+)\b")
# ... and not news of the application itself: the owner wants to hear of it.
_OWN_APPLICATION = re.compile(
    r"\b(?:my|this|your|the) (?:job )?application\b|\bapplication status\b|\bcandidacy\b|"
    r"\bfollow(?:s|ed|ing)?[ -]up\b|"
    r"\b(?:hiring|recruit\w+|selection|interview)\b|\binterviews?\b|"
    r"\b(?:ma|ta|votre|cette|la) candidature\b|\b(?:mon|votre|le) dossier\b|\bavancement\b|"
    r"\brecrutement\b|\bentretiens?\b|"
    r"\b(?:mein|ihr|dein|dies|di)e[rn]? bewerbung\b|\bbewerbungs\w+|\bvorstellungsgesprach\w*|"
    r"\beinstellungs\w+")


# ... and it says nothing else: every word of the box is one of these, or of the employer's
# name. "weekly instead of daily", "when the employer replies", "the offer letter" and "the
# instructions on this page" are words that are not here, and such a box is the owner's. One
# job and one offer are not here either ("news about this job", "your job offer", "l'offre"):
# they may be the job that the owner applies for and the offer that he is made. A job stands
# only as the kind of the alerts or openings that are sent (`_JOB_KIND`). News, updates and
# the employer are not here: "news from the employer" may be the answer to the application.
_OFFER_WORDS = frozenset("""
    yes please i would like want wish agree to follow subscribe sign me up send keep informed
    updated posted receive add join notify email emails e mail mails the a an our your their
    its this company companys newsletter newsletters jobs alert alerts
    marketing promotional promotions page pages on linkedin stay
    date with about for from and or of by in via talent pool community network similar new
    latest openings opportunities vacancies career careers events also at us them s
    oui je souhaite veux desire accepte de j suivre m abonner abonnez moi recevoir tenez
    informe informee ajoutez rejoindre inscrivez la le les l une un des du au aux lettre d
    information informations alerte alertes emplois
    entreprise societe par courriel et ou sur pour rester vivier talents notre nos votre vos
    leur leurs similaires
    ja ich mochte bitte den die das dem der des abonnieren erhalten folgen beitreten angebote
    stellenangebote jobalarm talentpool unternehmensseite auf laufenden bleiben
    und oder per zu von uber unternehmen unternehmens seite ahnliche
""".split())


_JOB_KIND = re.compile(
    r"\bjob (?=(?:alerts?|openings|opportunities|vacancies)\b)|"
    r"\boffres d ?' ?emplois?\b|(?<=\balerte )(?:d ?' ?)?emplois?\b|"
    r"(?<=\balertes )(?:d ?' ?)?emplois?\b")


def ticked_offer(action: Control, company: str = "") -> str | None:
    """The words of an optional box for news or a page to follow that came ticked.

    *company*: the employer. Its name may stand in the box ("Follow Example ...").
    """
    if action.get("checked") != "true":
        return None
    words = optional_offer(cast(Control, {**action, "checked": "false"}))
    text = _normal(words or "")
    known = _OFFER_WORDS | set(re.findall(r"[^\W\d_]+", _normal(company)))
    return words if words and _ADDS.match(text) and _OFFERED.search(text) and not (
        _LESS.search(text) or _OWN_APPLICATION.search(text) or re.search(r"\d", text)
    ) and all(word in known for word in re.findall(
        r"[^\W\d_]+", _JOB_KIND.sub("", text))) else None


def ticked_again(left: list[str], ticked: list[str]) -> list[str]:
    """The boxes that were left or made empty and that the page shows ticked."""
    def plain(words):  # the page reader and the page space a label in two ways: letters only
        return re.sub(r"[\W_]+", "", _normal(words))

    shown = [plain(label) for label in ticked if plain(label)]
    return [words for words in left if any(
        plain(words) == label or min(len(label), len(plain(words))) >= 5 and (
            label in plain(words) or plain(words) in label)
        for label in shown)]



# ── What sending itself accepts ───────────────────────────────────────────────

_BY_SENDING = re.compile(
    r"\b(?:submission|l'envoi|absenden|by\s+(?:\w+\s+){0,2}(?:submitting|sending|applying|"
    r"clicking|pressing|continuing|proceeding|"
    r"completing|providing|using|selecting|tapping)|"
    r"(?:when|if|once|before)\s+you\s+(?:submit|send|apply|click|press)|"
    r"(?:submitting|sending|clicking|pressing|applying)\s+(?:\w+\s+){0,5}(?:means|constitutes|"
    r"implies|"
    r"confirms|indicates)|"
    r"en\s+(?:envoyant|soumettant|postulant|validant|cliquant|transmettant|deposant|appuyant|"
    r"continuant)|"
    r"(?:mit|durch)\s+(?:\w+\s+){0,4}(?:absend\w*|send\w*|klick\w*|abschick\w*|einreich\w*|"
    r"anklick\w*|"
    r"ubermitt\w*|bewerbung|bestatig\w*))\b"
)
_YOU_AGREE = re.compile(
    r"\b(?:you|vous)\s+(?:\w+\s+){0,3}(?:agree|accept|consent|acknowledge|authori[sz]e|certify|"
    r"declare|"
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


def same_value(value: str, shown: str) -> bool:
    """Whether a field shows exactly what was typed. Only spaces and phone separators may differ."""
    from .controls import same_phone

    value, shown = " ".join(value.split()), " ".join(shown.split())
    number = r"\+?[\d\s()./-]+"
    return value == shown or bool(
        re.fullmatch(number, value) and re.fullmatch(number, shown)
        and (value.startswith(("+", "00")) or len(re.sub(r"\D", "", value)) >= 9)
        and same_phone(value, shown)
    )


def _sentences(text: str, measured: bool = False) -> list[str]:
    """The sentences of a line.

    *measured*: the line is of the own page of a job site that was read live. There a point
    between two digits is the point of a number ("1897.35 EUR"), seen in the pay of a job
    on the live page; on every other page it ends a sentence, as before.
    """
    ends = r"(?<!\d)\.|\.(?!\d)|[!?;]" if measured else r"[.!?;]"
    return [part.strip() for part in re.split(ends, _normal(text)) if part.strip()]


def _agreement(sentence: str) -> bool:
    if _BY_DOING.search(sentence) or _I_DECLARE.search(sentence):
        return True
    return bool(_YOU_AGREE.search(sentence) or _BY_SENDING.search(sentence) and (
        re.search(_AGREES, sentence) or _LEGAL.search(sentence)
        or OPT_IN_WORDS.search(sentence)))


# Single words, on purpose too many of them: the owner looks when one of them stands on the page.
# The first list is about money, sharing and checks: a box that only offers news has none of it.
_COSTS = re.compile(
    r"\b(?:"
    # money
    r"premium|paypal|financial\w*|trials?|renew\w*|commissions?|cotisations?|(?:per|every|"
    r"each) month|monthly|mensuel\w*|"
    r"monatlich\w*|\w*gebuhr\w*|\w*zahlung\w*|fees?|pay|pays|paid|paying|payments?|payable|"
    r"payers?|charge[ds]?|charging|bill(?:ed|ing)|"
    r"invoic\w*|prices?|pricing|costs?|purchas\w*|refund\w*|deposits?|debit\w*|credits?|"
    r"(?:bank|saved|payment|visa|your) cards?|due (?:today|now)|checkout|instal?lments?|"
    r"frais|payer|payez|payant\w*|paiements?|payees?|factur\w*|prelev\w*|cout\w*|tarif\w*|prix|"
    r"rembours\w*|cartes? (?:bancaires?|bleues?|de paiement)|euros?|"
    r"kosten\w*|gebuhr\w*|zahlung\w*|zahlbar|zahlen sie|bezahl\w*|kostenpflichtig\w*|preise?|"
    r"abgebucht|abbuch\w*|belast\w*|rechnung\w*|kreditkarte\w*|erstatt\w*|"
    # sharing
    r"recruiters|employers|recruteurs|employeurs|visible (?:to|par|for|fur)|publish\w*|publiee?s?|"
    r"distribut\w*|police|(?:other|autres|andere\w*) (?:companies|employers|recruiters|"
    r"entreprises|employeurs|"
    r"recruteurs|unternehmen|arbeitgeber)|diffus\w*|\w*weitergabe\w*|\w*weitergeb\w*|shar(?:e|es|"
    r"ed|ing)|partners?|partner\w*|third[ -]part\w*|agency|agencies|affiliat\w*|"
    r"subsidiar\w*|group companies|transfer\w*|forward(?:s|ed|ing)|disclos\w*|pass(?:es|"
    r"ed)? (?:\w+ )?on|"
    r"sells?|sold|brokers?|partag\w*|partenaires?|partenariat\w*|tiers|tierces?|filiales?|"
    r"transmis\w*|transmet(?:tons|trons|tra|tent)|communiquees?|communiques|cede\w*|"
    r"weitergabe|weitergeb\w*|weitergegeben|weitergeleitet|weiterleit\w*|geteilt|teilen|"
    r"dritte[nr]?|"
    r"ubermittelt|ubermitteln|ubermittlung|ubertrag\w*|tochtergesellschaft\w*|"
    # checks
    r"dbs|check (?:your|the|all)|\w*auskunft\w*|\w*uberpruf\w*|background|screening|screened|"
    r"vetting|criminal\w*|checks|(?:reference|identity|security|"
    r"credit|"
    r"employment) check|verif\w*|drug tests?|solvency|antecedents?|casier|solvabilite|enquetes?|"
    r"hintergrund\w*|uberpruf\w*|bonitat\w*|schufa|fuhrungszeugnis|"
    # authorisation
    r"procuration|\w*vollmacht\w*|authori[sz]\w*|permission|permit(?:s|ted|ting)?|allow (?:us|"
    r"the)|mandates?|on (?:your|"
    r"my) behalf|"
    r"in (?:your|my) name|power of attorney|autoris\w*|mandat\w*|en votre nom|ermachtig\w*|"
    r"bevollmacht\w*|genehmig\w*|in ihrem namen"
    r")\b"
)
_VOCABULARY = re.compile(
    _COSTS.pattern + r"|\b(?:"
    # subscription and news
    r"digests?|recommendations?|recommandations?|similar (?:jobs|roles)|\w*abo|passende jobs|"
    r"offres similaires|adher\w*|adhesion|sign up|\w*newsletter\w*|inscription a|"
    r"\w*mitgliedschaft\w*|subscri\w*|unsubscri\w*|"
    r"sign(?:s|ed|ing)? (?:\w+ )?up|enrol\w*|opt(?:s|ed|ing)?[ -]?(?:in|"
    r"out)|"
    r"memberships?|members?|mailing\w*|newsletters?|news|alerts?|updates|notif\w*|"
    r"follow (?:us|our)|keep (?:me|you) \w+|stay in touch|registers? you|abonn\w*|desabonn\w*|"
    r"inscri(?:t|te|ts|vons|vez)|alertes?|actualites|lettres? d'information|tenir informe\w*|"
    r"angemeldet|anmeldung|benachrichtig\w*|neuigkeiten|informiert|"
    # marketing
    r"marketing|promot\w*|advert\w*|sponsor\w*|offers|sms|whatsapp|prospect\w*|demarch\w*|"
    r"publicit\w*|promotion\w*|(?:nos|des|les|vos) offres|sollicit\w*|werbung|werbe\w*|angebote\w*|"
    # talent pool
    r"talents?|\w*pools?|communit\w*|communaute\w*|databases?|viviers?|cvtheque\w*|"
    r"future (?:roles|jobs|positions|opportunit\w*|openings|vacancies)|futur\w* (?:offres|"
    r"opportunites|postes)|"
    r"other (?:roles|jobs|positions|opportunit\w*|openings|vacancies)|autres (?:offres|postes|"
    r"opportunites)|"
    r"on file|retain\w*|retention|conserv\w*|talentnetzwerk\w*|bewerberdatenbank|aufbewahr\w*|"
    r"gespeichert|"
    # declaration
    r"correct|corrects|korrekt\w*|vollstandig|veracite|certification des|declar\w*|certif(?:y|"
    r"ies|ied|ying|ie|iez|ient|ier|iant)|attest\w*|affirm\w*|swear|warrant\w*|"
    r"guarantee\w*|truthful\w*|accurate|accuracy|true|confirm(?:s|ed|ing)?|perjury|signatures?|"
    r"signed|"
    r"garanti\w*|honneur|exactitude|exactes?|veridique\w*|sinceres?|confirme[rz]?|soussigne\w*|"
    r"erklar\w*|bestatig\w*|versicher\w*|wahrheit\w*|richtigkeit|unterschr\w*|"
    # agreement
    r"vouch|undertake\w*|legal contract|legally|give up|engagement du|agree\w*|accept\w*|"
    r"acknowledg\w*|consent\w*|approv\w*|waiv\w*|bound|binding|obligat(?:es?|"
    r"ed|ion|ions)|"
    r"subject to|understood|understand that|constitut\w*|accord|approuv\w*|engage[rz]?|renonc\w*|"
    r"reconnai\w*|obligations?|consens|akzept\w*|zustimm\w*|stimm(?:e|en|st|t)|einwillig\w*|"
    r"willig\w*|"
    r"einverstand\w*|vereinbar\w*|verzicht\w*|verpflicht\w*|verbindlich\w*"
    r")\b"
)
# An amount of money, but not a salary; and a part of what the owner will earn.
_AMOUNT = re.compile(
    r"(?:[€$£]|\b(?:eur|usd|gbp|chf))\s?\d|\d\s?(?:[€$£]|(?:eur|usd|gbp|chf|dollars?|pounds?)\b)"
)
_PART_OF = re.compile(
    r"(?:%|\bper ?cent|\bpour ?cent|\bprozent) (?:of|de|du|des|d'|ihre\w*|vo[nm])\b"
)
_SALARY = re.compile(r"\b(?:salar\w*|salaires?|remuneration|gehalt\w*|compensation|wages?)\b")
# The question whether somebody may work in a country.
_WORK_PERMIT = re.compile(
    r"\b(?:(?:legally )?authori[sz]ed to work|work authori[sz]ation|autorisee? a travailler|"
    r"autorisation de travail)\b"
)
# The site's own "Share" buttons: they post the job, and nothing of the applicant, where the
# visitor says. Only the bare button, and nothing else.
_THIS_JOB = r"(?: (?:this|cette|diese\w*) (?:job|offer|page|offre|stelle|seite))?"
_SHARE_BUTTON = re.compile(rf"\W*(?:share|partager|teilen){_THIS_JOB}\W*")
# Among the words of a page, also the button that names its network or e-mail.
_NETWORK = (
    r"x|twitter|facebook|linkedin|xing|viadeo|whatsapp|telegram|messenger|bluesky|mastodon|"
    r"threads|reddit|pinterest|e[- ]?mail|mail|courriel"
)
_SHARE_ON = re.compile(
    rf"\W*(?:(?:share|partager|teilen){_THIS_JOB}"
    rf" (?:on|by|via|sur|par|auf|per|uber|bei) (?:{_NETWORK})|"
    rf"(?:diese\w* (?:stelle|seite) )?(?:auf|per|via|uber|bei) (?:{_NETWORK}) teilen)\W*"
)
# The box of a sign-in, alone on its line: "signed" there is no signature.
_STAY = re.compile(r"\W*(?:(?:stay|keep me|remain) (?:signed|logged) in|angemeldet bleiben)\W*")
# "Share on:" over these buttons is their heading: a line of its own, on a page that has
# such a button. A line that ends in ":" would run into the next one. The same words with
# anything after them on their line are a sentence.
_SHARE_HEADING = re.compile(
    rf"\W*(?:share{_THIS_JOB} (?:on|by|via)|partager{_THIS_JOB} (?:sur|par|via)|"
    rf"(?:diese\w* (?:stelle|seite) )?teilen (?:auf|per|via|uber|bei))\s*:\W*"
)
# What a field invites the applicant to tell the reader of the form: "Add anything else you
# want to share". The sentence begins as an invitation and ends with these words: "... to
# share with our partners" names another reader, and "Our clients receive the information
# you wish to share" invites nobody.
_INVITES = re.compile(
    r"\W*(?:(?:please|feel free to|you (?:can|may)|merci d[e']|veuillez|vous pouvez|"
    r"n'hesitez pas a|bitte|hier konnen sie|sie konnen) ?)?(?:"
    r"add|attach|include|enter|write|describe|provide|tell us|list|mention|upload|paste|"
    r"ajoute[rz]|joindre|joignez|indique[rz]|precise[rz]|decri(?:re|vez)|ecri(?:re|vez)|"
    r"mentionne[rz]|saisi(?:r|ssez)|insere[rz]|renseigne[rz]|"
    r"fugen sie|beschreiben sie|nennen sie|geben sie|schreiben sie|erganzen sie)\b"
)
# Or the sentence is these words and no more: "Any other information you wish to share?".
_NO_MORE = re.compile(
    r"\W*(?:(?:is there|any other|any additional|other|additional|further|autres?|"
    r"toute? autre|toutes? les autres|sonstige[sr]?|weitere|zusatzliche) )?"
)
_OWN_SHARING = [re.compile(pattern + r"(?=\W*$)") for pattern in (
    r"\b(information|details|anything|everything|something|whatever|documents?|links?)"
    r"(?: else)?(?: that| which)? you (?:wish|want|would like|'d like) to share(?: with us)?",
    r"\b(informations?|elements?|documents?|tout ce|ce) que vous "
    r"(?:souhaitez|voulez|souhaiteriez|aimeriez|desirez) partager(?: avec nous)?",
    r"\b(informationen|angaben|dokumente|unterlagen|alles|etwas)(?: hinzu)?,? (?:die|was) sie "
    r"(?:gerne? )?(?:mit uns )?teilen (?:mochten|wollen)",
)]
# A pay range that stands alone on its line: two amounts of at least 1,000, the lower one
# first and the higher one at most three times as much, with at most the period and "gross".
# Less is an hourly rate or a price; a wider range is no pay; and one amount, or any other
# word beside the two, says too little about what the money is for.
_MONEY = r"[€$£]|eur(?:os?)?|usd|gbp|chf|dollars?|pounds?"
_SUM = (
    rf"(?:(?:{_MONEY})\s?)?(\d{{1,3}}(?:[ .,']\d{{3}})+|\d+)(?:[.,]\d\d)?\s?(k)?"
    rf"\s?(?:{_MONEY})?"
)
# "per year", also after each of the two amounts ("$90K/yr - $120K/yr", seen on job boards).
_PER = (
    r"(?: ?(?:(?:/|per|a|par|pro|im) ?(?:year|yr|annum|month|mo|an|annee|mois|jahr|monat)|"
    r"yearly|annually|monthly|annuels?|mensuels?|jahrlich|monatlich))?"
)
_PAY_RANGE_EACH = re.compile(
    rf"[^\w*+]*(?:(?:from|between|de|entre|von|zwischen) )?({_SUM}){_PER}"
    rf"\s?(?:-|to|and|a|et|bis|und)\s?({_SUM})(?: ?(?:gross|brut|brutto))?{_PER}"
    r"(?: ?(?:gross|brut|brutto))?[^\w*+]*"
)
# On every other page, as before: the period stands once, after the range.
_PAY_RANGE = re.compile(
    rf"[^\w*+]*(?:(?:from|between|de|entre|von|zwischen) )?({_SUM})\s?(?:-|to|and|a|et|bis|und)\s?"
    rf"({_SUM})(?: ?(?:gross|brut|brutto))?"
    r"(?: ?(?:(?:/|per|a|par|pro|im) ?(?:year|annum|month|an|annee|mois|jahr|monat)|"
    r"yearly|annually|monthly|annuels?|mensuels?|jahrlich|monatlich))?"
    r"(?: ?(?:gross|brut|brutto))?[^\w*+]*"
)
# One amount of pay that its own line names, with nothing beside it but the period, "gross" and
# a bonus: "Remuneration : 1897.35 EUR bruts mensuels + primes sur objectifs" (seen live).
_PAY_LINE = re.compile(
    rf"[^\w*+]*(?:remuneration|salaire|salary|gehalt) ?: ?(?:(?:a partir de|from|ab) )?({_SUM})"
    rf"(?: ?(?:gross|bruts?|brutto))?{_PER}(?: ?(?:gross|bruts?|brutto))?"
    r"(?: ?\+ ?(?:primes?|bonus)(?: (?:trimestriel(?:le)?s?|annuel(?:le)?s?|mensuel(?:le)?s?|"
    r"sur objectifs?|de performance))*)?[^\w*+]*"
)
# What money is owed for. A range that stands under or over such a word has a name.
_OWED = re.compile(
    r"\b(?:penalt\w+|fines?|fees?|tuition|deposits?|prices?|costs?|charges?|payments?|payable|"
    r"(?:you|must|to) pay|owe[ds]?|due|amount|invoice\w*|"
    r"amendes?|penalites?|frais|caution|depots?|prix|couts?|tarifs?|devez|doit|payer|paiement\w*|"
    r"redevances?|montant|factur\w+|"
    r"strafen?|\w*gebuhr\w*|kaution|preise?|kosten|\w*zahl\w+|betrag|schulgeld|rechnung\w*)\b"
)


def _pay_range(line: str, measured: bool = False) -> bool:
    """Whether a line is nothing but the range of a salary.

    *measured*: the line is of the own page of a job site that was read live
    (`backend/applier/site_policy.py#dialog_form`): there the form of a job board counts too.
    """
    found = (_PAY_RANGE_EACH if measured else _PAY_RANGE).fullmatch(_dashes(_normal(line)))
    if not found:
        return False
    first, low, low_k, second, high, high_k = found.groups()
    if not re.search(_MONEY, first + second):
        return False
    low, high = (int(re.sub(r"\D", "", figure)) for figure in (low, high))
    # "25-35 k€": the thousand stands once, for both.
    low, high = low * (1000 if low_k or high_k else 1), high * (1000 if high_k else 1)
    return 1000 <= low < high <= 3 * low


# Beside a pay line: what is owed or paid back, and any word to the applicant.
_MONEY_MOVES = re.compile(
    _OWED.pattern + r"|\b(?:vers(?:e[rz]?|ement\w*)|retenu\w*|retenue|prelev\w*|rembours\w*|"
    r"repa(?:y|id)\w*|refund\w*|withdraw\w*|deduct\w*|taken|training|formation)\b")
_NOT_BESIDE_PAY = re.compile(
    _MONEY_MOVES.pattern + r"|\b(?:you|your|vous|votre|vos|sie|ihre?[nmrs]?|je|i|my|mon|ma|mes|ich|mein\w*)\b")


# "Prise en charge employeur 60 %": the employer pays, although "charge" is in it.
_EMPLOYER_PAYS = re.compile(r"\bprises? en charge (?:par l')?employeur\b")


def _pay_line(line: str) -> bool:
    """Whether a whole line is nothing but the pay of the job, by its own name."""
    found = _PAY_LINE.fullmatch(_dashes(_normal(line)))
    if not found or not re.search(_MONEY, found[1]):
        return False
    return int(re.sub(r"\D", "", found[2])) * (1000 if found[3] else 1) >= 1000


# A second field for the same address, and the title of a legend about required fields.
_TWICE = re.compile(
    r"\bconfirm (?:your )?(?:e-?mail(?: address)?|password)\b|"
    r"\bconfirme[rz] (?:votre |le |l')?(?:e-?mail|adresse e-?mail|mot de passe)\b|"
    r"\b(?:e-?mail(?:-adresse)?|passwort) bestatigen\b"
)


def _says_more(sentence: str) -> bool:
    if _SHARE_BUTTON.fullmatch(sentence):
        return False
    sentence = _TWICE.sub(" ", _WORK_PERMIT.sub(" ", sentence))
    # "Opt-in" and "third-party" are the same words with any dash, or none.
    dashed = _dashes(sentence)
    return any(_flagged(form) for form in {dashed, dashed.replace("-", " ")})


def _dashes(text: str) -> str:
    return re.sub(r"[\u2010-\u2015\u2212]", "-", text)


# A count says how many there are; it offers none ("1 notification", the hidden heading of a
# site's own messages inside its form).
_COUNT = re.compile(
    r"\d+ (?:new |nouvelles? |neue )?(?:notifications?|alerts?|alertes?|messages?|"
    r"benachrichtigung(?:en)?|nachricht(?:en)?)(?: total)?")


# A past employment question names the companies the question covers. Remove
# only that reference. Any wording about sharing, terms or money still counts.
_FORMER_GROUP = re.compile(
    r"^(have you (?:ever |previously )?worked for [\w &'’-]{1,100})"
    r" or (?:any |one )?of (?:its|it's|their) (?:subsidiaries|affiliates)(?= as |$)")


def _binds(sentence: str, measured: bool = False) -> bool:
    """Whether a sentence among the words of a page may bind, cost or enrol the owner.

    *measured*: the sentence is of the own page of a job site that was read live. There a
    bare count ("1 notification") is the site's counter, unless a line above gives it to the
    applicant (`_given`). On every other page a count is judged by its words, as any line.
    """
    if (_SHARE_ON.fullmatch(_dashes(sentence)) or _STAY.fullmatch(sentence)
            or measured and _COUNT.fullmatch(sentence)):
        return False
    sentence = _FORMER_GROUP.sub(r"\1", sentence)
    for own in _OWN_SHARING:
        found = own.search(sentence)
        if found and (_INVITES.match(sentence) or _NO_MORE.fullmatch(sentence[:found.start()])):
            sentence = sentence[:found.start()] + found[1]
    return _says_more(sentence)


def _flagged(sentence: str) -> bool:
    return bool(
        _VOCABULARY.search(sentence) or _agreement(sentence) or _PART_OF.search(sentence)
        or _AMOUNT.search(sentence) and not _SALARY.search(sentence)
    )


# A document or profile that the site holds already.
_PAPERS = (
    r"resumes?|cvs?|curriculum|cover letters?|documents?|files?|attachments?|fichiers?|dossiers?|"
    r"lettres? de motivation|pieces? jointes?|lebenslauf\w*|anschreiben|dokument\w*|unterlagen|"
    r"dateien?"
)
_KEPT_THERE = (
    r"stored|saved|existing|previous\w*|earlier|already|older?|default|on file|selected|"
    r"(?:re-?)?used?|"
    r"using|with (?:your|my)|sent|sends|will send|receives?|gets?|sees?|shows?|cop(?:y|ies)|"
    r"included|"
    r"attached|from your|we have|enregistr\w*|existant\w*|precedent\w*|deja|utilis\w*|envoyee?s?|"
    r"enverr\w*|recevr\w*|recoi\w*|verra\w*|jointe?s?|copie|avec (?:votre|mon)|selectionne\w*|"
    r"vorhanden\w*|hinterlegt\w*|gespeichert\w*|bisherig\w*|bereits|verwende\w*|erhalt\w*|gesendet|"
    r"ausgewahlt\w*|kopie|mit (?:ihrem|meinem|deinem)|part of|partie de|teil|goes|along|accompan\w*"
)
# These also stand in "Upload your latest CV", which asks for a new one.
_THE_OLD_ONE = r"my|last|latest|current|recent|20\d\d|mon|ma|dernier\w*|actuel\w*|recente?|mein\w*|" \
    r"letzt\w*|aktuell\w*"
_ASKS_FOR = re.compile(
    r"\W*(?:please |veuillez |bitte )?(?:be sure to |make sure to )?(?:upload|attach|add|include|"
    r"drop|"
    r"choose|select|browse|joindre|joignez|ajoute[rz]|telecharge[rz]|depose[rz]|laden|fugen|"
    r"hangen)\b"
)


def _both(one: str, other: str) -> re.Pattern[str]:
    return re.compile(rf"\b(?:{one})\b.*\b(?:{other})\b|\b(?:{other})\b.*\b(?:{one})\b")


_KEPT_PAPER, _KEPT_PROFILE = _both(_PAPERS, _KEPT_THERE), _both(r"profil\w*", _KEPT_THERE)
_OLD_PAPER = _both(_PAPERS, _THE_OLD_ONE)
_FILE_NAME = re.compile(r"[\w)\]…]\.(?:pdf|docx?|odt|rtf|pages|txt)\b", re.I)


def _whole_name(name: str) -> re.Pattern[str]:
    # "cv.pdf" is not found inside "2023_cv.pdf", nor in "cv.pdf.docx".
    return re.compile(rf"(?<![\w.\-]){re.escape(name)}(?![\w\-]|\.\w)", re.I)


# What a list of files or a review shows beside a name: its kind, a date, a size, a label.
_DATE_OR_SIZE = (
    r"\d{1,4}[/.\-]\d{1,2}[/.\-]\d{1,4}|\d{1,2}:\d{2}|\d+(?:[.,]\d+)? ?(?:[km]b|[km]o|bytes|octets)"
)
_LIST_ENTRY = re.compile(
    rf"(?:[^\w]|{_DATE_OR_SIZE}|\b(?:pdf|docx?|odt|rtf|download|telecharger|herunterladen)\b)*",
    re.I)
# The words that may stand before the name of JobPilot's own file on its line. "Old cv.pdf"
# and "Copy of cv.pdf" are other files.
_BEFORE_OWN = re.compile(
    rf"(?:[^\w]|{_DATE_OR_SIZE}|\b(?:pdf|docx?|odt|rtf|resume|cv|curriculum vitae|lebenslauf|"
    r"cover letter|letter|lettre de motivation|lettre|anschreiben|motivationsschreiben|file|"
    r"fichier|datei|document|dokument|attachment|piece jointe|anhang|uploaded|attached|selected|"
    r"chosen|added|your|the|new|name|filename|file name|televerse|telecharge|joint|ajoute|"
    r"selectionne|votre|le|la|nouveau|hochgeladen|angehangt|ausgewahlt|ihr|ihre|der|die|das|"
    r"neu|download|telecharger|herunterladen|remove|delete|supprimer|retirer|entfernen|loschen|"
    r"replace|remplacer|ersetzen|change|modifier|andern|view|voir|preview|apercu|vorschau|"
    r"upload|uploaded on|on|le|am)\b)*",
    re.I,
)
# A name of a file, as one word.
_NAME_TOKEN = re.compile(r"[^\s/\\:*?\"<>|]{1,120}\.(?:pdf|docx?|odt|rtf|pages|txt)\b", re.I)


def names_outside_lists(words: list[str], listed: list[str]) -> list[str]:
    """The file names that a page shows somewhere else than in its lists of stored files.

    *listed*: what the lists themselves say. A name that the page shows more often than its
    lists do stands outside one of them: as a caption, in a sentence, on another step.
    """
    whole, inside = _as_read("\n".join(words)), _as_read("\n".join(listed))
    return sorted({
        # A sign before the name (a paper clip, a tick, a quote) is not of the name.
        name for name in (re.sub(r"^\W+", "", token) for token in _NAME_TOKEN.findall(whole))
        if name and whole.count(name) > inside.count(name)
    })


def _as_read(text: str) -> str:
    """A text without the characters that nobody sees (a zero-width space, a soft hyphen)."""
    return "".join(ch for ch in text if unicodedata.category(ch) != "Cf").casefold()


def _without_own(line: str, files: Iterable[str], stored: Iterable[str] = ()) -> str:
    """The line without the names of JobPilot's own files, where they stand as such.

    *stored*: the names of the files that the site listed as stored. One that ends with the
    name of an own file ("New cv.pdf", "2023-03-16 cv.pdf") is that stored file, where it stands.
    """
    longer = [other.casefold() for other in stored]
    for name in files:
        kept, at = "", 0
        for found in _whole_name(name).finditer(line):
            before = line[at:found.start()]
            # Back to the file name before it on the line, if there is one.
            label = _FILE_NAME.split(before)[-1] if _FILE_NAME.search(before) else before
            upto = line[:found.end()].casefold()
            own = _BEFORE_OWN.fullmatch(_normal(label)) and not any(
                len(other) > len(name) and other.endswith(name.casefold())
                and upto.endswith(other) for other in longer)
            kept += before + (" " if own else found[0])
            at = found.end()
        line = kept + line[at:]
    return line


def _kept_there(line: str, files: Collection[str], profile: bool, listed: Collection[str] = (),
                outside: Collection[str] = (), stored: Collection[str] = ()) -> bool:
    """Whether a line speaks of a document or profile of the site, not of what JobPilot attached.

    *profile*: the owner allowed the site's profile to go with the application.
    *listed*: the files of a list of stored files in which JobPilot's own file is the chosen one;
    *outside*: the file names that a page showed somewhere else than in such a list.
    *stored*: the names of all the files that the site listed as stored.
    """
    # What an empty field says of itself: "No file selected".
    line = _HOLDS_NONE.sub(" ", line)
    # Also as the line reads with each own name taken out wherever it stands: what runs on
    # directly after the name ("cv.pdfStored resume", two boxes on one line) is no part of it.
    plain = line
    for name in files:
        plain = re.sub(re.escape(name), " ", plain, flags=re.I)
    line = _without_own(line, files, [*listed, *stored])
    # A file of a list that is settled: only as an entry of that list, with nothing said.
    for name in listed:
        if not any(loose in _as_read(name) or _as_read(name) in loose
                   for loose in outside) and _LIST_ENTRY.fullmatch(
                _normal(_whole_name(name).sub(" ", line))):
            return False
    # Also what the site says it keeps for later ("your resume will be saved ..."): what it
    # does with it then is said beside it, and is the owner's to read.
    return any(bool(_FILE_NAME.search(text)) or any(
        _KEPT_PAPER.search(sentence)
        or _OLD_PAPER.search(sentence) and not _ASKS_FOR.match(sentence)
        or not profile and _KEPT_PROFILE.search(sentence)
        for sentence in _sentences(text)
    ) for text in dict.fromkeys([line, plain]))


# A sentence that runs on over the next line, as a link in a block of its own makes it do.
_RUNS_ON = re.compile(
    r"(?<=[,:(])\s*\n\s*|\s*\n\s*(?=[^\W\d_A-ZÀ-ÖØ-Þ]|[,(])|"
    r"(?<=\b(?:to|of|by)\b)\s*\n\s*|(?<=\b(?:and|our|the|les|nos|und|die|der|des)\b)\s*\n\s*"
)


def _short_gap(gap: re.Match[str]) -> str:
    """A run of blanks as one or two line ends, or as the one blank that it amounts to."""
    return "\n" * min(gap[0].count("\n"), 2) or next(
        (c for c in gap[0] if len(f"a{c}a".splitlines()) > 1), " ")


def _lines(text: str) -> list[str]:
    # A soft hyphen or a joiner inside a word shows nothing and would hide the word.
    text = "".join(c for c in text if unicodedata.category(c) != "Cf")
    # The time of _RUNS_ON grows with the cube of a run of blanks. A list whose entries are web
    # components leaves thousands of empty lines (live 2027-01-02: half an hour for one page).
    text = re.sub(r"\s+", _short_gap, text)
    return [" ".join(line.split()) for line in _RUNS_ON.sub(" ", text).splitlines()]


def _as_shown(words: str) -> str:
    # The page reader puts a space where an inline element ends: "of <b>Example</b>?".
    return r"\s*".join(map(re.escape, re.findall(r"\w+|[^\w\s]", words)))


def _without(lines: list[str], boxes: Iterable[str]) -> list[str]:
    """The lines without the words of the *boxes* already dealt with."""
    lines = list(lines)
    # An answer counts only right under its own question, or right after it on its line.
    for box in boxes:
        question, _, answer = box.partition("\n")
        if not (question.strip() and answer.strip()):
            continue
        asked = re.compile(_as_shown(question) + r"[\s*:]*")
        # An inline submit button may run directly into the label. Require the
        # whole remaining line, and keep requiring this answer's own question.
        given = re.compile(_as_shown(answer) + r"[\s.]*(?:Send application|Submit application|Envoyer ma candidature)?")
        both = re.compile(asked.pattern + given.pattern)
        above = ""
        for at, line in enumerate(lines):
            if given.fullmatch(line) and asked.fullmatch(above) or both.fullmatch(line):
                lines[at] = ""
            if line.strip():
                above = line
    # Only as a text of their own: "... and marketing" after them is another agreement.
    known = [re.compile(_as_shown(box) + r"(?=\s*(?:$|[.:;!?*A-ZÀ-ÖØ-Þ]))")
             for box in boxes if box.strip() and "\n" not in box]
    for box in known:
        lines = [box.sub(". ", line) for line in lines]
    return lines


def accepted_by_sending(
    texts: list[str], boxes: Sequence[str] = (), *, measured: bool = False
) -> list[str]:
    """The sentences of a page that may bind, cost or enrol the owner when the form is sent.

    *boxes*: the words of the boxes already dealt with. They stand on the page as well.
    *measured*: the page is the own page of a job site that was read live.
    """
    def _tidy(text: str) -> str:
        return _normal(text).strip(" \t.*!?:;")

    # A sentence the owner already accepted by ticking its box is not accepted by sending, even
    # when a trailing mark or a repeat keeps _without from matching the box word for word. Only
    # a box that stands on its own line, as _without already subtracts everywhere: an answer
    # under a "question\nanswer" box is known only under its own question (_without keeps that).
    box_said = {_tidy(sentence) for box in boxes if "\n" not in box
                for line in _lines(box) for sentence in _sentences(line, measured)
                if _tidy(sentence)}
    found, above, before = [], "", ""
    for line in _read_lines(texts, boxes, measured):
        for sentence in _sentences(line, measured):
            if _tidy(sentence) in box_said:
                continue
            if _binds(sentence, measured):
                found.append(sentence)
            # Under a line that ends in ordering or buying stands what is ordered; and a
            # sentence in which the applicant orders or buys says so itself.
            elif _ORDERS.search(_normal(above)) or _given(
                    sentence, above, before, measured=measured):
                found.append(f"{_normal(above)}: {sentence}")
            elif _YOU_ORDER.search(sentence):
                found.append(sentence)
        above, before = line, above
    return list(dict.fromkeys(found))


# A line that leaves open what is ordered: "With your application you order", "Vous achetez :".
_ORDERS = re.compile(
    r"\b(?:orders?|ordering|buy(?:s|ing)?|purchas(?:e|es|ing)|pay(?:s|ing)?(?: for)?|"
    r"subscribe(?:s)? to|book(?:s|ing)?|commande[zr]?|achete[zr]?|paye[zr]?|souscrivez|"
    r"reserve[zr]?|bestell(?:en|st|t)|kauf(?:en|st|t)|buch(?:en|st|t)|zahl(?:en|st|t))\W*$")
_YOU_ORDER = re.compile(
    r"\b(?:you|vous|sie|du) (?:\w+ ){0,2}?(?:order|buy|purchase|subscribe to|commandez|achetez|"
    r"souscrivez|bestellen|bestellst|kaufen|kaufst)\b")
# A line that gives something to the applicant, or says how often: a count under it is what
# he gets ("Every week you get by e-mail" / "5 alerts"), not a counter of the site's page.
_YOU_GET = re.compile(
    r"\b(?:you|vous|sie|du|every|each|per|daily|weekly|monthly|chaque|tous les|toutes les|"
    r"par (?:jour|semaine|mois)|quotidien\w*|hebdomadaire\w*|mensuel\w*|jede\w*|"
    r"pro (?:tag|woche|monat)|taglich|wochentlich|monatlich|e-?mails?|courriels?|sms|"
    r"(?:mon|tues|wednes|thurs|fri|satur|sun)days?|lundis?|mardis?|mercredis?|jeudis?|"
    r"vendredis?|samedis?|dimanches?|montags?|dienstags?|mittwochs?|donnerstags?|freitags?|"
    r"samstags?|sonntags?)\b")


# The button of a step: what stands under it is no more of the step.
_STEP_BUTTON = re.compile(
    r"\W*(?:next|continue|review|back|suivant|continuer|verifier|retour|weiter|uberprufen|"
    r"zuruck)\W*")


# The label of the field for an e-mail address: alone on its line, or with the mark of a
# required field (the labels of several fields can stand on one line).
_MAIL_FIELD = re.compile(
    r"^\W*(?:your |votre )?(?:e-?mail(?: address)?|adresse e-?mail)\W*$|"
    r"\b(?:e-?mail(?: address)?|adresse e-?mail) ?\*")


def _given(sentence: str, *above: str, measured: bool = False) -> bool:
    """Whether a count stands under a line, or two, that gives it to the applicant.

    *measured*: the page is the own page of a job site that was read live. There the site's
    counter stands under the button of the step (live 2027-01-02: "Email address", "Next",
    "0 notifications"), and the field for the e-mail address above that button gives nothing.
    """
    if measured and above and "notification" in sentence.casefold() and (_STEP_BUTTON.fullmatch(_normal(above[0])) or only_sends(above[0])):
        above = tuple(_MAIL_FIELD.sub(" ", _normal(line)) for line in above)
    return bool(_COUNT.fullmatch(sentence) and any(
        _YOU_GET.search(_normal(line)) for line in above))


# A word for applying or for sending the form.
_APPLYING = re.compile(
    r"\b(?:appl(?:y|ies|ied|ying|ications?|icants?)|submit\w*|submission\w*|send(?:s|ing)?|sent|"
    r"postul\w*|candidat\w*|soumett\w*|soumis\w*|envo(?:i|ie|ies|yer|yez|yant)|"
    r"bewerb\w*|bewirb\w*|beworben|absend\w*|abschick\w*|einreich\w*|"
    r"(?:this|the) form|ce formulaire|dieses formular)\b")


# What belongs to the applicant: papers, answers, data.
_YOURS = re.compile(
    r"\b(?:your|votre|vos|ihre?[nmrs]?|deine?[nmrs]?)\s+"
    r"(?:[\w-]+\s+){0,2}?(?:cv|resume|curriculum|lebenslauf|data|donnees|daten|answers|"
    r"reponses|antworten|information\w*|details|coordonnees|angaben|documents?|unterlagen|"
    r"application|candidature|bewerbung\w*|consent|consentement|einwilligung|e-?mail|"
    r"phone|telephone|telefon\w*|card|carte|karte|account|compte|konto|"
    r"profiles?|profils?|infos?|responses|names?|noms?|namen?|photos?|fotos?|numbers?|numeros?|"
    r"nummer|mobile|dossiers?|contacts?|kontakt\w*|address(?:es)?|adresses?|adressen?)\b")


# The same without "your": "the information you provide", "all personal data". Not with "my":
# the buttons of a site's own page say "Tailor my resume" and "My jobs" (seen live).
_PERSONAL = re.compile(
    r"\b(?:personal|personnel(?:le)?s?|personenbezogene[nrs]?|personliche[nrs]?)\s+"
    r"(?:data|information\w*|details|donnees|daten|angaben)\b|"
    r"\b(?:data|information|details|documents|answers|donnees|informations|reponses|daten|"
    r"angaben|unterlagen)\s+(?:a caractere personnel\b|personnelles?\b|"
    r"(?:that |which )?you\b|que vous\b|,? ?die (?:sie|du)\b)")
# The sign that the page reader puts before a heading behind a modal dialog, by its rank
# (h1 to h6; 7: a legend, the head of a row, a line that ends in a colon).
_RANKS = "\ue001\ue002\ue003\ue004\ue005\ue006\ue007"
_AT_RANK = re.compile(f"(?=[{_RANKS}])")
_FRAME = "\ue008"  # where a frame stands in the text behind a dialog


def _marked(line: str) -> bool:
    text = _normal(line)
    return bool(_APPLYING.search(text) or _YOURS.search(text) or _PERSONAL.search(text)
                or any(_agreement(sentence) for sentence in _sentences(line)))


# Links to a help page that stand on every posting of the job site, behind its dialog.
_SITE_HELP_LINKS = {"linkedin": {"learn more about sharing your profile with recruiters"}}


def _without_help_links(text: str, url: str) -> str:
    """The text behind the dialog without the names of the site's own help links, whole lines."""
    links = _SITE_HELP_LINKS.get(own_page(url), ()) if url else ()
    return "\n".join(line for line in text.splitlines()
                     if _normal(line).strip() not in links) if links else text


def about_applying(texts: list[str]) -> list[str]:
    """The lines behind a modal dialog that may speak of the form or of the applicant.

    For what is not shown there, and for the names of its links, buttons and choices: the
    menus and offers of the site's page are nothing that the form sends. A line that speaks of
    applying or of sending ("When you apply, your CV is shared with ..."), an agreement ("By
    continuing you accept ...") and a line about the applicant's papers or data are judged as
    lines of the form are. Under a heading that does so ("When you apply", "Your profile",
    "By applying:") stands what it is about: its block is kept whole, up to the next heading
    of its rank. What is shown there in so many words is judged in full (`PageRead.beyond`).
    """
    kept, framed = [], set()
    for at, text in enumerate(texts):
        block, until = [], 0  # the lines under a heading with a mark, and the rank of it
        for raw in (part for line in text.splitlines() for part in _AT_RANK.split(line)):
            rank = _RANKS.index(raw[0]) + 1 if raw[:1] and raw[0] in _RANKS else 0
            # As `_lines` gives them: a soft hyphen in a word shows nothing.
            line = " ".join(_lines(raw.lstrip(_RANKS).replace(_FRAME, " ")))
            rank = rank or (7 if line.endswith(":") else 0)
            if rank and until and rank <= until:
                until = 0
            if not line:
                continue
            if rank and not until and _marked(line):
                until = rank
            if until:
                block.append(line)
                if _FRAME in raw:
                    framed.add(at)
        plain = text.replace(_FRAME, " ").translate(dict.fromkeys(map(ord, _RANKS), "\n"))
        kept += [line for line in _lines(plain)
                 if line and (_marked(line) or any(part in line for part in block))]
    # A frame under such a heading is read by itself: which of the frames behind the dialog
    # it is cannot be told, so each of them is kept whole.
    if framed:
        kept += [line for at, text in enumerate(texts) if at not in framed
                 for line in _lines(text.replace(_FRAME, " ").translate(
                     dict.fromkeys(map(ord, _RANKS), "\n"))) if line]
    return list(dict.fromkeys(kept))


def _read_lines(texts: list[str], boxes: Sequence[str] = (), measured: bool = False) -> list[str]:
    """The lines of a page as they are judged.

    Without the heading of its share buttons, and without a pay range that stands alone. A
    range under or over a word for money that is owed is joined to that word: it has a name.
    """
    def plain(line: str):
        return _dashes(_normal(" ".join(line.split())))

    buttons = any(_SHARE_ON.fullmatch(plain(line)) for text in texts for line in text.splitlines())
    shown = []
    for text in texts:
        if buttons:
            text = "\n".join("." if _SHARE_HEADING.fullmatch(plain(line)) else line
                             for line in text.splitlines())
        shown.extend(_lines(text))
    # All the lines in a row: an answer stands under its question, in one text or the next.
    lines = [line for line in _without(shown, boxes) if line]
    read = []
    for at, line in enumerate(lines):
        if _pay_range(line, measured):
            named = [other for other in (*lines[max(0, at - 1):at], *lines[at + 1:at + 2])
                     if _OWED.search(_normal(other))]
            if not named:
                continue
            line = f"{named[0]} {line}"
        elif measured and _pay_line(line):
            named = [other for other in (*lines[max(0, at - 2):at], *lines[at + 1:at + 3])
                     if _NOT_BESIDE_PAY.search(_EMPLOYER_PAYS.sub(" ", _normal(other)))]
            if not named:
                continue
            # Joined, since the line is judged once more by itself later.
            line = f"{named[0]} {line}"
        read.append(line)
    return read


def priced(texts: list[str], *, measured: bool = True) -> list[str]:
    """The lines that name a price and no pay ("We charge 20 EUR to the card on file").

    Only what stands behind the dialog of a job site that was read live is judged so.
    *measured*: the lines are of a frame of that site, not of a frame of another site there.
    """
    return list(dict.fromkeys(
        line for line in _read_lines(texts, measured=measured)
        if any(_AMOUNT.search(sentence) and _binds(sentence, measured)
               for sentence in _sentences(line, measured))))


def kept_by_the_site(
    texts: list[str], files: Collection[str] = (), *, profile: bool = False,
    listed: Collection[str] = (), outside: Collection[str] = (), stored: Collection[str] = (),
) -> list[str]:
    """The lines that say that a document or a profile of the site goes with the application.

    *listed*: the files of a list of stored files in which JobPilot's own file is the chosen one.
    *outside*: the file names that a page showed somewhere else than in such a list.
    *stored*: the names of all the files that the site listed as stored.
    """
    return list(dict.fromkeys(
        line for text in texts for line in _lines(text)
        if _kept_there(line, files, profile, listed, outside, stored)))


# The notice of a job site on its own form, as it was read there on 2026-12-29. The owner
# allows it word for word: a line passes only when each of its sentences is one of these.
SITE_NOTICES = {
    "linkedin": (
        "Application powered by LinkedIn. Your answers and resume will be saved to simplify "
        "future applications and personalize your experience. Learn more about how LinkedIn "
        "uses your data in AI-Assisted features that connect hirers and job seekers. Notice of "
        "Employment Rights"
    ),
}


# The first sentence of such a notice names the system that takes the form: the job site's, or
# the employer's (live 2027-01-02: "Application powered by Workable."). Only one word passes, and
# then the end of the sentence: two words can already say something.
# The page reader looks for it as well, so the pattern is one that a script of a page can read.
_POWERED = r"(Application powered by )([A-Za-z0-9]{2,20}(?:\.[a-z]{2,4})?)(?=\s*(?:\.(?!\w)|$))"


def _without_system(line: str, site: str) -> str:
    """The line with the name of the notice itself where another system is named."""
    own = re.search(_POWERED, SITE_NOTICES.get(site, ""))
    return line if own is None else re.sub(
        "^" + _POWERED, lambda found: found[0] if _says_more(_normal(found[2]))
        else found[1] + own[2], line.strip())


def beside_the_notice(line: str, site: str) -> list[str]:
    """The sentences of a line that are not of the notice of this job site on its own form."""
    allowed = set(_sentences(SITE_NOTICES.get(site, "")))
    return [said for said in _sentences(_without_system(line, site)) if said not in allowed]


def site_notice(line: str, site: str) -> bool:
    """Whether a line is the notice of this job site on its own form, and nothing else."""
    return bool(_sentences(line)) and not beside_the_notice(line, site)


def _notice_letters(url: str) -> str:
    """The notice of the job site of this page, letters only, as the page is searched for it."""
    return re.sub(r"[\W_]+", "", _normal(SITE_NOTICES.get(own_page(url), "")))


# What the job site itself says in a last part of its dialog when an upload is done.
_SITE_TOASTS = {"linkedin": re.compile(r"\d{1,2} notifications?|Resume uploaded successfully")}


def _beside_notice(frames: list[dict], site: str = "") -> list[str] | None:
    """What the form says beside the notice of its job site; None: the notice is not shown.

    The notice is accepted as the last thing that the form says. What stands after it in the
    code or is drawn beside or under it (a sentence, a link, a label of no field, a text that
    a style sheet draws) continues it, whatever its words; so does what another frame says.
    """
    shown = [f for f in frames if f["afterNotice"] is not None]
    if not shown:
        return None
    toast = _SITE_TOASTS.get(site)
    return list(dict.fromkeys([
        *(said for f in shown for said in (" ".join(p.split()) for p in f["afterNotice"])
          if not (toast and toast.fullmatch(said))),
        # Another frame of the form, by all that it says: a link, a label, a drawn text.
        *(" ".join(piece.split()) for f in frames if f["afterNotice"] is None
          for piece in f["pieces"])]))


def conditions(texts: list[str], *, measured: bool = False) -> list[str]:
    """The lines of a step that the owner may have to read, as they stand there.

    *measured*: the step is of the own page of a job site that was read live.
    """
    found, above, before = [], "", ""
    for line in _read_lines(texts, measured=measured):
        # What stands under a line that ends in ordering is what is ordered.
        ordered = bool(above and (_ORDERS.search(_normal(above)) or any(
            _given(sentence, above, before, measured=measured) for sentence in _sentences(line))))
        if ordered or any(_binds(sentence, measured) or _YOU_ORDER.search(sentence)
                          for sentence in _sentences(line, measured)
                          ) or _kept_there(line, (), False):
            # "I agree" alone says nothing without its question: both are kept.
            alone = above and (ordered or _AFFIRMS.fullmatch(_normal(line)))
            # A count that the line before the last gives: that line is kept with it.
            far = ordered and before and not _ORDERS.search(_normal(above)) and not any(
                _given(sentence, above) for sentence in _sentences(line))
            found.append(f"{before}\n{above}\n{line}" if far else
                         f"{above}\n{line}" if alone else line)
        above, before = line, above
    return found


# ── What the page shows ───────────────────────────────────────────────────────

# All the words of a frame, not only those on the screen; the values nobody was shown; and the
# state of every control, to see a late change.
READ_PAGE = r"""({whole, behind: allBehind, notice: noticeOfSite, powered, found}) => {
    const c = window.__jobpilotHarness, words = [], values = [], hidden = [], state = [];
    const pictures = [], rows = [], letters = t => /\p{L}{2}/u.test(t || '');
    const countries = [], above = [], filled = [], stored = [], ticked = [], done = new Set();
    const tickedBack = [], chosenBack = [], hiddenBack = [], tickedAlso = [], fileValues = [];
    const given = [], posting = [];
    // A posting with an Apply button and no fields. Keep a reference
    // to the very same visible text nodes. A new document loses this evidence.
    const postingButton = !allBehind && whole && window === top && c &&
        !document.querySelector('input:not([type=hidden]),textarea,select,iframe,[contenteditable]') &&
        [...document.querySelectorAll('button,[role=button]')].find(e =>
            /^(postuler|apply(?: now)?)$/i.test(e.innerText?.trim()) &&
            e.checkVisibility() && !e.closest('form,dialog,[role=dialog]'));
    if (postingButton && !c.posting) { c.posting = new WeakMap(); c.postingLines = new Map(); }
    // The number of an element, as the page reader gives it.
    const number = e => { if (!c.ids.has(e)) c.ids.set(e, c.next++);
        const n = c.ids.get(e); c.nodes.set(n, e); return n; };
    let fields = 0;
    // Where the words of an element go: to the page's words, or to those behind a modal
    // dialog; and beside that to the words of a list of stored files, when it stands in one.
    let out = words, back = false, skip = null, inList = false;
    const say = (...texts) => { out.push(...texts); if (inList) stored.push(...texts); };
    // A picture can hold a sentence when it is as large as a line of text, or as a stamp.
    const large = r => r.width >= 150 && r.height >= 12 ||
        r.width >= 40 && r.height >= 40 && r.width * r.height >= 10000;
    // The name of a file ("IMG_2231.png") describes nothing.
    const says = t => letters(t) && !/^\S+\.(?:png|jpe?g|gif|webp|svg|bmp|avif|tiff?)$/i.test(
        t.trim());
    const described = e => ['alt', 'aria-label', 'title'].some(a => says(e.getAttribute(a))) ||
        (e.getAttribute('aria-labelledby') || '').split(/\s+/).some(id => id && says(
            (e.getRootNode().getElementById?.(id) || document.getElementById(id))?.textContent));
    const styled = style => /url\(/.test(style.backgroundImage) || /url\(/.test(style.content);
    // What only eyes can read: a picture, a drawing or a film without words beside it in the
    // code, and a picture that a style sheet draws on a box that says nothing itself. The
    // text inside a canvas is for browsers that cannot draw: it does not describe the drawing.
    // Decoration: a picture that only the style sheet draws, on a box in the head of the
    // page. No field stands before it in the code, shown or not, and it is not in a form, a
    // dialog, a group of fields or a note, where the conditions of a form stand. It is
    // nothing to press, it names no field, and it does not float over the page. Where it is
    // drawn counts as well: whether it lies clear of the form is known at the end.
    const elsewhere = 'form,dialog,fieldset,details,[role=dialog],[role=alertdialog],' +
        '[role=form],[role=group],[role=radiogroup],[role=alert],[role=status],[role=note],' +
        '[role=tooltip],[popover],a,button,label,summary,[role=button],[role=link],' +
        '[onclick],[tabindex]';
    const floats = e => {
        for (let p = e; p; p = p.parentElement)
            if (getComputedStyle(p).position !== 'static' &&
                getComputedStyle(p).position !== 'relative') return true;
        return false;
    };
    const fillable = 'input,select,textarea,iframe,[contenteditable],[role=textbox],' +
        '[role=combobox],[role=listbox],[role=searchbox],[role=checkbox],[role=switch],' +
        '[role=radio],[role=slider],[role=spinbutton]';
    const field = e => e.matches(fillable) &&
        !['hidden', 'submit', 'button', 'reset', 'image'].includes(e.type);
    // Drawn above the first field and over no field or form: a style sheet can move a box
    // from the head of the code onto the form, or under it.
    const clear = r => filled.length > 0 && r.top <= Math.min(...filled.map(f => f.top)) &&
        [...filled, ...[...document.forms].filter(f => f.checkVisibility())
            .map(f => f.getBoundingClientRect())].every(f =>
            r.right <= f.left || f.right <= r.left || r.bottom <= f.top || f.bottom <= r.top);
    const decoration = e => !fields && e.getRootNode() === document && !e.closest(elsewhere) &&
        !floats(e);
    const picture = e => {
        const tag = e.tagName.toLowerCase();
        const kind = ['img', 'canvas', 'video', 'object', 'embed'].includes(tag) ||
            tag === 'input' && e.type === 'image' || e.getAttribute('role') === 'img' ? tag :
            tag === 'svg' ? 'svg' : styled(getComputedStyle(e)) &&
                !e.querySelector('input,select,textarea,button,a,img,svg,canvas,iframe')
                ? 'background' : '';
        const box = e.getBoundingClientRect();
        if (kind && !described(e) && large(box) &&
            (['img', 'canvas', 'video', 'object', 'embed', 'input'].includes(kind) ||
             !letters(e.textContent)))
            (kind === 'background' && decoration(e) ? above : pictures).push([
                /([^\/?#]{1,40}\.[a-z]{3,4})(?:[?#]|$)/i.exec(
                    e.currentSrc || e.src || '')?.[1] || kind, box]);
        // The same on "::before" and "::after". Their own size counts when the style sheet
        // gives one; otherwise the box does, when it says nothing itself.
        for (const side of ['::before', '::after']) {
            const style = getComputedStyle(e, side);
            if (style.content === 'none' || !styled(style) || described(e)) continue;
            const width = parseFloat(style.width), height = parseFloat(style.height);
            if (width && height ? large({width, height}) : large(box) && !letters(e.textContent))
                // "::after" of a box around the form is drawn below the form, and one that
                // is placed by itself is drawn where its box is not.
                (e.getAttribute('role') !== 'img' && decoration(e) &&
                 style.position === 'static' && style.transform === 'none' &&
                 !e.querySelector(fillable + ',form') ? above : pictures).push(
                    ['background', box]);
        }
    };
    // "Question" and "value" as two parts of one row: cells, a definition, or a box of two.
    const said = n => (n.nodeType === 3 ? n.data : n.innerText || n.textContent || '')
        .replace(/\s+/g, ' ').trim();
    const reads = n => n.nodeType === 3 ||
        !n.matches('label,button,a,option,select,script,style') &&
        !n.querySelector('input,select,textarea,button,[contenteditable]');
    const row = (a, b) => {
        const asked = said(a).replace(/\s*:$/, ''), shown = said(b);
        if (rows.length < 500 && asked && shown && asked.length <= 100 && shown.length <= 200 &&
            reads(a) && reads(b)) rows.push([asked, shown]);
    };
    const pair = e => {
        const parts = [...e.children];
        if (e.tagName === 'DT') {
            if (e.nextElementSibling?.tagName === 'DD') row(e, e.nextElementSibling);
        } else if (e.tagName === 'TR') {
            const cells = parts.filter(n => /^T[HD]$/.test(n.tagName));
            if (cells.length === 2 || cells.length === 3) row(cells[0], cells[1]);
        } else if (!/^(?:DL|TABLE|THEAD|TBODY|TFOOT|UL|OL|SELECT|SVG|HEAD|HTML)$/i
                   .test(e.tagName)) {
            const texts = [...e.childNodes].filter(n => n.nodeType === 3 && n.data.trim());
            if (parts.length === 2 && !texts.length) row(parts[0], parts[1]);
            if (parts.length === 1 && texts.length === 1 &&
                parts[0].compareDocumentPosition(texts[0]) & Node.DOCUMENT_POSITION_FOLLOWING)
                row(parts[0], texts[0]);
        }
    };
    // The same without any box: a text, and the next text, with no field between them or
    // right after them. A label and its hint stand before a field; a summary does not.
    const sequence = root => {
        const walker = document.createTreeWalker(root, 5);
        const items = [];
        for (let n = walker.nextNode(); n; n = walker.nextNode()) {
            if (n.nodeType === 1) {
                if (n.matches('input,select,textarea,[contenteditable]') && n.checkVisibility() &&
                    !['hidden', 'submit', 'button', 'reset', 'image'].includes(n.type))
                    items.push(null);
            } else if (n.data.trim() && n.parentElement?.checkVisibility() &&
                       !n.parentElement.closest('script,style,noscript,template,select,textarea,' +
                                                'title,[contenteditable]'))
                // The words of a button or a heading are neither a question nor its value.
                items.push(n.parentElement.closest(
                    'button,[role=button],h1,h2,h3,h4,h5,h6,[role=heading],legend') ? 0 :
                    n.data.replace(/\s+/g, ' ').trim().replace(/\s*:$/, ''));
        }
        for (let i = 0; i + 1 < items.length && rows.length < 2000; i++) {
            const [asked, shown, next] = items.slice(i, i + 3);
            if (asked && shown && next !== null && asked.length <= 100 && shown.length <= 200)
                rows.push([asked, shown, 1]);
        }
    };
    const seen = c ? c.seenValues ||= new WeakMap() : new WeakMap();
    const inPage = e => {
        const r = e.getBoundingClientRect();
        return r.width > 2 && r.height > 2 && r.right + scrollX > 0 && r.bottom + scrollY > 0;
    };
    const listed = e => {
        if (!c) return true;
        const at = c.anchor(e);
        if (c.visible(at) && inPage(at)) return true;
        const around = e.closest(
            '[role=checkbox],[role=radio],[role=switch],[role=option],button,label');
        return !!around && c.visible(around) && inPage(around);
    };
    // The words of the elements that name this one (aria-labelledby).
    const labelled = e => (e.getAttribute('aria-labelledby') || '').split(/\s+/)
        .map(id => id && (e.getRootNode().getElementById?.(id) ||
                          document.getElementById(id))?.innerText || '').join(' ').trim();
    const named = e => [...(e.labels || [])].map(l => l.innerText.trim()).join(' ') ||
        labelled(e) || e.ariaLabel || e.name || e.id || 'a hidden field';
    // A choice with the question of its group before it: "Yes" alone says nothing.
    const GROUP = 'fieldset,[role=radiogroup],[role=group],[role=listbox],[role=menu]';
    // What stands right before a set of radio buttons, where it is a plain text: its
    // question, where no group names it. A field or a button there is no question.
    const before = e => {
        const set = e.type === 'radio' && e.name ? [...e.getRootNode().querySelectorAll(
            'input[type=radio]')].find(o => o.name === e.name) : null;
        const choice = 'label,input[type=radio],[role=radio]';
        for (let n = set || e, hops = 0; n?.parentElement && hops < 4; n = n.parentElement, hops++)
            for (let p = n.previousSibling; p; p = p.previousSibling) {
                if (p.nodeType === 3 && /\p{L}{3}/u.test(p.data)) return p.data.slice(-300);
                if (p.nodeType !== 1 || p.matches(choice + ',script,style')) continue;
                return p.matches('input,select,textarea,button,a') || !p.checkVisibility() ||
                    p.querySelector('input,select,textarea,button') ? '' :
                    (p.innerText || '').slice(-300);
            }
        return '';
    };
    const under = (e, words) => {
        const group = e.closest(GROUP);
        // A list by its own words, without those of its entries.
        const bare = l => {
            const copy = l.cloneNode(true);
            for (const n of copy.querySelectorAll('select,script,style')) n.remove();
            return copy.textContent;
        };
        // Every group around it, from the outside in: the inner one may bear no name.
        const groups = [];
        for (let g = group; g; g = g.parentElement?.closest(GROUP))
            groups.unshift(g.querySelector('legend')?.innerText || labelled(g) || g.ariaLabel);
        const asked = groups.filter(Boolean).join(': ') || e.tagName === 'SELECT' && (
            [...(e.labels || [])].map(bare).join(' ') || labelled(e) || e.ariaLabel) ||
            (e.type === 'radio' || e.matches('[role=radio]')) && before(e) || '';
        return [asked, words].map(t => (t || '').replace(/\s+/g, ' ').trim()).filter(Boolean)
            .join(': ');
    };
    // The list of countries of a phone widget: it stands with one phone field, and with no
    // other control, in a box at most three levels above it. Who chose the country is not
    // known here; whether it is the country of the number that JobPilot typed is judged later.
    const controls = 'input,select,textarea,button,iframe,[contenteditable],[role=checkbox],' +
        '[role=switch],[role=radio],[role=textbox],[role=combobox],[role=listbox],' +
        '[role=button],[role=option]';
    const country = e => {
        if (!c || e.tagName !== 'SELECT' || e.multiple) return null;
        let box = e.parentElement;
        for (let i = 0; box && i < 2 && !box.querySelector('input[type=tel]'); i++)
            box = box.parentElement;
        const held = box ? [...box.querySelectorAll(controls)] : [];
        const phone = held.find(f => f.matches('input[type=tel]'));
        if (held.length !== 2 || !phone || !held.includes(e)) return null;
        // Its own words, without those of its entries.
        const own = l => {
            const copy = l.cloneNode(true);
            for (const n of copy.querySelectorAll('select,script,style')) n.remove();
            return copy.textContent;
        };
        const name = ([...(e.labels || [])].map(own).join(' ') || e.ariaLabel || e.name ||
            e.id || '').replace(/\s+/g, ' ').trim();
        c.lists ||= new WeakMap();
        if (!c.lists.has(e))
            c.lists.set(e, `${performance.timeOrigin}:${c.listCount = (c.listCount || 0) + 1}`);
        // A list of countries: twenty entries or more, written as countries or as codes.
        const entries = [...e.options].filter(o => o.value), share = test =>
            entries.filter(test).length >= 0.9 * entries.length;
        const whole = entries.length >= 20 && (
            share(o => /^[A-Za-z]{2}$/.test(o.value)) ||
            share(o => /(?<![\w+])\+ ?\d{1,3}(?!\d)/.test(`${o.value} ${o.label}`)));
        return [c.lists.get(e), name || 'a hidden field', e.value,
                e.selectedOptions[0]?.label || '', phone.value,
                whole && c.touched.has(phone) && !phone.matches(':disabled') &&
                    !phone.readOnly && listed(phone)];
    };
    // The names and addresses that the site itself put into its form, each with the label of
    // its field: a text that JobPilot did not type, and the chosen entry of a list that
    // holds addresses and, before them, at most one entry that asks to choose. Last all the
    // addresses of that list: a text field has none, its value can be from anywhere.
    const MAIL = /^[^\s@<>,;]+@[^\s@<>,;]+\.[^\s@<>,;]+$/;
    const fromSite = e => {
        if (!c || back || !e.checkVisibility() || c.touched.has(e)) return;
        let value = '', list = [];
        if (e.tagName === 'SELECT' && !e.multiple) {
            const all = [...e.options].map(o => o.label.trim());
            const mails = MAIL.test(all[0] || '') ? all : all.slice(1);
            if (mails.length && mails.every(o => MAIL.test(o)))
                [value, list] = [e.selectedOptions[0]?.label.trim() || '', mails];
        } else if (e.tagName === 'INPUT' && ['text', 'email'].includes(e.type))
            value = e.value.trim();
        if (value) given.push([ownLabel(e), value.slice(0, 200), number(e), list]);
    };
    // What a control holds, for the last look before the click.
    const mark = e => {
        const choice = ['checkbox', 'radio'].includes(e.type);
        state.push([e.tagName, e.type, e.name, e.id, e.disabled, e.getAttribute('form'),
                    choice && e.checked, e.type === 'password' ? e.value.length : e.value,
                    e.tagName === 'SELECT' ? [...e.selectedOptions].map(o => o.label) : 0]);
    };
    const control = e => {
        const choice = ['checkbox', 'radio'].includes(e.type);
        const secret = e.type === 'password';
        mark(e);
        if (done.has(e)) return;
        done.add(e);
        // What is ticked is read everywhere: a script may send a box from behind a dialog.
        if (e.type === 'checkbox' && e.checked) {
            ticked.push(named(e));
            if (back) tickedBack.push(named(e));
            // By every name it has: the page reader may have named it by another one.
            tickedAlso.push(...[[...(e.labels || [])].map(l => l.innerText.trim()).join(' '),
                                labelled(e), e.ariaLabel, e.title].filter(Boolean));
        }
        // What is chosen behind a dialog is judged by its words, under those of its group.
        if (back && e.type === 'radio' && e.checked) chosenBack.push(under(e, named(e)));
        if (back && e.tagName === 'SELECT')
            for (const o of e.selectedOptions) chosenBack.push(under(e, o.label));
        // A field there that is not shown, of whatever kind, says yes as a hidden field of
        // the form does: a script may send it. One that is shown is judged by what it holds.
        if (back && !choice && !['submit', 'button', 'reset', 'image', 'file', 'password']
                .includes(e.type)) {
            if (e.type === 'hidden' || !e.checkVisibility())
                hiddenBack.push([e.name || e.id, String(e.value).slice(0, 200)]);
            else if (e.tagName !== 'SELECT' && e.value.trim())
                chosenBack.push(under(e, named(e) + ': ' + e.value.slice(0, 200)));
        }
        if (back) return;  // behind a dialog only its state counts beyond that
        fromSite(e);
        if (!choice && !secret && e.type !== 'hidden' && e.checkVisibility() &&
            (e.matches(':disabled') || e.readOnly)) say(String(e.value));
        if (e.matches(':disabled') || ['submit', 'button', 'reset', 'image', 'file', 'password']
            .includes(e.type)) return;
        if (e.type === 'hidden') { hidden.push([e.name || e.id, e.value.slice(0, 200)]); return; }
        // Where Google's widget keeps its answer: no answer of the applicant.
        if (e.tagName === 'TEXTAREA' && e.name === 'g-recaptcha-response' && !e.checkVisibility())
            return;
        if (choice) {
            if (e.checked && !listed(e)) {
                values.push(named(e));
                // A stored file that is chosen out of sight, with the number of its choice.
                if (c && STORED.test(named_by(e))) fileValues.push([named(e), number(e)]);
            }
            return;
        }
        if (['date', 'month', 'week', 'time', 'datetime-local', 'range'].includes(e.type)) {
            if (e.value && e.checkVisibility()) values.push(named(e));
            return;
        }
        // A field out of sight that was never shown with this value, nor filled by JobPilot.
        if (listed(e)) seen.set(e, e.value);
        else if (e.value && !c?.touched.has(e) && seen.get(e) !== e.value) {
            const list = country(e);
            if (list) countries.push(list); else values.push(named(e));
        }
    };
    const read = (root, itself) => {
        for (const e of itself ? [root, ...root.querySelectorAll('*')]
                               : root.querySelectorAll('*')) {
            if (skip && skip(e)) continue;
            const within = !back && lists.some(l => l === e || l.contains(e));
            inList = within;
            if (e.shadowRoot) {
                for (const n of e.shadowRoot.childNodes)
                    say(n.nodeType === 3 ? n.data :
                        n.nodeType === 1 && n.checkVisibility() ? n.innerText || '' : '');
                read(e.shadowRoot);
                inList = within;
            }
            if (['INPUT', 'TEXTAREA', 'SELECT'].includes(e.tagName)) control(e);
            // An editor that the page reader does not list, with a text in it.
            else if (!back && e.isContentEditable && !e.parentElement?.isContentEditable &&
                     e.getAttribute('contenteditable') !== 'true' && e.innerText.trim())
                values.push(e.ariaLabel || e.id || 'a text field');
            if (e.matches('[role=checkbox],[role=switch]') &&
                e.getAttribute('aria-checked') === 'true') {
                ticked.push(labelled(e) || e.ariaLabel || e.innerText || '');
                if (back) tickedBack.push(ticked.at(-1));
                tickedAlso.push(...[labelled(e), e.ariaLabel, e.innerText, e.title]
                    .filter(Boolean));
            }
            // Whatever shows itself as chosen: a radio button, a pressed switch, an entry
            // of a list or of a menu.
            if (back && e.matches('[aria-checked=true]:not([role=checkbox]):not([role=switch]),' +
                                  '[aria-pressed=true],[aria-selected=true]:not([role=tab]),' +
                                  '[aria-current=true]'))
                chosenBack.push(under(e, labelled(e) || e.ariaLabel || e.innerText || ''));
            // A list that shows what is chosen in it as its own text.
            if (back && e.matches('[role=combobox]') && !('value' in e) && e.checkVisibility() &&
                e.innerText.trim())
                chosenBack.push((labelled(e) || e.ariaLabel || '') + ': ' +
                                e.innerText.replace(/\s+/g, ' ').trim().slice(0, 200));
            const whole = ['FORM', 'BUTTON', 'IFRAME'].includes(e.tagName);
            // Behind a dialog a link or a picture may change as it likes; a form may not.
            for (const a of back && e.tagName !== 'FORM' ? [] : e.attributes)
                if (/^(?:on.*|href|src|srcdoc|form.*|action|method|target|type|name|for)$/
                        .test(a.name) || whole && !['class', 'style'].includes(a.name))
                    state.push([e.tagName, a.name, a.value]);
            // What a person can fill in, shown or not: a step that is hidden now stood
            // before what follows it. A frame may hold a form.
            if (!back && field(e)) fields++;
            if (!e.checkVisibility()) continue;
            if (!back) {
                if (field(e)) filled.push(e.getBoundingClientRect());
                // A text with line breaks or bold words in it is remembered line by line.
                if (c?.posting && ![...e.querySelectorAll('*')].some(x =>
                        !/^(?:BR|B|STRONG|I|EM|U|SPAN|SMALL)$/.test(x.tagName)) &&
                    e.matches('p,li,div,span,dd,h1,h2,h3,h4,h5,h6') && e.innerText?.trim() &&
                    decoration(e)) {
                    const text = e.innerText.trim();
                    const pay = !!e.closest('[itemprop=baseSalary],[class*=salary i],' +
                        '[class*=salaire i],[class*=remuneration i]') ||
                        /^(salaire|rémunération|salary)\s*:?$/i.test(
                            e.previousElementSibling?.innerText?.trim()) ||
                        // Live 2027-01-02: the pay stands beside an icon, without a word.
                        !e.previousElementSibling?.innerText?.trim() &&
                        /money|salary|salaire|remuneration/i.test(
                            e.previousElementSibling?.getAttribute('class') || '');
                    const lines = text.split('\n').map(line => line.trim()).filter(Boolean);
                    if (postingButton && !c.posting.has(e)) {
                        c.posting.set(e, {text, pay});
                        for (const line of lines)
                            c.postingLines.set(line, {pay, from: new WeakRef(e)});
                    }
                    // A page that draws itself anew when its form opens shows the same line in
                    // another element. Only then: beside the line of the posting it is another.
                    const own = c.posting.get(e), box = e.getBoundingClientRect();
                    for (const line of lines) {
                        const first = c.postingLines.get(line);
                        const old = own?.text === text ? own :
                            first && !first.from.deref()?.isConnected ? first : null;
                        if (old) posting.push([line, old.pay && pay, box]);
                    }
                }
                picture(e);
                pair(e);
            }
            for (const a of e.attributes) {
                if (/^(?:title|alt|placeholder|aria-label|aria-description)$/.test(a.name) ||
                    /^data-.*(?:tip|title|text|content|label|hint|help|info|descr|message)/
                        .test(a.name) && /\w\s+\w/.test(a.value)) say(a.value);
                if (/^aria-(?:describedby|details|labelledby|errormessage)$/.test(a.name))
                    for (const id of a.value.split(/\s+/))
                        say((e.getRootNode().getElementById?.(id) ||
                             document.getElementById(id))?.textContent || '');
            }
            if (e.tagName === 'DETAILS' && !e.open || e.tagName.toLowerCase() === 'svg')
                say(e.textContent);
            if (e.matches('[aria-selected=true]:not([role=tab]),[aria-checked=true],' +
                          '[aria-pressed=true]') && e.innerText?.length <= 200)
                say('Selected: ' + e.innerText.replace(/\s+/g, ' '));
            const drawn = ['::before', '::after', '::marker']
                .map(side => getComputedStyle(e, side).content);
            if (getComputedStyle(e).display === 'list-item')
                drawn.push(getComputedStyle(e).listStyleType);
            for (const text of drawn)
                for (const [, said] of text.matchAll(/"((?:[^"\\]|\\.)*)"/g))
                    if (/\w{3}/.test(said)) say(said);
        }
        inList = false;
    };
    // "Where did you find this job?": the names of places that nobody chose say nothing there
    // ("Newsletter", seen live 2026-12-30). In every other list they may tell what silence
    // means or what something costs, and an entry that says more than a name is kept here too.
    const plain = t => (t || '').normalize('NFKD').replace(/\p{M}/gu, '').toLowerCase()
        .replace(/[\u2018\u2019]/g, "'").replace(/\s+/g, ' ').trim();
    const places = new RegExp('^(?:' + found + ')$');
    // The label of a field by its own words, without those of the entries of a list in it.
    const ownLabel = e => [...(e.labels || [])].map(l => {
        const copy = l.cloneNode(true);
        for (const n of copy.querySelectorAll('select,script,style')) n.remove();
        return copy.textContent;
    }).join(' ') || labelled(e) || e.getAttribute('aria-label') || '';
    const asks_place = e => e.tagName === 'SELECT' && !e.multiple && e.size <= 1 &&
        places.test(plain(ownLabel(e)));
    const MORE = /[.,;:!?]|(?:^| )(?:and|or|et|ou|und|oder|i|you|your|je|vous|votre|vos|ich|sie|ihre?|no|not|never|ne|pas|nicht|kein\w*) /;
    const kept_entries = e => [...e.querySelectorAll('optgroup')].map(g => g.label).concat(
        [...e.options].filter(o => o.selected || MORE.test(plain(o.text) + ' ')).map(o => o.text))
        .join('\n');
    const told = root => {
        let text = String(root.innerText || '');
        for (const e of root.querySelectorAll('select')) {
            const all = asks_place(e) && e.checkVisibility() ? e.innerText : '';
            if (all && e.options.length > 1) text = text.replace(all, () => kept_entries(e));
        }
        return text;
    };
    // innerText runs a word into the button beside it: "newsletterSend".
    const apart = (n, all) => {
        // A sign of this reader in the page's own text is no heading: an icon font uses them.
        // Taken out only behind a dialog, where the signs are read: elsewhere the character
        // stays, since it parts two words ("Application", icon, "fee").
        if (n.nodeType === 3)
            return (back ? n.data.replace(/[\uE000-\uE008]/g, '') : n.data).replace(/\s+/g, ' ');
        if (n.nodeType !== 1 || ['SCRIPT', 'STYLE', 'NOSCRIPT', 'TEMPLATE'].includes(n.tagName) ||
            !all && !n.checkVisibility() || skip && skip(n)) return '';
        if (!back && asks_place(n)) return '\n' + kept_entries(n) + '\n';
        let said;
        if (!back) said = [...n.childNodes].map(k => apart(k)).join('');
        else {
            // Behind a dialog all that stands under a heading stands in its place: what a
            // shadow root holds, what a closed box holds, what a style sheet draws, the text
            // of a picture, and the place of a frame, which is read by itself.
            const closed = all || n.tagName === 'DETAILS' && !n.open;
            const draws = side => [...getComputedStyle(n, side).content
                .matchAll(/"((?:[^"\\]|\\.)*)"/g)].map(m => m[1]).join(' ');
            said = [draws('::marker'), draws('::before'),
                    [...(n.shadowRoot?.childNodes || []), ...n.childNodes]
                        .map(k => apart(k, closed)).join(''),
                    n.getAttribute('alt') || '', n.getAttribute('title') || '',
                    draws('::after'), n.tagName === 'IFRAME' ? '\uE008' : '']
                .filter(Boolean).join(' ');
        }
        // Behind a dialog a heading bears the sign of its rank: what stands under a heading
        // that speaks of applying is judged with it.
        const rank = !back ? 0 : /^H[1-6]$/.test(n.tagName) ? +n.tagName[1] :
            n.matches('[role=heading]') ? Math.min(Math.max(+n.ariaLevel || 2, 1), 6) :
            n.matches('legend,summary,dt,caption,th') ? 7 : 0;
        if (rank) return '\n' + String.fromCharCode(0xE000 + rank) +
            said.replace(/[\uE001-\uE008\n]/g, ' ') + '\n';
        return /^(?:inline|contents)$/.test(getComputedStyle(n).display) && n.tagName !== 'BR' ?
            said : '\n' + said + '\n';
    };
    // What a page says in so many words: the text that is shown, without the names of what
    // can be pressed or chosen. Behind a modal dialog nobody can press those.
    const NAMES = 'a,button,select,option,summary,label,nav,[role=button],[role=link],' +
        '[role=menuitem],[role=tab],[role=option],[role=switch],[role=checkbox],[role=radio],' +
        '[role=navigation]';
    // Read from the top down: a box with `display: contents` has no box of its own and
    // still shows what is in it (seen live: the site's page stands in such boxes).
    const prose = n => {
        if (n.nodeType === 3) return n.data.replace(/\s+/g, ' ');
        if (n.nodeType !== 1 || ['SCRIPT', 'STYLE', 'NOSCRIPT', 'TEMPLATE'].includes(n.tagName) ||
            skip && skip(n) || n.matches(NAMES)) return '';
        const style = getComputedStyle(n);
        if (style.display === 'none' || style.contentVisibility === 'hidden') return '';
        const seen = style.visibility === 'visible';
        const said = [...(n.shadowRoot?.childNodes || []), ...n.childNodes]
            .map(c => c.nodeType === 3 && !seen ? '' : prose(c)).join('');
        return /^(?:inline|contents)$/.test(style.display) && n.tagName !== 'BR' ?
            said : '\n' + said + '\n';
    };
    // Every element of the page, also inside the shadow roots that scripts can read.
    const FIELDS = 'input:not([type=button]):not([type=submit]):not([type=reset])' +
        ':not([type=image]),textarea,select,[contenteditable],[role=checkbox],[role=switch],' +
        '[role=radio],[role=textbox],[role=combobox],[role=listbox]';
    const deep = (root, selector, found = []) => {
        for (const e of root.querySelectorAll('*')) {
            if (e.matches(selector)) found.push(e);
            if (e.shadowRoot) deep(e.shadowRoot, selector, found);
        }
        return found;
    };
    // The lists of stored files: the choices that a file names, and the box around them.
    // What such a box says is kept apart: a file that is only an entry there is not sent.
    const named_by = e => (e.getAttribute('aria-label') ||
        [...(e.labels || [])].map(l => l.innerText).join(' ') || '').replace(/\s+/g, ' ').trim();
    const STORED = /^.{1,120}\.(?:pdf|docx?|rtf|odt)$/i;
    const groups = new Map();
    for (const e of deep(document,
                         'input[type=radio],input[type=checkbox],[role=radio],[role=checkbox]'))
        if (STORED.test(named_by(e)))
            groups.set(e.getRootNode(), [...(groups.get(e.getRootNode()) || []), e]);
    // Each entry by itself: the largest box around one choice that holds no other choice
    // and names one file, once. A caption between two entries, or between two lists, is no
    // entry of a list; nor is a box in which a second name stands, or the name twice.
    const FILE = /[^\s\/\\:*?"<>|]{1,120}\.(?:pdf|docx?|odt|rtf|pages|txt)(?![\p{L}\p{N}_])/giu;
    const names = box => ((box.innerText ?? box.textContent) || '').match(FILE)?.length || 0;
    // A heading that names no file is a caption: of another list, or of what follows.
    const caption = box => [...box.querySelectorAll(
        'h1,h2,h3,h4,h5,h6,[role=heading],legend,caption,summary,dt,th')].some(
        h => !names(h) && (h.innerText ?? h.textContent).trim());
    const entry = (e, group) => {
        let box = e;
        while (box.parentElement && names(box.parentElement) <= 1 &&
               !caption(box.parentElement) &&
               !group.some(o => o !== e && box.parentElement.contains(o)))
            box = box.parentElement;
        return group.length > 1 ? box : e;
    };
    // An entry that is not shown says nothing that the page's words could be counted against.
    // A box with `display: contents` has no box of its own and shows what is in it.
    const drawn = box => box.checkVisibility() ||
        getComputedStyle(box).display === 'contents' && [...box.children].some(drawn);
    let lists = [...groups.values()].flatMap(group => group.map(e => entry(e, group)))
        .filter(drawn);
    // A form in a modal dialog: the browser lets nobody press or fill what stands outside
    // it. Only a dialog that the browser itself holds modal, and only one: with two, or
    // with a box that merely calls itself a dialog, all is read as one page.
    const modals = deep(document, 'dialog').filter(d => d.matches(':modal'));
    const behind = [];
    let shown = '', narrowed = false;
    // What stands on top: the dialog, and a popover that is shown over it.
    const inside = (e, top) => {
        for (let p = e; p; p = p.parentNode || p.host) if (p === top) return true;
        return false;
    };
    const tops = modals.length !== 1 ? [] : [modals[0], ...deep(document, ':popover-open')
        .filter(p => !inside(p, modals[0]))];
    const onTop = e => tops.some(top => inside(e, top));
    // A page on which JobPilot filled, chose or unticked something behind the dialog is the
    // form itself, and the dialog a step of it ("Ready? Submit"): all is read as one page.
    // *whole*: it did so on this tab before; the page may have drawn its fields again since.
    const worked = tops.length && (whole || deep(document, FIELDS).some(
        e => !onTop(e) && c?.touched.has(e)));
    // A list behind the dialog is not of the form: it does not pay for a name in the dialog.
    if (allBehind) lists = [];
    else if (tops.length && !worked) lists = lists.filter(onTop);
    for (const list of lists) stored.push(list.innerText || '', apart(list));
    // What the form says beside the notice of its job site: null where the notice is not
    // shown. *notice*: its letters. The pieces of what is said, in the order of the code:
    // each text, and what a style sheet draws before and after a box; not what is pressed
    // or filled, nor the label of a field. The notice is the run of pieces from its first
    // one on that are a part of it. What follows that run is beside it, and so is what
    // stands before it in the code and is drawn beside it or under it.
    const beside = roots => {
        if (!noticeOfSite) return [null, []];
        const plain = t => (t || '').normalize('NFKD').replace(/\p{M}/gu, '').toLowerCase()
            .replace(/[^\p{L}\p{N}]+/gu, '');
        // The notice names the system that takes the form: the name that this page gives.
        const name = new RegExp(powered, 'm').exec(
            roots.map(r => (r.innerText || '').replace(/[^\S\n]+/g, ' ')).join('\n'));
        const notice = name ? noticeOfSite.replace(/^(applicationpoweredby)linkedin/,
                                               (_, lead) => lead + plain(name[2])) : noticeOfSite;
        const pieces = [];
        const drawn = (n, side) => [...getComputedStyle(n, side).content
            .matchAll(/"((?:[^"\\]|\\.)*)"/g)].map(m => m[1]).join(' ');
        const walk = n => {
            if (n.nodeType === 3) {
                const range = document.createRange();
                range.selectNodeContents(n);
                if (plain(n.data)) pieces.push([n.data, range.getBoundingClientRect()]);
                return;
            }
            if (n.nodeType !== 1 || n.matches('script,style,noscript,template,button,select,' +
                    'option,textarea,input,[role=button],[role=option],[role=menuitem]') ||
                n.tagName === 'LABEL' && n.control) return;
            const style = getComputedStyle(n);
            if (style.display === 'none' || style.contentVisibility === 'hidden') return;
            const box = n.getBoundingClientRect();
            // The text of a picture and a tip are of the element that bears them. Not a
            // name for a screen reader: the bar of the steps bears one after the notice.
            for (const said of [drawn(n, '::marker'), drawn(n, '::before'),
                                n.getAttribute('alt'), n.getAttribute('title')])
                if (plain(said)) pieces.push([said, box]);
            for (const k of [...(n.shadowRoot?.childNodes || []), ...n.childNodes])
                if (k.nodeType !== 3 || style.visibility === 'visible') walk(k);
            if (plain(drawn(n, '::after'))) pieces.push([drawn(n, '::after'), box]);
        };
        roots.forEach(walk);
        const all = pieces.slice(0, 40).map(
            ([text]) => text.replace(/\s+/g, ' ').trim().slice(0, 200));
        let start = pieces.findIndex(([text]) =>
            plain(text).length >= 20 && notice.includes(plain(text)));
        if (start < 0) return [null, all];
        // Its first words may stand in a short piece of their own, before a link: "Your".
        let first = start, head = plain(pieces[start][0]);
        while (first > 0 && notice.includes(plain(pieces[first - 1][0]) + head))
            head = plain(pieces[--first][0]) + head;
        start = first;
        let end = start, run = '';
        while (end < pieces.length && notice.includes(run + plain(pieces[end][0])))
            run += plain(pieces[end++][0]);
        const top = pieces[start][1].top;
        return [[...pieces.slice(0, start).filter(([, box]) => box.height > 0 &&
                     box.bottom > top + 1), ...pieces.slice(end)]
            .map(([text]) => text.replace(/\s+/g, ' ').trim().slice(0, 200)), all];
    };
    // What is read says in so many words, in its order: for a frame beside a notice.
    let spoken = '', afterNotice = null, pieces = [];
    if (allBehind) {
        // A frame that stands wholly behind a modal dialog of a page above it: read as the
        // page behind that dialog is.
        out = behind;
        back = true;
        if (document.body) {
            behind.push(apart(document.body), '\uE001');
            read(document.body);
            shown = prose(document.body);
        }
        out = words;
        back = false;
    } else if (!tops.length || worked) {
        if (document.body) {
            words.push(told(document.body), apart(document.body));
            read(document.body);
            sequence(document.body);
            shown = spoken = prose(document.body);  // for a frame behind a dialog above
            [afterNotice, pieces] = beside([document.body]);
        }
    } else {
        narrowed = true;
        spoken = tops.map(prose).join('\n');
        const forms = new Set();
        for (const top of tops) {
            // The dialog itself as well: its own name, and what a style sheet draws on it.
            words.push(told(top), apart(top));
            read(top, true);
            sequence(top);
            forms.add(top.closest('form'));
            for (const e of deep(top, '*')) forms.add(e.tagName === 'FORM' ? e : e.form);
        }
        // A form that a control on top belongs to is sent whole, wherever it stands: its
        // words, its fields and what is ticked in it are read as those of the dialog are.
        // A field that stands elsewhere and belongs to a form on top is sent with it too.
        const outer = [...forms].filter(form => form && !onTop(form));
        [afterNotice, pieces] = beside([...tops, ...outer]);
        skip = onTop;
        for (const form of forms) {
            if (!form) continue;
            if (outer.includes(form)) {
                words.push(told(form), apart(form));
                read(form, true);
            }
            for (const e of form.elements)
                if (!onTop(e) && ['INPUT', 'TEXTAREA', 'SELECT'].includes(e.tagName)) control(e);
        }
        // Behind it: shown, and not to be pressed. Its words are kept apart, also those in a
        // shadow root, in an attribute or drawn by a style sheet, for what they say about
        // applying; what its controls and forms hold counts for the last look.
        skip = e => onTop(e) || outer.some(form => inside(e, form));
        out = behind;
        back = true;
        if (document.body) {
            behind.push(apart(document.body), '\uE001');  // the last block ends here
            read(document.body);
            shown = prose(document.body);
        }
        out = words;
        back = false;
        skip = null;
    }
    // A banner with no field after it is not the head of a form, and one that is drawn on
    // the form or under it is not in the head of the page.
    pictures.push(...above.filter(([, box]) => !clear(box)));
    // The links of the site's menu and footer, outside every form: they lead to other pages.
    const menu = [...document.querySelectorAll('nav a[href],header a[href],footer a[href]')]
        .filter(a => /^https?:$/.test(a.protocol) && !a.closest('form,[role=dialog],dialog') &&
            a.href.split('#')[0] !== location.href.split('#')[0] &&
            !a.closest('nav,header,footer').querySelector(
                'input:not([type=hidden],[type=search]),textarea,select'))
        .map(a => (a.innerText || a.textContent).replace(/\s+/g, ' ').trim()).filter(Boolean);
    return {menu, posting: posting.filter(([, , r]) => r.height && (postingButton ||
                clear(r) && filled.every(f => r.bottom <= f.top))).map(([text, pay]) => [text, pay]),
            words: words.join('\n'), values, hidden, state, behind: behind.join('\n'),
            listed: stored.join('\n'), ticked, tickedBehind: tickedBack, shown, narrowed,
            chosenBehind: chosenBack, said: spoken, hiddenBehind: hiddenBack, tickedAlso,
            fileValues, given, document: performance.timeOrigin, afterNotice, pieces,
            pictures: pictures.map(([name]) => name), rows, countries};
}"""
# What a closed shadow root shows. The page keeps it from its own scripts; the browser does not.
_CLOSED = r"""function () {
    const shows = n => n.nodeType === 3 ? !!n.data.trim() : n.nodeType === 1 &&
        !['STYLE', 'SCRIPT', 'SLOT', 'TEMPLATE'].includes(n.tagName) && n.checkVisibility() &&
        (n.matches('input,select,textarea,button,img,svg,canvas,iframe') ||
         [...n.childNodes].some(shows));
    return !!this.host?.checkVisibility() && [...this.childNodes].some(shows);
}"""


# French descriptions of work. "Approvisionnement" is not "approval",
# "démarche qualité" is not solicitation. Leave every surrounding word intact.
_DUTY = re.compile(
    r"\b(?:approvisionnements?|d[ée]marche (?:qualit[ée]|qh?se)|"
    r"garantir l['’]exactitude des (?:mesures|analyses|r[ée]sultats))\b", re.I)


# What a job advertisement may hold that binds whoever applies. Everything else in it says what
# the job is: 264 of 277 stored postings held a form for a duty, a benefit or the pay (2027-01-02).
_AD_TAKES = re.compile(
    r"\b(?:talent ?(?:pool|community|network|bank)|vivier|cvtheque|newsletters?|job alerts?|"
    r"alertes? (?:emploi|e-?mail)|marketing (?:e-?mails?|messages?|communications?)|"
    r"(?:application|processing|registration|training|admin\w*) fees?|"
    r"frais (?:de (?:dossier|inscription|candidature|formation|traitement|gestion)|d'inscription)|"
    r"a (?:votre|la) charge du candidat|a votre charge|bearbeitungsgebuhr\w*|"
    r"you (?:must|will|shall|need to) pay|vous (?:devez|devrez) (?:payer|regler))\b|"
    r"\b(?:share[ds]?|sharing|transmis\w*|transmett\w*|communiqu\w*|partag\w*|weitergegeben)\b"
    r".{0,60}\b(?:partners?|partenaires?|third part\w+|tiers|dritte\w*)\b")
_AD_AGREES = re.compile(
    r"\b(?:i|je|ich)\s+(?:\w+\s+)?" + _AGREES + r"\w*|\bj'\s*(?:accepte|atteste|autorise|ai\s+lu)\b|"
    r"\bje\s+(?:consens|soussigne)|\bsur\s+l'honneur\b")


# Who or what the sentence is about, and what it takes from them.
_AD_APPLICANT = re.compile(
    r"\b(?:candidates?|candidats?|applicants?|bewerber\w*|postulants?|vos donnees|ihre daten|your data)\b")
_AD_DOES = re.compile(
    r"\b(?:share[ds]?|sharing|sell|sold|transfer\w*|pass(?:ed)? on|disclos\w*|forward\w*|transmis\w*|"
    r"transmett\w*|communiquee?s?|partagee?s?|cedee?s?|vendue?s?|proposee?s?|weitergegeben|weitergabe|"
    r"weitergeleitet|authori[sz]\w*|autoris\w*|subscrib\w*|abonn\w*|inscri(?:t|ts|te|tes|vez)|"
    r"vaut|valent|emporte|implique|constitutes?|implies|means|gilt|accept\w*|agree\w*|consent\w*|"
    r"pay|pays|paid|payer|paye\w*|payez|regler|charged?|fees?|frais|kosten|zahl\w*|participation de|"
    r"background checks?|credit checks?|contact (?:their|your))\b")
_AD_SELLS = re.compile(
    r"\b(?:abonnements? (?:de|a)|subscription|debite\w*|(?:compte|account|konto) premium|premium (?:account|plan)|"
    r"preleve\w* (?:sur|apres|de)|offres? (?:commercial|promotionnel|partenaire)\w*|abgebucht|"
    r"(?:offers|jobs|offres|angebote)\b.{0,20}\b(?:by|par|per) e-?mail)\b")
# What the work asks for, in an advertisement: travel, shifts, weekends.
_AD_WORK = re.compile(
    r"\b(?:vous|you) (?:acceptez|accept|agree to) (?:les |le |des |de |d'|to )?(?:\w+ )?"
    r"(?:deplacements?|travail\w*|horaires|week-?ends?|astreintes|nuits?|shifts?|travel\w*|work\w*)\b")


def _ad_binds(said: str) -> bool:
    """Whether a sentence of an advertisement takes something from whoever applies."""
    text = _AD_WORK.sub(" ", re.sub(
        r"\bvous vous reconnaissez\b|\babonnements? (?:de |aux? )?transports?\b|"
        r"\bdebutant\w* accepte\w*\b", " ", _normal(said)))
    about = (_APPLYING.search(text) or _YOURS.search(text) or _PERSONAL.search(text)
             or _AD_APPLICANT.search(text))
    return bool(
        _AD_TAKES.search(text) or _AD_SELLS.search(text) or _AD_AGREES.search(text)
        or _YOU_AGREE.search(text) or about and _AD_DOES.search(text)
        or _BY_SENDING.search(text) and (re.search(_AGREES, text) or _LEGAL.search(text)
                                         or OPT_IN_WORDS.search(text)))


def _bare(text: str) -> str:
    return " ".join(re.findall(r"\w+", _normal(text)))


def without_the_menu(texts: list[str], menu: list[str]) -> list[str]:
    """The words without the names of links in the menu and the footer ("News", "Prices").

    Only a line that is such a name and nothing more, and that stands nowhere else: a box of
    the form can bear the same name. The browser and the block reader each give a line once.
    """
    names = Counter(_normal(name) for name in menu if not _ad_binds(name))
    shown = Counter(_normal(line) for text in texts for line in text.split("\n"))
    return ["\n".join(
        "—" if 0 < shown[_normal(line)] <= 2 * names[_normal(line)] else line
        for line in text.split("\n")) for text in texts] if names else texts


def stands_in_the_ad(said: str, ad: str) -> bool:
    """Whether a heading is of the advertisement: "Lyon, France | Quality Control".

    Each part is a line of it or stands there in two words or more, and names no person.
    """
    known, lines = f" {_bare(ad)} ", {_bare(line) for line in ad.splitlines()}
    parts = [_bare(part) for part in re.split(r"[|•·–]", said) if _bare(part)]
    return bool(parts) and not _ad_binds(said) and not re.search(_PERSON, _normal(said)) and all(
        part in lines or len(part.split()) >= 2 and f" {part} " in known for part in parts)


def without_the_ad(text: str, ad: str) -> str:
    """The words of a page without the sentences of the job's own advertisement.

    *ad*: the posting as the job site gave it. Only whole sentences that stand there word for
    word are left out, and none that binds whoever applies. An amount alone on its line says
    nothing about what it is for, so it is still judged.
    """
    known, lines = f" {_bare(ad)} ", {_bare(line) for line in ad.splitlines()}
    if len(known) < 200:
        return text

    def _left(said: str) -> str:
        bare = _bare(said)
        if not re.search(r"[^\W\d_]{4}", bare) or _ad_binds(said):
            return said
        whole = bare in lines or len(bare.split()) >= 4 and f" {bare} " in known
        return "—" if whole else said

    out, kept = [], 0
    for line in text.split("\n"):
        if _ad_binds(line):
            # Under "By applying you accept:" stands what is accepted.
            kept = 8 if _normal(line).endswith(":") else 0
        elif kept:
            kept -= 1
        else:
            line = "—" if _left(line) == "—" else " ".join(
                _left(part) for part in re.split(r"(?<=[.!?;:])\s+", line))
        out.append(line)
    return "\n".join(out)


@dataclass
class PageRead:
    words: list[str] = field(default_factory=list[str])  # of every frame
    unlisted: list[str] = field(default_factory=list[str])  # names of the values nobody was shown
    # The country lists of phone widgets among them, each by a key of its own: its name, and
    # whether it is the country of the number that JobPilot typed beside it.
    countries: dict[str, tuple[str, bool]] = field(default_factory=dict[str, tuple[str, bool]])
    # Pictures large enough to hold a sentence, with no words that code can read.
    pictures: list[str] = field(default_factory=list[str])
    # "Question" and "value" that the page shows as the two parts of one row, or as one text
    # after the other (then with a third part).
    rows: list[tuple[str, ...]] = field(default_factory=list[tuple[str, ...]])
    closed: bool = False  # something visible stands where JobPilot cannot read
    # The words that stand behind a modal dialog, of the page and of the frames there.
    behind: list[str] = field(default_factory=list[str])
    # What the lists of stored files say, and the words of the boxes that are ticked.
    listed: list[str] = field(default_factory=list[str])
    ticked: list[str] = field(default_factory=list[str])
    # Behind a modal dialog: the lines that are shown there and are no name of something to
    # press, and the words of the boxes that are ticked there.
    shown_behind: list[str] = field(default_factory=list[str])
    # The same of the frames there that are of another site, and the words of the frames of
    # another site that stand before the dialog: judged as on any page, never by the rules
    # of the job site that holds them.
    shown_foreign: list[str] = field(default_factory=list[str])
    foreign: list[str] = field(default_factory=list[str])
    # A frame of another site is shown on the page: the page is not of one site alone.
    mixed: bool = False
    # A modal dialog of a job site that was read live stands open: what is behind it was
    # not read whole.
    narrowed: bool = False
    ticked_behind: list[str] = field(default_factory=list[str])
    # What is chosen there in another way (a radio button, a pressed switch, an entry of a
    # list), each under the question of its group.
    chosen_behind: list[str] = field(default_factory=list[str])
    # What is read says in so many words, frame by frame, without the names of what can be
    # pressed or chosen.
    said: list[str] = field(default_factory=list[str])
    # What the form says beside the notice of its job site; None: the notice is not shown.
    beside_notice: list[str] | None = None
    # Every other name of the boxes that are ticked.
    ticked_also: list[str] = field(default_factory=list[str])
    # The stored files that are chosen out of sight: frame, document, number of the choice
    # as the page reader gives it, name.
    unlisted_files: list[tuple[Frame, object, int, str]] = field(
        default_factory=list[tuple[Frame, object, int, str]])
    # The e-mail addresses that the job site itself put into its own form, for an account that
    # bears the applicant's name, each with the texts that stand over its field.
    addresses: dict[str, list[str]] = field(default_factory=dict[str, list[str]])
    signature: str = ""
    posting: list[tuple[str, bool]] = field(default_factory=list[tuple[str, bool]])
    ad: str = ""  # the advertisement of the job, as its job site gave it
    menu: list[str] = field(default_factory=list[str])  # names of links in the site's menus

    def consent_words(self) -> list[str]:
        """The words to judge: without the advertisement of this job and the site's menu."""
        return [without_the_ad(text, self.ad)
                for text in without_the_menu(self._without_the_posting(), self.menu)]

    def _without_the_posting(self) -> list[str]:
        """Resolve ambiguous words only in the same posting above the newly opened form.

        Both the browser and the block reader must show the exact same standalone
        line once each. A copy in a field, attribute or condition is still judged.
        """
        if not self.posting or len(self.words) != 1:
            return self.words
        lines = [line for line in self.words[0].split("\n") if line.strip()]
        known = {line: pay for line, pay in self.posting if "\n" not in line}
        for at, raw in enumerate(lines):
            line = raw.strip()
            if line not in known:
                continue
            plain = _normal(line)
            if known[line] and re.fullmatch(r"[1-9]\d{4,5} ?(?:€|eur)", plain):
                # Below it the form can begin: "Déposez votre CV" says nothing about the pay.
                before, after = (_normal(" ".join(part)) for part in (
                    lines[max(0, at - 3):at], lines[at + 1:at + 4]))
                if _NOT_BESIDE_PAY.search(before) or _MONEY_MOVES.search(after) or (
                        _ORDERS.search(f"{before} {after}")):
                    continue
                replacement = "—"
            elif _DUTY.search(line):
                replacement = _DUTY.sub("—", line)
            else:
                continue
            if self.words[0].count(line) == 2:
                lines[at] = replacement
        return ["\n".join(lines)]

    @property
    def apart(self) -> list[str]:
        """What the frames of another site say on a page of a job site that was read live.

        These words are judged a second time as on any page: no rule that was written for
        the job site's own page excuses a line of a frame that the site does not write.
        """
        return [*self.foreign, *priced(self.shown_foreign, measured=False)]

    @property
    def beyond(self) -> list[str]:
        """What stands behind a modal dialog and is judged as the words of the form are.

        A line that may speak of the form or of the applicant, wherever it stands there. A
        line that is shown there in so many words (no name of a link, a button or a choice)
        and names a price that is no pay. And what is chosen there, by its words. A box that
        is ticked there and a hidden field that says yes there are not judged by their words:
        they are values that nobody was shown (`unlisted`).
        """
        return list(dict.fromkeys([
            *about_applying(self.behind), *priced(self.shown_behind),
            *priced(self.shown_foreign, measured=False), *self.chosen_behind]))


def step_lines(read: PageRead, measured: bool) -> tuple[list[str], list[str], list[str]]:
    """What a step says about sending, kept for the send: the step may be gone by then.

    *measured*: the step stands on the own page of a job site that was read live. Three
    lists: the lines by the rule of that page; the lines that are judged by the rule of any
    page at every send (a step on another page, and on a page of the job site what a frame
    of another site says); and the lines of a step on the job site by the rule of any page,
    which count when the send is elsewhere. A rule of the job site excuses a line only
    where the step and the send both stand on that site, in a frame that the site writes.
    """
    said = [*read.consent_words(), *read.beyond]
    strict = conditions(said)
    if not measured:
        return strict, strict, []
    return conditions(said, measured=True), conditions(read.apart), strict


def lines_apart(always: list[str], elsewhere: list[str], measured: bool) -> list[str]:
    """The kept lines of the steps that the send judges by the rule of any page.

    *always*, *elsewhere*: the second and third list of `step_lines`, of all the steps.
    *measured*: the send stands on the own page of a job site that was read live.
    """
    return [*always, *([] if measured else elsewhere)]


def _closed_roots(node: dict):
    stack = [node]
    while stack:
        node = stack.pop()
        for root in node.get("shadowRoots", ()):
            if root.get("shadowRootType") == "closed":
                yield root["backendNodeId"]
        stack += [*node.get("shadowRoots", ()), *node.get("children", ())]
        if inner := node.get("contentDocument"):
            stack.append(inner)


async def _shows_closed(page: Page, *, any_root: bool = False) -> bool:
    """Whether a closed shadow root shows something, or exists at all for the entry guard."""
    for frame in page.frames:
        try:
            session = await page.context.new_cdp_session(
                page if frame is page.main_frame else frame)
        except PlaywrightError:
            if frame is page.main_frame:
                raise
            continue  # It shares the process of its page, whose tree holds it.
        try:
            tree = await session.send("DOM.getDocument", {"depth": -1, "pierce": True})
            for node in _closed_roots(tree["root"]):
                if any_root:
                    return True
                found = await session.send("DOM.resolveNode", {"backendNodeId": node})
                said = await session.send("Runtime.callFunctionOn", {
                    "functionDeclaration": _CLOSED, "returnByValue": True,
                    "objectId": found["object"]["objectId"]})
                if said["result"].get("value") is not False:
                    return True
        finally:
            await session.detach()
    return False


def _hidden_choice(name: str, value: str) -> bool:
    """Whether a hidden field says yes to something the page does not show."""
    if value.strip().casefold() in {"", "0", "false", "no", "off", "null", "none"}:
        return False
    text = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", f"{name} {value}")
    named = _normal(re.sub(r"[\W_]+", " ", re.sub(r"(?<=[a-z])(?=[A-Z])", " ", name)))
    if re.search(r"\b(?:resume|cv|curriculum|lebenslauf|cover letter|profile)\b", named):
        return True  # A document that the site chose.
    # The key by which a site knows its own form again: its letters mean nothing.
    if re.search(r"\b(?:csrf|xsrf|anti ?forgery|authenticity token|request verification token|"
                 r"view ?state\w*|event validation)\b", named):
        return False
    return _says_more(_normal(re.sub(r"[\W_]+", " ", text)))


async def read_step(page: Page, facts: list[Fact] | tuple[()] = ()) -> PageRead:
    """The words of every frame, the names of the values nobody was shown, and the pictures."""
    return await _read(page, facts)


# The boxes of a sign-up page: [label, ticked, required].
_BOXES = r"""() => {
    const found = [], scan = root => {
        for (const e of root.querySelectorAll('*')) {
            if (e.shadowRoot) scan(e.shadowRoot);
            if (e.matches('input[type=checkbox],[role=checkbox],[role=switch]') &&
                e.checkVisibility())
                found.push([[...(e.labels || [])].map(l => l.innerText).join(' ').trim() ||
                    e.ariaLabel || e.innerText || e.name || 'a box',
                    e.checked ?? e.getAttribute('aria-checked') === 'true',
                    e.required || e.getAttribute('aria-required') === 'true']);
        }
    };
    scan(document);
    return found;
}"""
_PROVES_ADDRESS = re.compile(
    r"\b(?:verif\w*|confirm\w*|bestatig\w*|uberpruf\w*|check (?:your|the)|members?)\b")


# "By creating an account you agree to ...": the press of that page, as "by applying" is of a form.
_MY_ACCOUNT = (r"(?:(?:an?|my|your|this|new|un|mon|votre|ce|ein(?:es)?|ihre?s?) )*"
               r"(?:account|profile|compte|profil|espace candidat|kontos?|profils?)\b")
_BY_JOINING = re.compile(
    rf"\b(?:by|when) (?:creating|opening|registering(?: for)?|signing up(?: for)?)(?: {_MY_ACCOUNT})?|"
    rf"\bby (?:clicking|pressing)(?: on)? \W*(?:create|open|register|sign up)(?: {_MY_ACCOUNT})?|"
    rf"\ben (?:creant|ouvrant) {_MY_ACCOUNT}|\ben (?:vous|m') ?inscrivant|"
    rf"\b(?:mit der|durch die) (?:erstellung|eroffnung|registrierung)(?: {_MY_ACCOUNT})?")
# Advertising that comes with the account, whatever the same sentence says about its proof.
_ADVERTISES = re.compile(
    r"\b(?:marketing|offers?|offres?|partner\w*|partenaires?|commercial\w*|promotion\w*|newsletters?|"
    r"weekly|daily|monthly|werbung|angebot\w*|publicit\w*|alerts?|alertes?)\b(?=.*\be-?mails?\b)|"
    r"\be-?mails?\b(?=.*\b(?:marketing|offers?|offres?|partner\w*|partenaires?|commercial\w*|"
    r"promotion\w*|newsletters?|weekly|werbung|angebot\w*)\b)")
_PROMISES = re.compile(
    r"\b(?:you (?:will|ll) (?:receive|get)|we (?:will|ll) send|vous recevrez|nous vous enverrons|"
    r"sie erhalten|wir senden)\b")
# The mail that proves the address of the new account.
_PROOF_MAIL = re.compile(
    r"\b(?:you (?:will|ll) (?:then )?(?:receive|get)|we (?:will|ll) send you|vous (?:recevrez|allez recevoir)|"
    r"sie erhalten)\b[^.]{0,30}\b(?:e-?mails?|link|lien)\b(?=[^.]*\b(?:verif\w*|confirm\w*|activ\w*|"
    r"bestatig\w*|aktivier\w*)\b)")


def _joins_only(sentence: str) -> bool:
    return notice_only(_BY_JOINING.sub(" ", _normal(sentence)))


async def account_asks_more(page: Page) -> list[str]:
    """What a sign-up page would bind the owner to beside its terms and privacy notice."""
    read = await read_page(page)
    boxes = [box for frame in page.frames for box in await frame.evaluate(_BOXES)]
    left = [label for label, ticked, required in boxes if notice_only(label)
            or not ticked and not required and _only_offers(label)]
    # Judged as on any page, on a job site that was read live as well: JobPilot opens no
    # account there, and what such a page excused would be kept nowhere.
    found = accepted_by_sending([*read.words, *read.beyond, *read.apart], left)
    offered = {_normal(label) for label in left}
    found += [s for text in (*read.words, *read.beyond, *read.apart)
              for s in re.split(r"(?<=[.!?;])\s+|\n", _normal(text))
              if _PROMISES.search(s) and _ADVERTISES.search(s) and not any(s in box for box in offered)]
    said = [s for s in dict.fromkeys(found)
            if not (notice_only(s) or _joins_only(s))
            and (_ADVERTISES.search(_normal(s))
                 or _says_more(_PROVES_ADDRESS.sub(" ", _PROOF_MAIL.sub(" ", s))))]
    return list(dict.fromkeys([
        *said, *read.unlisted, *unproven_countries(read.countries),
        *(["a part of the page could not be read"] if read.closed else []),
        *(f"a picture without a text description ({name})" for name in read.pictures),
        *(label for label, ticked, _ in boxes if ticked and not notice_only(label)),
    ]))


# A word by which somebody is addressed, or a degree or gender in place of one. A job has none.
_HONORIFIC = re.compile(
    r"\b(?:mr|mrs|ms|miss|mx|mister|sir|madam|madame|mme|mlle|mademoiselle|monsieur|m|frau|herr|"
    r"hr|fr|herrn|pr|sr|sra|senor|senora|lord|lady|mag|mgr|dott|sig|non-binary|manner|"
    r"dr|doctor|docteur|doktor|prof|professor|professeur|phd|ing|maitre|rev|"
    r"female|male|woman|man|femme|homme|weiblich|mannlich|divers|other|autre)\b")


def contradicts(
    texts: list[str], answers: list[tuple[str, str]], facts: list[Fact],
    rows: Sequence[tuple[str, ...]] = (), measured: bool = False,
) -> list[str]:
    """The lines "Question: value" of a summary that show another value than the owner's.

    *rows*: a question and a value that the page shows as the two parts of one row, as a
    summary in a table or a list does. A value that a script changed when its step left the
    page shows only there.
    """
    given = {" ".join(re.findall(r"\w+", _normal(asked))): value for asked, value in answers}
    found = []
    lines = [line for text in texts for line in _lines(text)]
    shown_as = [(line, *line.partition(":")[::2]) for line in lines if ":" in line]
    # "First name - Robert". A mark such as "*" or "(optional)" beside a label is no value.
    shown_as += [(line, *parts) for line in lines if ":" not in line
                 for parts in [re.split(r"\s[-–—]\s", line, maxsplit=1)]
                 if len(parts) == 2 and _content(parts[1])]

    def label(text: str):  # the next label of a list of labels, not the value of the one before
        return " ".join(re.findall(r"\w+", _normal(text))) in given or any(
            plain_identity(_MARK.sub(" ", _normal(text)), fact) for fact in facts)

    shown_as += [(f"{asked}: {shown}", asked, shown) for asked, shown, *loose in rows
                 if _content(shown) and not (loose and label(shown))]
    for line, asked, shown in shown_as:
        if not shown.strip() or len(asked) > 100:
            continue
        # "Location: Nantes" is mostly the place of the job. And "Your title: Engineer" is a
        # job, of which a stored "Title: Ms" says nothing, on the own page of a job site that
        # was read live (2027-01-02: the work experience that it adds from its profile).
        wanted = [fact.value for fact in facts if plain_identity(asked, fact)
                  and _normal(fact.meaning) not in {"location", "linkedin url"}
                  and (_normal(fact.meaning) not in {"title", "titre", "titel"}
                       or not measured or _normal(asked).strip() not in {"your title", "votre titre"}
                       or _HONORIFIC.search(_normal(shown)) or len(shown.strip()) < 4
                       or shown.strip().endswith(".")
                       or not _HONORIFIC.search(_normal(fact.value)))]
        wanted += [given[key] for key in [" ".join(re.findall(r"\w+", _normal(asked)))]
                   if key in given]
        if wanted and not any(same_value(value, shown) for value in wanted):
            found.append(line)
    return list(dict.fromkeys(found))


# What the country list of a phone widget is called, and nothing else.
_PHONE_LIST = frozenset(
    """
    phone telephone mobile number country code dial dialling dialing calling prefix
    pays indicatif telephonique numero prefixe du de le la
    land landesvorwahl landervorwahl vorwahl telefon telefonnummer mobilnummer handynummer der
    """.split()
)
# One of these says that the list belongs to a phone. "Country" and "Country code" may ask where
# the applicant lives.
_OF_A_PHONE = re.compile(
    r"\b(?:phone|telephon\w*|mobile|dial\w*|calling|indicatif|telefon\w*|\w*vorwahl|"
    r"mobilnummer|handynummer)\b")
_PHONE = r"\+?[\d\s()./-]+"


def country_of_phone(name: str, value: str, label: str, shown: str, facts: list[Fact]) -> bool:
    """Whether a list beside a phone field shows the country of a stored number that the
    field holds.

    A phone widget sets this list by itself when a number is typed. Nobody chose it, and it
    adds nothing to the number: its *value* is the country of the number as an ISO code, or
    its *value* or *label* gives the dialling code. *shown* is what the phone field holds.
    A number stored without its country proves none.
    """
    words = re.findall(r"[^\W\d_]+", _normal(re.sub(r"(?<=[a-z])(?=[A-Z])", " ", name)))
    if not words or not all(word in _PHONE_LIST for word in words):
        return False
    if len(label) > 60 or _says_more(_normal(label)) or not re.fullmatch(_PHONE, shown.strip()):
        return False
    for fact in facts:
        number = abroad(fact.value)
        region = phonenumbers.region_code_for_number(number) if number is not None else None
        if number is None or not region:
            continue
        # "+49", or "Germany (+49)": one code with its "+", not a row number.
        code, said = [str(number.country_code)], [
            re.findall(r"(?<![\w+])\+ ?(\d{1,3})(?!\d)", text) for text in (value, label)]
        if re.fullmatch(r"[A-Za-z]{2}", value.strip()):
            same = value.strip().upper() == region and said[1] in ([], code)
        else:
            same = (said[0] or said[1]) == code and said[1] in ([], code)
        if not same:
            continue
        try:
            typed = phonenumbers.parse(re.sub(r"^00", "+", shown.strip()), region)
        except phonenumbers.NumberParseException:
            continue
        if phonenumbers.is_number_match(typed, number) == phonenumbers.MatchType.EXACT_MATCH:
            return True
    return False


def unproven_countries(countries: dict[str, tuple[str, bool]]) -> list[str]:
    """The names of the country lists that are not proven by the number beside them."""
    return list(dict.fromkeys(name for name, proven in countries.values() if not proven))


# Whether a frame stands outside the one modal dialog of the page that holds it, and in no
# popover that is shown over it. A shadow root is crossed like any box.
_BEHIND = """e => { const modals = [...e.ownerDocument.querySelectorAll('dialog')]
    .filter(d => d.matches(':modal'));
    if (modals.length !== 1) return false;
    const on = n => { for (let p = n; p; p = p.parentNode || p.host)
        if (p === modals[0] || p.matches?.(':popover-open')) return true;
        return false; };
    if (on(e)) return false;
    // Where JobPilot worked behind the dialog, the page is the form: all of it is read.
    const touched = e.ownerDocument.defaultView.__jobpilotHarness?.touched;
    const worked = root => [...root.querySelectorAll('*')].some(n =>
        n.shadowRoot && worked(n.shadowRoot) || touched?.has(n) && !on(n) &&
        !n.matches('button,a,[type=button],[type=submit],[type=reset],[type=image]'));
    return !worked(e.ownerDocument); }"""


async def _behind_a_dialog(frame: Frame) -> bool:
    """Whether a modal dialog of a page above keeps everybody out of this frame."""
    while frame.parent_frame is not None:
        if not site_policy.by_dialog(frame.parent_frame):
            frame = frame.parent_frame
            continue  # A dialog of that page keeps nobody out, as far as the send check goes.
        try:
            element = await frame.frame_element()
            try:
                if await element.evaluate(_BEHIND):
                    return True
            finally:
                await element.dispose()
        except PlaywrightError:
            return False  # It is gone or not reachable: it is read like any frame.
        frame = frame.parent_frame
    return False


# Whether an iframe has a box on the page. The frames of other sites on the live form of a
# job site (trackers, an invisible reCAPTCHA) have none: no size, `display:none` or
# `visibility:hidden`. A frame that is only transparent has one.
_FRAME_SHOWN = """e => {
    const box = e.getBoundingClientRect();
    return box.width > 0 && box.height > 0 && e.checkVisibility({checkVisibilityCSS: true});
}"""

# Whether a modal dialog stands open in this document, in a shadow tree as well. Each rule
# that reads a page by its dialog (the page reader, the titles above a field, the search for
# an upload button, the send check) needs one: where none is open, none of them had an effect.
_DIALOG_OPEN = """() => {
    const open = root => [...root.querySelectorAll('*')].some(
        e => e.matches('dialog:modal') || e.shadowRoot && open(e.shadowRoot));
    return open(document);
}"""


async def dialog_open(page: Page) -> bool:
    """Whether a modal dialog stands open in a frame that is read by its dialog."""
    for frame in page.frames:
        if not site_policy.by_dialog(frame):
            continue
        try:
            if await frame.evaluate(_DIALOG_OPEN):
                return True
        except PlaywrightError:
            continue  # The frame is gone: no rule read it either.
    return False


async def _shown_frame(frame: Frame) -> bool:
    """Whether a frame, and each frame that holds it, has a box on the page."""
    while frame.parent_frame is not None:
        try:
            element = await frame.frame_element()
            try:
                if not await element.evaluate(_FRAME_SHOWN):
                    return False
            finally:
                await element.dispose()
        except PlaywrightError:
            return True  # It cannot be told: it counts as shown.
        frame = frame.parent_frame
    return True


async def of_two_sites(page: Page) -> bool:
    """Whether a page is not of a job site that was read live alone.

    Its address is another one, or a frame of another site has a box on it. Asked at every
    look, apart from what is read there: a read may fail, and a page may show no form.
    """
    if not site_policy.dialog_form(page.url):
        return True
    for frame in page.frames:
        if not site_policy.by_dialog(frame) and await _shown_frame(frame):
            return True
    return False


# A line under a name that is no headline of a card, but speaks of an address or of somebody.
_NO_HEADLINE = re.compile(
    r"\b(?:we|us|please|write|send|contact|e-?mails?|copy|employer|person|notify|company|firm|hr|"
    r"nous|veuillez|ecrire|envoyer|prevenir|personne|entreprise|societe|benachrichtigen|firma|"
    r"employeur|wir|bitte|senden|arbeitgeber)\b")


async def _account_addresses(
    frame: Frame, words: str, given: Sequence[tuple[str, str, int, list[str]]],
    facts: Iterable[Fact],
) -> dict[str, list[str]]:
    """The applicant's e-mail addresses that a job site chose by itself in its own form.

    They are those of the signed-in account (live 2027-01-02: the account was older than the
    address in the profile). Only from a list, which a browser does not fill in, and with no
    other address in it: between two the applicant chooses. And only for an account that bears
    the applicant's name, on the card above the fields or in the fields for it.
    With each address the texts over its field: see :func:`account_address`.
    """
    known = {_normal(fact.meaning): fact for fact in facts if fact.value}
    found = [(value, node) for label, value, node, listed in given
             if listed == [value] and plain_identity(label, Fact("", "email", ""))]
    if not found:
        return {}
    full = known.get("full name")
    card = full is not None and any(
        _normal(line).strip() == _normal(full.value).strip() for line in words.splitlines())
    parts = [known.get("first name"), known.get("last name")]
    if not card and not all(part is not None and any(
            plain_identity(label, part) and _normal(value) == _normal(part.value)
            for label, value, *_ in given) for part in parts):
        return {}
    own: dict[str, list[str]] = {}
    for value, node in found:
        titles = cast("Titles", await titles_above(frame, node))
        kept = _without_name_card(titles, full.value if full else "")
        over = [title for said in kept.values() for title in said]
        # What was taken for the headline and the place of the card, and is none.
        over += [line for line in titles.get("sentence", ()) if line not in over
                 and _NO_HEADLINE.search(_normal(line))]
        own.setdefault(value, []).extend(over)
    return own


def account_address(over: Iterable[str], *own: str) -> bool:
    """Whether the texts over the field of an address all leave it the applicant's: they hold
    nothing but neutral words, a bare count and the whole title or company of the job (*own*).
    "Your manager" is another person, also above the form for a "Project manager"."""
    names = [name for name in (" ".join(_normal(name).split()) for name in own) if name and (
        " " in name or not re.search(_PERSON, name))]

    def _left(text: str) -> str:
        for name in names:
            text = re.sub(rf"(?<!\w){re.escape(name)}(?!\w)", " ", text)
        return text

    left = [_left(" ".join(_normal(text).split())) for text in over]
    return all(_COUNT.fullmatch(text) or _content(text) <= _OWN_TITLES and not re.search(
        _PERSON, text) for text in left)


#: The advertisement of the job whose form stands on a tab.
ADS: weakref.WeakKeyDictionary[Page, str] = weakref.WeakKeyDictionary()


async def _read(page: Page, facts: list[Fact] | tuple[()] = ()) -> PageRead:
    # "The dialog, and what stands behind it" only on the own form of a job site where that
    # was read live, and not on a tab where JobPilot worked outside every modal dialog.
    # Frame by frame: an employer's frame on a page of that site is read whole.
    worked = worked_outside(page)
    notice, read = _notice_letters(page.url), []
    own = {}
    for frame in page.frames:
        own[frame] = site_policy.by_dialog(frame)
        whole = worked or not own[frame]
        behind = not worked and await _behind_a_dialog(frame)
        read.append((frame, behind, await frame.evaluate(
            READ_PAGE, {"whole": whole, "behind": behind, "notice": notice,
                        "powered": _POWERED, "found": _FOUND_JOB.pattern})))
    frames = [f for _, behind, f in read if not behind]
    # Each frame that was read and each one that came since.
    mixed = any([await _shown_frame(frame) for frame in dict.fromkeys([*own, *page.frames])
                 if not site_policy.by_dialog(frame)])
    addresses: dict[str, list[str]] = {}
    for frame, back, f in read:
        if own[frame] and not back:
            for address, over in (await _account_addresses(
                    frame, f["words"], f["given"], facts)).items():
                addresses.setdefault(address, []).extend(over)
    marked = [label for _, _, f in read for label in f["tickedBehind"]]
    chosen = [label for _, _, f in read for label in f["chosenBehind"] if label]
    return PageRead(
        [f["words"] for f in frames],
        [*(name for f in frames for name in [
            *f["values"], *(name or "a hidden field" for name, value in f["hidden"]
                            if _hidden_choice(name, value))]),
         # A box that is ticked behind a modal dialog: nobody ticked it in this form.
         *(f"{' '.join(label.split())[:80] or 'a box'} (ticked behind the dialog)"
           for label in marked),
         # A hidden field there that says yes: a script may send it with the form.
         *(f"{name or 'a hidden field'} (hidden behind the dialog)"
           for _, _, f in read for name, value in f["hiddenBehind"]
           if _hidden_choice(name, value))],
        {key: (name, typed and country_of_phone(name, value, label, shown, list(facts)))
         for f in frames for key, name, value, label, shown, typed in f["countries"]},
        list(dict.fromkeys(name for f in frames for name in f["pictures"])),
        [tuple(row) for f in frames for row in f["rows"]],
        behind=(behind := [
            _without_help_links(f["behind"], frame.url if own[frame] else "")
            for frame, _, f in read if f["behind"]]),
        listed=[f["listed"] for f in frames if f["listed"]],
        # What is ticked is read in every frame: a script may send a box from anywhere.
        ticked=[label for _, _, f in read for label in f["ticked"]],
        shown_behind=(shown := [
            f["shown"] for frame, back, f in read
            if own[frame] and (back or f["narrowed"]) and f["shown"].strip()]),
        shown_foreign=(apart := [
            f["shown"] for frame, back, f in read
            if not own[frame] and (back or f["narrowed"]) and f["shown"].strip()]),
        foreign=[f["words"] for frame, back, f in read if not back and not own[frame]],
        mixed=mixed,
        narrowed=any(back or f["narrowed"] for _, back, f in read) or await dialog_open(page),
        ticked_behind=marked,
        chosen_behind=chosen,
        said=[f["said"] for f in frames if f["said"].strip()],
        beside_notice=_beside_notice(frames, own_page(page.url)),
        ticked_also=[name for _, _, f in read for name in f["tickedAlso"]],
        addresses=addresses,
        posting=frames[0]["posting"] if len(read) == len(frames) == 1 else [],
        ad=ADS.get(page, ""),
        menu=[name for f in frames for name in f["menu"]],
        unlisted_files=[(frame, f["document"], node, name) for frame, back, f in read
                        if not back for name, node in f["fileValues"]],
        # What stands behind the dialog may change as it likes, a frame there as well: its
        # menus and counters do. What it says that the owner would have to read may not, nor
        # may its fields or what is ticked there.
        signature=hashlib.sha256(json.dumps([
            *([frame.url, {**f, "behind": "", "shown": "", "given": ""}] for frame, back, f in read if not back),
            # A frame behind the dialog: its fields, and what is hidden or chosen in it.
            *([frame.url, f["state"], f["hiddenBehind"], f["chosenBehind"]]
              for frame, back, f in read if back),
            about_applying(behind), priced(shown), priced(apart, measured=False), marked,
            mixed,  # A frame of another site that gets its box after the check is a change.
        ]).encode()).hexdigest(),
    )


async def read_page(page: Page, facts: list[Fact] | tuple[()] = ()) -> PageRead:
    """Everything the page says and holds. The last look before the click compares it all.

    *facts*: the stored facts. A phone number among them proves the country of its widget.
    """
    read = await _read(page, facts)
    read.closed = await _shows_closed(page)
    return read


# ── What stands above a field ─────────────────────────────────────────────────

# Another person, or a role that another person has.
_PERSON = (
    r"\b(?:emergency|referr\w*|recommend\w*|witness\w*|temoins?|recommand\w*|empfohlen\w*|"
    r"empfehl\w*|"
    r"zeugen?|in case of|next of kin|refere\w*|references?|managers?|supervisors?|boss|"
    r"parents?|"
    r"spouses?|husband|wife|guardians?|relatives?|colleagues?|friends?|mother|father|child|"
    r"children|"
    r"dependants?|dependents?|contact persons?|recruiters?|beneficiar\w*|"
    r"urgence|referents?|responsables?|superieurs?|conjoint\w*|epoux|epouse|mari|femme|tuteur\w*|"
    r"tutrice|mere|pere|proches?|enfants?|collegues?|personnes? a (?:contacter|prevenir)|"
    r"parraine\w*|"
    r"notfall\w*|referenz\w*|vorgesetzte\w*|eltern\w*|ehepartner\w*|ehegatt\w*|ehefrau|ehemann|"
    r"partner|angehorige\w*|kontaktperson\w*|ansprechpartner\w*|vormund|mutter|vater|kind\w*|"
    r"kollege\w*)\b"
)
_ABOVE = r"""([node, person, byDialog]) => {
    const c = window.__jobpilotHarness, found = {inside: [], outside: [], sentence: []};
    const plain = t => t.normalize('NFKD').replace(/[\u0300-\u036f]/g, '').toLowerCase();
    const text = e => (e.innerText || e.textContent || '').replace(/\s+/g, ' ').trim();
    const field = 'input:not([type=hidden]),select,textarea,button[type=button][aria-haspopup=listbox]';
    const titles = 'h1,h2,h3,h4,h5,h6,[role=heading],legend,[class*=title i],[class*=heading i],' +
        '[class*=header i],[class*=legend i],[id*=title i],[id*=heading i],b,strong,dt';
    const level = e => /^H\d$/.test(e.tagName) ? +e.tagName[1] :
        e.getAttribute('role') === 'heading' ? +(e.getAttribute('aria-level') || 2) : 7;
    const add = (where, said) => {
        said = said?.replace(/\s+/g, ' ').trim();
        if (said && !found[where].includes(said)) found[where].push(said.slice(0, 200));
    };
    let e = c.nodes.get(node);
    if (!e?.isConnected) return {inside: ['unknown'], outside: []};
    const form = e.form || c.closest(e, 'form');
    // The field's own hints, when they speak of another person.
    const hints = [e.placeholder, e.title, ...(e.getAttribute('aria-describedby') || '').split(/\s+/)
        .map(id => id && e.getRootNode().getElementById?.(id)?.textContent)];
    // Also a hint that is a sentence: it can say whom the field is about without a role.
    for (const hint of hints)
        if (hint && RegExp(person).test(plain(hint))) add('inside', hint);
        else if (hint && hint.trim().split(/\s+/).length >= 4) add('sentence', hint);
    // A text that is neither a title nor a label, such as "Whom should we call if something
    // happens to you?". It counts for the fields after it, back to the nearest heading, and
    // for the field before it when it stands in that field's own box, as a hint does. The
    // label and the hints of another field are that field's.
    const apart = 'script,style,noscript,template,option,select,textarea,nav,svg,' +
        '[aria-hidden=true],[role=alert],[role=status],[aria-live],[role=radio],' +
        '[role=checkbox],[role=option],[role=switch],[role=listbox],[role=combobox],' +
        '[role=menu],[role=menuitem],[role=tab]';
    const modals = [...document.querySelectorAll('dialog')].filter(d => d.matches(':modal'));
    const behind = n => {
        if (!byDialog || modals.length !== 1) return false;
        for (let p = n; p; p = p.parentNode || p.host) if (p === modals[0]) return false;
        return true;
    };
    const real = n => level(n) < 7 && n.checkVisibility() && !n.closest('nav') && !behind(n);
    const sentences = e => {
        const mine = f => f === e || !!e.name && f.name === e.name && f.type === e.type &&
            ['radio', 'checkbox'].includes(e.type);
        const named = (e.getAttribute('aria-labelledby') || '').split(/\s+/).filter(Boolean)
            .map(id => e.getRootNode().getElementById?.(id)).filter(Boolean);
        const counts = n => {
            const p = n.parentElement;
            if (!p || !/\p{L}{2}/u.test(n.data) || !p.checkVisibility() || behind(p) ||
                p.closest(apart) || named.some(l => l.contains(p))) return false;
            // A short text in a title is judged as a title, below.
            const title = p.closest(titles);
            if (title && text(title).length <= 200) return false;
            // "Help" and "Edit" say nothing about the field; a sentence in a link can.
            const press = p.closest('button,a,[role=button],[role=link]');
            if (press && text(press).split(/\s+/).length < 4) return false;
            const label = p.closest('label');
            if (label && (label.control || label.querySelector(field))) return false;
            for (let b = p; b; b = b.parentElement)
                if (b.querySelector(field)) return b.contains(e);
            return true;
        };
        // The field's own box: the largest one around it that holds no other field.
        let box = e;
        while (box.parentElement && !box.parentElement.matches('form,body,html') &&
               [...box.parentElement.querySelectorAll(field)].every(mine))
            box = box.parentElement;
        const root = e.getRootNode();
        const walker = document.createTreeWalker(root.documentElement || root, 5);
        let before = [], passed = false;
        const after = [];
        for (let n = walker.nextNode(); n; n = walker.nextNode()) {
            if (n === e) { passed = true; continue; }
            if (n.nodeType === 1) {
                if (!passed) { if (real(n)) before = []; }
                else if (!box.contains(n) || n.checkVisibility() &&
                         (n.matches(titles) || n.matches(field) && !mine(n))) break;
            } else if (passed ? counts(n) : n.data.trim()) (passed ? after : before).push(n);
        }
        for (const n of [...before.filter(counts).slice(-60), ...after.slice(0, 20)])
            add('sentence', n.data);
    };
    for (; e; e = e.getRootNode().host) {
        const root = e.getRootNode(), where = n => form && form.contains(n) ? 'inside' : 'outside';
        for (let p = e.parentElement; p; p = p.parentElement) {
            const to = where(p) === 'inside' && p !== form ? 'inside' : 'outside';
            if (p.tagName === 'FIELDSET') add(to, p.querySelector(':scope > legend')?.innerText);
            if (p.matches('[role],section,article,fieldset,form,dialog')) {
                add(to, p.getAttribute('aria-label'));
                for (const id of (p.getAttribute('aria-labelledby') || '').split(/\s+/))
                    if (id) add(to, root.getElementById?.(id)?.textContent);
            }
        }
        sentences(e);
        let above = 99;
        for (const t of [...root.querySelectorAll('*')].reverse()) {
            if (above <= 1) break;
            if (!(t.compareDocumentPosition(e) & Node.DOCUMENT_POSITION_FOLLOWING) ||
                t.contains(e) || !t.checkVisibility() || t.querySelector(field) ||
                t.closest('label,option,nav') || behind(t)) continue;
            const said = text(t);
            if (!said) continue;
            // A short text about another person counts up to the next real heading.
            const other = !t.children.length && said.length <= 80 &&
                RegExp(person).test(plain(said));
            if (other && above >= 7) { above = Math.min(above, level(t)); add(where(t), said); }
            // The legend of a group of choices is the question of those choices: it is no
            // heading of the fields after them, unless it speaks of another person.
            const group = t.closest('legend')?.closest('fieldset');
            const inputs = group && !group.contains(e) ? [...group.querySelectorAll(field)] : [];
            if (inputs.length && inputs.every(f => ['radio', 'checkbox'].includes(f.type)) &&
                !RegExp(person).test(plain(said))) continue;
            if (said.length > 200) continue;
            if (level(t) >= above || !t.matches(titles) || t.closest('button,a')) continue;
            if (['B', 'STRONG'].includes(t.tagName) && text(t.parentElement) !== said) continue;
            above = level(t);
            add(where(t), said);
        }
    }
    return found;
}"""


async def titles_above(frame: Frame, node: int) -> dict[str, list[str]]:
    """What stands over a field: the headings and group names ``inside`` its form and
    ``outside`` of it, and each ``sentence`` between the field and the nearest heading."""
    return await frame.evaluate(_ABOVE, [node, _PERSON, site_policy.by_dialog(frame)])


# Headings that only say that the applicant's own details or some questions follow.
_NEUTRAL = frozenset(
    """
    personal contact info information informations details detail data about yourself me profile
    basic general additional further other more question questions section step part page
    application apply applying applicant candidate job position role resume cv upload document
    documents attachment attachments cover letter add answer these from employer review identity
    address phone email mail name required field fields form start complete here work experience
    professional education skill skills language languages availability motivation
    coordonnee coordonnees personnelle personnelles personnel generale generales complementaire
    complementaires supplementaire supplementaires etape candidature postuler candidat formulaire
    identite adresse telephone propos moi poste emploi offre document piece pieces jointe jointes
    lettre experience experiences professionnelle professionnelles formation competence
    competences langue langues disponibilite champ champs obligatoire obligatoires
    personliche personlichen angabe angaben daten kontakt kontaktdaten kontaktinformationen
    allgemeine zusatzliche weitere frage fragen schritt bewerbung bewerber bewerben stelle
    formular lebenslauf anschreiben unterlagen dokumente anlagen person ausbildung
    berufserfahrung sprachen kenntnisse verfugbarkeit pflichtfelder
    submit send now today let us get started tell interested join our team ready
    fill provide following below above marked mark asterisk star indicates all mandatory optional
    remplir renseigner suivant suivants dessous ci marques marque asterisque tous toutes requis
    obligatoirement facultatif facultatifs merci
    ausfullen folgenden markiert markierte stern sternchen alle pflicht pflichtfeld optional
    freiwillig feld felder gekennzeichnet gekennzeichnete suivi suivis followed
    yes no oui non ja nein
    summary overview finish done confirmation recapitulatif validation envoi verification
    zusammenfassung ubersicht abschluss prufung
    von sur
    envoyer envoyez maintenant parlez nous rejoignez rejoindre equipe interesse
    absenden jetzt uber unser unserem team mitmachen
    """.split()
)


def _without_name_card(titles: Titles | None, name: str) -> Titles:
    """The texts over a field without the applicant's own card: name, headline and place.

    The first step of LinkedIn's form shows the card of the signed-in profile above its fields
    (live 2026-12-30). Only right under a neutral title (a heading is judged apart), only with
    the exact name of the applicant, and only the two short lines after it.
    """
    titles = dict(titles or {})
    said = list(titles.get("sentence", ()))
    for i, line in enumerate(said):
        if name.strip() and _normal(line).strip() == _normal(name).strip() and (
                not i or _content(said[i - 1]) <= _OWN_TITLES):
            end = i + 1
            while end < len(said) and end < i + 3 and len(said[end]) <= 80 and not (
                    re.search(r"[?:*]\s*$", said[end])):
                end += 1
            titles["sentence"] = said[:i] + said[end:]
            break
    return titles


# "0 of 20 characters" beside a field counts what is typed there.
_COUNTER = re.compile(
    r"[\d\s/]*(?:(?:of|sur|von|de)\s+\d+\s+)?(?:characters?|caracteres?|zeichen)"
    r"(?:\s+(?:left|remaining|max|maximum|restants?|ubrig))?\.?")


def _other_title(titles: Titles | None, question: str, fact_meaning: str, own: str) -> str:
    """The text that says that the field is not about the applicant, or not about this.

    *own*: the title of the job and its company, which many pages repeat above the form.
    """
    if not titles:
        return ""
    known = _content(own) | _content(question) | _content(fact_meaning)
    for where, said in titles.items():
        for title in said:
            if _COUNTER.fullmatch(_normal(title).strip()):
                continue
            # "Project manager" above the form is the job. Within the form it is a person.
            other = _content(title) - (_content(own) if where == "outside" else frozenset())
            if re.search(_PERSON, _normal(title)) and re.search(_PERSON, " ".join(other)):
                return title
            if where in {"inside", "sentence"} and any(
                not word.isdigit() for word in _content(title) - known - _OWN_TITLES
            ):
                return title
    return ""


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


_OWN_TITLES = frozenset(word for title in _NEUTRAL for word in _content(title))


def proven(question: str, value: str, fact: Fact) -> bool:
    """Whether a fact gives this very answer to this very question, without any judgement.

    The form model matched them. Here its choice counts only when the words agree as well: the
    value is the value of the fact, and the question names the same thing, no more and no less.
    """
    if plain_identity(_MARK.sub(" ", _normal(question)), fact):
        return _normal(value) == _normal(fact.value)
    asked, known = _content(question), _content(fact.meaning)
    if not asked or asked != known:
        return False
    said, stored = _truth(value), _truth(fact.value)
    if said is not None or stored is not None:
        return said == stored
    return match_option([value], fact.value) == 0


# These identify a person, or open an account in his name: always the owner's.
_PRIVATE = re.compile(
    r"\b(?:d ?o ?b|ni n(?:umber|o)|nino|sin|insee|cni|(?:government|national|tax) ids?|vat|"
    r"(?:account|card) ?holder|(?:credit|debit) cards?|card number|cvv|cvc|sort code|"
    r"n (?:de )?secu\w*|"
    r"numero (?:national|insee)|geb|passnummer|pass ?n(?:umme)?r|sv n(?:umme)?r|ahv\w*|blz|"
    r"identifikations\w*|nee? e le|birth\w*|born|nationalit\w*|citizen\w*|social (?:security|"
    r"insurance)|ssn|"
    r"national (?:id\w*|insurance)|(?:id|identity|identification|insurance|account|licen[cs]e|"
    r"personal|permit|visa) (?:cards?|numbers?|no|documents?)|passports?|iban|bic|swift|sort code|"
    r"routing number|bank\w*|tax\w*|tin|"
    r"naissance|nee?(?: le| a|\(e\))|citoyennete|securite sociale|nir|"
    r"numero (?:de |d')?(?:secu\w*|identi\w*|piece|carte|compte|fiscal\w*|titre)|"
    r"(?:piece|carte)s? (?:d'identite|nationale)|passeports?|rib|bancaires?|banques?|fisca\w*|"
    r"impots?|"
    r"titres? de sejour|"
    r"geburt\w*|geboren|staatsangehorig\w*|staatsburger\w*|sozialversicherung\w*|"
    r"rentenversicherung\w*|\w*versicherungsnummer|personalausweis\w*|\w*ausweis\w*|reisepass\w*|"
    r"konto\w*|steuer\w*|aufenthaltstitel\w*)\b"
)


def private(question: str) -> bool:
    # "D.O.B.", "Né(e) le", "Social-security number", "N° de sécu"
    text = " ".join(re.sub(r"[^\w\s']+", " ", _normal(question)).split())
    return bool(_PRIVATE.search(text) or _PRIVATE.search(_normal(question))) or (
        owner_only(question) == "sensitive")


def _in_two_parts(result: HarnessResult, phone: str, facts: list[Fact]) -> str | None:
    """The one entry that the site filled with the profile's number, its code in a list beside it.

    A site that knows the number may show "Greece (+30)" in one field and the rest of the number
    in the next (live 2026-12-30). The rest proves nothing without its country, so there must be
    one phone list, of the number's country, and one phone field.
    """
    number = abroad(phone)
    if number is None:
        return None
    fact, lists, numbers = Fact("profile_phone", "phone", phone), [], []
    for said in result.site_filled:
        asked, _, value = said.rpartition(": ")
        name = _normal(re.sub(r"(?<=[a-z])(?=[A-Z])", " ", asked))
        if plain_identity(_MARK.sub(" ", name), fact):
            numbers.append((said, value))
        elif _OF_A_PHONE.search(name):
            lists.append(country_of_phone(asked, value, value, phone, facts))
    if lists != [True] or len(numbers) != 1:
        return None
    said, value = numbers[0]
    return said if under_code(str(number.country_code), value, phone) else None


def unproven(
    result: HarnessResult, facts: list[Fact], own: str = "", *, name: str = "",
    why: list[str] | None = None,
) -> list[str]:
    """The questions whose answer the owner has to look at.

    *own*: the title of the job and its company. *name*: the applicant's, on the own form of a
    job site that shows the profile's card above the fields. *why*: gets the texts of the page
    that made an answer doubtful.
    """
    from backend.applier import persona  # it reads this module

    def another_subject(titles: Titles | None, question: str, meaning: str, own: str) -> bool:
        title = _other_title(titles, question, meaning, own)
        if title and why is not None and title not in why:
            why.append(title)
        return bool(title)

    by_id = {fact.id: fact for fact in facts}
    found = []
    for entry in result.answers_used:
        question, titles = entry["question"], _without_name_card(entry.get("above"), name)
        over = [title for where, said in titles.items() if where != "sentence" for title in said]
        sentences = titles.get("sentence", [])
        if withheld(entry):
            continue
        # The title of a list of choices is often the question itself.
        spoken = [t for t in (*titles.get("inside", ()), *sentences)
                  if _content(t) != _content(question)]
        if private(question) and not persona.states_nationality(
                question, by_id.get(entry.get("fact_id") or "")) or any(map(private, spoken)):
            found.append(question)
            continue
        if entry.get("fact_id") is None:
            continue  # a text: that has its own permission
        fact = by_id.get(entry["fact_id"] or "")
        plain = fact is not None and plain_identity(_MARK.sub(" ", _normal(question)), fact)
        if entry.get("new") or plain:
            sure = fact is not None and proven(question, entry["value"], fact) and (
                not another_subject(titles, question, fact.meaning, own))
        else:
            # The owner approved it for these words, but not under another person's title, nor
            # under a sentence that asks for something else.
            sure = not another_subject(
                {"outside": over, "sentence": sentences}, question,
                fact.meaning if fact is not None else "", own)
        if not sure:
            found.append(question)
    phone = next((fact.value for fact in facts if fact.id == "profile_phone"), "")
    in_two_parts = _in_two_parts(result, phone, facts)
    for said in result.site_filled:
        # "Label: value", as the page came. A country chosen by the site is an answer too.
        titles = _without_name_card(getattr(result, "above", {}).get(said), name)
        asked, _, value = said.rpartition(": ")
        # The country list of a phone number: the stored number itself says its country. No
        # field was looked at here, so the name of the list has to say that it is one.
        if _OF_A_PHONE.search(_normal(re.sub(r"(?<=[a-z])(?=[A-Z])", " ", asked))) and (
                country_of_phone(asked, value, value, phone, facts)) and not another_subject(
                titles, asked, "phone country code", own):
            continue
        if said == in_two_parts and not another_subject(titles, asked, "phone", own):
            continue
        if private(said.rsplit(": ", 1)[0]) or not any(
            said.casefold().endswith(f": {fact.value}".casefold())
            and proven(asked := said[: -len(fact.value) - 2], fact.value, fact)
            and not another_subject(titles, asked, fact.meaning, own) for fact in facts
        ):
            found.append(said.rsplit(": ", 1)[0])
    return list(dict.fromkeys(found))


def written(result: HarnessResult) -> list[str]:
    return [entry["question"] for entry in result.answers_used if entry.get("fact_id") is None]


__all__ = ["PageRead", "accepted_by_sending", "account_asks_more", "conditions",
           "own_page",
           "contradicts",
           "hides_more", "kept_by_the_site", "kept_words", "linked_names",
           "notice_only", "only_sends", "optional_offer", "page_texts", "private", "proven",
           "dialog_open", "of_two_sites", "read_page", "read_step", "required_terms",
           "titles_above", "unproven",
           "unproven_countries", "written"]
