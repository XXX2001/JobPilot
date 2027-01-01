"""Observe, choose, and execute bounded application steps up to owner review.

Adapted from browser-use/jev-ultrafast, jev_ultrafast/agent.py (MIT License).
https://github.com/browser-use/jev-ultrafast
"""

import asyncio
import json
import logging
import random
import re
import sys
import time
from collections.abc import Awaitable, Callable, Sequence
from contextlib import asynccontextmanager, contextmanager, suppress
from dataclasses import dataclass, field, fields, replace
from pathlib import Path
from urllib.parse import urlsplit

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Page

from backend.applier import experience, persona, site_policy, verification
from backend.applier.captcha_handler import check_and_handle_captcha, try_solver
from backend.applier.handover import Handover
from backend.browser.chrome import owner_answers
from backend.latex.letter_file import LetterError

from .account_flow import (
    OPT_IN_WORDS,
    SIGNIN_WORDS,
    SIGNUP_WORDS,
    VERIFY_WORDS,
    AccountError,
    AccountFlow,
    AccountHandoff,
    AccountPage,
    _account_page,
    _writable_frames,
    account_allowed,
    account_control,
    google_click,
    google_host,
    opt_in_click,
    site_host,
)
from .decide import Decision, DecisionError, RequestTooLong, classify_page, decide, pick_slot
from .execute import (
    ChoiceRefused,
    InputInterrupted,
    StalePage,
    act,
    attach,
    kept_in_front,
    note_work,
)
from . import pace, picks
from .phone import (
    UNCHOSEN,
    abroad,
    asks_country,
    choose_country,
    choose_in_box,
    code_beside,
    fits,
    is_number,
    national,
    no_country,
    wrong_country,
    wrong_under,
)
from .form_model import (
    NOT_LOADED,
    CallLimit,
    Fact,
    FormModelError,
    ModelChain,
    Step,
    _about_cookies,
    _answers,
    _group,
    _normal,
    _option_text,
    _owner_control,
    _question,
    control_key,
    declares_by_pressing,
    owner_only,
    plain_identity,
    refuses_tracking,
    sends_by_assent,
    statement,
    supports,
    supports_box,
    ticks_all,
    guesses_title,
    worst_concern,
    yes_no,
)
from .marks import black_out, draw_marks
from .send_guard import (
    StepPlace,
    another_step_follows,
    field_keys,
    moved_on,
    step_changed,
    step_evidence,
    step_place,
    watch_step,
)
from .snapshot import ADVANCE_PATTERN, SUBMIT_PATTERN, fresh, match_option, observe
from .trace import StepTrace
from .unattended import (
    account_asks_more,
    dialog_open,
    hides_more,
    kept_words,
    names_outside_lists,
    of_two_sites,
    optional_offer,
    page_texts,
    read_step,
    required_terms,
    same_value,
    step_lines,
    ticked_offer,
    titles_above,
)

logger = logging.getLogger(__name__)
#: How long a page that could not be read gets to load before it is read once more.
_READ_AGAIN_MS = 5_000
_POLL_SECONDS = 5
_MAX_REQUESTS = 120
MAX_COMPLETION_SCROLLS = 20
#: A page that changes or stops what is typed into this many fields of a form is the owner's.
MAX_INTERRUPTED_FIELDS = 3
#: Steps in a row that change neither the page nor what JobPilot holds, before the owner gets it.
MAX_IDLE_STEPS = 4
NO_PROGRESS = "no progress"
HANDOFF_TIMEOUT_S = 600
_LAST_READ_S = 10
_LINK_ENDED_POLLS = 4  # reads of the page after a phone link has ended
_UPLOAD_WAIT_S = 2.0
_ADVANCE_WAIT_S = 10
_ADVANCE_POLL_S = 0.1
_STRICT_SUBMIT = re.compile(
    r"submit|send|envoyer|soumettre|finish|complete|terminer|bewerben|absenden|"
    r"einreichen|abschicken|postule|postulez|candidater|valider|déposer|transmettre|confirm|"
    r"enviar|invia|verzenden|solliciteren",
    re.IGNORECASE,
)
_CV_WORDS = r"resume|résumé|cv|curriculum|lebenslauf"
_LETTER_WORDS = (
    r"cover|lettre|motivation|(?:motivations|bewerbungs)?anschreiben|"
    r"(?:motivations|bewerbungs)schreiben"
)
_UPLOAD = re.compile(rf"\b(?:attach|upload|{_CV_WORDS}|{_LETTER_WORDS})\b", re.I)
_ADVANCE_WORD = re.compile(
    r"\b(?:next|continue|continuer|suivante?|weiter|review|proceed|poursuivre|fortfahren|"
    r"nächste[nrs]?|(?<!de )suite)\b", re.I
)
_LETTER = re.compile(rf"\b(?:{_LETTER_WORDS})\b", re.I)
_CV = re.compile(rf"\b(?:{_CV_WORDS})\b", re.I)
# A button that opens the file chooser, where the page has no file input: its short name
# starts with what it does. "Télécharger" is left out: it also names a download.
_UPLOAD_BUTTON = re.compile(
    r"^\W*(?:upload|attach|add|import|browse|téléverser|importer|joindre|ajouter|charger|"
    r"déposer|parcourir|hochladen|anhängen|hinzufügen)\b.{0,30}$", re.I)
# The name of a stored file, as a list of files to choose from shows it.
_FILE_NAME = re.compile(r".{1,120}\.(?:pdf|docx?|rtf|odt)", re.I)
# The same as the name of something to press: its choice, its card or its download link.
_FILE_ENTRY = re.compile(
    r"(?:(?:pdf|docx?|rtf|odt|download)\s+)?(?P<name>.{1,120}?\.(?:pdf|docx?|rtf|odt))"
    r"(?:\s+[\d/.-]{6,10})?", re.I)
# How often a page names a file: in its words, and as the name of an element.
_NAMED_HERE = (
    "name => document.body.innerText.split(name).length - 1 + [...document."
    "querySelectorAll('[aria-label]')].filter(e => e.ariaLabel === name).length")


def _entries(files, name) -> int:
    return sum(entry["name"] == name for entry in files)
# The choices of a page that are named by a file, each with its number for the page reader.
_STORED_FILES = r"""() => { const c = window.__jobpilotHarness; if (!c) return [];
    const number = e => { if (!c.ids.has(e)) c.ids.set(e, c.next++);
        const n = c.ids.get(e); c.nodes.set(n, e); return n; };
    const name = e => (e.getAttribute('aria-label') ||
        [...(e.labels || [])].map(l => l.innerText).join(' ') || '').replace(/\s+/g, ' ').trim();
    return [...document.querySelectorAll(
        'input[type=radio],input[type=checkbox],[role=radio],[role=checkbox]')]
        .filter(e => /^.{1,120}\.(?:pdf|docx?|rtf|odt)$/i.test(name(e)))
        .map(e => ({node: number(e), name: name(e),
            // The set of choices it is one of: the name of its radio buttons, or its group.
            group: e.name || e.closest('[role=radiogroup],fieldset')?.getAttribute('aria-label')
                || '',
            checked: e.checked === true || e.getAttribute('aria-checked') === 'true'})); }"""
# The one button of a frame that uploads a document, brought into view: the page reader lists
# only what is on screen, and such a button may stand under the visible part of a scrolling box.
_REVEAL_UPLOAD = r"""([verb, word, other, byDialog]) => {
    const [v, w, o] = [verb, word, other].map(s => new RegExp(s, 'i'));
    const label = e => (e.getAttribute('aria-label') || e.innerText || '')
        .replace(/\s+/g, ' ').trim();
    const modals = [...document.querySelectorAll('dialog')].filter(d => d.matches(':modal'));
    const behind = e => {
        if (!byDialog || modals.length !== 1) return false;
        for (let p = e; p; p = p.parentNode || p.host) if (p === modals[0]) return false;
        return true;
    };
    const found = [...document.querySelectorAll('button,[role=button]')].filter(e =>
        e.offsetWidth && e.offsetHeight && !e.disabled && e.getAttribute('aria-disabled') !== 'true'
        && !behind(e) && v.test(label(e)) && w.test(label(e)) && !o.test(label(e)));
    if (found.length !== 1) return false;
    const r = found[0].getBoundingClientRect(), x = r.left + r.width / 2, y = r.top + r.height / 2;
    const top = document.elementFromPoint(x, y);
    if (top && (top === found[0] || found[0].contains(top))) return false;  // already in sight
    found[0].scrollIntoView({block: 'center', inline: 'nearest', behavior: 'instant'});
    return true; }"""
#: How long the page gets to show a file that went in through its upload button.
_UPLOAD_SHOWN_S = 8.0
# What JobPilot may write a letter for: an upload whose words are one of these phrases and,
# beside it, only words that say nothing about the document. Any other word ("manuscrite",
# "signed", "et RIB", "Zeugnisse") leaves the upload to the owner.
_LETTER_PHRASE = re.compile(
    r"lettre (?:motivation|candidature|accompagnement)|coverletter|"
    r"(?:cover|covering|motivation|motivational|application) letter|"
    r"letter (?:motivation|application)|"
    r"(?:motivations|bewerbungs)?anschreiben|(?:motivations|bewerbungs)schreiben"
)
_SAYS_NOTHING = frozenset(
    "a an and as the your my of to in or here only please "
    "upload attach add choose select browse drag drop click file files field "
    "required mandatory optional format formats accepted allowed size max maximum mb kb gb "
    "pdf doc docx odt rtf "
    "la le les l un une de d du des votre vos ma mon ta ton au en ou ici pour et uniquement "
    "seulement veuillez merci svp "
    "joindre joignez ajouter ajoutez téléverser téléversez télécharger téléchargez déposer "
    "déposez importer importez glisser glissez sélectionner sélectionnez choisir choisissez "
    "cliquer cliquez parcourir fichier fichiers champ "
    "obligatoire requis requise facultatif facultative optionnel optionnelle "
    "acceptés accepté autorisés taille maximale maximal mo ko go "
    "das die der ein eine ihr ihre ihren dein deine als im oder hier nur bitte zum und "
    "hochladen anhängen hinzufügen auswählen durchsuchen ziehen klicken ablegen datei dateien "
    "pflichtfeld pflicht erforderlich freiwillig maximale input attachment document".split()
)
# "Next month" of a calendar and "Continue with Google" open no further part of the form.
_ASIDE = re.compile(
    r"\b(?:months?|mois|monate?|years?|slides?|images?|photos?|jobs?|google|linkedin|indeed|facebook|"
    r"apple|xing|without|sans|ohne|shopping|reading|browsing)\b", re.I
)
_FILE_WORDS = {"file", "files", "upload", "input", "field", "attachment", "document", "fichier", "datei"}
# What a drop area says of any file: it does not name the document.
_DROP_WORDS = _FILE_WORDS | set(
    "drop drag here select choose browse your from computer device either types type size maximum "
    "docx html formats format accepted supported glissez glisser déposez déposer votre votres "
    "fichiers parcourir choisir sélectionner sélectionnez taille maximale dateien hier ablegen "
    "ziehen auswählen hochladen oder ihre or and to of in max mb kb pdf doc txt rtf odt ou et un une "
    "le la les ici de und eine die der".split())
_LATER = re.compile(r"\b(?:later|draft|plus tard|brouillon|später|entwurf)\b", re.I)
# A page can ask for the CV without a file input: it is made by the button or the drop area.
_ASKS_FILE = re.compile(
    r"\b(?:attach|upload|add|drop|drag|choose|select|browse|joindre|joignez|ajoute[rz]|dépose[rz]|"
    r"glisse[rz]|télécharge[rz]|importe[rz]|hochladen|anhängen|ablegen|hinzufügen|ziehen)\b", re.I
)
_OPTIONAL = re.compile(r"\b(?:optional|optionnel(?:le)?|facultati(?:f|ve)|freiwillig)\b", re.I)
_UPLOAD_FAILED = re.compile(
    r"fail|could ?n[o']t|cannot|can't|unable|error|not (?:allowed|supported|accepted|valid)|invalid|"
    r"too (?:large|big)|exceed|reject|échec|échou|impossible|erreur|non (?:autorisé|valide|pris)|"
    r"trop (?:volumineu|gros|lourd)|dépasse|fehl(?:er|ge)|nicht (?:erlaubt|unterstützt|möglich)|"
    r"ungültig|zu groß|\bonly\b|\bseuls?\b|uniquement|\bnur\b|refus|pending", re.I
)
# Said only of a text that appeared after a value went in.
_WRONG_VALUE = re.compile(
    _UPLOAD_FAILED.pattern + r"|please|\bmust\b|required|incorrect|wrong|expected|\bformat|"
    r"\benter\b|\bvalide?\b|gültig|\bnot\b|\bpas\b|\bnicht\b|attendue?s?\b|erwartet|"
    r"\b(?:too|trop|zu) (?:long|short|court|lang|kurz)|veuillez|merci de|\bdoi(?:t|vent)\b|obligatoire|bitte|\bmuss\b|erforderlich|falsch", re.I
)
_COUNTER = re.compile(r"\d.*\b(?:characters?|caractères?|zeichen|words?|mots|wörter)\b", re.I)
# The mark of a required field, or the note that explains the mark.
_ONLY_REQUIRED = re.compile(
    r"^\W*(?:required|obligatoire|requis|pflichtfeld|erforderlich)?\W*$|"
    r"^\s*\*\W*(?:champs?\s+)?(?:required|obligatoires?|requis|pflicht(?:feld(?:er)?|angaben?)|"
    r"erforderlich)(?:\s+fields?)?\W*$", re.I)
# What a page says when it took a file, and what it says when only reading it for the form failed.
_TOOK_FILE = re.compile(
    r"\b(?:added|attached|uploaded|received|saved|ajoutée?|jointe?|reçue?|téléversée?|enregistrée?|"
    r"hinzugefügt|hochgeladen|angehängt|gespeichert|erhalten|ready|prête?|bereit)\b", re.I
)
_NOT = re.compile(r"\b(?:not|no|never|pas|non|nicht|kein\w*)\b|n't\b|n’t\b|\b(?:if|after|once|si|wenn)\b", re.I)
_AUTOFILL = re.compile(r"\bauto-?\s?(?:read|fill)|\bpars(?:e|ed|ing)\b|pre-?fill|"
                       r"\b(?:read|extract|recogni[sz]e|lire|extraire|auslesen|erkennen)\b.{0,30}"
                       r"\b(?:fields?|details|information|champs|informations|felder|angaben)\b|"
                       r"\b(?:felder|angaben)\b.{0,40}\b(?:auslesen|ausgelesen|erkannt)\b", re.I)
# A page that thanks is the end, even when it holds a survey and its step bar moved.
_FINISHED = re.compile(
    r"\bthank(?:s| you)\b|\bmerci\b(?! de\b)|\bdanke?\b|geschafft|félicitation|congratulation|"
    r"\ball (?:set|done)\b|c'est (?:fait|envoyé|parti)|\bbei uns\b|"
    r"(?:application|candidature|bewerbung|unterlagen|dossier)\b[^.]{0,30}\b(?:received|sent|"
    r"submitted|reçue?|envoyée?|transmise?|eingegangen|erhalten|gesendet|übermittelt)\b", re.I
)
_CLEAR_SEND = re.compile(
    r"\b(?:submit|send|apply|envoyer|envoie|postule[rz]?|soumettre|transmettre|absenden|abschicken|"
    r"einreichen|senden|bewerben)\b", re.I
)
_SURVEY = re.compile(r"feedback|survey|umfrage|enquête|\bavis\b|bewertung|newsletter|rating", re.I)
_APPLICATION = re.compile(r"\b(?:application|candidature|dossier|bewerbung)\b", re.I)
# Buttons that neither send the form nor open another part of it.
_NO_STEP = re.compile(
    r"\b(?:back|previous|cancel|reset|clear|help|add|remove|delete|edit|show|hide|print|"
    r"retour|précédente?|annuler|effacer|aide|ajouter|supprimer|modifier|afficher|imprimer|"
    r"zurück|abbrechen|löschen|hilfe|hinzufügen|entfernen|bearbeiten|anzeigen|drucken)\b", re.I
)
# Words a list of attached files may hold beside the name of the file.
_FILE_LIST = re.compile(
    r"\b(?:[kmg]?[bo]|bytes|pdf|docx?|cv|résumé|resume|lebenslauf|files?|fichiers?|datei|document|"
    r"remove|delete|replace|change|supprimer|retirer|remplacer|modifier|entfernen|löschen|ersetzen|"
    r"uploaded|attached|selected|successfully|joint|ajouté|sélectionné|hochgeladen|ausgewählt)\b", re.I
)
_GOOD_NEWS = re.compile(
    r"success|succès|erfolg|saved|enregistré|gespeichert|uploaded|téléversé|téléchargé|hochgeladen|"
    r"^\W*(?:ok|valid|valide|gültig)\W*$", re.I
)
# "Valid number", "Merci, format valide", unless the sentence asks for something.
_VALID = re.compile(r"^\s*[✓✔☑]|\b(?:valide?|gültige?\w*|correcte?|korrekt|perfect|parfait)\b", re.I)
_DEMANDS = re.compile(
    r"please|\benter\b|\bmust\b|should|required|expected|invalid|merci de\b|veuillez|saisi|indiquez|"
    r"\bdoi(?:t|vent)\b|obligatoire|bitte|geben|\bmuss\b|erforderlich|\bonly\b|seulement|\bnur\b", re.I
)
_EXAMPLE = re.compile(r"^\W*(?:format|e\.?g|ex|exemple|example|z\.?\s?b|beispiel)\b[.\s]*:", re.I)


def _good_news(text):
    return bool(_GOOD_NEWS.search(text)) or bool(_VALID.search(text)) and not (
        _DEMANDS.search(text) or _NOT.search(text) or _UPLOAD_FAILED.search(text))


_CONSENT = re.compile(
    r"^(?:accept(?: cookies)?|agree|got it|close|dismiss|accepter|j'accepte|fermer|"
    r"tout accepter|alle akzeptieren|schließen)$",
    re.I,
)
# Unfolds the text of a posting.
_READ_MORE = re.compile(
    r"\W*(?:(?:read|see|show|view|learn)\s+(?:more|less|all|details)|(?:en\s+)?(?:voir|lire|savoir|afficher)\s+"
    r"(?:plus|moins|la suite)|mehr\s+(?:anzeigen|lesen|erfahren)|weiterlesen)\W*", re.I
)
_UNFOLDS = re.compile(
    r"\W*(?:(?:read|see|show)\s+more|(?:voir|lire|afficher)\s+(?:plus|la suite)|"
    r"mehr\s+(?:anzeigen|lesen)|weiterlesen)\W*", re.I
)
MAX_UNFOLDS = 3
_UNFOLD_WAIT_S = 0.3  # for a request that a script sends a moment after the press
# Closing something accepts nothing; the other words above do.
_CLOSE = re.compile(r"^(?:got it|close|dismiss|fermer|schließen)$", re.I)
# The button that closes a dialog box. In a box that holds the form it is not offered to the
# model: live, the model pressed it first on every LinkedIn form, and the site then asked
# whether to discard the application (2026-12-30).
_CLOSE_BOX = re.compile(r"^(?:close|dismiss|fermer|schließen|[x×✕])$", re.I)
_APPLY = re.compile(r"\b(?:apply|postule[rz]?|bewerben|candidate[rz]?)\b", re.I)
# On a page without a form, one press of such a control can send a stored profile.
_INTEREST = re.compile(r"\b(?:interested|intéressée?|interessiert)\b", re.I)
_STORED_PROFILE = re.compile(
    r"\b(?:quick|easy|express|instant|rapide|simplifiée?|schnell\w*|(?:one|1)[\s-]?click|en (?:un|1) clic|"
    r"saved|stored|enregistrée?|gespeichert\w*|with|avec|mit|profil\w*)\b", re.I
)
_MAILBOX = re.compile(r"^(?:mail|webmail|outlook|messagerie)\.|(?:^|\.)outlook\.", re.I)
# How long a form may take to appear after the press of its button: 16 looks, half a second each.
_ENTRY_LOOKS, _ENTRY_WAIT_S = 16, 0.5
_MAY_HAVE_SENT = "The page may have sent the application while JobPilot filled it in"
_NON_SUBMIT_ROLES = {
    "checkbox",
    "radio",
    "option",
    "combobox",
    "switch",
    "tab",
    "menuitem",
    "menuitemradio",
    "gridcell",
}
_CHOICE_ROLES = {"radio", "checkbox", "switch"}
_SEARCH_FIELD = re.compile(
    r"\b(?:search|rechercher?|recherche par|suche|suchen|keywords?|mot-clé|mots-clés)\b", re.I
)
_UPLOAD_TARGET = """e => ({
    label: window.__jobpilotHarness?.guard(e, true)?.[2] || '',
    submits: !!window.__jobpilotHarness?.guard(e, true)?.[14],
    required: !!window.__jobpilotHarness?.required?.(e),
    name: e.name || '', input_id: e.id || '', accept: e.accept || '',
    nearby_text: e.parentElement?.innerText || '',
    around: (() => {  // each box that holds this field and no other one, from the inside out
        const found=[], field='input:not([type=hidden]),textarea,select,[role=textbox]';
        for (let p=e.parentElement; p && found.length<6 && !p.matches('body,html,form,main');
            p=p.parentElement) {
            if ([...p.querySelectorAll(field)].some(f=>f!==e)) break;
            const text=(p.innerText||'').trim();
            if (text.length>400) break;
            if (text && text!==found.at(-1)) found.push(text);
        }
        return found;
    })()
})"""


# The parts of the page beside a field, down to the next one.
_BESIDE = r"""e => {
    const field='input:not([type=hidden]),textarea,select,[role=combobox],[role=textbox]';
    const other=f=>f!==e && !(e.name && f.name===e.name && f.type===e.type);
    let box=e;
    for (let p=e.parentElement; p && !p.matches('body,html,form'); p=p.parentElement) {
        if ([...p.querySelectorAll(field)].some(other)) break;
        box=p;
    }
    const near=[box], stop=field+',button,label,legend,h1,h2,h3,h4';
    for (let n=box.nextElementSibling; n && near.length<4 && !n.matches(stop) &&
        !n.querySelector(stop); n=n.nextElementSibling) near.push(n);
    return near;
}"""
_UPLOAD_LINES = (f"e => ({_BESIDE})(e).flatMap(n=>(n.innerText||'').split('\\n'))"
                 ".map(s=>s.trim()).filter(Boolean)")
# Each text beside a field, or that the field names as its description or error, and whether
# the page marks it as an error. A red text counts only when it is new: a brand can be red.
_NOTES = r"""e => {
    const linked=['aria-describedby','aria-errormessage']
        .flatMap(a=>(e.getAttribute(a)||'').split(/\s+/)).filter(Boolean)
        .map(id=>e.getRootNode().getElementById?.(id)).filter(Boolean);
    const found=new Map();
    // Drawn, because a page may write its colours as oklch() or lab().
    const pen=Object.assign(e.ownerDocument.createElement('canvas'),{width:1,height:1})
        .getContext('2d',{willReadFrequently:true}), drawn={};
    const rgb=color=>drawn[color] ||= (pen.fillStyle=color, pen.clearRect(0,0,1,1),
        pen.fillRect(0,0,1,1), [...pen.getImageData(0,0,1,1).data]);
    for (const root of [...(BESIDE)(e), ...linked]) for (const n of [root,...root.querySelectorAll('*')]) {
        if (n.matches('option,select,button,textarea,script,style,[role=option],[role=listbox] *')) continue;
        const text=[...n.childNodes].filter(c=>c.nodeType===3).map(c=>c.data).join(' ')
            .replace(/\s+/g,' ').trim();
        if (!text || !n.checkVisibility({checkOpacity:true,checkVisibilityCSS:true})) continue;
        let bad=false;
        for (let p=n; p && !p.contains(e) && !p.matches('body,form'); p=p.parentElement)
            bad ||= p.matches('[role=alert]') || /(?:^|[\s_-])(?:errors?|invalid|danger|fehler|erreur)(?![a-z])/i
                .test((p.getAttribute('class')||'').replace(/([a-z])([A-Z])/g,'$1-$2'));
        const [r,g,b]=rgb(getComputedStyle(n).color);
        found.set(text,{text,bad,red:r>150 && g<100 && b<100});
    }
    return [...found.values()];
}""".replace("BESIDE", _BESIDE)


class HarnessBlocked(RuntimeError):
    """The application needs owner input or another application strategy."""

    def __init__(self, message, *, result=None):
        super().__init__(message)
        self.result = result


class PostingClosed(HarnessBlocked):
    """The employer's page says that the job is no longer open; this run put nothing in.

    Two readings agree: the form model saw no application form, and code found the sentence.
    """

    def __init__(self, sentence, *, result=None):
        super().__init__("the page says that the job is no longer open", result=result)
        self.sentence = sentence


class HarnessStuck(HarnessBlocked):
    """The harness exhausted a progress, action, request, or time limit."""


def profile_slots(
    full_name: str,
    email: str,
    phone: str,
    location: str,
    linkedin_url: str,
    extra: dict[str, str],
) -> dict[str, tuple[str, str]]:
    names = full_name.split()
    values = {
        "first_name": names[0] if names else "",
        "last_name": " ".join(names[1:]),
        "full_name": full_name,
        "email": email,
        "phone": phone,
        "location": location,
        "linkedin_url": linkedin_url,
    }
    slots = {
        key: (f"{key.replace('_', ' ')}: {value}", value)
        for key, value in values.items()
        if value.strip()
    }
    # Separate IDs preserve additional answers even when a key names a standard slot.
    slots.update(
        {
            f"extra_{index}": (f"{key}: {value}", value)
            for index, (key, value) in enumerate(extra.items())
            if value.strip()
        }
    )
    slots["needs_written_answer"] = ("Write an answer using only the stored CV and profile.", "")
    slots["leave_empty"] = ("No stored value answers this field; leave it for the owner.", "")
    return slots


def build_goal(
    job_title: str,
    company: str,
    full_name: str,
    email: str,
    phone: str,
    location: str,
    linkedin_url: str,
) -> str:
    linkedin = f", LinkedIn {linkedin_url}" if linkedin_url else ""
    return (
        f"Fill in this job application for {job_title} at {company} as {full_name}, "
        f"email {email}, phone {phone}, location {location}{linkedin}. "
        "Attach the CV when asked. Do not submit the application: "
        "when every field you can fill is filled, choose DONE."
    )


@dataclass(frozen=True)
class ReadyReport:
    ready: bool
    missing: list[str]
    invalid: list[str]
    not_read_back: list[str]
    filled: int
    cv: bool | None
    # The button or step that still follows, when this is not the last part of the form.
    next_step: str = ""
    # Optional fields nobody answered: they do not stop the owner, but he should know.
    left_empty: list[str] = field(default_factory=list)


class SendWatch:
    """Whether the page or the owner may have sent the form since a moment.

    A press or a submit outside Google's widget counts, and a request that carries the answer
    of the widget: a script can send without either. The statistics of a page do not count.
    """

    def __init__(self, page):
        self.page, self.before, self.posted = page, {}, []
        self.answers: set[str] = set()

    @classmethod
    async def start(cls, page):
        watch = cls(page)
        for frame in page.frames:
            if not _widget_url(frame.url):
                with suppress(PlaywrightError):  # A frame that goes away now held nothing.
                    watch.before[frame] = await frame.evaluate(_USES)
        page.on("request", watch.note)
        return watch

    def note(self, request):
        if not _widget_url(request.url):
            read = request.method in ("GET", "HEAD", "OPTIONS")
            # The body of a form with a file cannot always be read here.
            hidden = not read and request.post_data_buffer is None and (
                "multipart" in request.headers.get("content-type", ""))
            self.posted.append(None if hidden else (
                request.url.encode() + b" " + (request.post_data_buffer or b""), read))

    async def sent(self) -> bool:
        for frame, (document, uses, fields) in self.before.items():
            try:
                now, used, _ = await frame.evaluate(_USES)
            except PlaywrightError:
                now, used = None, 0
            # A frame without a field, such as an advert, may load again.
            if (now != document if fields or frame is self.page.main_frame else False) or (
                    now == document and used > uses):
                return True
            with suppress(PlaywrightError):
                self.answers.update(await frame.evaluate(
                    "() => [...document.querySelectorAll('[name=g-recaptcha-response]')]"
                    ".map(e => e.value)"))
        answers = [answer.encode() for answer in self.answers if answer]
        return any(item is None or any(answer in item[0] for answer in answers)
                   or not item[1] and b"g-recaptcha-response" in item[0] for item in self.posted)

    def stop(self):
        with suppress(KeyError, ValueError):  # Stopped before.
            self.page.remove_listener("request", self.note)


@dataclass
class HarnessResult:
    stop: str
    submit_action: dict | None
    typed: dict[str, dict]
    needs_you: list[str]
    written: list[str]
    uploads: list[str]
    steps: int
    clicked_submit: bool = False
    clicked: int = 0
    # The page may have sent the form by itself when a value went in, or shows no form at the end:
    # after either of these, or a click that submits, nobody may assume that nothing was sent.
    maybe_sent: bool = False
    form_gone: bool = False
    # The owner pressed the button JobPilot left to them, and the page did not visibly change.
    owner_pressed: bool = False
    press_why: str = ""  # why the last press was left to the owner, in words for the owner
    # Answers the model picked by clicking (dropdown options, radios, checkboxes): shown to the
    # owner for review, since they can be claims ("Right to work: Yes").
    chosen: list[str] = field(default_factory=list)
    login_host: str = ""
    login_note: str = ""
    open_questions: list[dict] = field(default_factory=list)
    answers_used: list[dict] = field(default_factory=list)
    model: str = ""
    report: ReadyReport | None = None
    site_filled: list[str] = field(default_factory=list)
    waiting_for: str = ""
    work_seconds: float = 0
    # Without the owner: the notices ticked for him, and the offers left empty.
    accepted_terms: list[str] = field(default_factory=list)
    accepted_shown: list[str] = field(default_factory=list)  # the same as they stand on the page
    accepted_by_sending: list[str] = field(default_factory=list)
    account_terms: list[str] = field(default_factory=list)
    left_unticked: list[str] = field(default_factory=list)
    # The file names that a step showed somewhere else than in a list of stored files.
    kept_by_site: list[str] = field(default_factory=list)  # the site's notice, accepted
    outside_lists: list[str] = field(default_factory=list)
    step_words: list[str] = field(default_factory=list)  # what the pages say about sending
    # The same by the rule of any page: of the steps on a page that is not of a job site
    # read live and of the frames of another site (`strict_words`, judged so at any send),
    # and of the steps on such a site (`left_words`, judged so when the send is elsewhere).
    strict_words: list[str] = field(default_factory=list)
    left_words: list[str] = field(default_factory=list)
    # At a look the page was not of a job site read live alone (`other_site`), whether it
    # showed a form, a sign-up or nothing to fill, and whether it could be read; a rule
    # of such a site could have its effect (`site_rules`): a modal dialog stood open on its
    # page at a look, whether the page showed a form then or not; a list of stored files was
    # settled; an upload was proven by its list. A form with both is of two sites, and no
    # rule of one site can vouch for it.
    other_site: bool = False
    site_rules: bool = False
    # A step whose words could not be read, and not because the page was leaving.
    unread: list[str] = field(default_factory=list)
    unlisted: list[str] = field(default_factory=list)  # values that the page reader does not list
    # What a step said beside the notice of its job site.
    beside_notice: list[str] = field(default_factory=list)
    stored_files: list[str] = field(default_factory=list)  # of the lists that are settled
    # Each entry of such a list, as an element of a page; and where each value that nobody
    # was shown stood as a choice of a stored file. JobPilot's own file is excused there only.
    own_entries: set = field(default_factory=set)
    unlisted_at: dict = field(default_factory=dict)
    # The country lists of phone widgets, as each was last seen: see PageRead.countries.
    countries: dict[str, tuple[str, bool]] = field(default_factory=dict)
    # Pictures of any step that are large enough for a sentence and have no words code can read.
    pictures: list[str] = field(default_factory=list)
    # The page as the ready check found it, on and off the screen, and the typed values of
    # earlier steps.
    ready_markers: str = ""
    # What stands above each value that the site filled in, by the text in site_filled.
    above: dict[str, dict] = field(default_factory=dict)
    page_signature: str = ""  # of the page that autopilot judged; the last look compares it
    passed: list[str] = field(default_factory=list)
    # Fields where the page changed or stopped what JobPilot typed: such a form is never ready.
    interrupted: list[str] = field(default_factory=list)
    # The owner pressed a key or the mouse in the form while a model was asked: maybe he sent it.
    owner_used: bool = False
    # From the automated try at a CAPTCHA until the click that sends.
    send_watch: "SendWatch | None" = field(default=None, repr=False, compare=False)
    # The steps in a row that changed nothing when the run was stopped for that; 0 otherwise.
    no_progress: int = 0
    # With `verify_forms`, the worst judgement of the form at any step so far, and the step that
    # gave it: "" while no model has judged, "none", or a reason to hold. It never gets better.
    concern: str = ""
    concern_step: int = 0
    # The latest page had not loaded when the model looked: it has still to be judged.
    unjudged: bool = False

    def judged(self, concern: str) -> None:
        """Take in the judgement of one more step: a later "none" takes nothing back."""
        self.unjudged = concern == NOT_LOADED
        if self.unjudged:
            return
        worst = worst_concern(self.concern, concern)
        if worst != self.concern:
            self.concern, self.concern_step = worst, self.steps + 1


def markers(snap) -> str:
    """Everything the page reader saw in each frame, also below the screen."""
    return json.dumps([state and state["marker"] for state in snap["frames"]])


class _LimitedClient:
    def __init__(self, client, clean=lambda value: value):
        self.client = client
        self.model = client.model
        self.requests = 0
        self.clean = clean

    async def post(self, body):
        if self.requests >= _MAX_REQUESTS:
            raise HarnessStuck("Reached the model request limit")
        self.requests += 1
        return await self.client.post(self.clean(body))


def _identity(snap, action):
    index = action["frame"]
    # Node IDs restart on navigation; a new document must get new fill opportunities.
    return (snap["_frame_refs"][index], snap["frames"][index]["page_key"][0], action["node"])


def _says_only_file(text):
    words = re.findall(r"[^\W\d_]{2,}", text.casefold())
    return not _CV.search(text) and not _LETTER.search(text) and set(words) <= _DROP_WORDS


def _upload_hint(target):
    """The words that say which document an upload wants: its own, else those beside it."""
    named = " ".join(target.get(key, "") for key in ("full_label", "label")).strip()
    own = " ".join((named, target.get("name", ""), target.get("input_id", ""))).strip()
    around = target.get("nearby_text", "").strip()
    # Treat identifier separators as word boundaries (e.g. cover_letter).
    hint = (own or around).replace("_", " ")
    says = {w for w in re.findall(r"[^\W\d_]{4,}", own.casefold()) if w not in _FILE_WORDS}
    if around and not named and not says and not _CV.search(hint):
        hint = around  # "x9f6" says nothing; the words beside the input do.
    if hint and _says_only_file(hint):
        # "Drop file here": the nearest box that says more names the document.
        hint = next((text for text in target.get("around", ()) if not _says_only_file(text)), hint)
    return hint


def _document(target, documents, *, default=False, single_upload=False):
    hint = _upload_hint(target)
    letter, cv = bool(_LETTER.search(hint)), bool(_CV.search(hint))
    if letter and cv:
        return None  # Shared nearby text does not identify either input.
    if letter:
        kind = "letter"
    elif (
        cv
        or default
        or (
            single_upload
            and not hint
            and re.search(r"pdf|word|\.doc", target.get("accept", ""), re.I)
        )
    ):
        kind = default if isinstance(default, str) and not cv else "cv"
    else:
        return None
    return kind if documents.get(kind) else None


def _letter_alone(target):
    """Whether an upload asks for a letter of motivation, for nothing else, and takes a PDF.

    Stricter than `_document`: a letter that the owner gave goes where the owner's words fit,
    a letter that JobPilot wrote goes only where exactly that is asked. The words are those of
    the label when there is one, else those `_document` reads. An unknown word means no.
    """
    hint, accept = _upload_hint(target), target.get("accept", "").strip()
    named = " ".join(target.get(key, "") for key in ("full_label", "label")).strip()
    words = re.findall(r"[^\W\d_]+", (named or hint).casefold())
    asked = " ".join(word for word in words if word not in _SAYS_NOTHING)
    # A label that the reader gives twice (its own and the full one) names the letter twice.
    return bool(
        re.fullmatch(rf"(?:(?:{_LETTER_PHRASE.pattern})(?: |$))+", asked)
        and not _CV.search(hint)
        and (not accept or re.search(r"pdf|\*/\*|application/\*", accept, re.I))
    )


def _append_once(items, value):
    if value not in items:
        items.append(value)


def _numbers(text):
    """The numbers a text can mean: "52.000" is 52000 for some readers and 52 for others."""
    text = re.sub(r"(?<=\d)[\s'’](?=\d{3}(?!\d))", "", text.strip())
    found = re.fullmatch(r"(?:[^\W\d_]{1,3}\b)?[^\w-]*(-?\d+(?:[.,]\d+)*)\D*", text)
    if not found:
        return set()
    digits, readings = found[1], set()
    if re.fullmatch(r"-?\d+(?:[.,]\d+)?", digits):
        readings.add(float(digits.replace(",", ".")))
    whole = re.sub(r"[.,](?=\d{3}(?!\d))", "", digits)
    if re.fullmatch(r"-?\d+(?:[.,]\d+)?", whole):
        readings.add(float(whole.replace(",", ".")))
    return readings


def _phone(text):
    """The digits of a phone number, and whether they begin with the country code."""
    text = re.sub(r"\(\s*0\s*\)", "", text.strip())
    digits = re.sub(r"\D", "", text)
    if text.startswith("+") or digits.startswith("00"):
        return digits.removeprefix("00"), True
    return digits.removeprefix("0"), False


def _same_phone(typed, shown):
    (typed, abroad), (shown, shown_abroad) = _phone(typed), _phone(shown)
    if abroad == shown_abroad or typed == shown:
        return typed == shown
    full, national = (typed, shown) if abroad else (shown, typed)
    # What the national form leaves out is a country code, never a part of the number.
    return len(national) >= 6 and full.endswith(national) and 1 <= len(full) - len(national) <= 3


def _kept(value, shown):
    """Whether a field shows what was typed; a page may format it, not shorten or replace it."""
    value, shown = value.strip(), shown.strip()
    if re.fullmatch(r"\+?[\d\s()./-]+", value) and (
        value.startswith(("+", "00")) or len(re.sub(r"\D", "", value)) >= 9
    ):
        return _same_phone(value, shown)
    if re.fullmatch(r"-?(?!0\d)[\d\s.,]*\d", value) and _numbers(value):
        return bool(_numbers(value) & _numbers(shown))
    decimals = r"(?<![\d.,])\d+[.,]\d{1,2}(?![\d.,])"
    if [_numbers(n) for n in re.findall(decimals, value)] != [
        _numbers(n) for n in re.findall(decimals, shown)
    ]:
        return False
    typed, shown = (re.sub(r"[\W_]", "", text).casefold() for text in (value, shown))
    return typed in shown if typed else bool(shown)


async def _close_quietly(tab):
    try:
        await tab.close()
    except PlaywrightError:
        pass  # It is closed already.


def _links(action):
    """The links of a control, as words and addresses."""
    return sorted((str(link.get("text", "")), str(link.get("href", "")))
                  for link in action.get("links") or ())


def _click_labels(action):
    return (action["full_label"].strip(), action.get("full_text", "").strip())


def _matches(action, pattern):
    return any(pattern.search(label) for label in _click_labels(action))


def about_cookies(action):
    return _about_cookies(" ".join(_click_labels(action)), action)


def _goes_on(action):
    """A button that opens another part of the form, judged by its words."""
    if _advance_only(action):
        return True
    return (
        action.get("role") == "button" and "expanded" not in action
        and _matches(action, _ADVANCE_WORD) and not _matches(action, _ASIDE)
        and not _matches(action, SUBMIT_PATTERN)
    )


def _advance_only(action):
    labels = [label for label in _click_labels(action) if label]
    return bool(labels) and all(ADVANCE_PATTERN.fullmatch(label) for label in labels)


_PLACEHOLDER = re.compile(
    r"^(?:(?:please )?(?:select|choose)|(?:veuillez )?(?:sélectionne|choisi)|"
    r"(?:bitte )?(?:aus)?w[äa]hlen)|^[-–—. …]+$", re.I
)


_COOKIE_ACCEPT = re.compile(
    r"\b(?:accept\w*|allow\w*|agree|ok|okay|autoriser|j['’]accepte|akzept\w*|zustimm\w*|einverstanden)\b",
    re.I,
)


def _name(action):
    """How to name a field to the owner: a choice by its question, another field by its label."""
    label = action.get("full_label") or action["label"]
    if action.get("role") in _CHOICE_ROLES | {"button", "option"} or label == action.get("role"):
        near = action.get("full_nearby", "").strip()
        return _question(action) or (near[-80:] if near and label == action.get("role") else label)
    return label


def check_this_field(name, why=None):
    """What the owner reads about a field where the page changed or stopped what was typed.

    *why*: what is wrong there, when it is something else.
    """
    return f'the field "{name}" ' + (
        f"({why})" if why else "(the page interfered while JobPilot typed: check this field)")


def _clip(text, limit=80):
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def typed_and_shown(typed, shown):
    """What the owner reads beside the question of a field that the page changed."""
    now = "the field is gone from the page" if shown is None else (
        f'the page shows "{_clip(shown)}"' if shown else "the field is empty")
    return f'JobPilot typed "{_clip(typed)}", {now}: check this field'


def saved_question(entry):
    """An open question as it is stored: the question the page asks, and why it is open."""
    note = entry.get("note")
    return f"{entry['question']} ({note})" if note else entry["question"]


def _target(action):
    """The name of a step's control for the trace: never the answer that was given."""
    if action is None:
        return ""
    if action["kind"] == "select":
        return action["label"].split(" → ")[0]
    if action["kind"] == "click" and (
            action.get("role") in {"radio", "option", "menuitemradio"} or _answers(action)):
        return _question(action) or action.get("nearby") or "choice"
    if action["kind"] == "click" and action.get("role") in {"combobox", "listbox"}:
        return _question(action) or "list"  # A drawn list is often named by what it holds.
    return action.get("label", "")


def _given_value(action, text):
    """What a step put into the page, for its length alone."""
    if text is not None:
        return text
    if action["kind"] == "select" or action["kind"] == "click" and (
            action.get("role") in {"radio", "option", "menuitemradio"} or _answers(action)):
        return _option_text(action)
    return None


# The page without where it is scrolled to: its address, its words and what its fields hold.
# A sentence that makes every field of a form required, in English, French and German.
_ALL_REQUIRED = (
    r"(?:tous les champs|all (?:the )?fields|every field|alle felder|champs ci-dessous|"
    r"champs suivants|fields below|following fields)[^*]{0,80}"
    r"(?:obligatoire|required|mandatory|compulsory|pflicht|erforderlich)"
)

_PAGE_MARK = r"""() => {
    const parts=[location.href, document.title];
    let depth=window.scrollY;
    const read=root=>{
        for(const e of root.querySelectorAll('*')) {
            if(e.shadowRoot) { parts.push(e.shadowRoot.textContent||''); read(e.shadowRoot); }
            // A form in a panel that scrolls by itself moves the panel, not the window.
            if(e.scrollTop>0 && !e.matches('textarea,input,select')) depth+=e.scrollTop;
            if(!e.matches('input,textarea,select')) continue;
            parts.push(e.type, e.disabled ? 'd' : '',
                e.type==='checkbox' || e.type==='radio' ? String(e.checked) :
                e.type==='file' ? String(e.files.length) : String(e.value));
        }
    };
    read(document);
    parts.push(document.body ? document.body.innerText : '',
        String(document.querySelectorAll('*').length));
    let hash=0;
    for(const part of parts) for(let i=0;i<part.length;i++)
        hash=(Math.imul(hash,31)+part.charCodeAt(i))|0;
    return [parts.length, hash, Math.round(depth)];
}"""


def human_pause(changed):
    """People do not act at a fixed pace; the pause also lets a new page finish loading."""
    median = 4 if changed else 1.4
    return min(3 * median, max(0.4 * median, random.lognormvariate(0, 0.45) * median))


_CAPTCHA_TRY_S = 150  # the one automated try, all its rounds together
_CAPTCHA_SETTLE_S = 2.0  # a script of the widget may send the form just after the answer
_WIDGET_HOSTS = frozenset({"www.google.com", "google.com", "www.recaptcha.net", "recaptcha.net"})


# The document, what was pressed or submitted in it, and whether it holds a field.
_USES = """() => {
    const c = window.__jobpilotHarness;
    return [performance.timeOrigin, c ? c.presses + c.submitted : 0,
            !!document.querySelector('input,select,textarea,button')];
}"""


def _widget_url(url: str) -> bool:
    """Whether this is an address of Google's own reCAPTCHA widget."""
    parts = urlsplit(url)
    return parts.hostname in _WIDGET_HOSTS and parts.path.startswith("/recaptcha/")


async def captcha_open(page):
    for frame in page.frames:
        if frame.parent_frame is not None:
            try:
                host = await frame.frame_element()
                if not await host.is_visible():
                    continue
            except PlaywrightError:
                continue
        try:
            solved = []
            for child in frame.child_frames:
                try:
                    if await child.evaluate("""() => !!document.querySelector(
                        '#recaptcha-anchor[aria-checked="true"],.recaptcha-checkbox-checked')"""):
                        solved.append(await child.frame_element())
                except PlaywrightError:
                    continue
            opened = await frame.evaluate(r"""solved => {
                const visible=e=>e.checkVisibility({checkOpacity:true,checkVisibilityCSS:true}) &&
                    !!(e.getBoundingClientRect().width && e.getBoundingClientRect().height);
                const query=(root,s)=>[...root.querySelectorAll(s),
                    ...[...root.querySelectorAll('*')].flatMap(e=>e.shadowRoot?query(e.shadowRoot,s):[])];
                const tokens=query(document,'input,textarea').some(e=>
                    /(?:recaptcha|hcaptcha|turnstile).*response|fc-token/i
                    .test(e.name+' '+e.id) && e.value);
                if (tokens || query(document,'[aria-checked="true"]').some(e=>
                    /recaptcha|captcha/i.test(e.id+' '+e.className))) return false;
                if(query(document,'input,textarea').some(e=>visible(e) && !e.value &&
                    new RegExp("captcha|characters you see|caractères de l['’]image|" +
                        "recopiez le code|Zeichen im Bild", 'i')
                    .test([e.name,e.id,e.ariaLabel,
                        ...[...(e.labels||[])].map(l=>l.innerText)].join(' '))))
                    return true;
                return query(document,'iframe,.g-recaptcha,.h-captcha,.cf-turnstile').some(e=>
                    !solved.some(host=>host===e || e.contains(host)) &&
                    visible(e) && e.dataset.size!=='invisible' &&
                    !/size=invisible|badge/i.test(e.src+' '+e.className+' '+e.title) &&
                    (e.matches('.g-recaptcha,.h-captcha,.cf-turnstile') ||
                    /recaptcha|hcaptcha|turnstile|arkoselabs|funcaptcha|geetest/i
                    .test(e.src+' '+e.title)));
            }""", solved)
            for host in solved:
                await host.dispose()
            if opened:
                return True
        except PlaywrightError:
            continue
    return False


# An emptied search input may display its option beside it, but not in another field. The words of
# an open menu, a label or a message to screen readers do not show that the option was taken.
_OPTION_SHOWN = r"""(e, value) => {
    const clean=s=>(s||'').replace(/\s+/g,' ').trim().toLowerCase(), wanted=clean(value);
    const taken=o=>o.getAttribute('aria-selected')==='true' || o.getAttribute('aria-checked')==='true';
    const option='[role=option],[role=menuitem],[role=menuitemradio]';
    if (e.matches(option) ? taken(e) : clean(e.value || e.innerText)===wanted) return true;
    const names=(e.getAttribute('aria-labelledby')||'').split(/\s+/).filter(Boolean)
        .map(id=>e.getRootNode().getElementById?.(id)).filter(Boolean);
    const other=n=>n.closest('[role=listbox],[role=menu],[aria-live],label,legend,'+option) ||
        names.some(l=>l.contains(n));
    for (let p=e.parentElement; p && !p.matches('body,html'); p=p.parentElement) {
        const fields=[...p.querySelectorAll(
            'input:not([type=hidden]),textarea,select,[role=combobox]')];
        if (fields.some(f=>f!==e)) return false;
        for (const n of p.querySelectorAll('*')) {
            if (n===e || !n.checkVisibility({checkOpacity:true,checkVisibilityCSS:true})) continue;
            if (n.matches(option) && taken(n) && clean(n.innerText)===wanted) return true;
            if (!other(n) && (clean(n.innerText)===wanted || [...n.childNodes].some(
                t=>t.nodeType===3 && clean(t.data)===wanted))) return true;
        }
    }
    return false;
}"""
# What a searchable list of a common library shows as chosen while its input stays empty.
_LIST_VALUE = r"""e => {
    for (let p=e.parentElement; p && !p.matches('body,html'); p=p.parentElement) {
        if ([...p.querySelectorAll('input:not([type=hidden]),textarea,select,[role=combobox]')]
            .some(f=>f!==e)) return '';
        const shown=[...p.querySelectorAll('[class]')].filter(n=>
            /(?:single|multi)-?value(?![a-z-]*(?:remove|label))|selection-item(?!-)/i
            .test(n.getAttribute('class')) && n.checkVisibility());
        if (shown.length) return shown.map(n=>n.innerText.trim()).filter(Boolean).join(', ');
    }
    return '';
}"""


# What a person sees on a page beside its fields: buttons, messages and parts not yet opened.
_PAGE_STATE = r"""() => {
    const c=window.__jobpilotHarness;
    const clean=s=>(s||'').replace(/\s+/g,' ').trim();
    const query=(root,s)=>[...root.querySelectorAll('*')].flatMap(e=>
        [...(e.matches(s) ? [e] : []), ...(e.shadowRoot ? query(e.shadowRoot,s) : [])]);
    const box=e=>{const r=e.getBoundingClientRect(); return r.width>1 && r.height>1;};
    const seen=s=>query(document,s).filter(e=>c.visible(e) && box(e));
    const name=e=>clean(e.ariaLabel || e.innerText || e.value || e.title);
    const field='input:not([type=hidden]):not([type=button]):not([type=submit]),textarea,select,'+
        '[role=combobox],[role=radio],[role=checkbox]';
    const holds=e=>!!e && query(e,field).length>0;
    const inForm=e=>!!c.closest(e,'form,dialog,[role=dialog]');
    const target=e=>(e.getAttribute('aria-controls')||'').split(/\s+/).filter(Boolean)
        .map(id=>e.getRootNode().getElementById?.(id)).find(Boolean);
    const asks=/required|questions?|obligatoire|fragen|pflicht/i;
    const last=seen(field).at(-1);
    const buttons=seen('button,[role=button],input[type=submit],input[type=button],a[href]')
        .map(e=>{
            if(!c.ids.has(e)) {c.ids.set(e,c.next++);c.nodes.set(c.ids.get(e),e);}
            let around=c.closest(e,'dialog,[role=dialog],[role=alertdialog],aside,footer');
            // The foot of a dialog that holds the form is part of the form: its send button
            // stands there (live 2026-12-30). A foot with fields of its own is not.
            if (around?.matches('footer') && !holds(around))
                around=c.closest(around.parentElement,'dialog,[role=dialog]') || around;
            return {node:c.ids.get(e), label:clean(e.ariaLabel || e.innerText || e.value),
                text:clean(e.innerText || e.value), link:e.tagName==='A' && e.role!=='button',
                sends:e.type==='submit' && inForm(e),
                below:!!last && !!(last.compareDocumentPosition(e)&Node.DOCUMENT_POSITION_FOLLOWING),
                disabled:e.matches(':disabled') || !!c.closest(e,'[aria-disabled="true"]'),
                expands:e.hasAttribute('aria-expanded') || e.hasAttribute('aria-haspopup'),
                // A form that stands whole in the footer, a newsletter, is not the application.
                aside:!!around && (!holds(around) || around.matches('aside,footer') &&
                    around.contains(c.closest(e,'form')) &&
                    query(document,field).some(f=>c.visible(f) && !around.contains(f)))};
        });
    const unopened=[
        ...seen('details:not([open])').filter(holds)
            .map(e=>name(e.querySelector('summary')||e)),
        ...seen('button[aria-expanded=false],[role=button][aria-expanded=false]')
            .filter(e=>!e.hasAttribute('aria-haspopup') && (target(e) ? holds(target(e)) :
                inForm(e) && asks.test(name(e)))).map(name),
        ...seen('[role=tab][aria-selected=false]').filter(e=>target(e) ? holds(target(e)) :
            inForm(e) && asks.test(name(e))).map(name)];
    return {buttons, unlisted:c.unlisted(), unopened:[...new Set(unopened)],
        signatures:seen('canvas').map(e=>clean(e.ariaLabel || e.parentElement?.innerText))
            .filter(s=>/signature|unterschrift/i.test(s)).map(s=>s.slice(0,100)),
        loading:seen('[aria-busy=true]').some(e=>inForm(e) || holds(e) ||
            /load|charge|lade|lädt/i.test(name(e)) || !!e.querySelector('form')),
        alerts:seen('[role=alert]').filter(e=>!c.closest(e,'aside,footer') &&
            !/cookie/i.test(e.innerText) && (inForm(e) || holds(document.body))).map(e=>clean(e.innerText)).filter(Boolean)
            .map(s=>s.slice(0,200)),
        files:[...buttons.filter(b=>!b.link).map(b=>b.label), ...seen('label').map(name),
            ...seen('div,p,span,section').filter(e=>[...e.childNodes].some(n=>n.nodeType===3 &&
                n.data.trim()) && name(e).length<=120).map(name)]};
}"""


async def _on_show(frame):
    """A frame the owner cannot see holds nothing to complete."""
    while frame.parent_frame is not None:
        if not await (await frame.frame_element()).is_visible():
            return False
        frame = frame.parent_frame
    return True


async def _left(frame, node, kind, value):
    """What a field that JobPilot filled held when it left the page; None when nobody saw it."""
    return await frame.evaluate("""([node,kind,value]) => {
        const left=window.__jobpilotHarness?.left?.get(node);
        if(!left || kind==='option') return null;
        if(kind==='choice') return left.checked;
        if(kind==='select') return left.selected===value;
        return left.value;
    }""", [node, kind, value])


async def _shows(frame, node, kind, value):
    """What a field that JobPilot filled holds now: its text, or whether the choice is still made."""
    return await frame.evaluate(f"""([node,kind,value]) => {{
        const e=window.__jobpilotHarness?.nodes.get(node);
        if(!e?.isConnected) return 'gone';
        const box=window.__jobpilotHarness.picker?.(e);
        // A search box of a list holds an answer only as its one chosen entry.
        if(kind==='option' && box) return box.chosen.length===1 && box.chosen[0]===value;
        if(kind==='option') return ({_OPTION_SHOWN})(e,value);
        if(kind==='choice') return e.checked===true ||
            e.getAttribute('aria-checked')==='true' ||
            e.getAttribute('aria-pressed')==='true';
        if(kind==='select') return [...e.selectedOptions].map(o=>o.label).join(', ')===value;
        return e.value || e.innerText || '';
    }}""", [node, kind, value])


async def check_ready(run) -> ReadyReport:
    try:
        return await _check_ready(run)
    except PlaywrightError as exc:
        raise StalePage('A frame moved during the ready check') from exc


async def _check_ready(run):
    readings, missing, invalid, not_read_back, omitted = {}, [], [], [], {}
    # A page that sends the form with the file may need a moment to say so.
    if run.before_upload is not None:
        await asyncio.sleep(max(0, run.uploaded_at + _UPLOAD_WAIT_S - time.monotonic()))
        await run.stop_if_sent()
    # Leaving the last field hides its hints and makes the page check what was typed.
    for frame in run.page.frames:
        await frame.evaluate("() => { const e=document.activeElement; "
                             "if (e?.matches('input,textarea')) e.blur(); }")
    baseline = await run.observation()
    await run.sent_by_upload()
    await run.settle_press(baseline)
    documents = {f: s['page_key'][0]
                 for f, s in zip(baseline['_frame_refs'], baseline['frames']) if s}
    for frame in baseline['_frame_refs']:
        if frame not in documents:
            box = await (await frame.frame_element()).bounding_box()
            if box and box['width'] > 100 and box['height'] > 30:
                raise StalePage('A frame is unreadable during the ready check')
    for frame in documents:
        # At once: a page with `scroll-behavior: smooth` draws a plain scroll over half a second,
        # and what is read meanwhile looks like a page that changed.
        await frame.evaluate("""() => {
            const top=root=>{for(const e of root.querySelectorAll('*')) {
                if(e.scrollHeight>e.clientHeight && (e.shadowRoot ||
                    e.querySelector('input,textarea,select,button,iframe,[role]')))
                    e.scrollTo({top:0,behavior:'instant'});
                if(e.shadowRoot) top(e.shadowRoot);
            }};
            top(document); window.scrollTo({top:0,left:0,behavior:'instant'});
        }""")
    shown = False
    for _ in range(31):
        snap = await run.observation()
        current = {f: s['page_key'][0] for f, s in zip(snap['_frame_refs'], snap['frames']) if s}
        holding = {run.page.main_frame, *(i[0] for i in [*readings, *run.read_back])}
        if snap['url'] != baseline['url'] or any(
            current.get(frame) != documents[frame] for frame in holding & set(documents)
        ):
            raise StalePage('The page moved during the ready check')
        shown |= run.shows_form(snap)
        omitted.update({_identity(snap, item): item['label'] for item in snap['omitted']})
        for action in [*snap['covered'], *snap['actions'], *snap['uploads']]:
            if 'node' not in action or action.get('kind') == 'scroll':
                continue
            identity = _identity(snap, action)
            covered = action in snap['covered']
            old = readings.get(identity)
            if old is None or not covered or old[2]:
                if old and old[0] is snap and old[1].get('kind') == 'fill':
                    continue
                readings[identity] = snap, action, covered
        scroll = next((a for a in snap['actions'] if a['id'] == 'scroll_down'
                       and a.get('rank', 0) < 2), None)
        if scroll is None or await act(run.page, snap, scroll) is False:
            break
    else:
        missing.append('The end of the form was not reached')
    for identity, label in omitted.items():
        if identity not in readings:
            _append_once(missing, label + ' (not read: too many controls)')
    run.ready_fields = readings
    # Fields JobPilot can still work on; what was left to the owner stays with him.
    run.problems = problems = []
    groups, missing_groups, named, left_empty = set(), set(), set(), []
    cv = None
    await run.settle_answered()
    for identity, (seen, action, covered) in readings.items():
        if identity in run.site_values and not action.get('prefilled') and not action.get(
                'current_value', action.get('value')):
            run.site_values.pop(identity)  # The site emptied it again.
        key, label = run.question_key(seen, action), _name(action)
        left = key in run.questions and not run.questions[key][2]['settled']
        if left:
            label = run.questions[key][2]['question']
        if 'filled' in action:
            target = await identity[0].evaluate(
                f"node => ({_UPLOAD_TARGET})(window.__jobpilotHarness.nodes.get(node))",
                identity[2])
            wanted = _document(target, {'cv': True, 'letter': True},
                               single_upload=len(seen['uploads']) == 1)
            refusal = await run.upload_failed(identity, emptied=not action['filled'])
            if refusal:
                _append_once(invalid, refusal)
            attached = (action['filled'] or await run.upload_shown(identity)) and not refusal
            if wanted == 'cv':
                cv = bool(cv or attached)
            elif not attached and await identity[0].evaluate("""node => {
                const c=window.__jobpilotHarness; return c.required(c.nodes.get(node));
            }""", identity[2]):
                why = run.letter_refused if _letter_alone(target) else ''
                _append_once(missing, action['label'] + (
                    f' (JobPilot attached no letter of its own: {why})' if why else ''))
                named.add(identity)
            continue
        if covered:
            if action.get('required'):
                _append_once(missing, label + ' (covered)')
                named.add(identity)
                if not left:
                    problems.append(identity)
            continue
        kind, role = action.get('kind'), action.get('role')
        value = action.get('current_value', action.get('value', ''))
        if action.get('required') and key not in groups:
            groups.add(key)
            empty = await run.unanswered(seen, action)
            if kind == 'select' and _PLACEHOLDER.search(value):
                empty = True
            if empty and (role == 'combobox' or 'expanded' in action) and key in run.answers:
                answer = run.result.answers_used[run.answers[key][0]]['value']
                empty = not await identity[0].evaluate(
                    f"([node,value]) => ({_OPTION_SHOWN})("
                    "window.__jobpilotHarness.nodes.get(node),value)",
                    [identity[2], answer])
            elif empty and 'expanded' in action and action.get('prefilled'):
                # A list built from a button shows its value as text, or its prompt.
                empty = not run.states(value)
            elif empty and role == 'combobox':
                chosen = await identity[0].evaluate(
                    f"node => ({_LIST_VALUE})(window.__jobpilotHarness.nodes.get(node))",
                    identity[2])
                if chosen:
                    empty = False
                    await run.site_value(identity, f'{label}: {chosen}', False)
            if empty:
                run.site_values.pop(identity, None)
                missing_groups.add(key)
                _append_once(missing, label)
                named.add(identity)
                if not left:
                    problems.append(identity)
        elif not action.get('required') and not left and action.get('typed') and not value:
            # Typed text in the search box of a list is no answer, and nobody can say what the
            # site makes of it.
            groups.add(key)
            _append_once(missing, label + ' (text was typed and no entry is chosen)')
            named.add(identity)
            problems.append(identity)
        elif not action.get('required') and not left and key not in groups and (
            kind == 'fill' and action.get('role') != 'searchbox'
            and not _SEARCH_FIELD.search(label) or kind == 'select' or role == 'radio'
        ):
            groups.add(key)
            if await run.unanswered(seen, action) or (
                kind == 'select' and _PLACEHOLDER.search(value)
            ):
                _append_once(left_empty, label)
        if action.get('invalid') and identity not in named:
            _append_once(invalid, label)
            named.add(identity)
            if not left:
                problems.append(identity)
    page_state = []
    for frame, document in documents.items():
        if not await _on_show(frame):
            continue
        page_state.append((frame, await frame.evaluate(_PAGE_STATE)))
        bad = await frame.evaluate("""() => {
            const c=window.__jobpilotHarness, found=[];
            const first=e=>{const copy=document.createElement('input'); copy.type=e.type;
                for(const k of ['min','max','step','value'])
                    if(e.hasAttribute(k)) copy.setAttribute(k,e.getAttribute(k));
                return copy.value;};
            const scan=root=>{for(const e of root.querySelectorAll('*')) {
                if(e.shadowRoot) scan(e.shadowRoot);
                if(!e.matches('input,textarea,select')) continue;
                if(c.apart(e)) continue;
                const invalid=e.form && !e.form.noValidate && e.matches(':invalid');
                const select=e.tagName==='SELECT' && c.usable(e) && !e.disabled;
                // The page reader does not list these types, so the model was never offered them.
                const unlisted=['date','month','week','time','datetime-local','range','color']
                    .includes(e.type) && c.usable(e) && !e.matches(':disabled') && !e.readOnly;
                if(!invalid && !select && !unlisted) continue;
                if(!c.ids.has(e)) {c.ids.set(e,c.next++);c.nodes.set(c.ids.get(e),e);}
                found.push({node:c.ids.get(e),
                    label:c.guard(e)?.[2] || c.guard(e,true)?.[2] || e.ariaLabel ||
                    [...(e.labels||[])].map(l=>l.textContent.trim()).join(' ') ||
                    e.name || e.id || 'Field',
                    missing:invalid && e.validity.valueMissing, invalid, unlisted,
                    // These always hold a value; only a person can say that it is the right one.
                    untouched:unlisted && (['range','color'].includes(e.type) ?
                        e.value===first(e) : !e.value),
                    select, required:select || unlisted ? c.required(e) : e.required,
                    prefilled:select && !c.touched.has(e),
                    first:select && e.selectedIndex===0,
                    value:select ? [...e.selectedOptions].map(o=>o.label).join(', ') : ''});
            }};
            scan(document); return found;
        }""")
        for item in bad:
            identity = frame, document, item['node']
            if item['select']:
                placeholder = not item['value'] or _PLACEHOLDER.search(item['value']) or (
                    item['required'] and item['first'] and item['prefilled']
                    and not run.states(item['value']))
                if item['prefilled'] and not placeholder and identity not in run.read_back:
                    await run.site_value(identity, f"{item['label']}: {item['value']}", False)
                if item['required'] and placeholder:
                    item['missing'] = True
            if item['unlisted'] and item['untouched']:
                if item['required']:
                    item['missing'] = True
                elif not item['invalid']:
                    _append_once(left_empty, item['label'])
            if not (item['missing'] or item['invalid']):
                continue
            reading = readings.get(identity)
            if (reading and item['missing']
                and run.question_key(reading[0], reading[1]) in missing_groups):
                continue
            if item['missing'] and item['label'] in invalid:
                invalid.remove(item['label'])
                named.discard(identity)
            if identity not in named:
                _append_once(missing if item['missing'] else invalid, item['label'])
                named.add(identity)
                if reading and run.question_key(reading[0], reading[1]) not in run.questions:
                    problems.append(identity)
    for identity, (kind, value, label) in run.read_back.items():
        frame, document, node = identity
        if documents.get(frame) != document:
            continue
        kept, wrong = await _shows(frame, node, kind, value), None
        if kept == 'gone':
            # An earlier step, or the site drew the field again: then the new one must agree.
            again = [] if identity in run.passed else [
                i[2] for i, (_, a, _) in readings.items() if i[:2] == identity[:2]
                and _name(a) == label and (
                    kind == a.get('kind') if kind in {'fill', 'select'}
                    else kind == 'choice' and a.get('role') in _CHOICE_ROLES
                    and value in _click_labels(a))]
            if not again:
                # A script can change a value as its step leaves the page: what the field
                # held when it went must still be what JobPilot gave.
                left = await _left(frame, node, kind, value)
                if left is not None and not (
                        run.kept(value, left) if kind == 'fill' else left is True):
                    _append_once(not_read_back, label)
                continue
            states = [(other, await _shows(frame, other, kind, value)) for other in again]
            kept = False
            for other, state in states:
                if kind != 'fill':
                    kept = state is True
                elif run.kept(value, state):
                    wrong = await wrong_under(frame, other, value, state)
                    kept = not wrong
                if kept:
                    break
        elif kind == 'fill':
            # A number beside a dialling code is the number only under its own code.
            wrong = await wrong_under(frame, node, value, kept) if run.kept(value, kept) else None
            kept = run.kept(value, kept) and not wrong
        if not kept:
            _append_once(not_read_back, f'{label} ({wrong})' if wrong else label)
            problems.append(identity)
    for text in await run.complaints(readings, named):
        _append_once(invalid, text)
    for question in run.result.open_questions:
        if not question.get('settled'):
            _append_once(missing, question['question'])
    for name in run.result.interrupted:
        _append_once(missing, check_this_field(name, run.why.get(name)))
    if await captcha_open(run.page):
        _append_once(missing, 'CAPTCHA')
    if not shown:
        _append_once(missing, 'The form is no longer shown')
    labels = []
    for frame, state in page_state:
        for name in state['unopened']:
            _append_once(missing, f'"{name}" was not opened')
        for name in state['unlisted']:
            if not _UPLOAD.search(name):  # What asks for a file is judged below.
                _append_once(missing, name)
        for name in state['signatures']:
            _append_once(missing, name)
        if state['loading']:
            _append_once(missing, 'Part of the page is still loading')
        for text in state['alerts']:
            if (_UPLOAD_FAILED.search(text) or not _good_news(text)) and not any(
                name.casefold() in text.casefold() for name in [*missing, *invalid]
            ):
                _append_once(invalid, text)
        if cv is None and 'cv' not in run.result.uploads and any(
            _CV.search(text) and _ASKS_FILE.search(text) and not _OPTIONAL.search(text)
            for text in state['files']
        ):
            cv = False
        labels += [(frame, button) for button in state['buttons']]
    sending = [b for _, b in labels if not b['aside'] and (b['sends'] or run.sends(_button(b)))]
    if sending and all(b['disabled'] for b in sending):
        _append_once(missing, f'"{sending[-1]["label"]}" is still disabled')
    next_step = await run.what_follows(labels, [frame for frame, _ in page_state])
    await run.require_fresh(snap)
    run.ready_snapshot = snap
    run.result.site_filled = list(dict.fromkeys(value for value, _ in run.site_values.values()))
    filled = len(run.filled_fields) + len(run.result.uploads) + sum(
        text for _, text in run.site_values.values())
    ready = bool(filled and not (missing or invalid or not_read_back or next_step)
                 and cv is not False and not run.in_doubt())
    return ReadyReport(ready, missing, invalid, not_read_back, filled, cv, next_step,
                       [name for name in left_empty if name not in [*missing, *invalid]])


def _button(button):
    """A button of the page state, in the form the word checks expect."""
    return dict(label=button["label"], full_label=button["label"], full_text=button["text"],
                role="link" if button["link"] else "button",
                **({"expanded": "false"} if button["expands"] else {}))


@dataclass
class _Press:
    """A press that may have sent the application, until the page proves the opposite."""

    texts: dict  # the address and text of each frame before it
    fields: set  # the names of the visible fields before it
    place: StepPlace | None  # where the step bar stood; None when the press only opened a form
    proven: bool = False  # the step bar said that the button does not send
    link_from: str = ""  # the address of the page, when a plain link was followed


@dataclass
class _Run:
    page: Page
    goal: str
    slots: dict
    documents: dict[str, Path]
    writer: Callable[[dict], Awaitable[str | None]] | None
    client: _LimitedClient | None
    job_id: int | None
    cancel_event: asyncio.Event | None
    max_actions: int
    notify: Callable[[str, str], Awaitable[None]] | None
    account_flow: AccountFlow
    account: AccountPage | None = None
    result: HarnessResult = field(
        default_factory=lambda: HarnessResult("ready", None, {}, [], [], [], 0)
    )
    history: list = field(default_factory=list)
    excluded: set = field(default_factory=set)
    skipped_clicks: set = field(default_factory=set)
    unfolded: set = field(default_factory=set)  # "Read more" pressed on a page without a form
    completion_scrolls: int = 0
    attached: set = field(default_factory=set)
    attached_names: dict = field(default_factory=dict)
    choosers: list = field(default_factory=list)
    #: Upload buttons that JobPilot pressed itself, and the names of the files that went in.
    late_chooser: bool = False  # an upload button was pressed and no chooser came in time
    pressed_uploads: set = field(default_factory=set)
    revealed_uploads: list = field(default_factory=list)
    #: Addresses of "Apply" links that were opened instead of pressed.
    followed: set = field(default_factory=set)
    #: "Apply" buttons of a page without a form that were pressed once, with sending cut off.
    entries: set = field(default_factory=set)
    guards: list = field(default_factory=list)  # what refuses their repeated requests
    own_files: set = field(default_factory=set)
    # The sets of choices that an upload of JobPilot went to: the first list that is settled
    # after an upload. A list of another set that shows the same name later is another list.
    own_lists: set = field(default_factory=set)
    await_list: bool = False
    own_chosen: bool = False  # a file that JobPilot uploaded is a chosen one, at the last look
    # The list of stored files as it stood when JobPilot pressed the upload button: its
    # choices, and the names of those that the site had chosen.
    listed_at_upload: set = field(default_factory=set)
    # Where a stored file was seen chosen out of sight: by name, the choices that showed it.
    unlisted_at: dict = field(default_factory=dict)
    clicked_toggles: set = field(default_factory=set)
    unticked: set = field(default_factory=set)  # the offers that came ticked and were unticked
    shown_offers: set = field(default_factory=set)  # brought into view to be unticked
    accepted_links: dict = field(default_factory=dict)  # where the links of an accepted box led
    accepted_once: set = field(default_factory=set)  # the boxes pressed, by what they say
    popups: list = field(default_factory=list)  # (tab, when) for every tab this page opened
    watching_popups: bool = False
    pressed_when: float = 0  # when JobPilot last pressed a control of the form model's choice
    chose_field: bool = False
    chooser_document: str | None = "cv"
    upload_press: bool = False  # the open chooser is the answer to `upload_by_button`'s press
    timeout: asyncio.Timeout | None = None
    chain: ModelChain | None = None
    facts: Sequence[Fact] = ()
    may_type: Callable[[str], bool] = lambda url: True
    skipped: set = field(default_factory=set)
    # Why a field is left to the owner, by its name, when the page did not interfere there.
    why: dict = field(default_factory=dict)
    # The phone fields whose country JobPilot chose once: a page that puts its own back is
    # not asked again.
    countries_chosen: set = field(default_factory=set)
    #: Search boxes whose list JobPilot opened once: the second time they are the owner's.
    searched: set = field(default_factory=set)
    #: Empty required fields that were brought into view once, before a step was left.
    revealed: set = field(default_factory=set)
    #: The fields that the page refused when the step was to be left, with what they held then.
    refused: dict = field(default_factory=dict)
    corrected: bool = False  # the fields that the page refused were given back to the model once
    questions: dict = field(default_factory=dict)
    answers: dict = field(default_factory=dict)
    blocking: list = field(default_factory=list)  # required questions the owner answers first
    to_check: list = field(default_factory=list)  # fields the page changed: the owner presses on
    models: list = field(default_factory=list)
    known: Callable[[str, list, Fact, str], Awaitable[bool]] | None = None
    #: Answers a question from the papers, after a second look; None leaves it to the owner.
    infer: Callable[[str, list], Awaitable[Fact | None]] | None = None
    inferred: set = field(default_factory=set)  # questions that were given to it once
    cv_text: str = ""
    entered: tuple | None = None  # the page just before the last value JobPilot gave
    read_back: dict = field(default_factory=dict)
    filled_fields: set = field(default_factory=set)
    answer_nodes: dict = field(default_factory=dict)
    site_values: dict = field(default_factory=dict)
    ready_fields: dict = field(default_factory=dict)
    ready_snapshot: dict | None = None
    problems: list = field(default_factory=list)
    asked_empty: set = field(default_factory=set)  # questions whose field was empty when asked
    passed: set = field(default_factory=set)  # values given on a step that is behind us
    last_problems: frozenset | None = None
    upload_lines: dict = field(default_factory=dict)  # what the page said before the upload
    tried_buttons: set = field(default_factory=set)
    statements: set = field(default_factory=set)  # groups of boxes that are separate questions
    going_on: bool = False  # this part is done: press its button instead of asking the model
    press: _Press | None = None  # the doubt that a later page may still settle
    pressed_at: StepPlace | None = None  # where the step bar stood at JobPilot's last advance
    notes: dict = field(default_factory=dict)  # texts beside a field before its value went in
    before_upload: _Press | None = None  # the page before the first file of this step
    uploaded_at: float = 0
    pause: Callable[[bool], float] | None = None
    arrived: Callable[[str], None] | None = None
    arrival_host: str | None = None
    paused_step: int = -1
    last_page: tuple | None = None
    advance_pause: bool = False
    started_at: float = field(default_factory=time.monotonic)
    off_seconds: float = 0
    writer_failed_seconds: Callable[[], float] = lambda: 0
    off_depth: int = 0
    unattended: bool = False  # nobody reviews this form
    captcha_tried: bool = False
    # Whether nothing but the CAPTCHA keeps the form from being sent; *label*: a button that waits.
    may_solve: Callable[[HarnessResult, str], Awaitable[bool]] | None = None
    accept_terms: bool = False
    #: The Full level ticks a box that only declares having read a notice or the terms.
    declare_notices: bool = False
    #: The Full level verifies each form and holds any on which one step raised a concern.
    verify_forms: bool = False
    company: str = ""
    job_countries: frozenset[str] = frozenset()
    handoff_s: float | None = None
    #: Makes the phone link of a wait (page, kind); None when the owner has it switched off.
    open_phone: Callable[[Page, str], Awaitable[Handover | None]] | None = None
    phone: Handover | None = None  # the link of the wait that is going on
    left_optional: dict = field(default_factory=dict)  # optional empty fields no fact answers
    text_model: str = ""  # the model that wrote the last text, when the writer says it
    idle: int = 0  # steps in a row that changed neither the page nor what JobPilot holds
    halted: bool = False  # stopped for no progress: code ends the form without the model
    deepest: dict = field(default_factory=dict)  # how far down each frame has been scrolled
    seen: set = field(default_factory=set)  # every control that an observation has shown
    mark: tuple | None = None  # the page and the run as the last step left them
    acted: bool = False  # a step was chosen since the mark was taken
    trace: StepTrace | None = None
    #: Typesets a written letter (its text) to a file: an object with `path` and `text`.
    letter_file: Callable[[str], Awaitable] | None = None
    wrote_letter: bool = False  # the letter document is one that JobPilot wrote on this form
    letter_refused: str = ""  # why JobPilot wrote no letter file; it is tried once on a form
    last_step: Step | None = None  # the model's answer behind the step being noted
    pause_seconds: float = 0  # pauses of a person's pace since the last noted step
    pace_mark: float = 0

    def allow_input(self, frame):
        self.note_arrival()
        self.arrival_host = None
        while frame.parent_frame is not None and frame.url in {"about:blank", "about:srcdoc"}:
            frame = frame.parent_frame
        if not self.may_type(frame.url):
            host = site_host(frame.url) or frame.url
            self.result.waiting_for = "permission"
            raise HarnessBlocked(f"Owner permission is needed before entering data on {host}.")

    async def note_dialog(self):
        """Note that a modal dialog stands open on a page that is read by its dialog."""
        if not self.result.site_rules and await dialog_open(self.page):
            self.result.site_rules = True

    async def note_site(self):
        """Note at every look whether the page is of a job site read live alone."""
        if not self.result.other_site and (
                site_policy.stood_elsewhere(self.page) or await of_two_sites(self.page)):
            self.result.other_site = True

    async def titles(self, frame, node: int):
        """The titles above a field; with a dialog open they are those of the dialog alone."""
        found = await titles_above(frame, node)
        await self.note_dialog()
        return found

    def add_persona_facts(self, snap):
        """A fact for each usual question on the page that the stored answers settle."""
        asked = {}
        assert isinstance(self.facts, list)
        for action in snap["actions"]:
            question, label = _question(action), action.get("full_label") or ""
            choice = action.get("role") in {"radio", "option", "menuitemradio"} or (
                action.get("role") == "button" and yes_no(label))
            if action["kind"] in {"fill", "select"}:
                # Under "May you work here?" a field "If not, explain" asks something else.
                if question and label and label != action.get("role") and (
                        _normal(label) != _normal(question)):
                    continue
                question = question or label
            elif not choice or not question:
                continue
            _, options, _ = asked.setdefault(self.question_key(snap, action), (
                question, None if action["kind"] == "fill" else [],
                f"{label} {action.get('full_nearby') or action.get('nearby', '')}"))
            if options is None:
                continue
            if action["kind"] == "select" and not options:
                options.append(action.get("current_value", ""))  # it is not offered again
            options.append(_option_text(action) if action["kind"] == "select" else label)
        for question, options, around in asked.values():
            fact = persona.answer(question, self.facts, options, around=around,
                                  countries=self.job_countries)
            if fact:
                self.facts.append(fact)

    async def observation(self):
        snap = await observe(self.page, values=[f.value for f in self.facts],
                             lists=self.account is None) if self.chain else (
            await observe(self.page, lists=False)
        )
        await self.note_site()
        if self.chain and self.account is None and isinstance(self.facts, list):
            # Into the list of the caller: the send check proves the answer by the same fact.
            for action in snap["actions"]:
                fact = action["kind"] == "fill" and experience.answer(
                    _question(action) or action.get("full_label", ""), self.facts, self.cv_text)
                if fact and all(f.id != fact.id for f in self.facts):
                    self.facts.append(fact)
            self.add_persona_facts(snap)
        # What the page reader itself narrowed: the page may be another one by now.
        if any(state and state.get("narrowed") for state in snap["frames"]):
            self.result.site_rules = True
        await self.note_dialog()
        # Neither the challenge nor its text box is a fact question.
        for index, frame in enumerate(snap['_frame_refs']):
            if snap['frames'][index] is None:
                continue
            try:
                nodes = await frame.evaluate(r"""() => {
                    const c=window.__jobpilotHarness;
                    return [...c.nodes].filter(([node,e])=>e.isConnected && (
                        /recaptcha|hcaptcha|turnstile|arkoselabs|funcaptcha|geetest/i
                        .test(location.href) ||
                        c.closest(e,'.g-recaptcha,.h-captcha,.cf-turnstile') ||
                        new RegExp("captcha|characters you see|caractères de l['’]image|" +
                            "recopiez le code|Zeichen im Bild", 'i')
                        .test([e.name,e.id,e.ariaLabel,
                            ...[...(e.labels||[])].map(l=>l.innerText)].join(' '))
                    )).map(([node])=>node);
                }""")
            except PlaywrightError:
                continue  # It is loading another page; the freshness checks see that.
            for node in nodes:
                identity = frame, snap['frames'][index]['page_key'][0], node
                self.excluded.add(identity)
                self.skipped_clicks.add(identity)
        self.keep_redrawn(snap)
        await self.keep_own_files(snap)
        # A text field is listed twice: to type in, and to open.
        texts = {_identity(snap, a) for a in snap['actions'] if a['kind'] == 'fill'}
        for action in snap['actions']:
            if not action.get('prefilled') or action.get('box') in snap['private_boxes']:
                continue
            if self.account is not None:
                continue  # A sign-up page: its terms are kept apart, and it sends no application.
            identity = _identity(snap, action)
            if identity in self.read_back or identity in self.excluded:
                continue
            value = action.get('current_value', action.get('value', ''))
            if action.get('role') in _CHOICE_ROLES or (
                action.get('role') == 'button' and 'expanded' not in action
            ):
                value = action.get('full_label') or action['label']
            if value:
                await self.site_value(
                    identity, f'{_name(action)}: {value}', identity in texts)
        self.result.site_filled = list(dict.fromkeys(
            value for value, _ in self.site_values.values()))
        if self.chain and self.account is None:
            for action in snap["actions"]:
                if (
                    ("nearby" in action or "group" in action)
                    and action.get("role") not in {
                        "option", "menuitem", "menuitemradio", "gridcell"
                    }
                    and _owner_control(action)
                    and _identity(snap, action) not in self.excluded
                ):
                    await self.leave_question(snap, action)
                    if self.unattended:
                        self.leave_offer(snap, action)
            if self.unattended and self.shows_form(snap):
                await self.read_conditions()
        return snap

    def keep_redrawn(self, snap):
        """A choice of JobPilot that the page drew again is still that choice.

        A page made of components replaces a question after a choice (live: the element of a
        radio was another one a moment after the click). The new element is the old control
        when the old one is gone and exactly one control of the same document has its role,
        its name and its words, and shows the choice. Drawn again without the choice, it is a
        new question.
        """
        shown = {_identity(snap, a): a for a in snap["actions"] if a.get("node") is not None}
        for old, (kind, value, name) in list(self.read_back.items()):
            if kind != "choice" or old in shown or len(old) != 3:
                continue
            twins = [
                (identity, a) for identity, a in shown.items()
                if identity[:2] == old[:2] and identity not in self.read_back
                and identity not in self.excluded
                and a.get("role") in _CHOICE_ROLES and a.get("checked") == "true"
                and _name(a) == name and value in _click_labels(a)
            ]
            if len(twins) != 1:
                continue
            new, action = twins[0]
            if old in self.accepted_links and self.accepted_links[old] != _links(action):
                continue  # Other links than those accepted: a new question.
            if old in self.accepted_links:
                self.accepted_links[new] = self.accepted_links[old]
            self.read_back[new] = self.read_back.pop(old)
            if old in self.clicked_toggles:
                self.clicked_toggles.add(new)
            for key, identity in list(self.answer_nodes.items()):
                if identity == old:
                    del self.answer_nodes[key]
                    self.answer_nodes[self.answer_key(snap, action)] = new
                    if key in self.filled_fields:
                        self.filled_fields.add(self.answer_key(snap, action))
                    if key in self.answers:
                        self.answers.setdefault(self.answer_key(snap, action), self.answers[key])
            for key, (seen, asked, entry) in list(self.questions.items()):
                if asked is not None and _identity(seen, asked) == old:
                    self.questions.setdefault(self.question_key(snap, action),
                                              (snap, action, entry))

    def kept(self, value, shown):
        """Nobody reviews an unattended form: what the page made of a value must be the value."""
        return (same_value if self.unattended else _kept)(value, shown)

    async def site_value(self, identity, text, counts):
        self.site_values[identity] = text, counts
        if self.unattended and text not in self.result.above:
            try:
                self.result.above[text] = await self.titles(identity[0], identity[2])
            except PlaywrightError as exc:
                raise StalePage('The page moved while it was read') from exc

    async def judge_account_page(self):
        """Without a review, an account may cost its terms and privacy notice, and nothing else."""
        if self.unattended and (more := await account_asks_more(self.page)):
            self.result.login_host = self.account_flow.clean(site_host(self.page.url))
            self.result.login_note = self.account_flow.clean(
                "read this on the page first: " + "; ".join(more)[:300])
            raise HarnessBlocked("The sign-up page asks for more than its terms.",
                                 result=self.result)

    async def loaded(self):
        """When each frame got its document: the same list means that no page was left."""
        try:
            return [await frame.evaluate("performance.timeOrigin") for frame in self.page.frames]
        except PlaywrightError:
            return None

    async def read_conditions(self):
        """Note what this step says about sending: at the end the step is gone."""
        before = await self.loaded()
        try:
            read = await read_step(self.page, self.facts)
        except PlaywrightError:
            # Either the page is leaving, or the reader fails on this page (a field named as a
            # property of its form breaks it). The words of the error do not tell which: a
            # script of the page writes them too. So the page gets the time to load and is read
            # once more; a second failure means that what the step said is lost for good.
            try:
                await self.page.wait_for_load_state("domcontentloaded", timeout=_READ_AGAIN_MS)
                read = await read_step(self.page, self.facts)
                if before and before == await self.loaded():
                    # Nothing left: what made the reader fail may have changed the page too.
                    _append_once(self.result.unread, urlsplit(self.page.url).hostname or "a page")
            except PlaywrightError:
                _append_once(self.result.unread, urlsplit(self.page.url).hostname or "a page")
                return
        # Also what stands behind a modal dialog and is judged: the next step may not show it.
        if read.mixed or not site_policy.dialog_form(self.page.url):
            self.result.other_site = True
        measured = not self.result.other_site
        if read.narrowed:
            self.result.site_rules = True
        kept, always, elsewhere = step_lines(read, measured)
        for lines, found in ((self.result.step_words, kept), (self.result.strict_words, always),
                             (self.result.left_words, elsewhere)):
            for line in found:
                _append_once(lines, line)
        # A file name that a step shows outside a list of stored files is no entry of one.
        for name in names_outside_lists(read.words, read.listed):
            _append_once(self.result.outside_lists, name)
        for name in read.unlisted:
            _append_once(self.result.unlisted, name)
        for frame, document, node, name in read.unlisted_files:
            self.unlisted_at.setdefault(name, set()).add((frame, document, node))
            self.result.unlisted_at.setdefault(name, set()).add((frame, document, node))
        # The notice of a job site is the last thing that a step says, on every step.
        for piece in read.beside_notice or ():
            _append_once(self.result.beside_notice, piece)
        # A widget sets its country when the number is typed: the last look at it counts.
        self.result.countries.update(read.countries)
        for name in read.pictures:
            _append_once(self.result.pictures, name)

    def leave_offer(self, snap, action):
        """An optional box for news or a talent pool stays empty, and needs nobody."""
        entry = self.questions.get(self.question_key(snap, action), (None, None, None))[2]
        if entry is None or entry["settled"]:
            return
        if offer := optional_offer(action):
            entry["settled"] = True
            _append_once(self.result.left_unticked, offer)

    async def show_ticked_offer(self) -> bool:
        """Bring an offer that came ticked into view, once: the next look unticks it.

        Live 2026-12-30: the box stood below the fold of a one-page form. Only the ready check,
        which reads the whole form, saw it, and the form went to the owner over it.
        """
        if not (self.unattended and self.chain) or self.account is not None:
            return False
        for identity, (_, action, covered) in self.ready_fields.items():
            if covered or identity in self.clicked_toggles or identity in self.shown_offers or (
                    not ticked_offer(action, self.company)):
                continue
            self.shown_offers.add(identity)
            frame, document, node = identity
            if await frame.evaluate("""([document,node]) => {
                const e=window.__jobpilotHarness?.nodes.get(node);
                if (performance.timeOrigin!==document || !e?.isConnected) return false;
                e.scrollIntoView({block:'center',behavior:'instant'}); return true;
            }""", [document, node]):
                return True
        return False

    async def untick_offers(self, snap):
        """An optional offer that came ticked is unticked, once: it stays empty.

        Seen live 2026-12-29: "Follow <company> to stay up to date with their page" came ticked
        on the last step of a job board's form, and the form, complete otherwise, waited for the
        owner. A box that JobPilot or the form model pressed is not touched again.
        """
        if not (self.unattended and self.chain) or self.account is not None:
            return False
        for action in snap["actions"]:
            words = action.get("node") is not None and ticked_offer(action, self.company)
            if not words:
                continue
            identity = _identity(snap, action)
            if identity in self.unticked:
                # The page ticked it again: it is not "left unticked", and it is the owner's.
                if words in self.result.left_unticked:
                    self.result.left_unticked.remove(words)
                    entry = self.questions.get(
                        self.question_key(snap, action), (None, None, None))[2]
                    if entry is not None:
                        entry["settled"] = False
                    _append_once(self.result.needs_you, words)
                    await self.note("leave", words, "the page ticked it again: left to the owner")
                continue
            if identity in self.clicked_toggles:
                continue
            await self.require_fresh(snap, action)
            self.check_limits()
            self.allow_input(snap["_frame_refs"][action["frame"]])
            self.account_flow.application_started = True
            self.clicked_toggles.add(identity)
            self.unticked.add(identity)
            await self.note_input(snap, action)
            self.result.clicked += 1
            try:
                await act(self.page, snap, action)
            except ChoiceRefused:
                return True  # Still ticked: the owner's.
            self.site_values.pop(identity, None)
            self.result.site_filled = list(dict.fromkeys(
                value for value, _ in self.site_values.values()))
            _append_once(self.result.left_unticked, words)
            await self.note("leave", words, "unticked: it came ticked")
            await self.stop_if_sent()
            self.result.steps += 1
            self.history.append(dict(kind="click", action=action["label"], text=None,
                                     page_changed=None, skipped=False, click_id=None))
            return True
        return False

    async def accept_required_terms(self, snap):
        """Tick one required notice, when the owner allowed it. Whether a box was ticked."""
        if not (self.unattended and (self.accept_terms or self.declare_notices) and self.chain) \
                or self.account is not None:
            return False
        for action in snap["actions"]:
            words = action.get("node") is not None and required_terms(
                action, self.company, declare=self.declare_notices, accept=self.accept_terms)
            if not words or _identity(snap, action) in self.clicked_toggles:
                continue
            # One press per box: a box that comes back unticked after it is the owner's.
            said = (action.get("role"), _name(action), *_click_labels(action), *_links(action))
            if said in self.accepted_once:
                continue
            key = self.question_key(snap, action)
            entry = self.questions.get(key, (None, None, None))[2]
            if entry is None or entry["settled"]:
                continue
            frame = snap["_frame_refs"][action["frame"]]
            if await hides_more(frame, action, self.company, declare=self.declare_notices):
                continue
            await self.require_fresh(snap, action)
            self.allow_input(frame)
            self.account_flow.application_started = True
            self.clicked_toggles.add(_identity(snap, action))
            self.accepted_links[_identity(snap, action)] = _links(action)
            self.accepted_once.add(said)
            await self.note_input(snap, action)
            self.result.clicked += 1
            self.chose_field = True
            try:
                await act(self.page, snap, action)
            except ChoiceRefused:
                return True  # Still open: the owner's.
            # Before anything else can fail: this was accepted in his name.
            _append_once(self.result.accepted_terms, kept_words(action, words))
            for text in page_texts(action):
                _append_once(self.result.accepted_shown, text)
            self.remember(snap, action, _option_text(action))
            entry["settled"] = True
            await self.note("accept", entry["question"], "accepted for the owner")
            if await self.left_page(snap, action):
                self.result.clicked_submit = True
            await self.stop_if_sent()
            self.result.steps += 1
            self.history.append(dict(kind="click", action=action["label"], text=None,
                                     page_changed=None, skipped=False, click_id=None))
            return True
        return False

    async def accept_verified_terms(self, snap):
        """Tick a box the deterministic gate holds, when the model found nothing wrong so far.

        The companion to `accept_required_terms`: the deterministic pass ticks what it can vet on
        its own. This ticks the rest only when the verifier (`verify_forms`) judged this page and
        raised no concern on it or on any step before it, and the deterministic FLOOR inside
        `hides_more(verified=True)` finds nothing of money, opt-in, a data pool, a declaration of
        fact or an obligation beside the notice. What the floor finds, no model can release.
        Whether a box was ticked.
        """
        if not (self.unattended and self.verify_forms and self.chain):
            return False
        # The loop calls this right after model_decision, so this page is judged as well.
        if self.result.concern != "none" or self.result.unjudged:
            return False
        for action in snap["actions"]:
            words = action.get("node") is not None and required_terms(
                action, self.company, declare=self.declare_notices, accept=self.accept_terms)
            if not words or _identity(snap, action) in self.clicked_toggles:
                continue
            # One press per box: a box that comes back unticked after it is the owner's.
            said = (action.get("role"), _name(action), *_click_labels(action), *_links(action))
            if said in self.accepted_once:
                continue
            key = self.question_key(snap, action)
            entry = self.questions.get(key, (None, None, None))[2]
            if entry is None or entry["settled"]:
                continue
            frame = snap["_frame_refs"][action["frame"]]
            # Only a box the deterministic gate holds (verified=False) but the floor then clears
            # (verified=True): the verifier made the difference. The deterministic pass already
            # ticks whatever it sends on its own, so leave those to it.
            if not await hides_more(frame, action, self.company, declare=self.declare_notices):
                continue
            if await hides_more(frame, action, self.company, declare=self.declare_notices,
                                 verified=True):
                continue
            await self.require_fresh(snap, action)
            self.allow_input(frame)
            self.account_flow.application_started = True
            self.clicked_toggles.add(_identity(snap, action))
            self.accepted_links[_identity(snap, action)] = _links(action)
            self.accepted_once.add(said)
            await self.note_input(snap, action)
            self.result.clicked += 1
            self.chose_field = True
            try:
                await act(self.page, snap, action)
            except ChoiceRefused:
                return True  # Still open: the owner's.
            # Before anything else can fail: this was accepted in his name.
            _append_once(self.result.accepted_terms, kept_words(action, words))
            for text in page_texts(action):
                _append_once(self.result.accepted_shown, text)
            self.remember(snap, action, _option_text(action))
            entry["settled"] = True
            await self.note("accept", entry["question"], "accepted for the owner (verified)")
            if await self.left_page(snap, action):
                self.result.clicked_submit = True
            await self.stop_if_sent()
            self.result.steps += 1
            self.history.append(dict(kind="click", action=action["label"], text=None,
                                     page_changed=None, skipped=False, click_id=None))
            return True
        return False

    def question_key(self, snap, action):
        identity = _identity(snap, action)
        group = _group(action)
        if action.get("owner") is not None:  # an entry of the list of a search box
            return (*identity[:2], action["owner"])
        if action.get("role") in {"option", "menuitem", "menuitemradio"} and _question(action):
            owners = {_identity(snap, a) for a in snap["actions"]
                      if a.get("frame") == action["frame"]
                      and (a.get("role") == "combobox" or "expanded" in a)
                      and a.get("full_label") == _question(action)}
            if len(owners) == 1:
                return next(iter(owners))
            group = (action["frame"], "list", _question(action))
        if group is not None and (*identity[:2], group) in self.statements:
            group = None
        return (*identity[:2], group or identity[2])

    async def question_data(self, snap, action):
        # The page reader names an unlabelled field after its role.
        label = action.get("full_label") or action.get("label", "")
        around = action.get("full_nearby") or action.get("nearby", "")
        question = (label if statement(action) else _question(action)) or (
            "" if label.removeprefix("Open ") == action.get("role") else label) or (
            around or label
        )
        options = []
        if action["kind"] == "select":
            frame = snap["_frame_refs"][action["frame"]]
            options = await frame.evaluate(
                "node => [...(window.__jobpilotHarness?.nodes.get(node)?.options || [])]"
                ".map(o => o.label)", action["node"],
            )
        elif _group(action) is not None or action.get("role") in {
            "option", "menuitem", "menuitemradio"
        }:
            options = list(dict.fromkeys(
                a.get("full_label") or a["label"] for a in snap["actions"]
                if a.get("node") is not None
                and a.get("role") == action.get("role")
                and self.question_key(snap, a) == self.question_key(snap, action)
            ))
        return question, options

    async def leave_question(self, snap, action):
        if statement(action) and _group(action) is not None:
            # Boxes under each other, each with its own words: the owner is asked for every one.
            index = _identity(snap, action)[:2]
            if (*index, _group(action)) not in self.statements:
                self.statements.add((*index, _group(action)))
                for member in snap["actions"]:
                    if (member.get("node") is not None and _group(member) == _group(action)
                            and member["node"] != action["node"]):
                        await self.leave_question(snap, member)
        key = self.question_key(snap, action)
        if ticks_all(action):
            self.skipped.add(control_key(snap, action))
            return  # It asks nothing by itself; the boxes below it do.
        if key not in self.questions:
            question, options = await self.question_data(snap, action)
            entry = dict(question=question, options=options, kind=_owner_control(action) or "fact",
                         required=bool(action.get("required")), settled=False)
            self.result.open_questions.append(entry)
            self.questions[key] = (snap, action, entry)
            if await self.unanswered(snap, action):
                self.asked_empty.add(key)
            # "Yes" alone would tell the owner nothing.
            _append_once(self.result.needs_you, question)
        else:
            self.questions[key][2]["required"] |= bool(action.get("required"))
        for member in snap["actions"]:
            if member.get("node") is not None and self.question_key(snap, member) == key:
                self.skipped.add(control_key(snap, member))

    async def optional_empty(self, snap, action):
        """Whether this is an empty field that the page does not require and no fact answers.

        Such a field stays empty and needs nobody: only a text field or a list, never a box, a
        yes/no choice or anything that only the owner may answer.
        """
        if not self.chain or self.account is not None:
            return False
        key = self.question_key(snap, action)
        if key in self.questions:
            return False
        members = [a for a in snap["actions"] if a.get("node") is not None
                   and self.question_key(snap, a) == key]
        if not any(a["kind"] in {"fill", "select"} for a in members) or any(
            a.get("required") or a.get("invalid") or a.get("submits") or _owner_control(a)
            or a.get("role") in _CHOICE_ROLES or _identity(snap, a) in self.read_back
            for a in members
        ):
            return False
        frame = snap["_frame_refs"][action["frame"]]
        try:
            required = await frame.evaluate(
                r"""([nodes, all]) => { const c=window.__jobpilotHarness;
                    // "All fields below are mandatory", with no word about a mark.
                    const text=document.body ? document.body.innerText : '';
                    if(text.split(/[.!?\n]+/).some(s => new RegExp(all,'i').test(s) &&
                        !/\*|ast[ée]ris|marqu|marked|signal|suivi|\bstars?\b|stern|gekennzeichnet/i.test(s)))
                        return true;
                    return nodes.some(node => { const e=c?.nodes.get(node);
                        if(!e?.isConnected || c.required(e) || e.matches(':invalid')) return true;
                        // A mark drawn as a picture in the field's own label cannot be read.
                        const named=[...(e.labels||[]), e.closest('label'),
                            ...(e.getAttribute('aria-labelledby')||'').split(/\s+/)
                                .map(id => id && document.getElementById(id))].filter(Boolean);
                        return named.some(l => l.querySelector('img,svg,i[class]')); }); }""",
                [[a["node"] for a in members], _ALL_REQUIRED])
        except PlaywrightError:
            return False
        return not required and await self.unanswered(snap, action) is True

    async def ask_owner(self, snap, action, *, no_fact=False):
        """Leave a question to the owner.

        `no_fact`: the model itself found no fact for it. Only then may an optional empty field
        stay empty without a question; a value that code refused still goes to the owner.
        """
        if no_fact and await self.optional_empty(snap, action):
            key = self.question_key(snap, action)
            self.left_optional[key] = _name(action)
            for member in snap["actions"]:
                if member.get("node") is not None and self.question_key(snap, member) == key:
                    self.skipped.add(control_key(snap, member))
            self.result.steps += 1
            self.history.append(dict(kind="ask", action=f"Left empty (optional): {action['label']}",
                                     skipped=True, page_changed=None))
            await self.note("leave", _name(action).removeprefix("Open "),
                            "left empty: optional, no stored value")
            return
        if await self.infer_answer(snap, action):
            return
        await self.leave_question(snap, action)
        self.result.steps += 1
        self.history.append(dict(kind="ask", action=f"Left for the owner: {action['label']}",
                                 skipped=True, page_changed=None))
        await self.note("ask", _target(action).removeprefix("Open "), "left for the owner")

    async def infer_answer(self, snap, action):
        """Give a question without a fact to the papers once; True: the model now has a fact."""
        key = self.question_key(snap, action)
        if (self.infer is None or self.chain is None or self.account is not None
                or not isinstance(self.facts, list) or key in self.inferred
                or key in self.questions or _owner_control(action) or action.get("submits")
                or action.get("role") in {"checkbox", "switch"}):
            return False
        self.inferred.add(key)
        question, options = await self.question_data(snap, action)
        with self.off_clock():
            fact = await self.infer(question, options)
        await self.note("infer", question, "answered from the CV, after a second look"
                        if fact else "no answer that holds: it is the owner's")
        if fact is None:
            return False
        self.facts[:] = [f for f in self.facts if f.id != fact.id] + [fact]
        self.result.steps += 1
        self.history.append(dict(kind="ask", action=f"A fact was found for: {action['label']}",
                                 skipped=True, page_changed=None))
        return True

    async def note(self, kind, target="", result="ok", *, value=None, changed=None):
        """One line of the trace: what the step was, never what it entered."""
        if self.trace is None:
            return
        step, self.last_step = self.last_step, None
        spent = pace.spent(self.page)
        paced, self.pace_mark = spent - self.pace_mark + self.pause_seconds, spent
        self.pause_seconds = 0
        await self.trace.add(
            kind, target, result,
            step=self.result.steps,
            value_len=len(value) if value is not None else None,
            model=step.model if step else None,
            prompt_tokens=step.prompt_tokens if step else None,
            answer_tokens=step.answer_tokens if step else None,
            concern=step.concern if step and self.verify_forms else None,
            model_s=round(step.latency_ms / 1000, 2) if step else None,
            pace_s=round(paced, 2),
            work_s=round(max(0, time.monotonic() - self.started_at - self.off_seconds), 1),
            page_changed=changed,
        )

    async def progress_mark(self, snap):
        """The page without its scroll position, and what JobPilot holds of this form."""
        pages = []
        for index, frame in enumerate(snap["_frame_refs"]):
            try:
                count, digest, scrolled = await frame.evaluate(_PAGE_MARK)
            except PlaywrightError:
                pages.append(None)  # It is loading: that is a change.
                continue
            pages.append((count, digest))
            # Scrolling into a part never shown before is progress; going back over it is not.
            self.deepest[index] = max(self.deepest.get(index, 0), scrolled)
        self.seen.update(_identity(snap, a) for a in snap["actions"] if a.get("node") is not None)
        result = self.result
        return (tuple(pages), tuple(sorted(self.deepest.items())), len(self.seen),
                self.page.url, len(self.page.context.pages),
                tuple((key, len(item.get("value", ""))) for key, item in result.typed.items()),
                tuple(result.uploads), len(result.answers_used), len(result.chosen),
                tuple(bool(q.get("settled")) for q in result.open_questions),
                len(self.skipped), len(self.left_optional), len(self.excluded),
                len(self.skipped_clicks), len(result.interrupted), len(result.accepted_terms),
                self.account is not None, getattr(self.chain, "position", None))

    def answer_key(self, snap, action):
        # Several boxes of one question can all be ticked.
        return _identity(snap, action) if action.get("role") in {"checkbox", "switch"} else (
            self.question_key(snap, action)
        )

    def given(self, snap, action):
        """Whether a second click would undo this answer."""
        if action.get("role") in {"checkbox", "switch"}:
            return action.get("checked") == "true"
        index, _ = self.answers.get(self.answer_key(snap, action), (None, None))
        return action.get("role") == "button" and index is not None and (
            self.result.answers_used[index]["value"] == _option_text(action)
        )

    def fact(self, step):
        return next((f for f in self.facts if f.id == step.fact_id), None)

    async def approved(self, question, options, fact, value):
        """Whether the owner has already agreed to this answer to this very question."""
        return self.known is not None and await self.known(question, options, fact, value)

    def states(self, value):
        """Whether a fact says just this value. "Yes" alone tells nothing."""
        return not yes_no(value) and any(
            match_option([value], fact.value) == 0 for fact in self.facts)

    def in_doubt(self):
        """Whether the application may have been sent already."""
        return self.result.clicked_submit or self.result.maybe_sent

    async def unsupported(self, snap, action, fact):
        """A yes/no answer or a ticked box whose fact speaks of something else."""
        option = _option_text(action)
        if guesses_title(option, fact):
            question, options = await self.question_data(snap, action)
            return not await self.approved(question, options, fact, option)
        box = action.get("role") in {"checkbox", "switch"}
        if box and action.get("group_size") != 1 and not yes_no(option):
            # Boxes of one group are separate statements: each needs its own proof.
            label = action.get("full_label") or option
            if supports_box(label, fact):
                return False
            question, options = await self.question_data(snap, action)
            return not await self.approved(question, options, fact, option)
        if not yes_no(option) and not box:
            return False
        question, options = await self.question_data(snap, action)
        around = action.get("full_nearby") or action.get("nearby", "")
        return not supports(f"{question} {around} {action.get('full_label', '')}", fact) and (
            not await self.approved(question, options, fact, option)
        )

    async def note_input(self, snap, action):
        """Remember the page before a value goes in; an account form is not the application."""
        frame = snap["_frame_refs"][action["frame"]]
        identity = _identity(snap, action)
        if identity not in self.notes:
            self.notes[identity] = {note["text"] for note in await frame.evaluate(
                f"node => {{ const e=window.__jobpilotHarness?.nodes.get(node); "
                f"return e ? ({_NOTES})(e) : []; }}", action["node"])}
        self.entered = None if self.account else (
            snap, action, self.page.url, await verification.page_text(frame)
        )

    async def sent_by_input(self):
        """Whether the page may have sent the form because JobPilot typed, chose or attached.

        A script can send from any input event and leaves no trace in the page beforehand. A new
        page after a choice or a CV can also be the next part of the form, so that only marks
        the run: it may then never end as if nothing had been sent.
        """
        if self.entered is None:
            return False
        snap, action, url, text = self.entered
        frame, state = snap["_frame_refs"][action["frame"]], snap["frames"][action["frame"]]
        sent = False
        try:
            document, submitted = await frame.evaluate(
                "[performance.timeOrigin, window.__jobpilotHarness?.submitted || 0]"
            )
            same = document == state["page_key"][0]
            sent = same and submitted > state["submitted"]
        except PlaywrightError:
            same = False
        if not same:
            # Typing never opens the next part of a form.
            sent = self.chain is not None and action.get("kind") == "fill"
        if not same or self.page.url != url:
            doubted, self.result.maybe_sent = self.in_doubt(), True
            if not doubted:
                # This may also have been the next part of the form: a later step can show that.
                try:
                    self.press = await self.before_press(
                        place=await step_place(self.page.main_frame))
                except PlaywrightError:
                    pass  # The page is changing now: the doubt stays.
        if not sent and frame in self.page.frames:
            check = await verification.verify_page(frame, before_url=url, before_text=text)
            sent = check.outcome == "confirmed"
        if sent:
            self.result.maybe_sent = True
            self.press = None
        return sent

    async def stop_if_sent(self):
        if await self.sent_by_input():
            raise HarnessBlocked(_MAY_HAVE_SENT)

    async def record_answer(self, snap, action, step, value, data=None):
        key = self.answer_key(snap, action)
        question, options = data or await self.question_data(snap, action)
        fact = self.fact(step)
        entry = dict(question=question, options=options, value=value,
                     fact_id=None if step.written else step.fact_id,
                     new=fact is None or not (
                         step.operation == "TYPE_TEXT" and plain_identity(question, fact)
                         or await self.approved(question, options, fact, value)
                     ))
        if step.written and self.text_model:
            entry["model"] = self.text_model
        if self.unattended:
            try:
                # An option can be drawn anywhere: its list stands under the title.
                node = key[2] if isinstance(key[2], int) else action["node"]
                entry["above"] = await self.titles(snap["_frame_refs"][action["frame"]], node)
            except PlaywrightError:
                # The choice opened another page: what stood above it is not known.
                entry["above"] = {"inside": ["unknown"]}
        chosen = f"{question}: {value}" if step.operation != "TYPE_TEXT" else None
        if key in self.answers:
            index, old = self.answers[key]
            self.result.answers_used[index] = entry
            if old in self.result.chosen:
                self.result.chosen.remove(old)
        else:
            index = len(self.result.answers_used)
            self.result.answers_used.append(entry)
        self.answers[key] = index, chosen
        if chosen:
            self.result.chosen.append(chosen)
        self.remember(snap, action, value)

    def remember(self, snap, action, value):
        identity = _identity(snap, action)
        key = self.answer_key(snap, action)
        kind = action['kind']
        if kind == 'click':
            kind = ('option' if action.get('role') in {'option', 'menuitem', 'menuitemradio'}
                    else 'choice')
        if action.get('picker'):
            kind = 'option'  # The box shows its chosen entry; its own text is a search.
        if kind == 'option' and isinstance(key[2], int):
            identity = key
        old = self.answer_nodes.get(key)
        if old is not None:
            self.read_back.pop(old, None)
        self.answer_nodes[key] = identity
        self.read_back[identity] = kind, value, _name(action)
        self.filled_fields.add(key)
        self.site_values.pop(identity, None)
        for member in snap['actions']:
            if member.get('node') is not None and self.answer_key(snap, member) == key:
                self.site_values.pop(_identity(snap, member), None)
        self.result.site_filled = list(dict.fromkeys(
            value for value, _ in self.site_values.values()))

    async def selection_kept(self, snap, action):
        try:
            return await snap["_frame_refs"][action["frame"]].evaluate(
                """([node, value]) => {
                    const e=window.__jobpilotHarness?.nodes.get(node);
                    return !e?.isConnected || e.value===value;
                }""", [action["node"], action["value"]],
            )
        except PlaywrightError:
            return True  # The choice opened another page.

    async def unanswered(self, snap, action):
        frame = snap["_frame_refs"][action["frame"]]
        if frame not in self.page.frames:
            return False
        members = [a["node"] for a in [*snap["actions"], *snap.get("beyond", ())]
                   if a.get("node") is not None
                   and self.question_key(snap, a) == self.question_key(snap, action)]
        state = await frame.evaluate(
            """({node, document, members, required}) => {
                const c=window.__jobpilotHarness;
                let e=c?.nodes.get(node);
                if (c?.entries?.get(e)?.isConnected) e=c.entries.get(e);
                if (performance.timeOrigin!==document || !e?.isConnected || !c.usable(e) ||
                    e.matches(':disabled') || c.closest(e,'[inert],[aria-disabled="true"]'))
                    return false;
                const box=c.picker?.(e);
                if (box) return !box.chosen.length;
                if (e.type==='radio' && !e.name) return !e.checked;
                if (e.type==='radio') return ![...e.getRootNode().querySelectorAll('input')]
                    .some(a=>a.type==='radio' && a.name===e.name && a.form===e.form && a.checked);
                if (e.type==='checkbox') return !(e.checked || !e.required && members.some(
                    node=>c.nodes.get(node)?.checked));
                // Nobody chose the first entry of a required list: it may be its prompt.
                if (e.tagName==='SELECT' && required && e.value && e.selectedIndex===0 &&
                    !c.touched.has(e)) return [e.selectedOptions[0].label];
                const group=c.closest(e,'[role="radiogroup"]');
                if (group) return !group.querySelector('[aria-checked="true"]');
                if (e.hasAttribute('aria-checked')) return e.getAttribute('aria-checked')!=='true';
                if (e.hasAttribute('aria-pressed')) return !members.some(node=>{
                    const a=c.nodes.get(node);
                    return a?.isConnected && a.getAttribute('aria-pressed')==='true';
                });
                return !(e.value || (e.isContentEditable && e.innerText));
            }""", {"node": action["node"], "document": _identity(snap, action)[1],
                   "members": members, "required": bool(action.get("required"))},
        )
        return not self.states(state[0]) if isinstance(state, list) else state

    async def settle_answered(self):
        """The owner may answer in the tab at any time."""
        for key, (snap, action, entry) in self.questions.items():
            frame, document, node = _identity(snap, action)
            if entry["settled"] or key not in self.asked_empty or frame not in self.page.frames:
                continue
            if await frame.evaluate("""([document,node]) => performance.timeOrigin===document &&
                    !!window.__jobpilotHarness?.nodes.get(node)?.isConnected &&
                    window.__jobpilotHarness.usable(window.__jobpilotHarness.nodes.get(node)) &&
                    !window.__jobpilotHarness.nodes.get(node).matches(':disabled')""",
                    [document, node]) and not await self.unanswered(snap, action):
                entry["settled"] = True

    async def upload_failed(self, identity, emptied=False):
        """What the page has written beside the input since the file went in, if it refuses it.

        ``emptied``: the page took the file out of the input. Then only its name in a list of
        files shows that it was kept, and a name inside a sentence may be part of an error.
        """
        if identity not in self.upload_lines:
            return ""
        name = self.attached_names.get(identity, "")
        lines = await identity[0].evaluate(
            f"([node,name]) => {{ const e=window.__jobpilotHarness.nodes.get(node); "
            f"return [...({_UPLOAD_LINES})(e), ...document.body.innerText.split('\\n')"
            f".filter(s=>name && s.includes(name))]; }}", [identity[2], name])
        for line in lines:
            said = line.replace(name, " ") if name else line
            if line not in self.upload_lines[identity] and (
                _UPLOAD_FAILED.search(said) and (emptied or not _AUTOFILL.search(said))
                or emptied and name and name in line
                and len(re.findall(r"[^\W\d_]+", _FILE_LIST.sub(" ", said))) > 2
                and (_NOT.search(said) or not _TOOK_FILE.search(said))
            ):
                return line[:200]
        return ""

    async def complaints(self, readings, named):
        """Errors the page writes beside its fields, as far as no attribute says them."""
        found, frames = [], {}
        for identity, (_, action, covered) in readings.items():
            if not covered and identity not in named and (
                action.get("kind") in {"fill", "select"} or action.get("role") in {
                    "radio", "checkbox", "switch", "combobox"}):
                frames.setdefault(identity[:2], {})[identity[2]] = _name(action)
        for (frame, document), names in frames.items():
            notes = await frame.evaluate(f"""([document,nodes]) =>
                performance.timeOrigin!==document ? [] : nodes.map(node => {{
                    const e=window.__jobpilotHarness?.nodes.get(node);
                    return e?.isConnected ? ({_NOTES})(e) : [];
                }})""", [document, list(names)])
            for (node, name), texts in zip(names.items(), notes):
                before = self.notes.get((frame, document, node))
                for note in texts:
                    text = note["text"]
                    new = before is not None and text not in before
                    if (note["bad"] or new and (note["red"] or _WRONG_VALUE.search(
                        _EXAMPLE.sub("", text)
                    ))) and not (
                        _good_news(text) or _COUNTER.search(text) or text == name
                        or _ONLY_REQUIRED.search(text)
                    ):
                        _append_once(found, f"{name}: {text[:160]}")
        return found

    async def what_follows(self, buttons, frames):
        """Name what still follows this part of the form, or "" on its last part."""
        sends = any(self.sends(_button(b)) for _, b in buttons if not b["aside"])
        # The counter and the step bar come first, whatever the button is called.
        places = [await step_place(frame) for frame in frames]
        step = next(filter(None, [place.follows(sends) for place in places]), "")
        # Many bars stand at 75 % on the last of four steps, so that a plain "Send" wins there.
        if not any(_CLEAR_SEND.search(b["label"]) for _, b in buttons if not b["aside"]):
            step = step or next((place.progress for place in places if place.progress), "")
        ahead = [(f, b) for f, b in buttons if not b["aside"] and _goes_on(_button(b))]
        for frame, button in reversed(ahead):
            if step or not sends or frame in self.page.frames and another_step_follows(
                await step_evidence(self.page, {
                    "frame": self.page.frames.index(frame), "node": button["node"]})):
                return button["label"]
        if step or sends or any(b["sends"] and not b["aside"] for _, b in buttons):
            return step
        # No button is known to send: the last one below the fields may open another part.
        unknown = [b for _, b in buttons if b["below"] and not (
            b["aside"] or b["link"] or b["expands"]) and b["label"] and not any(
            pattern.search(b["label"]) for pattern in (_NO_STEP, _UPLOAD, _ASIDE, _LATER, _CLOSE))
            and not about_cookies(_button(b)) and not refuses_tracking(_button(b))]
        return unknown[-1]["label"] if unknown else ""

    def sends(self, action):
        """A button that sends the application, judged by its words."""
        return action.get("role") == "button" and _matches(action, SUBMIT_PATTERN) and (
            not self.advances(action) and not _matches(action, _LATER))

    async def next_button(self, snap):
        """The button to press when every field of this part of the form is done."""
        offered = self.offered(snap)["actions"]
        found = [a for a in offered if a["kind"] == "click" and a.get("role") in {"button", "link"}
                 and _goes_on(a) and not about_cookies(a) and not refuses_tracking(a)
                 and _identity(snap, a) not in self.tried_buttons]
        exact = [a for a in found if _advance_only(a)] or found
        # A page with a send button is a last page unless its own step bar says otherwise.
        if any(a["kind"] == "click" and self.sends(a) for a in offered):
            exact = [a for a in exact
                     if another_step_follows(await step_evidence(self.page, a))]
        return exact[-1] if exact else None

    async def upload_shown(self, identity):
        """Many sites empty the file input after an upload and show the name of the file."""
        name = self.attached_names.get(identity)
        return bool(name) and await identity[0].evaluate("""([name,stem]) => {
            const text=document.body.innerText;
            return text.includes(name) || stem.length>7 && text.includes(stem);
        }""", [name, Path(name).stem[:12]])

    async def required_questions(self):
        pending = []
        for snap, action, entry in self.questions.values():
            if entry["required"] and not entry["settled"] and await self.unanswered(snap, action):
                pending.append(entry)
        return pending

    def others_file(self, action, settled):
        """An entry of a list of stored files that the form model has nothing to do with.

        Live 2026-12-30: the CV of the job was uploaded and chosen, and the model then chose an
        old stored one. Which file goes is known: code uploads it, and where the site lists it
        and does not choose it, only the entry of that name is left to choose.
        """
        if action["kind"] != "click" or action.get("role") not in {"radio", "button", "link"}:
            return False
        entry = _FILE_ENTRY.fullmatch(" ".join((action.get("full_label") or "").split()))
        return bool(entry) and (settled or action["role"] == "link"
                                or entry["name"] not in self.own_files)

    def offered(self, snap):
        if self.chain and self.documents.get("cv") and (
                self.own_files or site_policy.dialog_form(self.page.url)):
            snap = {**snap, "actions": [
                a for a in snap["actions"] if not self.others_file(a, self.own_chosen)]}
        return {**snap, "actions": [a for a in snap["actions"] if not (
            a["kind"] == "fill" and _identity(snap, a) in self.excluded
        ) and not (
            a["kind"] == "click" and a.get("form_box") and any(_click_labels(a)) and all(
                _CLOSE_BOX.fullmatch(label) for label in _click_labels(a) if label)
        ) and not (
            a["kind"] == "click" and (_identity(snap, a) in self.skipped_clicks or (
                self.chain and a["label"].startswith("Open ") and a.get("role") != "combobox"
                and _identity(snap, a) in self.excluded
            ))
        )]}

    async def picture_allowed(self, snap):
        if self.account or any(state is None for state in snap["frames"]):
            return False
        for frame in self.page.frames:
            host = site_host(frame.url)
            if google_host(frame.url) or re.search(
                r"(?:^|\.)(?:outlook|live|office|yahoo|proton|protonmail|icloud|gmx|gmail|"
                r"microsoft|microsoftonline|apple)\.|(?:^|\.)web\.de$|^(?:mail|webmail)\.", host,
            ):
                return False
        # Strict detection propagates unreadable frames instead of authorizing a picture.
        if await _account_page(self.page, strict=True) is not None:
            return False
        fields = {(a["frame"], a["node"]) for a in snap["actions"]
                  if a["kind"] in {"fill", "select"} and a.get("box") not in snap["private_boxes"]}
        # Email-first sign-in and code pages are no account form for the automation.
        signs_in = any(
            a["kind"] == "click" and a.get("role") == "button"
            and any(words.fullmatch(label) for label in _click_labels(a)
                    for words in (SIGNIN_WORDS, SIGNUP_WORDS, VERIFY_WORDS))
            for a in snap["actions"]
        )
        return not ((snap["private_boxes"] or signs_in) and len(fields) <= 1
                    or snap["private_boxes"] and signs_in)

    def picture_key(self, snap):
        return (snap["private_boxes"], [
            (_identity(snap, a), a.get("box")) for a in snap["actions"] if "node" in a
        ], snap["fingerprint"])

    async def picture(self, snap):
        for _ in range(3):
            try:
                if not await self.picture_allowed(snap):
                    return snap, self.offered(snap), None
                png = await self.page.screenshot(type="png", scale="css", timeout=10_000)
                current = await self.observation()
                if self.picture_key(snap) == self.picture_key(current):
                    offered = self.offered(current)
                    png = black_out(png, current["private_boxes"], scale=1)
                    return current, offered, draw_marks(png, offered, scale=1)
                snap = current
            except PlaywrightError:
                return snap, self.offered(snap), None
        raise StalePage("Page moved while taking its picture")

    def sending(self, snap):
        return any(a["kind"] == "click" and a.get("submits") and _matches(a, SUBMIT_PATTERN)
                   and not _advance_only(a) for a in snap["actions"])

    async def model_decision(self, snap, offered, goal, image):
        if _MAILBOX.search(site_host(self.page.url)):
            raise HarnessBlocked("The tab shows a mailbox; its text is not sent to a model")
        final = self.account is None and (
            self.sending(snap)
            or bool(self.result.typed or self.result.uploads or self.chose_field)
            and await self.form_complete(snap)
        )
        try:
            provider = getattr(self.chain, "position", None)
            started = time.monotonic()
            with self.off_clock():
                step = await self.chain.step(offered, goal, [
                    f for f in self.facts if not experience.is_list(f)], self.history, image,
                                             skipped=frozenset(self.skipped), final=final)
            changed = provider != getattr(self.chain, "position", None)
            self.charge(step.latency_ms / 1000 if changed else time.monotonic() - started)
            if not self.result.owner_used:
                self.result.owner_used = await self.pressed_since(snap)
        except CallLimit as exc:
            raise HarnessStuck(str(exc)) from exc
        except FormModelError as exc:
            for found in self.chain.raised if self.verify_forms else ():
                self.result.judged(found)
            raise HarnessBlocked(str(exc)) from exc
        _append_once(self.models, step.model)
        self.result.model = ", ".join(self.models)
        # The verifier judges the page at every step, and each step is of the same form: one
        # concern counts to the end. Off, no judgement is kept and none is asked for later.
        if self.verify_forms:
            self.result.judged(step.concern)
        action, operation = step.action, step.operation
        fact = self.fact(step)
        choosing = operation == "SELECT" or operation == "CLICK" and action and _answers(action)
        if action and operation in {"TYPE_TEXT", "SELECT", "CLICK"} and (
            self.account is None and _owner_control(action)
            or operation == "TYPE_TEXT" and (
                fact is None and not step.written
                or self.account is None and action.get("submits")
            )
            or choosing and (fact is None or await self.unsupported(snap, action, fact))
        ):
            operation = "ASK_OWNER"
        return Decision(operation, action, step.page_kind, 1.0, None, 0, 1.0, 1.0,
                        step.latency_ms), step

    async def pressed_since(self, snap) -> bool:
        """Whether a key or the mouse was pressed in the page since *snap*. JobPilot itself
        presses nothing while a model is asked."""
        try:
            for frame, state in zip(snap["_frame_refs"], snap["frames"]):
                if state and state["presses"] < await frame.evaluate(
                    "window.__jobpilotHarness?.presses ?? 0"
                ):
                    return True
        except PlaywrightError:
            pass  # The page went on by itself, or was closed: it is read again.
        return False

    def handoff_key(self, snap):
        return (snap["url"], tuple(s["page_key"][0] if s else None for s in snap["frames"]),
                frozenset((a["kind"], a["label"]) for a in snap["actions"]))

    def check_limits(self):
        if self.cancel_event is not None and self.cancel_event.is_set():
            raise HarnessBlocked("Application cancelled")
        if self.result.steps >= self.max_actions:
            raise HarnessStuck("Reached the action limit")

    async def require_fresh(self, snap, action=None):
        if not await fresh(self.page, snap, action):
            raise StalePage("Page changed since the decision. Observe again.")

    def note_arrival(self):
        if self.arrival_host is not None and site_host(self.page.url) != self.arrival_host:
            if self.arrived:
                self.arrived(self.page.url)
            self.arrival_host = None

    def watch_popups(self):
        if not self.watching_popups:
            self.watching_popups = True
            self.page.on("popup", lambda tab: self.popups.append((tab, time.monotonic())))

    async def one_tab(self):
        """A form stays in its own tab: what a press opened in another tab is opened here.

        A job page often opens the employer's form in a new tab (live 2026-12-29: the press
        was repeated, two tabs were left open, and the run stopped). The tab that came within
        ten seconds of JobPilot's own press is closed and its address is opened in this tab,
        so that every rule for arriving on a page holds. Any other tab is left alone: the
        owner may have opened it.
        """
        self.watch_popups()
        opened, self.popups = self.popups, []
        mine = [tab for tab, when in opened if 0 <= when - self.pressed_when <= 10]
        for tab in mine[1:]:
            await _close_quietly(tab)
        if not mine:
            return
        tab = mine[0]
        address = ""
        for _ in range(30):
            address = "" if tab.is_closed() else tab.url
            if address.startswith(("http://", "https://")) or tab.is_closed():
                break
            await asyncio.sleep(0.1)
        await _close_quietly(tab)
        if not address.startswith(("http://", "https://")):
            return
        try:
            await self.page.goto(address, wait_until="domcontentloaded", timeout=30_000)
        except PlaywrightError:
            return  # The page did not load: the next look sees where this tab stands.
        await self.note("entry", "the page that the press opened in another tab",
                        "opened in this tab")

    async def before_read(self):
        self.watch_popups()
        self.note_arrival()
        if self.paused_step == self.result.steps:
            await self.one_tab()
            self.note_arrival()
            return
        key = self.page.url, None
        try:
            key = self.page.url, await self.page.evaluate("performance.timeOrigin")
        except PlaywrightError:
            pass  # The page is changing now.
        if self.pause:
            with self.off_clock():
                seconds = max(0, self.pause(self.advance_pause or key != self.last_page))
                self.pause_seconds += seconds
                await asyncio.sleep(seconds)
        self.paused_step, self.last_page = self.result.steps, key
        self.advance_pause = False
        await self.one_tab()
        self.note_arrival()

    async def cookie_refusal(self, snap, action):
        """The control of the same banner that refuses, or only closes, instead of accepting."""
        if not about_cookies(action) or not _COOKIE_ACCEPT.search(action["full_label"]):
            return None
        node = await snap['_frame_refs'][action['frame']].evaluate(r"""node => {
            const c=window.__jobpilotHarness, e=c.nodes.get(node);
            const rank=text=>{
                if(/reject|refuse|decline|refuser|rejeter|ablehnen/i.test(text)) return 0;
                if(new RegExp('only necessary|necessary only|essential only|'+
                    'uniquement.*nécess|seulement.*nécess|nur.*notwendig|nur.*erforderlich', 'i')
                    .test(text)) return 1;
                if(/without accepting|sans accepter|ohne.*akzept/i.test(text)) return 2;
                if(/^(close|dismiss|fermer|schließen|schliessen|×|✕|x)$/i
                    .test(text.trim())) return 3;
                return 9;
            };
            const label=a=>c.guard(a)?.[2]||a.innerText, found=new Set();
            let named=false;  // once the banner's own text is reached, "Close" further out is not its
            for(let p=e.parentElement;p && !p.matches('body,html');p=p.parentElement) {
                if(p.querySelector('input:not([type=hidden]):not([type=button])'+
                    ':not([type=submit]),textarea,select,[role=combobox]')) break;
                for(const a of p.querySelectorAll('button,a[href],input[type=button],[role=button]'))
                    if(c.usable(a) && !a.matches(':disabled') && rank(label(a))<(named ? 3 : 9))
                        found.add(a);
                if(p.matches('dialog,[role=dialog],[role=alertdialog]')) break;
                named ||= /cookie|traceur/i.test(p.innerText.replace(e.innerText,''));
            }
            const best=[...found].sort((a,b)=>rank(label(a))-rank(label(b)))[0];
            return best ? c.ids.get(best) : null;
        }""", action['node'])
        return next((a for a in snap['actions'] if a['kind'] == 'click' and a.get('node') == node
                     and a['frame'] == action['frame'] and not a.get('submits')
                     and not _matches(a, SUBMIT_PATTERN)), None)

    def filechooser(self, chooser):
        if self.phone is not None:
            return  # The owner acts from the phone page: JobPilot attaches nothing meanwhile.
        self.choosers.append(
            asyncio.create_task(self.answer_chooser(chooser, self.chooser_document))
        )

    async def answer_chooser(self, chooser, opening_document):
        target = await chooser.element.evaluate(_UPLOAD_TARGET)
        # The opening control is a better fallback than a shared parent's text.
        kind = self.document_for({**target, "nearby_text": ""}, default=opening_document)
        if await self.account_flow.detect(self.page) is None:
            self.account_flow.application_started = True
        self.allow_input(await chooser.element.owner_frame())
        if target["submits"]:
            raise HarnessBlocked("Attaching a file sends this form: attach it yourself")
        # A file input that stands in the page; one that a script made for the press stands
        # nowhere, and the press of its button counted already. So it did for an input that the
        # site keeps under the body, shown to nobody and in no form (live 2026-12-30): it is
        # the tool of the button in the dialog, not a field of the page behind it.
        if not (self.upload_press and site_policy.by_dialog(await chooser.element.owner_frame())
                and await chooser.element.evaluate(
                    "e => e.parentNode===document.body && !e.form && !e.checkVisibility()")):
            await note_work(self.page, chooser.element)
        await chooser.set_files(self.documents[kind] if kind else [], timeout=1000)
        if kind is None:
            raise HarnessBlocked("No document available for the file chooser")
        _append_once(self.result.uploads, kind)

    async def drain_choosers(self):
        if self.choosers:
            pending, self.choosers = self.choosers, []
            await asyncio.gather(*pending)

    async def pending_uploads(self, snap):
        pending = []
        for upload in snap["uploads"]:
            if upload["filled"] or _identity(snap, upload) in self.attached:
                continue
            frame = snap["_frame_refs"][upload["frame"]]
            # Snapshot upload labels may include a shared parent's text. Read the
            # input's own accessible name before considering any nearby fallback.
            target = await frame.evaluate(
                f"node => {{ const e = window.__jobpilotHarness?.nodes.get(node); "
                f"return e?.isConnected ? ({_UPLOAD_TARGET})(e) : null; }}",
                upload["node"],
            )
            if target is None:
                raise StalePage("Upload changed since observation")
            if target["submits"]:
                self.attached.add(_identity(snap, upload))
                _append_once(self.result.needs_you, upload["label"])
                continue
            kind = self.document_for(target, single_upload=len(snap["uploads"]) == 1)
            if kind is None and self.writes_letter(target):
                kind = "letter"
            if kind:
                pending.append((upload, kind))
        return pending

    def document_for(self, target, **how):
        """The document that an upload gets, of those at hand."""
        kind = _document(target, self.documents, **how)
        if kind == "letter" and self.wrote_letter and not _letter_alone(target):
            return None  # What JobPilot wrote goes only where a letter alone is asked.
        return kind

    def writes_letter(self, target):
        """Whether JobPilot writes the letter this upload asks for: the page requires it, none
        was given, a model can write one, and no earlier try on this form failed. A letter
        upload that the page does not require stays empty, as an optional field without a
        fact does."""
        return bool(
            self.letter_file is not None and self.writer is not None
            and not self.documents.get("letter") and not self.letter_refused
            and target.get("required") and _letter_alone(target)
        )

    async def write_letter(self, snap, upload):
        """Write the letter that an upload asks for and make it the letter document.

        It is a written text like one typed into a field: the owner reads it in the report, and
        autopilot sends it only with the permission for texts. Without a text, or without a
        valid one-page file of it, the reason is kept and the upload stays for the owner.
        """
        label = self.account_flow.clean(upload["label"])
        made, text = None, await self.written_text(snap, upload, file=True)
        if not text:
            self.letter_refused = "the CV and profile did not give a text"
        else:
            assert self.letter_file is not None
            try:
                made = await self.letter_file(text)
            except Exception as exc:  # noqa: BLE001 - no letter file never stops a form
                self.letter_refused = (
                    isinstance(exc, LetterError) and str(exc)) or "the file could not be made"
                logger.warning("No letter file: %s", type(exc).__name__)
        if made is None:
            await self.note("write", label, f"no letter file: {self.letter_refused}")
            return
        # The page shows the name of the file beside this label, never the text: with the name
        # in the question, a summary line "label: file name" is not read as another answer.
        entry: dict = dict(question=f"{label} (file {made.path.name})", options=[],
                           value=made.text, fact_id=None, new=True, file=made.path.name)
        if self.text_model:
            entry["model"] = self.text_model
        if self.unattended:
            try:
                entry["above"] = await self.titles(
                    snap["_frame_refs"][upload["frame"]], upload["node"])
            except PlaywrightError:
                entry["above"] = {"inside": ["unknown"]}
        # The text is on record before the file can be attached: never one without the other.
        self.result.answers_used.append(entry)
        _append_once(self.result.written, label)
        self.documents["letter"], self.wrote_letter = made.path, True
        await self.note("write", label, "letter file made", value=made.text)

    async def upload_documents(self, snap):
        changed = False
        while True:
            pending = await self.pending_uploads(snap)
            if not pending:
                return changed
            candidate, kind = pending[0]
            self.check_limits()
            if kind not in self.documents:
                # The page had the time of a model call to change: it is read again, and so is
                # the list of what to attach, with the letter in it or without.
                await self.write_letter(snap, candidate)
                changed, snap = True, await self.observation()
                continue
            if await self.account_flow.detect(self.page) is None:
                self.account_flow.application_started = True
            self.allow_input(snap["_frame_refs"][candidate["frame"]])
            await self.note_input(snap, candidate)
            if self.chain and self.before_upload is None:
                self.before_upload = await self.before_press(
                    place=await step_place(self.page.main_frame))
            self.upload_lines[_identity(snap, candidate)] = await (
                snap["_frame_refs"][candidate["frame"]].evaluate(
                    f"node => ({_UPLOAD_LINES})(window.__jobpilotHarness.nodes.get(node))",
                    candidate["node"]))
            await attach(self.page, snap, candidate, self.documents[kind])
            self.uploaded_at = time.monotonic()
            self.attached.add(_identity(snap, candidate))
            self.attached_names[_identity(snap, candidate)] = self.documents[kind].name
            _append_once(self.result.uploads, kind)
            await self.stop_if_sent()
            self.result.steps += 1
            self.history.append(
                {"action": candidate["label"], "kind": "upload", "page_changed": True}
            )
            await self.note("upload", kind, "attached", changed=True)
            changed = True
            snap = await self.observation()

    async def upload_by_button(self, snap):
        """Attach a document through the page's own upload button, where no file input is.

        Seen live 2026-12-29: the CV step of a job board's own form offers the files that the
        site stores and a button "Upload resume"; the page holds no file input. The CV of this
        job never went in, and the site's choice was left to the owner. The button is pressed
        by code, as a file input is filled by code: only on a form, only for a document that is
        at hand and not attached yet, only when exactly one button asks for it, and once.
        """
        if self.late_chooser or not self.form_context(snap):
            return False
        for kind, words, other in (("cv", _CV, _LETTER), ("letter", _LETTER, _CV)):
            if kind not in self.documents or kind in self.result.uploads:
                continue
            buttons = [
                a for a in snap["actions"]
                if a["kind"] == "click" and a.get("role") == "button" and a.get("node") is not None
                and not a.get("submits") and not a.get("opens_page") and not self.sends(a)
                and _UPLOAD_BUTTON.search(a["full_label"]) and words.search(a["full_label"])
                and not other.search(a["full_label"])
            ]
            if buttons:
                # Seen: a later step of JobPilot may scroll it away again, and then it is
                # looked for again. The limit is for a page that never brings it into view.
                self.revealed_uploads = [k for k in self.revealed_uploads if k != kind]
            if not buttons and self.revealed_uploads.count(kind) < 2:
                # Looked for in the page itself, at every look: the step of the files may come
                # late in the form. Scrolled to at most twice; the next look lists it.
                for index, frame in enumerate(snap["_frame_refs"]):
                    if snap["frames"][index] is None:
                        continue
                    try:
                        wanted = [_UPLOAD_BUTTON.pattern, words.pattern, other.pattern]
                        if await frame.evaluate(
                                _REVEAL_UPLOAD, [*wanted, site_policy.by_dialog(frame)]):
                            self.revealed_uploads.append(kind)
                            await self.note_dialog()
                            return True
                    except PlaywrightError:
                        continue
            if len(buttons) != 1 or _identity(snap, buttons[0]) in self.pressed_uploads:
                continue
            action = buttons[0]
            self.check_limits()
            # Counted as pressed only once the page is known to be the one that was looked at:
            # a page that changed in between gets its press at the next look (live 2026-12-30).
            await self.require_fresh(snap, action)
            self.pressed_uploads.add(_identity(snap, action))
            name = self.documents[kind].name
            # A stored file may bear the same name, and a page may name the file in an error:
            # where the page lists stored files, the upload must add an entry to that list.
            before = await self.page.main_frame.evaluate(_NAMED_HERE, name)
            listed = await self.page.main_frame.evaluate(_STORED_FILES)
            if self.page.main_frame in snap["_frame_refs"]:
                index = snap["_frame_refs"].index(self.page.main_frame)
                if snap["frames"][index] is not None:
                    document = snap["frames"][index]["page_key"][0]
                    self.listed_at_upload |= {
                        (self.page.main_frame, document, entry["node"]) for entry in listed}
            self.chooser_document, self.upload_press = kind, True
            try:
                self.pressed_when = time.monotonic()
                await act(self.page, snap, action, answer=True)  # an upload is work on the form
                for _ in range(20):  # The chooser opens a moment after the press.
                    if self.choosers:
                        break
                    await asyncio.sleep(0.1)
                await self.drain_choosers()
            except StalePage:
                # The page changed while JobPilot read it at its human pace: nothing was
                # pressed, and the button gets its press at the next look.
                if not self.choosers and kind not in self.result.uploads:
                    self.pressed_uploads.discard(_identity(snap, action))
                raise
            finally:
                self.chooser_document, self.upload_press = "cv", False
            await self.stop_if_sent()
            self.result.steps += 1
            self.history.append({"action": action["label"], "kind": "upload", "page_changed": True})
            if kind not in self.result.uploads:
                await self.note("upload", kind, "the button opened no file chooser")
                # A chooser that opens late gets this document, so no other button is pressed.
                self.late_chooser, self.chooser_document = True, kind
                return True
            self.uploaded_at = time.monotonic()
            shown = False
            for _ in range(int(_UPLOAD_SHOWN_S / 0.25)):
                files = await self.page.main_frame.evaluate(_STORED_FILES)
                # By the entries of a list only on the form of a job site that was read
                # live. Elsewhere the page must show the name once more, as before: an
                # entry may bear a name that nobody is shown.
                if (listed or files) and site_policy.by_dialog(self.page.main_frame):
                    shown = _entries(files, name) == _entries(listed, name) + 1
                    self.result.site_rules = self.result.site_rules or shown
                else:
                    shown = await self.page.main_frame.evaluate(_NAMED_HERE, name) > before
                if shown:
                    break
                await asyncio.sleep(0.25)
            if shown:
                self.own_files.add(name)
                self.await_list = True
            await self.note("upload", kind, "attached through the page's button" if shown else
                            "given to the page's button; the page does not show it", changed=True)
            return True
        return False

    async def keep_own_files(self, snap):
        """A list of stored files is settled once the file JobPilot uploaded is the chosen one.

        The other files of the list are the site's, not a question for the form model, and the
        chosen one is no value "filled by the site". With another file chosen, or two, nothing
        is claimed and the list stays as any choice that the site made. The list is read in the
        page: it may stand in a scrolling box, with the chosen file out of sight.
        """
        if not self.own_files:
            return
        self.own_chosen = False
        for index, frame in enumerate(snap["_frame_refs"]):
            state = snap["frames"][index]
            if state is None:
                continue
            try:
                files = await frame.evaluate(_STORED_FILES)
            except PlaywrightError:
                continue  # It is loading another page; the freshness checks see that.
            chosen = [entry for entry in files if entry["checked"]]
            self.own_chosen |= any(entry["name"] in self.own_files for entry in chosen)
            if len(chosen) != 1 or chosen[0]["name"] not in self.own_files:
                continue
            if _entries(files, chosen[0]["name"]) != 1:
                continue  # Two files of that name: which one is chosen cannot be told.
            group = frame, chosen[0]["group"]
            if self.await_list:
                self.own_lists.add(group)
                self.await_list = False
            elif group not in self.own_lists:
                continue  # Not the list that the upload went to.
            names = {entry["name"] for entry in files}
            listed = set()
            for entry in files:
                identity = frame, state["page_key"][0], entry["node"]
                listed.add(identity)
                self.excluded.add(identity)
                self.skipped_clicks.add(identity)
                self.site_values.pop(identity, None)
            for action in snap["actions"]:
                if action.get("node") is None or action["kind"] != "click" or (
                        action["frame"] != index):
                    continue
                identity = _identity(snap, action)
                if identity not in listed and any(
                        name in action.get("full_label", "") for name in names):
                    self.skipped_clicks.add(identity)  # The card of a file, or its download link.
            own = frame, state["page_key"][0], chosen[0]["node"]
            if own not in self.read_back:
                self.read_back[own] = "choice", chosen[0]["name"], chosen[0]["name"]
            self.result.site_filled = list(dict.fromkeys(
                value for value, _ in self.site_values.values()))
            # What follows excuses the other files of the list. Only on the own form of a
            # job site that was read live: elsewhere a stored file that a page lists holds
            # the form, as it did before lists were read.
            if not site_policy.by_dialog(frame):
                continue
            # The site may draw the list again: what an element of before showed went with it.
            # Only a choice of the list as it stood at the upload: a file that the site chose
            # in another list, on this step or an earlier one, stays the site's choice.
            for identity, (value, _) in list(self.site_values.items()):
                if identity in self.listed_at_upload and any(
                        value == f"{name}: {name}" for name in names):
                    self.site_values.pop(identity)
            self.result.site_rules = True
            for name in sorted(names):
                _append_once(self.result.stored_files, name)
            self.result.own_entries |= listed
            # The file that the site had chosen there was counted as a value nobody was
            # shown, while the list stood so: only where every choice that showed it so was
            # one of that list. The same name chosen in another list stays what it was.
            was = {name for name in names if self.unlisted_at.get(name)
                   and self.unlisted_at[name] <= self.listed_at_upload}
            self.result.unlisted[:] = [n for n in self.result.unlisted if n not in was]
            self.result.site_filled = list(dict.fromkeys(
                value for value, _ in self.site_values.values()))

    def charge(self, seconds):
        """Count the useful part of a model call; a provider that failed costs no work time."""
        self.off_seconds -= seconds
        if self.timeout is not None and self.timeout.when() is not None:
            deadline = self.timeout.when() - seconds
            self.timeout.reschedule(deadline)
            if deadline <= asyncio.get_running_loop().time():
                raise HarnessStuck("Harness work time limit reached")

    @contextmanager
    def off_clock(self):
        outer = self.off_depth == 0
        self.off_depth += 1
        if outer:
            started = time.monotonic()
            deadline = self.timeout.when() if self.timeout is not None else None
            remaining = (deadline - asyncio.get_running_loop().time()
                         if deadline is not None else None)
            if self.timeout is not None:
                self.timeout.reschedule(None)
        try:
            yield
        finally:
            self.off_depth -= 1
            if outer:
                self.off_seconds += time.monotonic() - started
                if self.timeout is not None and not self.timeout.expired():
                    self.timeout.reschedule(asyncio.get_running_loop().time() + remaining
                                            if remaining is not None else None)

    @contextmanager
    def owner_time(self):
        with self.off_clock(), owner_answers(self.page):
            yield

    @asynccontextmanager
    async def phone_link(self, kind):
        """A link for the owner's phone while this wait lasts; None when it is switched off.

        From here to the owner's Done no model is asked, and JobPilot does nothing in the tab.
        """
        phone = None
        if self.open_phone is not None:
            try:
                phone = await self.open_phone(self.page, kind)
            except Exception as exc:  # noqa: BLE001 - the wait goes on without a link
                logger.warning("No phone link for this wait: %s", type(exc).__name__)
        self.phone = phone
        try:
            yield phone
        finally:
            self.phone = None
            if phone is not None:
                phone.end()

    def owner_wait_s(self, phone):
        """How long the owner has: with a phone link, as long as the link works.

        A few pauses more, so that a page the owner changed without pressing Done is read once.
        """
        seconds = self.handoff_s or HANDOFF_TIMEOUT_S
        if phone is None:
            return seconds
        return max(seconds, phone.seconds_left + _LINK_ENDED_POLLS * _POLL_SECONDS)

    async def owner_pause(self, phone):
        """One pause of a wait. True when the owner pressed Done on the phone page."""
        if phone is None:
            await asyncio.sleep(_POLL_SECONDS)
            return False
        if await phone.wait(_POLL_SECONDS):
            return True
        if self.page.is_closed():
            raise HarnessBlocked("Application tab closed during owner hand-off")
        return False

    def only_captcha(self, report) -> bool:
        """Whether an open CAPTCHA is all that this form lacks. A send button may wait for it."""
        rest = [m for m in report.missing if m != "CAPTCHA" and m != self.waiting_button(report)]
        return ("CAPTCHA" in report.missing and not rest and not report.invalid
                and not report.not_read_back and not report.next_step
                and report.cv is not False and not self.in_doubt())

    @staticmethod
    def waiting_button(report) -> str:
        return next((m for m in report.missing if m.endswith('" is still disabled')), "")

    async def solve_captcha(self, report) -> bool:
        """One automated try, as the last thing before JobPilot sends the form by itself.

        Only when ``may_solve`` says that nothing else holds the form: the widget's own script
        may send it. So whatever is pressed, submitted or posted meanwhile, by that script or by
        the owner, counts as a send. After a failed try the CAPTCHA is the owner's.
        """
        if (not self.chain or self.may_solve is None or self.captcha_tried
                or not self.only_captcha(report)):
            return False
        label = self.waiting_button(report).split('"')[1:2]
        if not await self.may_solve(self.result, label[0] if label else ""):
            return False
        self.captcha_tried = True
        # It goes on after the try, until the click: the widget's script may send a little later.
        watch = self.result.send_watch = await SendWatch.start(self.page)
        with self.off_clock(), suppress(TimeoutError):
            async with asyncio.timeout(_CAPTCHA_TRY_S):
                watch.answers.add(await try_solver(self.page, self.job_id))
        solved = any(watch.answers)
        await asyncio.sleep(_CAPTCHA_SETTLE_S)
        if await watch.sent():
            self.result.maybe_sent = True
            raise HarnessBlocked(_MAY_HAVE_SENT)
        # The page says whether it is done, not the solver.
        solved = solved and not await captcha_open(self.page)
        await self.note("check", "captcha", "solved" if solved else "left to the owner")
        return solved

    async def handoff(self, kind, note=""):
        async with self.phone_link("signin" if kind == "login_wall" else "captcha") as phone:
            watch = await SendWatch.start(self.page) if (
                kind == "captcha" and self.result.typed) else None
            try:
                await self.owner_handoff(kind, note, phone)
            finally:
                if watch is not None:
                    watch.stop()
                    # He may have pressed more than the CAPTCHA.
                    self.result.owner_used |= await watch.sent()

    async def owner_handoff(self, kind, note, phone):
        self.entered = None
        self.idle, self.mark, self.acted = 0, None, False  # The owner's turn is no idle step.
        await self.note("owner", "sign-in" if kind == "login_wall" else "captcha", "waiting")
        # With a phone link the end of the wait is read from the page, never asked of a model.
        plain = self.chain or phone is not None
        baseline = self.handoff_key(await self.observation()) if plain else None
        challenge = kind == "captcha" and await captcha_open(self.page)
        closed = 0
        host = self.account_flow.clean(site_host(self.account_flow.login_url or self.page.url))
        if kind == "login_wall":
            self.result.login_host = host
            self.result.login_note = self.account_flow.clean(note)
        try:
            with self.owner_time():
                async with asyncio.timeout(self.owner_wait_s(phone)):
                    if kind == "captcha" and not plain and await check_and_handle_captcha(
                        self.page, job_id=self.job_id, cancel_event=self.cancel_event
                    ):
                        return
                    if self.notify is not None:
                        await self.notify(
                            "login" if kind == "login_wall" else "captcha",
                            f"{'Sign-in needed' if kind == 'login_wall' else 'Captcha'} on {host}"
                            + (f": {self.account_flow.clean(note)}" if note else ""),
                        )
                    while True:
                        self.check_limits()
                        if await self.owner_pause(phone):
                            # Done: the loop reads the page again, as after any hand-over.
                            self.result.login_host = self.result.login_note = ""
                            return
                        if phone is not None and phone.opened and phone.live:
                            continue  # The owner is in the tab: nothing is read until Done.
                        if google_host(self.page.url):
                            continue
                        if (
                            kind == "login_wall"
                            and await self.account_flow.detect(self.page) is not None
                        ):
                            continue
                        snap = await self.observation()
                        if plain:
                            if kind == "login_wall" and snap["private_boxes"]:
                                continue
                            if await self.account_flow.detect(self.page) is not None:
                                continue
                            if challenge:
                                closed = 0 if await captcha_open(self.page) else closed + 1
                            if self.handoff_key(snap) != baseline or closed >= 2:
                                self.result.login_host = self.result.login_note = ""
                                return
                            continue
                        # Owner time and page-kind-only polls are outside run budgets.
                        current, p = await classify_page(
                            self.client.client, self.account_flow.clean(snap["text"])
                        )
                        if current != kind or p < 0.6:
                            self.result.login_host = self.result.login_note = ""
                            return
        except TimeoutError as exc:
            if kind == "captcha":
                self.result.waiting_for = "captcha"
            raise HarnessBlocked("Owner hand-off timed out") from exc

    async def page_baseline(self, action):
        """What the page shows before an advance click, by JobPilot or by the owner."""
        watch = await watch_step(self.page, action)
        return watch, {
            frame: (frame.url, await verification.page_text(frame)) for frame in self.page.frames
        }

    async def advanced(self, watch):
        """Whether a clicked advance control led anywhere within the allowed time."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + _ADVANCE_WAIT_S
        while True:
            self.check_limits()
            try:
                if await step_changed(self.page, watch):
                    return True
            except PlaywrightError:
                if self.page.is_closed():
                    raise
            if loop.time() >= deadline:
                return False
            await asyncio.sleep(_ADVANCE_POLL_S)

    async def before_press(self, texts=None, place=None, proven=False):
        """The page before a press that may send, so that a later page can settle the doubt."""
        if texts is None:
            texts = {frame: (frame.url, await verification.page_text(frame))
                     for frame in self.page.frames}
        return _Press(texts, await field_keys(self.page), place, proven)

    async def sent_by_upload(self):
        """Mark the run when the page thanks, or drops the whole form, after a file went in.

        A script can send the form with the file and leaves no submit event behind.
        """
        before = self.before_upload
        if before is None or self.in_doubt():
            return
        fields = {key for key in before.fields if json.loads(key)[0] != "file"}
        sent = bool(fields) and not fields & await field_keys(self.page)
        for frame in self.page.frames:
            _, old = before.texts.get(frame, ("", ""))
            text = await verification.page_text(frame) or ""
            sent |= any(
                len(line) <= 120 and line not in (old or "") and _FINISHED.search(line)
                and (_APPLICATION.search(line) or not re.search(r"\bcv\b|résumé|resume|lebenslauf|"
                                                                r"files?\b|fichier|datei", line, re.I))
                and not any(name in line for name in self.attached_names.values())
                for line in text.splitlines())
        if sent:
            self.result.maybe_sent = True
            self.press, self.before_upload = before, None

    async def settle_press(self, snap):
        """Drop the doubt when the page shows that the last press sent nothing.

        A moved step bar alone may be the recruitment process, and a new field alone may be on
        a thank-you page. After a step two signs are needed: the bar and a new field, or, when
        the bar had proved the button harmless, a button that sends and one of the two. A button
        that names the application is such a sign too: nobody sends it twice.
        """
        press = self.press
        if press is None or self.account is not None:
            return
        for frame in self.page.frames:
            url, text = press.texts.get(frame, (snap["url"], None))
            check = await verification.verify_page(frame, before_url=url, before_text=text)
            if check.outcome == "confirmed":
                self.press = None
                return
            if any(len(line) <= 120 and line not in (text or "") and _FINISHED.search(line)
                   for line in (await verification.page_text(frame) or "").splitlines()):
                return
        more = bool(await field_keys(self.page) - press.fields)
        if press.place is None:
            settled = more or bool(press.link_from) and (
                self.page.url.split("#")[0] != press.link_from.split("#")[0])
        else:
            places = [await step_place(frame) for frame in self.page.frames]
            moved = any(moved_on(press.place, place) for place in places)
            sends = [a["label"] for a in snap["actions"] if a["kind"] == "click"
                     and self.sends(a) and not _SURVEY.search(a["label"])]
            # On a last step without a button that sends, there is nothing left to send.
            settled = (sends or not any(place.last() for place in places)) and more + moved + bool(
                sends and (press.proven or any(map(_APPLICATION.search, sends)))) >= 2
        if settled:
            self.press = None
            self.result.clicked_submit = self.result.maybe_sent = False

    def own_fields(self):
        """The fields of the application form that the last ready check still found."""
        answered = {*self.read_back, *self.attached, *self.answer_nodes.values(), *(
            _identity(snap, action) for snap, action, _ in self.questions.values())}
        own = [a for identity, (_, a, _) in self.ready_fields.items() if identity in answered]
        if len(own) == 1 and re.search(r"mail|newsletter", _name(own[0]), re.I):
            return []  # The newsletter of a thank-you page.
        return own

    async def empty_required(self, snap):
        """Whether a required field of this step, which JobPilot could fill, is still empty."""
        for action in snap["actions"]:
            if action.get("required") and action.get("node") is not None and (
                self.question_key(snap, action) not in self.questions
            ) and (action["kind"] in {"fill", "select"} or action.get("role") == "radio") and (
                action.get("role") != "combobox" and "expanded" not in action
            ) and await self.unanswered(snap, action):
                return True
        return False

    async def gaps(self, snap) -> list:
        """The required fields of this step that are empty, also those out of view.

        A field that is left to the owner is not among them: its question keeps the step. A
        field that the page refused counts until it holds something else. On the own form of a
        job site that was read live, the older look at the visible part decides.
        """
        if self.account is not None:
            return []
        if site_policy.dialog_form(self.page.url):
            return [None] if await self.empty_required(snap) else []
        found, keys = [], set()
        for action in [*snap["actions"], *snap.get("beyond", ())]:
            if action.get("node") is None or not (
                action["kind"] in {"fill", "select", "unlisted"}
                or action.get("role") in _CHOICE_ROLES | {"combobox"}
                or action.get("role") == "button" and "nearby" in action
            ):
                continue
            identity = _identity(snap, action)
            if not action.get("required") and identity not in self.refused:
                continue
            key = self.question_key(snap, action)
            if key in keys or key in self.questions or control_key(snap, action) in self.skipped:
                continue
            keys.add(key)
            if await self.is_empty(snap, action) or identity in self.refused and (
                    self.refused[identity] == await self.held_value(identity)):
                found.append((identity, action))
        return found

    async def is_empty(self, snap, action) -> bool:
        """Whether a field shows no answer, judged by the page and not by who gave it."""
        if action["kind"] == "unlisted":
            return True
        value = action.get("current_value", action.get("value")) or ""
        if action["kind"] == "select" and _PLACEHOLDER.search(value):
            return True
        if not await self.unanswered(snap, action):
            return False
        if action.get("role") != "combobox" and "expanded" not in action or (
                action["kind"] == "select" or action.get("picker")):
            return True
        if action.get("role") not in _CHOICE_ROLES and value and not _PLACEHOLDER.search(value):
            return False  # A drawn list shows its choice as its own words.
        frame, _, node = _identity(snap, action)
        if await frame.evaluate(
                f"node => ({_LIST_VALUE})(window.__jobpilotHarness.nodes.get(node))", node):
            return False
        index, _ = self.answers.get(self.question_key(snap, action), (None, None))
        return index is None or not await frame.evaluate(
            f"([node,value]) => ({_OPTION_SHOWN})(window.__jobpilotHarness.nodes.get(node),value)",
            [node, self.result.answers_used[index]["value"]])

    async def held_value(self, identity):
        """What a field holds now, in a form that can be compared; None when it is gone."""
        frame, document, node = identity
        try:
            return await frame.evaluate("""([document,node]) => {
                const c=window.__jobpilotHarness, e=c?.nodes.get(node);
                if (performance.timeOrigin!==document || !e?.isConnected) return null;
                const set=e.type==='radio' && e.name ? [...e.getRootNode().querySelectorAll(
                    'input[type=radio]')].filter(r=>r.name===e.name && r.form===e.form) : [e];
                return JSON.stringify([c.picker?.(e)?.chosen ?? null, set.map(r=>[r.checked===true,
                    r.getAttribute('aria-checked'), r.getAttribute('aria-pressed')]),
                    ['radio','checkbox'].includes(e.type) ? '' : e.value ?? '',
                    'value' in e && e.value ? '' : e.innerText || '']);
            }""", [document, node])
        except PlaywrightError:
            return None

    async def show_field(self, identity) -> bool:
        """Bring a field into view and let the model work on it again."""
        self.excluded.discard(identity)
        self.skipped_clicks.discard(identity)
        frame, document, node = identity
        try:
            return await frame.evaluate("""([document,node]) => {
                const e=window.__jobpilotHarness?.nodes.get(node);
                if (performance.timeOrigin!==document || !e?.isConnected) return false;
                window.__jobpilotHarness.anchor(e)
                    .scrollIntoView({block:'center',behavior:'instant'});
                return true;
            }""", [document, node])
        except PlaywrightError:
            return False

    async def reveal(self, snap, gaps) -> bool:
        """Before a step is left: bring an empty required field into view, once for a field.

        Live 2026-12-30: "Next" was pressed with a required field below the visible part. The
        next look lists the field, and it is answered, or becomes a question for the owner.
        """
        beyond = {_identity(snap, a) for a in snap.get("beyond", ())}
        for gap in gaps:
            if gap is None or gap[0] not in beyond or gap[0] in self.revealed:
                continue
            identity, action = gap
            self.revealed.add(identity)
            if not await self.show_field(identity):
                continue
            self.going_on, self.paused_step = False, -1
            self.history.append(dict(kind="check", skipped=True, page_changed=None,
                                     action=f"Not finished. still empty: {_name(action)}"))
            await self.note("check", _name(action), "a required field out of view is empty")
            return True
        return False

    async def marks(self) -> set | None:
        """The fields that the page marks as wrong now; None when a frame cannot be read."""
        found = set()
        try:
            for frame in self.page.frames:
                document, nodes = await frame.evaluate(
                    "() => [performance.timeOrigin, "
                    "(window.__jobpilotHarness?.refusedFields?.() || []).map(f => f.node)]")
                found |= {(frame, document, node) for node in nodes}
        except PlaywrightError:
            return None
        return found

    async def refused_step(self, snap, action, before, marked) -> list:
        """The fields that the page marks as wrong on a step that is surely not the last one.

        Then a press of its button sent nothing: the page says what is wrong, on the same
        step, and its step bar still shows that another step follows. Empty in any doubt.
        *before*: the address and text of each frame before the press. *marked*: the fields
        that were marked before it. A mark that stood there already says nothing about this
        press, so one of them must be new.
        """
        if not self.chain or self.account is not None or marked is None or (
                site_policy.dialog_form(self.page.url)):
            return []
        try:
            if await self.left_page(snap, action):
                return []
            frame = snap["_frame_refs"][action["frame"]]
            place = await step_place(frame, action["node"])
            if place.last() or not another_step_follows(await step_evidence(self.page, action)):
                return []
            found = []
            for index, current in enumerate(snap["_frame_refs"]):
                if current not in self.page.frames:
                    return []
                url, text = before.get(current, (current.url, None))
                check = await verification.verify_page(
                    current, before_url=url, before_text=text)
                if check.outcome == "confirmed":
                    return []
                state = snap["frames"][index]
                if state is None or not await _on_show(current):
                    continue
                found += [((current, state["page_key"][0], item["node"]), item)
                          for item in await current.evaluate(
                              "() => window.__jobpilotHarness?.refusedFields?.() || []")]
            return found if any(identity not in marked for identity, _ in found) else []
        except PlaywrightError:
            return []  # The page is changing: nobody can say that it refused the step.

    async def give_back(self, refused) -> bool:
        """Let the model answer once more what the page refused; False when nothing is left."""
        if self.corrected:
            return False
        left = {}
        for key, (seen, asked, entry) in self.questions.items():
            left[key] = left[_identity(seen, asked)] = entry
        mine = [(identity, item) for identity, item in refused if identity not in left]
        if not mine:
            return False
        for identity, _ in refused:
            if identity in left:  # The page wants an answer: the step waits for the owner's.
                left[identity]["required"] = True
        self.corrected = True
        for identity, _ in mine:
            self.excluded.discard(identity)
            self.skipped_clicks.discard(identity)
            self.searched.discard(identity)
            self.refused[identity] = await self.held_value(identity)
        self.history.append(dict(
            kind="check", skipped=True, page_changed=None,
            action="The page did not go on. Wrong or empty: " + "; ".join(
                f"{item['name']}{': ' + item['error'] if item['error'] else ''}"
                for _, item in mine)[:600]))
        await self.note("check", ", ".join(item["name"] for _, item in mine),
                        "the page refused the step for these fields")
        await self.show_field(mine[0][0])
        self.paused_step = -1
        return True

    async def leave_refused(self, refused) -> str:
        """Each refused field becomes a question for the owner, with the words of the page."""
        self.blocking = []
        for identity, item in refused:
            await self.show_field(identity)
            snap = await self.observation()
            action = next((a for a in snap["actions"] if a.get("node") is not None
                           and _identity(snap, a) == identity), None)
            entry = None
            if action is not None:
                await self.leave_question(snap, action)
                entry = self.questions.get(self.question_key(snap, action), (None,) * 3)[2]
            if entry is None:
                entry = dict(question=item["name"], options=[], kind="fact", required=True,
                             settled=False)
                self.result.open_questions.append(entry)
                _append_once(self.result.needs_you, item["name"])
            entry["settled"] = False
            if item["error"]:
                entry.setdefault("note", item["error"])
            _append_once(self.blocking, entry)
        return "the page refuses this step: " + "; ".join(
            f'"{item["name"]}"' + (f" ({item['error']})" if item["error"] else "")
            for _, item in refused)[:400]

    async def owner_advance(self, snap, action, baseline=None, again=False):
        """Wait for the owner's press: "confirmed", "changed", or anything else at the limit.

        A press can send the application without any visible change, so the evidence stays
        set in every case: the runner must never fill the same form again.
        """
        doubted = self.in_doubt()
        self.before_upload = None
        self.result.clicked_submit = True
        self.result.report = None  # Of an earlier check.
        self.entered = None
        self.idle, self.mark, self.acted = 0, None, False  # The owner's turn is no idle step.
        if baseline is not None:
            self.result.press_why = "JobPilot pressed it and the step did not move on"
        await self.note("owner", _target(action), "waiting for the owner's press" + (
            f": {self.result.press_why}" if self.result.press_why else ""))
        identity = _identity(snap, action)
        with self.owner_time():
            initialized = False

            async def poll():
                self.check_limits()
                if self.page.is_closed():
                    raise HarnessBlocked("Application tab closed during owner advance")
                for frame in self.page.frames:
                    url, text = before.get(frame, (watch[0], None))
                    check = await verification.verify_page(frame, before_url=url, before_text=text)
                    if check.outcome == "confirmed":
                        return "confirmed"
                try:
                    return "changed" if await step_changed(self.page, watch) else "unchanged"
                except PlaywrightError:
                    if self.page.is_closed():
                        raise HarnessBlocked("Application tab closed during owner advance")
                    return "unreadable"

            async def last_read():
                try:
                    async with asyncio.timeout(_LAST_READ_S):
                        outcome = await poll()
                        if outcome == "unchanged":
                            # JobPilot's own press counts too: it may have sent the form.
                            self.result.owner_pressed = (
                                baseline is not None or await self.was_pressed())
                            current = await self.observation()
                            self.result.submit_action = next(
                                (a for a in current["actions"] if a["kind"] == "click"
                                 and _identity(current, a) == identity), action,
                            )
                        if outcome == "changed":
                            for question in self.blocking:
                                question["settled"] = True
                        return outcome
                except TimeoutError:
                    return "unreadable"

            try:
                async with asyncio.timeout(self.handoff_s or HANDOFF_TIMEOUT_S) as timeout:
                    watch, before = baseline or await self.page_baseline(action)
                    initialized = True
                    if not doubted:
                        self.press = await self.before_press(before, watch[2])
                    await self.watch_press(action)
                    async with self.phone_link("press") as phone:
                        if phone is not None:
                            timeout.reschedule(
                                asyncio.get_running_loop().time() + self.owner_wait_s(phone))
                        if self.notify is not None:
                            label = self.account_flow.clean(action["label"])
                            host = self.account_flow.clean(site_host(self.page.url))
                            await self.notify(
                                "advance",
                                f'JobPilot pressed "{label}" on {host} and the page did not '
                                "react. Look at the open tab before you press it again"
                                if baseline else
                                f'JobPilot pressed "{label}" on {host} and the step did not '
                                "change. Look at the open tab before you press it again; "
                                "JobPilot continues after it" if again else
                                ("Answer the open questions, then press" if self.blocking
                                 else "Press")
                                + f' "{label}" on {host} in the open tab; '
                                'JobPilot continues after it',
                            )
                        done = False
                        while True:
                            # While the owner is in the tab from the phone, nothing is read.
                            if done or phone is None or not (phone.opened and phone.live):
                                outcome = await poll()
                                if outcome in {"confirmed", "changed"}:
                                    if outcome == "changed":
                                        self.paused_step = -1
                                        self.advance_pause = True
                                        self.pass_step()
                                        for question in self.blocking:
                                            question["settled"] = True
                                    return outcome
                                if done:  # Done, and the step is the same: as at the limit.
                                    return await last_read()
                            done = await self.owner_pause(phone)
            except TimeoutError:
                if not timeout.expired():
                    raise
                if not initialized:
                    return "unreadable"
                return await last_read()

    async def watch_press(self, action):
        """Note a press of this button (or a form sent), for a page that shows no reaction."""
        for frame in self.page.frames:
            try:
                await frame.evaluate("""labels => {
                    window.__jobpilotPressed = false;
                    const clean = t => String(t||'').replace(/\\s+/g,' ').trim();
                    addEventListener('submit', () => { window.__jobpilotPressed = true; }, true);
                    addEventListener('click', event => {
                        const e = event.composedPath().find(x => x.matches &&
                            x.matches('button,a,input,[role="button"]'));
                        if (e && labels.includes(clean(e.innerText || e.value || e.ariaLabel)))
                            window.__jobpilotPressed = true;
                    }, true);
                }""", [action["label"], action["full_label"]])
            except PlaywrightError:
                continue

    def pass_step(self):
        """The values given so far are behind us; their fields may be gone."""
        self.passed.update(self.read_back)
        self.corrected = False
        self.refused.clear()
        self.result.passed = list(self.result.typed)

    async def was_pressed(self):
        for frame in self.page.frames:
            try:
                if await frame.evaluate("window.__jobpilotPressed === true"):
                    return True
            except PlaywrightError:
                return True  # Unreadable: nobody can say that it was not pressed.
        return False

    async def left_page(self, snap, action):
        if self.page.url != snap["url"]:
            return True
        frame = snap["_frame_refs"][action["frame"]]
        document = snap["frames"][action["frame"]]["page_key"][0]
        try:
            return await frame.evaluate("performance.timeOrigin") != document
        except PlaywrightError:
            return True

    def form_context(self, snap, decision=None):
        """Whether this is an application form; without a decision, by its fields alone."""
        return bool(
            (decision and decision.page_kind == "application_form" and decision.page_kind_p >= 0.5)
            or self.result.typed
            or self.result.uploads
            or self.chose_field
            or snap["uploads"]
            or any(
                a["kind"] in {"fill", "select"}
                or (a["kind"] == "click" and a.get("role") in _CHOICE_ROLES)
                for a in snap["actions"]
            )
        )

    async def form_complete(self, snap):
        if snap.get("covered"):
            return False
        if self.chain:
            for action in snap["actions"]:
                if action.get("node") is None:
                    continue
                key = self.question_key(snap, action)
                if (control_key(snap, action) in self.skipped or key in self.questions
                    or key in self.answers):
                    continue
                if action["kind"] == "fill":
                    if _identity(snap, action) not in self.excluded and not action.get("value"):
                        return False
                elif action.get("required") and (
                    action["kind"] == "select" or action.get("role") == "radio"
                ) and not action.get("prefilled") and await self.unanswered(snap, action):
                    return False
            return not await self.pending_uploads(snap)
        return not any(
            a["kind"] == "fill" and _identity(snap, a) not in self.excluded for a in snap["actions"]
        ) and not await self.pending_uploads(snap)

    async def scroll_for_more(self, snap) -> bool:
        """Only on-screen fields are observed, so a form is never complete while it can scroll.

        Live Greenhouse: the model chose DONE with the screening questions still below the fold.
        """
        if self.completion_scrolls >= MAX_COMPLETION_SCROLLS:
            return False
        scroll = next(
            (
                a
                for a in snap["actions"]
                # Rank 2 is a list of buttons outside any form: it cannot hide a missing field.
                if a["kind"] == "scroll" and a.get("delta", 0) > 0 and a.get("rank", 0) < 2
            ),
            None,
        )
        if scroll is None:
            return False
        if await act(self.page, snap, scroll) is False:
            return False
        self.paused_step = -1
        self.completion_scrolls += 1
        await self.note("scroll", "Scroll down", "looked for more of the form", changed=True)
        return True

    def advances(self, action):
        return self.account is None and not refuses_tracking(action) and (
            any(ADVANCE_PATTERN.fullmatch(label) for label in _click_labels(action))
            or action.get("role") not in _CHOICE_ROLES | {"option", "menuitemradio", "combobox"}
            and _matches(action, _ADVANCE_WORD)
        )

    def may_send_profile(self, action):
        """On a page without fields, "Apply" may open a form or send a stored profile at once.

        Only a plain link to another page is known to open something.
        """
        if self.account is not None or about_cookies(action) or self.advances(action):
            return False
        if _matches(action, SUBMIT_PATTERN) and _matches(action, _STORED_PROFILE):
            return True
        if self.chain is None:
            # The older decision path opens forms with such buttons; it ends as "needs
            # verification" when no form follows.
            return bool(action.get("submit_type"))
        # No list of words for "send my profile" is complete, so every other button is the
        # owner's. Closing a box is harmless.
        return not (action.get("opens_page") or not action.get("submits") and all(
            _CLOSE.fullmatch(label) for label in _click_labels(action) if label))

    def text_around(self, snap, index):
        """The text of a frame and of the pages it stands in."""
        texts, frame = [], snap["_frame_refs"][index]
        while frame is not None:
            state = snap["frames"][snap["_frame_refs"].index(frame)] if (
                frame in snap["_frame_refs"]) else None
            texts.append((state or {}).get("text", ""))
            frame = frame.parent_frame
        return "\n".join(texts)

    def opens_form(self, action):
        """A link of a posting that says "Postuler" opens the form, as "Apply" does."""
        return bool(self.chain and self.account is None and action.get("opens_page")
                    and _matches(action, _APPLY))

    async def follow_link(self, snap, action):
        """Open the form by the address of an "Apply" link that the owner would have to press.

        On a page without fields, "Apply" is pressed only when it is a plain link: a script on
        the press could send a stored profile. Seen live 2026-12-29: on the job page of a large
        applicant system that control is a link to the form's page, and the page's framework
        puts a script on every link. Its address is opened instead, in the same tab: that is
        what a plain link does, and no script of the page runs. Once for an address.
        """
        address = action.get("link_to")
        if not (
            self.chain and self.account is None and address and address not in self.followed
            and not action.get("submit_type") and not self.form_context(snap)
            and _matches(action, _APPLY) and not _matches(action, _STORED_PROFILE)
            and not about_cookies(action)
        ):
            return False
        self.followed.add(address)
        await self.require_fresh(snap, action)
        self.check_limits()
        self.arrival_host = site_host(self.page.url)
        try:
            await self.page.goto(address, wait_until="domcontentloaded")
        except PlaywrightError:
            return False  # The owner's press, as before.
        await self.stop_if_sent()
        self.result.steps += 1
        self.history.append({"action": action["label"], "kind": "click", "page_changed": True})
        await self.note("entry", action["label"], "opened by the address of the link",
                        changed=True)
        return True

    async def press_entry(self, snap, action):
        """Press the "Apply" button of a job page while the browser lets nothing out.

        Such a button mostly opens the form, and it could send a stored profile (live
        2027-01-01: two employer pages waited for the owner at a button that only opened the
        form). Nobody can tell by its name, so the press is made harmless: until fields are
        there, every request that is not a plain read is refused, also of a tab that the press
        opens. What was refused stays refused while the form is filled in, so that a page that
        tries again sends nothing either. Once for a button of a page, and never on a site where
        the applicant has an account.
        """
        entry = (self.page.url, action.get("full_label", ""))
        if entry in self.entries:
            self.held("JobPilot pressed it with sending cut off, and no form came")
            return False
        if not (
            self.chain and self.account is None and action.get("role") in {"button", "link"}
            # One field is a newsletter or a sign-in, not the form.
            and not (self.result.typed or self.result.uploads or self.chose_field)
            and not snap["uploads"] and self.fields_of(snap) <= 1
            and _matches(action, _APPLY) and not _matches(action, _STORED_PROFILE)
            and not about_cookies(action) and not self.in_doubt()
            and self.page.url.startswith(("http://", "https://"))
            and site_policy.site_of(self.page.url) in {"known_system", "other"}
        ):
            return False
        registry = self.account_flow.registry
        if await registry.find_account(registry.site_key(self.page.url)) is not None:
            return False
        with suppress(PlaywrightError):
            # A service worker sends by itself: the guard would not see all of it.
            if await self.page.evaluate("async () => !!(await navigator.serviceWorker"
                                        "?.getRegistrations())?.length"):
                return False
        await self.require_fresh(snap, action)
        self.check_limits()
        self.entries.add(entry)
        before, context = self.fields_of(snap), self.page.context
        others = [tab for tab in context.pages if tab is not self.page]
        cut, opening, connected = set(), True, []

        async def reads_only(route):
            request = route.request
            key = request.url, request.post_data_buffer
            try:
                foreign = request.frame.page in others
            except PlaywrightError:
                foreign = False  # The first request of a new tab has no frame yet.
            if foreign or request.method in {"GET", "HEAD", "OPTIONS"} or not (
                    opening or key in cut):
                await route.fallback()
                return
            cut.add(key)
            # Any other reason puts an error page in the place of the job page.
            await route.abort("aborted")

        def connects(socket):
            connected.append(socket.url)

        self.arrival_host = site_host(self.page.url)
        await context.route("**/*", reads_only)
        self.guards.append(reads_only)
        self.page.on("websocket", connects)
        opened = False
        try:
            self.pressed_when = time.monotonic()
            self.result.clicked += 1
            await act(self.page, snap, action)
            for _ in range(_ENTRY_LOOKS):
                await asyncio.sleep(_ENTRY_WAIT_S)
                if len(context.pages) > len(others) + 1:
                    await self.one_tab()
                with suppress(PlaywrightError, StalePage):  # The page is changing now.
                    if self.fields_of(await observe(self.page, lists=False)) > before:
                        opened = True
                        break
            if not opened and cut:
                # The page may thank for what never left: it is shown as it was.
                with suppress(PlaywrightError):
                    await self.page.reload(wait_until="domcontentloaded")
        except StalePage:
            self.entries.discard(entry)  # Nothing was pressed.
            raise
        except BaseException:
            self.result.maybe_sent = True
            raise
        finally:
            opening = False
            self.page.remove_listener("websocket", connects)
        if not opened:
            await self.lift_guards()  # The next press is the owner's.
        # A connection that is no request can carry anything.
        self.result.maybe_sent = self.result.maybe_sent or bool(connected)
        if site_host(self.page.url) == self.arrival_host:
            self.arrival_host = None
        self.result.steps += 1
        self.history.append({"action": action["label"], "kind": "click", "page_changed": opened})
        await self.note("entry", action["label"], "opened the form, with sending cut off"
                        if opened else "opened no form, with sending cut off", changed=opened)
        return True

    async def lift_guards(self):
        for guard in self.guards:
            with suppress(PlaywrightError):
                await self.page.context.unroute("**/*", guard)
        self.guards.clear()

    @staticmethod
    def fields_of(snap):
        return len(snap["uploads"]) + len({
            (a["frame"], a["node"]) for a in snap["actions"] if a["kind"] in {"fill", "select"}})

    def held(self, why):
        """The press is the owner's, and the trace and the owner are told why."""
        self.result.press_why = why
        return "submit_point"

    async def click_stop(self, snap, decision):
        action = decision.action
        self.result.press_why = ""
        label = action["full_label"].strip()
        if self.account is not None:
            # Check both the accessible name and the full visible text. Labels with
            # application verbs cannot borrow an account control's allowed name.
            labels = [label for label in _click_labels(action) if label]
            if any(OPT_IN_WORDS.search(label) for label in labels):
                return "skip"
            if action.get("role") in {"checkbox", "switch"} and action.get("checked") == "true":
                return "skip"
            if labels and all(
                SIGNIN_WORDS.fullmatch(s) or SIGNUP_WORDS.fullmatch(s) for s in labels
            ):
                return None
            # Verification verbs are safe only with one code input on the whole page.
            if self.account.code_only and labels and all(
                VERIFY_WORDS.fullmatch(s) for s in labels
            ):
                return None
        elif sends_by_assent(action):
            return self.held("pressing it agrees to something")
        elif refuses_tracking(action):
            return None
        if (about_cookies(action) and not action.get('submits')
            and not _matches(action, SUBMIT_PATTERN) and _COOKIE_ACCEPT.search(label)):
            return None  # "Accept and continue" of a banner moves no form on.
        on_form = self.form_context(snap, decision)
        identity = _identity(snap, action)
        if self.chain and self.account is None and not on_form and not action.get("submits") and (
            _READ_MORE.fullmatch(label)
        ):
            # It unfolds a part of the page, and the form may stand in that part. Each such
            # control is pressed once, and a few of them at most: a posting has many.
            # "Learn more" and "View all" lead to another page: only a button that unfolds.
            if (not _UNFOLDS.fullmatch(label) or action.get("role") == "link"
                    or action.get("opens_page") or identity in self.unfolded
                    or len(self.unfolded) >= MAX_UNFOLDS):
                return "skip"
            self.unfolded.add(identity)
            return None
        strict = _matches(action, _STRICT_SUBMIT) and (on_form or not self.opens_form(action))
        if on_form and not _advance_only(action):
            # Broad application verbs cannot hide behind an additional strict word
            # ("Apply and confirm"). Strict-only field names use the identity below.
            if any(
                not _STRICT_SUBMIT.fullmatch(match.group())
                for label in _click_labels(action)
                for match in SUBMIT_PATTERN.finditer(label)
            ):
                return self.held("it sends the form") if strict else "ready"
        # Open-field actions share their node with a fill action. Check these
        # before strict words: opening "Confirm email" does not submit a form.
        if any(a["kind"] == "fill" and _identity(snap, a) == identity for a in snap["actions"]):
            if self.account is None and action.get("submits"):
                return "skip"  # Leaving the field again could send the form.
            if self.chain and action.get("role") == "combobox" and not action.get("submits"):
                return None
            return "skip" if identity in self.excluded or action.get("value") else None
        if strict:
            return self.held("it sends the form")
        role = action.get("role")
        advance = any(ADVANCE_PATTERN.fullmatch(label) for label in _click_labels(action))
        if (
            # A page without a field may be the last step of a form filled earlier.
            self.account is None and (advance or not on_form and self.advances(action))
            and not another_step_follows(await step_evidence(self.page, action))
        ):
            return self.held("the page shows no step after it")
        if self.account is None and (advance or self.advances(action)) and declares_by_pressing(
            action, self.text_around(snap, action["frame"])
        ):
            # The agreement is the owner's: he presses, JobPilot goes on.
            return self.held("pressing it agrees to something")
        if not on_form:
            if not self.may_send_profile(action):
                return None
            # "Share" or "All jobs" that only runs a script is not worth the owner's time.
            aside = self.chain and action.get("role") == "link" and not action.get("submits") and (
                not _matches(action, _INTEREST) and not _matches(action, _STORED_PROFILE))
            return "skip" if aside else self.held("it may send a stored profile")
        if self.chain and not action.get("submits") and not self.advances(action) and (
            "nearby" in action and "expanded" in action or _answers(action)
        ):
            return "skip" if self.given(snap, action) else None
        # A button without a type sends its form, whatever its label says. A cookie banner's
        # own form holds no fields.
        if (
            self.account is None and action.get("submits") and not self.advances(action)
            and not about_cookies(action)
        ):
            return "skip"
        if (
            self.account is None and _CONSENT.fullmatch(label) and not _CLOSE.fullmatch(label)
            and role not in _CHOICE_ROLES and not about_cookies(action)
        ):
            return "skip"
        if not label.strip() and action.get("role") == "button":
            return "skip"
        if action.get("role") in {"checkbox", "switch"} and identity in self.clicked_toggles:
            return "skip"
        if (
            _advance_only(action)
            or action.get("role") in _NON_SUBMIT_ROLES
            or _UPLOAD.search(label)
            or _CONSENT.fullmatch(label)
        ):
            # "Continue without cover letter" moves on too; an answer with such a word does not.
            if self.advances(action) and not another_step_follows(
                await step_evidence(self.page, action)
            ):
                return self.held("the page shows no step after it")
            return None
        if self.chain and self.account is None and _goes_on(action):
            # "Save and next", "Next: Experience".
            return None if another_step_follows(
                await step_evidence(self.page, action)) else self.held(
                    "the page shows no step after it")
        # Default-deny: an unknown control on a form is never clicked. While fields remain it
        # is skipped (live Greenhouse: "Enter manually" ended the run with half the form empty).
        return "skip"

    def shows_form(self, snap):
        return bool(snap["uploads"] or snap["covered"] or any(
            a["kind"] in {"fill", "select"} or a["kind"] == "click" and (
                a.get("role") in _CHOICE_ROLES or a.get("submits") or self.advances(a)
            ) for a in snap["actions"]
        ))

    async def finish(self, snap, decision, stop="ready", action=None, last=False):
        """The result for the owner, or None when the run goes on.

        *last*: the run made no progress, so a form that is not ready goes to the owner now,
        without another try at its open fields.
        """
        if self.chain and stop == "ready" and await self.next_button(snap) is not None and (
                not await self.gaps(snap)):
            self.going_on = True
            return None
        submit = action or self.submit_for_done(snap, decision)
        identity = _identity(snap, submit) if submit else None
        self.result.report = None
        report = await check_ready(self)
        current = await self.observation()
        if current['fingerprint'] != self.ready_snapshot['fingerprint']:
            raise StalePage('The page changed after the ready check')
        self.result.report = report
        self.result.ready_markers = markers(current)
        self.result.form_gone = not self.shows_form(current) or bool(
            self.chain and self.in_doubt() and not self.own_fields())
        self.result.submit_action = next((a for a in current['actions'] if a['kind'] == 'click'
                                         and _identity(current, a) == identity), None)
        if stop == "ready" and not self.result.form_gone and await self.solve_captcha(report):
            # Read again: the button that sends may have waited for the answer.
            return await self.finish(await self.observation(), decision, stop, action, last)
        if not last and await self.show_ticked_offer():
            return None
        problems = frozenset(self.problems)
        if (self.chain and not report.ready and problems and problems != self.last_problems
                and not last):
            self.last_problems = problems
            for identity in problems:
                self.excluded.discard(identity)
                self.skipped_clicks.discard(identity)
            frame, document, node = self.problems[0]
            await frame.evaluate("""([document,node]) => {
                if(performance.timeOrigin!==document) return;
                window.__jobpilotHarness?.nodes.get(node)?.scrollIntoView(
                    {block:'center',behavior:'instant'});
            }""", [document, node])
            named = [f"{word}: {', '.join(labels)}" for word, labels in (
                ("still empty", report.missing), ("not valid", report.invalid),
                ("changed after filling", report.not_read_back)) if labels]
            self.history.append(dict(kind='check', action='Not finished. ' + '; '.join(named),
                                     skipped=True, page_changed=None))
            await self.note("check", "Ready check", "not finished: " + ", ".join(
                f"{len(labels)} {word}" for word, labels in (
                    ("still empty", report.missing), ("not valid", report.invalid),
                    ("changed after filling", report.not_read_back)) if labels))
            return None
        self.result.stop = ('needs_owner'
                            if self.chain and not report.ready and stop == 'ready' else stop)
        await self.note("check", "Ready check", "ready" if report.ready else "not ready")
        return self.result

    def submit_for_done(self, snap, decision):
        chosen = decision.submit_action
        # submit_target always names some click; trust it only for a submitting control.
        if (
            chosen is not None
            and decision.submit_p >= 0.3
            and (chosen.get("submits") or _matches(chosen, SUBMIT_PATTERN))
        ):
            return chosen
        candidates = [
            action
            for action in snap["actions"]
            if action["kind"] == "click"
            and action.get("submits")
            and _matches(action, SUBMIT_PATTERN)
            and not _advance_only(action)
        ]
        return candidates[0] if len(candidates) == 1 else None

    async def written_text(self, snap, action, *, file=False):
        """The text for a field, or with *file* the longer text of a letter sent as a file."""
        if self.writer is None:
            return ""
        frame_text = self.account_flow.clean(snap["frames"][action["frame"]]["text"])
        label = self.account_flow.clean(action["label"])
        start = max(0, frame_text.find(label) - 500)
        started, failed = time.monotonic(), self.writer_failed_seconds()
        field_data = (
            {
                "label": label,
                "page_text": frame_text[start : start + 1500],
                "page_title": self.account_flow.clean(snap["title"]),
                "goal": self.goal,
                "job_id": self.job_id,
                "profile": {key: value for key, (_, value) in self.slots.items() if value},
                **({"file": True} if file else {}),
            }
        )
        with self.off_clock():
            value = await self.writer(field_data)
        self.charge(time.monotonic() - started - (self.writer_failed_seconds() - failed))
        model = getattr(self.writer, "model", "")
        self.text_model = model if isinstance(model, str) else ""
        # A letter file is not cut here: one that is too long gives no file.
        value = (value or "").strip()
        value = value if file else value[:1200]
        return value

    async def shown(self, snap, action):
        """What a field holds now; None when it is gone."""
        try:
            return await snap["_frame_refs"][action["frame"]].evaluate(
                "node => { const e=window.__jobpilotHarness?.nodes.get(node); "
                "return e?.isConnected ? ('value' in e ? String(e.value) : e.innerText || '') "
                ": null; }", action["node"])
        except PlaywrightError:
            return None

    async def country_chosen(self, snap, action, number) -> bool:
        """Choose the country of a stored phone number in the list beside its field.

        Once for a field, and never on a sign-up page. The list is opened by code: for the
        model its button is an unknown control, and a click on it is skipped.
        """
        name, frame = _name(action), snap["_frame_refs"][action["frame"]]
        if self.account is not None or name in self.countries_chosen:
            return False
        self.countries_chosen.add(name)
        self.allow_input(frame)
        if not site_policy.dialog_form(self.page.url):
            await self.note_input(snap, action)  # A script behind the list can send the form.
        chosen, control = await choose_country(self.page, frame, action["node"], number)
        await self.stop_if_sent()
        if control is not None:
            # The list is JobPilot's from here on: no value of the site, nothing for the model.
            identity = frame, _identity(snap, action)[1], control
            self.site_values.pop(identity, None)
            self.excluded.add(identity)
            self.result.site_filled = list(dict.fromkeys(
                value for value, _ in self.site_values.values()))
        if chosen:
            await self.note("click", f"Country of {name}")
        return chosen

    async def recheck_phones(self, snap):
        """Before a step is left: each phone number still stands under the code of its country.

        The field loses the focus first, as it does when the button is pressed: a widget may
        set its country then, and a step that is gone cannot be read again.
        """
        fields = {_identity(snap, a): a for a in snap["actions"] if a["kind"] == "fill"}
        for identity, (kind, value, name) in list(self.read_back.items()):
            action = fields.get(identity)
            if kind != "fill" or not is_number(value):
                continue
            frame, document, node = identity
            if action is None:
                # Out of view: its country can stand in a field of its own that changed since.
                if identity in self.passed or site_policy.dialog_form(self.page.url) or (
                        frame not in self.page.frames):
                    continue
                shown = await frame.evaluate(
                    "([document,node]) => { const e=window.__jobpilotHarness?.nodes.get(node); "
                    "return performance.timeOrigin===document && e?.isConnected ? e.value ?? '' "
                    ": null; }", [document, node])
                if shown is not None and (wrong := await wrong_under(frame, node, value, shown)):
                    self.read_back.pop(identity)
                    self.why[name] = wrong
                    _append_once(self.result.interrupted, name)
                    self.to_check.append(
                        dict(question=check_this_field(name, wrong), settled=False))
                continue
            await frame.evaluate("() => { const e=document.activeElement; "
                                 "if (e?.matches('input,textarea')) e.blur(); }")
            await asyncio.sleep(0.1)
            shown = await self.shown(snap, action) or ""
            if wrong := await wrong_under(frame, node, value, shown):
                await self.check_field(snap, action, typed=value, note=wrong)

    async def check_field(self, snap, action, interrupted=None, typed=None, note=None):
        """The page changed or stopped what JobPilot typed here: the owner looks at this field.

        The open question keeps the question as the page asks it, with what was typed and
        what the page shows: its name alone would not tell the owner why it waits for him.
        *note* says it instead, when something else is wrong with the field.

        Nothing more is typed into it, the form is never reported ready, JobPilot does not
        press on from its step, and the other fields go on. The run stops when the page does
        this to several fields, or keeps something in front of the field after it took the
        focus. A sign-up form goes to the owner at once: a wrong value there opens a wrong account.
        """
        name = _name(action)
        if self.account is not None:
            raise AccountHandoff(
                (f'Check the field "{name}": {note}. Then' if note else
                 f'The page changed what JobPilot typed into the field "{name}". Check it and')
                + " complete sign-in in the open tab")
        identity = _identity(snap, action)
        self.result.typed.pop(f"{action['frame']}:{action['node']}", None)
        self.filled_fields.discard(self.answer_key(snap, action))
        self.read_back.pop(identity, None)  # The ready check does not hand it back to the model.
        self.excluded.add(identity)
        if self.chain:
            await self.leave_question(snap, action)
            entry = self.questions.get(self.question_key(snap, action), (None, None, None))[2]
            if entry is not None and (typed is not None or note) and "note" not in entry:
                entry["note"] = note or typed_and_shown(typed, await self.shown(snap, action))
        else:
            _append_once(self.result.needs_you, action["label"])
        if name in self.result.interrupted:
            return None, False  # The page drew the field again: it is the same field.
        self.result.interrupted.append(name)
        if note:
            self.why[name] = note
        self.to_check.append(dict(question=check_this_field(name, note), settled=False))
        if interrupted is not None:
            await self.stop_if_sent()
        if len(self.result.interrupted) >= MAX_INTERRUPTED_FIELDS:
            names = ", ".join(f'"{name}"' for name in self.result.interrupted)
            raise HarnessStuck(
                "The page changed or stopped what JobPilot typed into "
                f"{len(self.result.interrupted)} fields ({names}): check these fields")
        if interrupted is not None and interrupted.focus_taken and await kept_in_front(
                snap, action):
            raise HarnessBlocked(str(interrupted))
        return None, False  # The page did this, not the model: it is no step without effect.

    async def fill(self, snap, action, step=None):
        executed = False
        if step is not None:
            source = "written" if step.written else step.fact_id
            value = await self.written_text(snap, action) if step.written else next(
                f.value for f in self.facts if f.id == step.fact_id
            )
        else:
            criteria = {key: description for key, (description, _) in self.slots.items()}
            slot, p = await pick_slot(self.client, action, snap["title"], criteria)
            value = self.slots.get(slot, ("", ""))[1] if p >= 0.5 else ""
            source = slot
            if slot == "needs_written_answer" and p >= 0.5 and self.writer is not None:
                value = await self.written_text(snap, action)
                source = "written"
        await self.require_fresh(snap)
        if self.account is None and action.get("submits"):
            value = ""  # Typing here sends the form.
        if not value:
            if step is not None:
                await self.leave_question(snap, action)
            else:
                _append_once(self.result.needs_you, action["label"])
        elif self.account is None and _name(action) in self.result.interrupted:
            return await self.check_field(snap, action)  # Drawn again: still the owner's.
        elif step is not None and self.account is None and action.get("picker"):
            return await self.fill_list(snap, action, step, value)
        else:
            frame, text = snap["_frame_refs"][action["frame"]], value
            number = abroad(value)
            beside = await code_beside(frame, action["node"]) if is_number(value) else None
            if beside and number is None:
                # Nothing says that the number is one of the country that the page shows.
                return await self.check_field(snap, action, note=no_country(beside[0], value))
            if number is not None and beside and beside[1]:
                # The page shows a dialling code as text beside the field: the field goes on
                # after that code. Under another country's code the number would be another.
                if not fits(beside[0], number):
                    if await self.country_chosen(snap, action, number):
                        raise StalePage("The country of the phone number was chosen")
                    return await self.check_field(
                        snap, action, note=wrong_country(beside[0], value))
                text = national(number)
            if action.get("current_value", action.get("value", "")) != text:
                if await self.account_flow.detect(self.page) is None:
                    self.account_flow.application_started = True
                self.allow_input(frame)
                await self.note_input(snap, action)
                try:
                    await act(self.page, snap, action, text)
                except InputInterrupted as exc:
                    return await self.check_field(snap, action, exc, typed=value)
                executed = True
            if (typed := f"{action['frame']}:{action['node']}") in self.result.passed:
                self.result.passed.remove(typed)
            self.result.typed[typed] = {
                "label": action["label"],
                "value": value,
                "source": source,
                # Another page counts its fields from the start again.
                "document": _identity(snap, action)[1],
            }
            self.remember(snap, action, value)
            await self.stop_if_sent()
            if step is not None or is_number(value):
                accepted = await frame.evaluate(
                    "node => { const e=window.__jobpilotHarness?.nodes.get(node); "
                    "return e?.value || (e?.isContentEditable && e.innerText) || ''; }",
                    action["node"],
                )
                wrong = await wrong_under(frame, action["node"], value, accepted)
                if wrong:
                    # A widget may set its country a moment after the number went in.
                    await asyncio.sleep(0.3)
                    accepted = await self.shown(snap, action) or ""
                    wrong = await wrong_under(frame, action["node"], value, accepted)
                if wrong or step is not None and not self.kept(value, accepted):
                    return await self.check_field(snap, action, typed=value, note=wrong)
            if step is not None:
                await self.record_answer(snap, action, step, value)
            if source == "written":
                _append_once(self.result.written, action["label"])
        self.excluded.add(_identity(snap, action))
        return value or None, executed

    async def fill_list(self, snap, action, step, value):
        """Answer a field that searches a list: only an entry that the page shows as chosen counts.

        Code chooses the one entry that equals the stored value, and in the list of a phone's
        countries the one of the stored number. Otherwise the list stays open, and the next
        look offers its entries to the model. The second time the field goes to the owner.
        """
        identity = _identity(snap, action)
        frame, _, node = identity
        control = await picks.node_handle(frame, node)
        if control is None:
            raise StalePage("Target no longer exists. Observe again.")
        name = _name(action)
        self.excluded.add(identity)
        country = asks_country(name)
        shown = await picks.chosen(control)
        if country:
            stored = {fact.value.strip(): number for fact in self.facts if is_number(fact.value)
                      and (number := abroad(fact.value)) is not None}
            numbers = {(number.country_code, national(number)): (text, number)
                       for text, number in stored.items()}
            if len(numbers) != 1 or name in self.countries_chosen:
                await self.leave_question(snap, action)
                return None, False
            (text, number), = numbers.values()
            chosen = picks.country_of(number)(shown) == 0 and len(shown) == 1
            if not chosen:
                self.countries_chosen.add(name)
                await self.start_list(snap, action)
                chosen = await choose_in_box(self.page, frame, control, number)
                await self.stop_if_sent()
            if not chosen:
                beside = " ".join(await picks.chosen(control))
                code = next(iter(re.findall(r"\+ ?(\d{1,3})\b", beside)), UNCHOSEN)
                return await self.check_field(snap, action, note=wrong_country(code, text))
            # As for the list beside a number (`country_chosen`): it is no answer of its own.
            self.site_values.pop(identity, None)
            self.result.site_filled = list(dict.fromkeys(
                value for value, _ in self.site_values.values()))
            return value, True
        if len(shown) == 1 and picks.same(shown[0], value):
            self.chose_field = True
            await self.record_answer(snap, action, replace(step, operation="SELECT"), shown[0])
            return value, False
        fact = self.fact(step)
        if step.written or shown or identity in self.searched:
            # Another entry is chosen already, or the list was opened before without an answer.
            await self.leave_question(snap, action)
            return None, False
        self.searched.add(identity)
        await self.start_list(snap, action)
        # "Yes" needs a fact on the same subject: the model answers with the entry itself.
        alone = fact is not None and not yes_no(value) and not guesses_title(value, fact)
        try:
            got = await picks.pick(
                self.page, frame, control,
                picks.entry_of(value) if alone else lambda entries: None, text=value)
        except InputInterrupted as exc:
            return await self.check_field(snap, action, exc, typed=value)
        await self.stop_if_sent()
        if got.chosen:
            await picks.close(self.page, control)
            await self.record_answer(
                snap, action, replace(step, operation="SELECT"), got.chosen)
        elif not got.opened:
            await self.leave_question(snap, action)
            return None, False
        return value, True

    async def start_list(self, snap, action):
        """What precedes any input, for a list that code opens and answers by itself."""
        if await self.account_flow.detect(self.page) is None:
            self.account_flow.application_started = True
        self.allow_input(snap["_frame_refs"][action["frame"]])
        self.chose_field = True
        await self.note_input(snap, action)

    async def entry_taken(self, snap, action) -> str | None:
        """What a search box shows as chosen after a press on an entry of its list.

        "" when the entry only opened a further part of the list; None when neither happened.
        """
        control = await picks.node_handle(
            snap["_frame_refs"][action["frame"]], action["owner"])
        if control is None:
            return None
        if chosen := await picks.taken(control, _click_labels(action)):
            await picks.close(self.page, control)
            return chosen
        return "" if await picks.is_open(control) else None

    async def run(self):
        stale, unchanged = 0, 0
        previous = None
        last_decision = None
        while True:
            self.check_limits()
            try:
                await self.before_read()
                await self.stop_if_sent()  # Some scripts send a moment after the input.
                if self.result.uploads:
                    self.account_flow.application_started = True
                if await self.account_flow.detect(self.page) is not None:
                    for frame in await _writable_frames(self.page):
                        self.allow_input(frame)
                    await self.judge_account_page()
                self.account, terms, changed = await self.account_flow.prepare(self.page)
                self.result.login_host = (
                    self.account_flow.clean(site_host(self.page.url)) if self.account else ""
                )
                if not self.account:
                    self.result.login_note = ""
                for term in terms:
                    _append_once(self.result.chosen, term)
                    _append_once(self.result.account_terms, term)
                if changed:
                    self.result.steps += 1
                    stale, unchanged = 0, 0
                    previous = None
                    continue
                snap = await self.observation()
                await self.sent_by_upload()
                await self.settle_press(snap)
                if self.account is None:
                    await self.account_flow.observe_application(snap)
                # A site's job search box is never part of the application (live: FANUC's
                # "Rechercher par lieu" got the owner's city).
                self.excluded.update(
                    _identity(snap, a)
                    for a in snap["actions"]
                    if a["kind"] == "fill"
                    and (a.get("role") == "searchbox" and not a.get("picker")
                         or _SEARCH_FIELD.search(a.get("label", "")))
                )
                if previous is not None:
                    changed = snap["fingerprint"] != previous
                    self.history[-1]["page_changed"] = changed
                    if self.trace is not None:
                        self.trace.page_changed(changed)
                    if not changed and self.history[-1].get("click_id") is not None:
                        # An "Open <field>" click that changed nothing is not offered again (live
                        # OpenJev repeated "Open City" on a combobox that opens only on typing);
                        # other no-op clicks still count toward the stuck limit.
                        self.skipped_clicks.add(self.history[-1]["click_id"])
                    unchanged = (
                        unchanged + 1
                        if not changed
                        and (self.chain or self.history[-1]["kind"] != "wait")
                        and not self.history[-1].get("skipped")
                        else 0
                    )
                    previous = None
                    no_progress = unchanged
                    if self.chain and unchanged:
                        model = self.chain.model
                        self.chain.no_effect()
                        if self.chain.model != model:
                            unchanged = 0
                    if no_progress >= (2 if self.chain else 3):
                        if (
                            not self.account
                            and self.form_context(snap, last_decision)
                            and await self.form_complete(snap)
                        ):
                            if await self.scroll_for_more(snap):
                                unchanged = 0
                                continue
                            await self.require_fresh(snap)
                            finished = await self.finish(snap, last_decision)
                            if finished is not None:
                                return finished
                            stale = unchanged = 0
                            previous = None
                            continue
                        if unchanged >= 3:
                            raise HarnessStuck("Three unchanged steps made no progress")
                if await self.accept_required_terms(snap) or await self.untick_offers(snap):
                    stale = unchanged = 0
                    continue
                # Scrolling up and down changes what is on the screen, not the form: steps that
                # leave the page and the run as they were are counted apart from the screen.
                mark = await self.progress_mark(snap)
                if mark != self.mark:
                    self.mark, self.idle = mark, 0
                    if self.acted:  # A step of the model changed something: the halt is over.
                        self.result.no_progress, self.halted = 0, False
                elif self.acted:
                    self.idle += 1
                self.acted = False
                if self.account is not None:
                    self.idle = 0  # An account page has its own rules and its own limits.
                if self.chain and self.account is None and self.idle >= MAX_IDLE_STEPS:
                    self.idle = 0
                    await self.note("stop", "", f"{NO_PROGRESS}: {MAX_IDLE_STEPS} steps changed "
                                    "neither the page nor the form")
                    # The same halt twice, or a page that is no form: nothing more to try.
                    if self.result.no_progress or last_decision is None or (
                            not self.form_context(snap, last_decision)):
                        raise HarnessStuck(
                            f"No progress: {MAX_IDLE_STEPS} steps in a row changed nothing")
                    # From here code goes on as after DONE, without the model: it looks at the
                    # rest of the page and ends with the ready check. It presses nothing.
                    self.result.no_progress, self.halted = MAX_IDLE_STEPS, True
                if self.account_flow.google_failed:
                    for candidate in snap["actions"]:
                        if candidate["kind"] == "click" and await google_click(snap, candidate):
                            self.skipped_clicks.add(_identity(snap, candidate))
                if self.chain and self.account is None and snap["uploads"]:
                    if await self.upload_documents(snap):
                        snap = await self.observation()
                        stale = unchanged = 0
                # Two documents, and a pass may only bring a hidden button into view.
                for _ in range(4):
                    if not (self.chain and self.account is None
                            and await self.upload_by_button(snap)):
                        break
                    snap = await self.observation()
                    stale = unchanged = 0
                offered, image = self.offered(snap), None
                if self.chain and not self.going_on:
                    snap, offered, image = await self.picture(snap)
                decision_goal = self.goal
                if self.account:
                    mode = "sign in" if self.account_flow.mode == "signin" else "sign up"
                    decision_goal = (
                        f"Complete this isolated account form to {mode}. "
                        "Password and verification inputs are handled by code. Fill the other "
                        "profile fields, then click the sign-in, create-account or verify-code "
                        "control. Leave marketing, newsletter and job alert opt-ins unticked. "
                        "After leaving this account form, resume the application goal: " + self.goal
                    )
                step = None
                if (self.going_on or self.halted) and self.account is None and (
                        last_decision is not None):
                    decision = replace(last_decision, operation="DONE", action=None)
                elif self.chain:
                    decision, step = await self.model_decision(snap, offered, decision_goal, image)
                    self.last_step = step
                    self.acted = True
                    # The verifier's concern for THIS snapshot is now fresh: it may authorize a
                    # tick the deterministic pass held (accept_required_terms runs before the model
                    # judges, so its concern would be stale here).
                    if await self.accept_verified_terms(snap):
                        stale = unchanged = 0
                        continue
                else:
                    decision = await decide(self.client, offered, decision_goal, self.history)
                action = decision.action
                await self.stop_if_sent()  # A delayed script had the time of the model's answer.
                if decision.operation == "ASK_OWNER":
                    # Only this control matters: nothing is typed.
                    await self.require_fresh(snap, {**action, "kind": "click"})
                else:
                    await self.require_fresh(snap, action)
                last_decision = decision
                # A reCAPTCHA badge on a usable form is not a blocking captcha (live Greenhouse
                # was classed "captcha" while its fields were fillable): hand off only when the
                # page offers nothing to fill or choose.
                fillable = bool(self.result.typed or self.result.uploads) or any(
                    a["kind"] in ("fill", "select") for a in offered["actions"]
                )
                login = decision.page_kind == "login_wall" and self.account is None
                received = decision.page_kind == "application_received"
                if self.chain:
                    fields = {(a["frame"], a["node"]) for a in snap["actions"]
                              if a["kind"] in {"fill", "select"}}
                    fillable = bool(fields)
                    login = login and (bool(snap["private_boxes"]) or len(fields) < 2)
                    received = received and not fields and not self.sending(snap)
                if (login or decision.page_kind == "captcha"
                    and (not fillable or await captcha_open(self.page))
                    ) and decision.page_kind_p >= 0.6:
                    await self.handoff(decision.page_kind)
                    stale, unchanged = 0, 0
                    continue
                if received and decision.page_kind_p >= 0.8:
                    self.result.stop = "already_received"
                    return self.result
                on_form = self.form_context(snap, decision)
                if (not fillable and not on_form and not self.account
                        and not self.result.clicked_submit and not self.result.maybe_sent
                        and (decision.page_kind == "error" or decision.operation == "DONE")):
                    said = verification.closed_posting(await verification.page_text(self.page))
                    if said:
                        await self.note("closed", said[:80], "the job is no longer open")
                        raise PostingClosed(said)
                if not self.chain and on_form and await self.upload_documents(snap):
                    stale, unchanged = 0, 0
                    continue  # Upload events may have changed fields or navigated; decide again.
                if decision.operation == "DONE":
                    if self.account:
                        await self.handoff("login_wall", "Complete sign-in in the open tab")
                        continue
                    if not on_form:
                        raise HarnessBlocked("DONE outside an application form")
                    if await self.scroll_for_more(snap):
                        continue
                    self.going_on = False
                    open_fields = await self.gaps(snap) if self.chain and not self.halted else []
                    if await self.reveal(snap, open_fields):
                        stale = unchanged = 0
                        previous = None
                        continue
                    # What is empty here cannot be seen any more after the next step.
                    # After a halt, code presses nothing that the model did not ask for.
                    advance = await self.next_button(snap) if self.chain and not self.halted and (
                        not open_fields) else None
                    if advance is None:
                        # After a halt for no progress, a form that is not ready is the owner's.
                        finished = await self.finish(snap, decision, last=self.halted)
                        self.halted = False
                        if finished is not None:
                            return finished
                        stale = unchanged = 0
                        previous = None
                        continue
                    action = advance
                    self.tried_buttons.add(_identity(snap, action))
                    decision = replace(decision, operation="CLICK", action=action)
                if (
                    # A form model says WAIT while a page loads, never to finish.
                    not self.chain and decision.operation == "WAIT" and not self.account
                    and on_form and await self.form_complete(snap)
                ):
                    if await self.scroll_for_more(snap):
                        continue
                    await self.require_fresh(snap)
                    finished = await self.finish(snap, decision)
                    if finished is not None:
                        return finished
                    stale = unchanged = 0
                    previous = None
                    continue
                if decision.operation == "BLOCKED":
                    raise HarnessBlocked("The decision model cannot progress")
                if action is None or action not in offered["actions"]:
                    raise DecisionError("Decision has no observed target")
                if decision.operation == "ASK_OWNER":
                    await self.ask_owner(snap, action, no_fact=(
                        step is not None and step.operation == "ASK_OWNER"))
                    previous = None
                    continue
                text = None
                skipped = False
                if decision.operation == "CLICK":
                    refusal = await self.cookie_refusal(snap, action)
                    if refusal is not None:
                        action = refusal
                        decision = replace(decision, action=action)
                    # Recheck isolation immediately before relaxing the click guard.
                    self.account = (
                        await self.account_flow.detect(self.page)
                        if self.account and account_allowed(self.page.url)
                        and not self.account_flow.application_started
                        and not self.account_flow.application_seen and not self.result.uploads
                        else None
                    )
                    if self.account and not await account_control(
                        snap, action, code_only=self.account.code_only
                    ):
                        self.account = None
                    if self.account is None and (
                        _owner_control(action) if self.chain
                        else ticks_all(action) or action.get("role") in {"checkbox", "switch"}
                        and owner_only(" ".join((
                            _question(action), action.get("full_label", ""),
                            action.get("full_nearby", ""),
                        )))
                    ):
                        await self.ask_owner(snap, action)
                        previous = None
                        continue
                    stop = (
                        None if refusal is not None else
                        "skip" if self.account and await opt_in_click(snap, action)
                        else await self.click_stop(snap, decision)
                    )
                    if stop == "submit_point" and refusal is None and (
                            await self.follow_link(snap, action)
                            or await self.press_entry(snap, action)):
                        stale = unchanged = 0
                        previous = None
                        continue
                    if self.chain and self.account is None and action.get("submits") and (
                        not self.advances(action) and _answers(action)
                    ):
                        stop = "submit_point"  # The choice itself would send the form.
                    if self.chain and _answers(action) and stop and not self.given(snap, action):
                        await self.ask_owner(snap, action)
                        previous = None
                        continue
                    if (
                        self.chain and self.account is None and refusal is None
                        and self.advances(action) and (open_fields := await self.gaps(snap))
                    ):
                        if await self.reveal(snap, open_fields):
                            stale = unchanged = 0
                            previous = None
                            continue
                        finished = await self.finish(snap, decision)
                        if finished is not None:
                            return finished
                        stale = unchanged = 0
                        previous = None
                        continue
                    self.blocking = []
                    if self.advances(action) and refusal is None and self.account is None:
                        await self.recheck_phones(snap)
                    if self.advances(action) and refusal is None:
                        # A field the page changed keeps its step for the owner, like a question.
                        self.blocking = [e for e in self.to_check if not e["settled"]] + (
                            await self.required_questions() if self.chain else [])
                    if self.blocking:
                        stop = self.held("this step has something for you: " + ", ".join(
                            entry["question"] for entry in self.blocking)[:300])
                    again = bool(
                        stop is None and self.advances(action) and refusal is None
                        and self.account is None and self.pressed_at is not None
                        and not moved_on(self.pressed_at, await step_place(
                            snap["_frame_refs"][action["frame"]], action["node"]))
                    )
                    if again:
                        stop = self.held("JobPilot pressed it before and the step did not move on")
                    if stop == "skip":
                        if (
                            not self.account and (on_form or not self.chain)
                            and await self.form_complete(snap)
                            and not await self.scroll_for_more(snap)
                        ):
                            await self.require_fresh(snap, action)
                            if not self.chain or action.get("role") != "button" or (
                                self.form_context(snap) or _READ_MORE.fullmatch(action["label"])
                            ):
                                finished = await self.finish(snap, decision)
                                if finished is not None:
                                    return finished
                                stale = unchanged = 0
                                previous = None
                                continue
                            # No form here: the button may open or send one.
                            stop = self.held("no form is here: it may open one or send one")
                        else:
                            self.skipped_clicks.add(_identity(snap, action))
                            stop, skipped = None, True
                    if stop:
                        await self.require_fresh(snap, action)
                        if stop == "ready":
                            finished = await self.finish(snap, decision)
                            if finished is not None:
                                return finished
                            stale = unchanged = 0
                            previous = None
                            continue
                        self.result.stop, self.result.submit_action = stop, action
                        # Without a submit word, the stop is an advance button without proof; on a
                        # page without a form, "Postuler" opens one or sends a stored profile.
                        final = _matches(action, _STRICT_SUBMIT) and not (
                            self.chain and self.account is None and not self.form_context(snap))
                        if stop == "submit_point" and not final:
                            outcome = await self.owner_advance(
                                snap, action, **({"again": True} if again else {}))
                            if outcome == "changed":
                                self.tried_buttons.clear()
                                self.result.stop, self.result.submit_action = "ready", None
                                self.history.append({
                                    "action": action["label"], "kind": "click", "text": None,
                                    "page_changed": True, "skipped": False, "click_id": None,
                                })
                                previous = None
                                stale = unchanged = 0
                                continue
                            if outcome == "confirmed":
                                self.result.stop = "already_received"
                        if stop == "submit_point" and final:
                            finished = await self.finish(snap, decision, stop, action)
                            if finished is None:
                                stale = unchanged = 0
                                previous = None
                                continue
                            return finished
                        return self.result
                    kind = _document(action, self.documents, default=True)
                    if skipped:
                        pass
                    elif _UPLOAD.search(action["full_label"]) and kind in self.result.uploads:
                        self.skipped_clicks.add(_identity(snap, action))
                        skipped = True
                    else:
                        if self.account:
                            await self.account_flow.before_click(self.page, action, self.account)
                        if action.get("role") in _CHOICE_ROLES | {"option", "menuitemradio"} or (
                            _answers(action)
                        ):
                            self.allow_input(snap["_frame_refs"][action["frame"]])
                        # Input may succeed even when navigation/settling raises.
                        before_press = (self.pressed_at, self.press, self.before_upload)
                        evidence = (self.result.clicked, self.result.clicked_submit,
                                    self.result.maybe_sent)
                        self.result.clicked += 1
                        doubted = self.in_doubt()
                        advancing = self.advances(action) and refusal is None
                        cookies = refusal is not None or about_cookies(action) or (
                            self.account is None and refuses_tracking(action))
                        # Until a form appears, a press on a page without one may have sent
                        # something, whatever the button is called.
                        blind = self.account is None and not on_form and not cookies
                        # "Read more" is the one press allowed there. It counts as harmless
                        # only when the browser sent nothing at all while it was pressed.
                        unfold = bool(self.chain) and blind and not doubted and (
                            _identity(snap, action) in self.unfolded)
                        requests = []

                        def heard(request, requests=requests):
                            requests.append(request)
                        # Preserve evidence for the runner's no-fallback-after-submit rule.
                        if action.get("submits") and not (self.chain and cookies) or (
                            self.chain and self.account is None and advancing
                        ):
                            self.result.clicked_submit = True
                        elif self.chain and blind:
                            self.result.maybe_sent = True
                        if action.get("role") in _CHOICE_ROLES or self.chain and _answers(action):
                            self.chose_field = True
                        chosen = None
                        if action.get("role") in _CHOICE_ROLES | {"option", "menuitemradio"}:
                            if self.account is None:
                                self.account_flow.application_started = True
                            last = self.history[-1] if self.history else {}
                            # The question is the field the previous step really opened.
                            opened = (
                                last.get("action", "").startswith("Open ")
                                and last.get("page_changed")
                                and not last.get("skipped")
                            )
                            question = last["action"].removeprefix("Open ") if opened else ""
                            chosen = (
                                f"{question}: {action['label']}" if question else action["label"]
                            )
                        self.chooser_document = kind
                        self.advance_pause = advancing
                        if (not self.result.typed and not self.result.uploads
                            and not self.chose_field
                            and not on_form and action.get('opens_page')
                            and (_matches(action, SUBMIT_PATTERN) or _matches(action, _INTEREST))):
                            self.arrival_host = site_host(self.page.url)
                        else:
                            self.arrival_host = None
                        baseline = await self.page_baseline(action) if advancing else None
                        marked = await self.marks() if advancing else None
                        if advancing:
                            self.before_upload = None  # From here on the fields may change.
                            self.pressed_at = await step_place(
                                snap["_frame_refs"][action["frame"]], action["node"])
                        stepping = advancing and self.account is None
                        if self.chain and self.in_doubt() and not doubted and (
                            stepping or blind or self.account is not None
                        ):
                            self.press = await self.before_press(
                                place=self.pressed_at if stepping else None, proven=True)
                            if blind and action.get("opens_page"):
                                self.press.link_from = self.page.url
                        self.entered = None
                        if chosen or _answers(action) or _UPLOAD.search(action["full_label"]):
                            await self.note_input(snap, action)
                        tabs = len(self.page.context.pages)
                        if unfold:
                            self.page.context.on("request", heard)
                        try:
                            self.pressed_when = time.monotonic()
                            # A press that answers or uploads is work on the form.
                            await act(self.page, snap, action, answer=bool(
                                chosen or _answers(action)
                                or _UPLOAD.search(action["full_label"])))
                            await self.drain_choosers()
                            if unfold:
                                await asyncio.sleep(_UNFOLD_WAIT_S)
                                if not requests and len(self.page.context.pages) == tabs:
                                    self.result.maybe_sent, self.press = False, None
                        except ChoiceRefused:
                            if self.chain:
                                await self.ask_owner(snap, action)
                                previous = None
                                continue
                            # Clicked: the page may still tick it, so the owner must look.
                            _append_once(self.result.needs_you, chosen or action["label"])
                            raise
                        except StalePage:
                            # Nothing was clicked: the page changed before the press. Counted
                            # as one, the next look would leave the button to the owner as
                            # "pressed before" (live 2026-12-30, on the first step of a form).
                            self.pressed_at, self.press, self.before_upload = before_press
                            (self.result.clicked, self.result.clicked_submit,
                             self.result.maybe_sent) = evidence
                            raise
                        except Exception:
                            if self.chain and _answers(action):
                                await self.record_answer(snap, action, step, _option_text(action))
                            elif chosen:
                                self.result.chosen.append(chosen)
                            raise
                        finally:
                            self.chooser_document = "cv"
                            if unfold:
                                self.page.context.remove_listener("request", heard)
                        answer = _option_text(action)
                        if action.get("owner") is not None:
                            answer = await self.entry_taken(snap, action)
                            if answer is None:
                                # Pressed, and the box shows nothing of it: no answer.
                                await self.stop_if_sent()
                                await self.ask_owner(snap, action)
                                previous = None
                                continue
                        if answer == "" and action.get("owner") is not None:
                            chosen = None  # The entry opened a further part of its list.
                            await self.stop_if_sent()
                        elif self.chain and _answers(action):
                            await self.record_answer(snap, action, step, answer)
                            chosen = answer
                        elif chosen:
                            self.result.chosen.append(chosen)
                            self.remember(snap, action, _option_text(action))
                        if chosen:
                            if await self.left_page(snap, action):
                                # A script behind the choice may have sent the form.
                                self.result.clicked_submit = True
                            await self.stop_if_sent()
                        if advancing and not await self.advanced(baseline[0]):
                            # The page may still be working on the click: never press twice.
                            self.result.steps += 1
                            self.history.append({
                                "action": action["label"], "kind": "click", "text": None,
                                "page_changed": False, "skipped": False, "click_id": None,
                            })
                            refused = await self.refused_step(snap, action, baseline[1], marked)
                            if refused:
                                # The page says what is wrong, on a step that is not the last:
                                # the press sent nothing, and may be made again once.
                                self.pressed_at, self.press, _ = before_press
                                (_, self.result.clicked_submit, self.result.maybe_sent) = evidence
                                self.tried_buttons.discard(_identity(snap, action))
                                self.going_on = False
                                if await self.give_back(refused):
                                    previous = None
                                    stale = unchanged = 0
                                    continue
                                why = await self.leave_refused(refused)
                                self.held(why)
                                outcome = await self.owner_advance(snap, action)
                            else:
                                outcome = await self.owner_advance(snap, action, baseline)
                            if outcome != "changed":
                                self.result.stop = (
                                    "already_received" if outcome == "confirmed"
                                    else "submit_point"
                                )
                                self.result.submit_action = (
                                    self.result.submit_action or action
                                )
                                return self.result
                            self.tried_buttons.clear()
                            self.result.submit_action = None
                            self.history[-1]["page_changed"] = True
                            previous = None
                            stale = unchanged = 0
                            continue
                        if advancing:
                            self.pass_step()
                            self.tried_buttons.clear()
                        if action.get("role") in {"checkbox", "switch"}:
                            self.clicked_toggles.add(_identity(snap, action))
                elif decision.operation == "TYPE_TEXT":
                    text, executed = await self.fill(snap, action, step)
                    skipped = not executed
                elif self.chain and decision.operation == "WAIT":
                    for _ in range(10):
                        await asyncio.sleep(0.5)
                        if not await fresh(self.page, snap):
                            break
                else:
                    if action["kind"] == "select":
                        if action.get("submits"):
                            if self.chain:
                                await self.ask_owner(snap, action)
                                previous = None
                                continue
                            finished = await self.finish(snap, decision)
                            if finished is not None:
                                return finished
                            stale = unchanged = 0
                            previous = None
                            continue
                        self.allow_input(snap["_frame_refs"][action["frame"]])
                        if await self.account_flow.detect(self.page) is None:
                            self.account_flow.application_started = True
                        self.chose_field = True
                        await self.note_input(snap, action)
                    choosing = self.chain and action["kind"] == "select"
                    # Read before the choice: it may replace the page.
                    data = await self.question_data(snap, action) if choosing else None
                    self.pressed_when = time.monotonic()
                    await act(self.page, snap, action)
                    if choosing and await self.selection_kept(snap, action):
                        await self.record_answer(snap, action, step, _option_text(action), data)
                    elif choosing:
                        await self.leave_question(snap, action)
                    if action["kind"] == "select":
                        if not self.chain:
                            self.remember(snap, action, _option_text(action))
                        await self.stop_if_sent()
                self.result.steps += 1
                self.history.append(
                    {
                        "action": action["label"],
                        "kind": action["kind"],
                        "text": text,
                        "page_changed": None,
                        "skipped": skipped,
                        # not sent to the model: decide.build_request whitelists history keys
                        "click_id": _identity(snap, action)
                        if action["kind"] == "click" and action["label"].startswith("Open ")
                        else None,
                    }
                )
                await self.note(action["kind"], _target(action), "skipped" if skipped else "ok",
                                value=None if skipped else _given_value(action, text))
                previous = snap["fingerprint"]
                stale = 0
            except PlaywrightError:
                await self.sent_by_input()  # The input may have replaced the page.
                raise
            except StalePage as exc:
                stale += 1
                if stale >= 3:
                    raise HarnessStuck("Three consecutive stale decisions") from exc
            except AccountError as exc:
                await self.handoff("login_wall", str(exc))
                stale, unchanged = 0, 0
                previous = None


async def run_harness(
    page,
    *,
    goal: str,
    slots: dict,
    documents: dict[str, Path],
    writer: Callable[[dict], Awaitable[str | None]] | None,
    client,
    job_id: int | None,
    cancel_event: asyncio.Event | None = None,
    max_actions: int = 60,
    notify: Callable[[str, str], Awaitable[None]] | None = None,
    wall_clock_s: float = 300,
    account_flow: AccountFlow | None = None,
    chain: ModelChain | None = None,
    facts: Sequence[Fact] = (),
    may_type: Callable[[str], bool] = lambda url: True,
    work_seconds: float | None = None,
    known: Callable[[str, list, Fact, str], Awaitable[bool]] | None = None,
    infer: Callable[[str, list], Awaitable[Fact | None]] | None = None,
    cv_text: str = "",
    pause: Callable[[bool], float] | None = None,
    arrived: Callable[[str], None] | None = None,
    writer_failed_seconds: Callable[[], float] = lambda: 0,
    unattended: bool = False,
    accept_terms: bool = False,
    declare_notices: bool = False,
    verify_forms: bool = False,
    company: str = "",
    job_countries: frozenset[str] = frozenset(),
    handoff_s: float | None = None,
    open_phone: Callable[[Page, str], Awaitable[Handover | None]] | None = None,
    may_solve: Callable[[HarnessResult, str], Awaitable[bool]] | None = None,
    trace: StepTrace | None = None,
    letter_file: Callable[[str], Awaitable] | None = None,
) -> HarnessResult:
    """Consume and close the decision client; leave the caller's page and context open.

    ``known`` tells whether the owner approved an answer before (question, options, fact, value).
    ``letter_file`` typesets a letter that the writer wrote for an upload; it adds the file to
    ``documents``, which stays the caller's own dictionary.
    """
    account_flow = account_flow or AccountFlow(
        password=None, email=slots.get("email", ("", ""))[1], company=""
    )
    run = _Run(
        page,
        goal,
        slots,
        documents,
        writer,
        _LimitedClient(client, account_flow.clean) if chain is None else None,
        job_id,
        cancel_event,
        max_actions,
        notify,
        account_flow,
        chain=chain,
        facts=facts,
        may_type=may_type,
        known=known,
        infer=infer,
        cv_text=cv_text,
        pause=pause,
        arrived=arrived,
        writer_failed_seconds=writer_failed_seconds,
        unattended=unattended,
        accept_terms=accept_terms,
        declare_notices=declare_notices,
        verify_forms=verify_forms,
        company=company,
        job_countries=job_countries,
        handoff_s=handoff_s,
        open_phone=open_phone,
        may_solve=may_solve,
        trace=trace,
        letter_file=letter_file,
    )
    tasks = []
    ended = "stopped"

    async def bounded_run():
        # Keep the timeout in the worker task so handoff can restore it during
        # cancellation before the timeout context exits.
        seconds = wall_clock_s if work_seconds is None else work_seconds
        async with asyncio.timeout(seconds) as timeout:
            run.timeout = timeout
            return await run.run()

    try:
        try:
            page.on("filechooser", run.filechooser)
            if cancel_event is None:
                result = await bounded_run()
                ended = result.stop
                return result
            work = asyncio.create_task(bounded_run())
            cancelled = asyncio.create_task(cancel_event.wait())
            tasks = [work, cancelled]
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            if cancelled in done:
                raise HarnessBlocked("Application cancelled")
            ended = work.result().stop
            return work.result()
        finally:
            page.remove_listener("filechooser", run.filechooser)
            await run.lift_guards()
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await asyncio.gather(*run.choosers, return_exceptions=True)
            if client is not None:
                await client.aclose()
    except RequestTooLong as exc:
        ended = "the request to the model is too long"
        raise HarnessBlocked(
            "Decision request is still too long after shrinking", result=run.result
        ) from exc
    except TimeoutError as exc:
        ended = "work time limit reached"
        raise HarnessStuck("Harness wall-clock time limit reached", result=run.result) from exc
    except HarnessBlocked as exc:
        if account_flow.clean(str(exc)) != str(exc):
            raise HarnessBlocked(account_flow.clean(str(exc)), result=run.result) from None
        exc.result = run.result
        raise
    except asyncio.CancelledError as exc:
        exc.result = run.result
        raise
    except Exception as exc:
        safe = account_flow.clean(str(exc))
        if safe != str(exc):
            raise HarnessBlocked(safe, result=run.result) from None
        raise HarnessBlocked(safe, result=run.result) from exc
    finally:
        run.result.work_seconds = max(0, time.monotonic() - run.started_at - run.off_seconds)
        if trace is not None:
            # The class of an error only: its text can hold what the page or the owner wrote.
            failure = sys.exc_info()[1]
            if failure is not None and ended == "stopped":
                ended = "stopped: " + (
                    str(failure) if isinstance(failure, HarnessStuck) else type(failure).__name__)
            try:
                await asyncio.shield(run.note("end", "", ended))
                await asyncio.shield(trace.flush())
            except Exception:  # noqa: BLE001 - the end of the trace stops nothing
                pass
        if run.result.report is not None:
            report = run.result.report
            run.result.report = replace(report, missing=account_flow.clean(report.missing),
                                        invalid=account_flow.clean(report.invalid),
                                        not_read_back=account_flow.clean(report.not_read_back))
        for item in fields(run.result):
            setattr(run.result, item.name, account_flow.clean(getattr(run.result, item.name)))
