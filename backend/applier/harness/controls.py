# pyright: strict, reportPrivateUsage=false
"""What a control of a page is, judged by its words: a button, a field, a place for a file."""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping
from typing import Any, TypedDict, cast

from playwright.async_api import ElementHandle, Frame, Page
from playwright.async_api import Error as PlaywrightError

from .form_model import (
    _about_cookies,
    _answers,
    _option_text,
    _question,
)
from .outcome import OpenQuestion
from .page_types import (
    Click,
    Control,
    Identity,
    PageButton,
    Reading,
    Snapshot,
    UploadTarget,
)
from .snapshot import ADVANCE_PATTERN, SUBMIT_PATTERN

STRICT_SUBMIT = re.compile(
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
UPLOAD = re.compile(rf"\b(?:attach|upload|{_CV_WORDS}|{_LETTER_WORDS})\b", re.I)
ADVANCE_WORD = re.compile(
    r"\b(?:next|continue|continuer|suivante?|weiter|review|proceed|poursuivre|fortfahren|"
    r"nächste[nrs]?|(?<!de )suite)\b", re.I
)
LETTER = re.compile(rf"\b(?:{_LETTER_WORDS})\b", re.I)
CV = re.compile(rf"\b(?:{_CV_WORDS})\b", re.I)
# A button that opens the file chooser, where the page has no file input: its short name
# starts with what it does. "Télécharger" is left out: it also names a download.
UPLOAD_BUTTON = re.compile(
    r"^\W*(?:upload|attach|add|import|browse|téléverser|importer|joindre|ajouter|charger|"
    r"déposer|parcourir|hochladen|anhängen|hinzufügen)\b.{0,30}$", re.I)
# The name of a stored file, as a list of files to choose from shows it.
_FILE_NAME = re.compile(r".{1,120}\.(?:pdf|docx?|rtf|odt)", re.I)
# The same as the name of something to press: its choice, its card or its download link.
FILE_ENTRY = re.compile(
    r"(?:(?:pdf|docx?|rtf|odt|download)\s+)?(?P<name>.{1,120}?\.(?:pdf|docx?|rtf|odt))"
    r"(?:\s+[\d/.-]{6,10})?", re.I)
# How often a page names a file: in its words, and as the name of an element.
NAMED_HERE = (
    "name => document.body.innerText.split(name).length - 1 + [...document."
    "querySelectorAll('[aria-label]')].filter(e => e.ariaLabel === name).length")

# The lines of a page that name a file, also where it shortens the name ("robin_m..."), writes it
# in capitals, or shows it in a text box or a component of its own.
_NAMED = r"""([name,stem]) => { const texts=[document.body.innerText];
    const walk=root=>{ for (const e of root.querySelectorAll('*')) {
        if (e.matches('input:read-only') && !['file','hidden'].includes(e.type)) texts.push(e.value);
        if (e.ariaLabel) texts.push(e.ariaLabel);
        if (e.shadowRoot) { texts.push(...[...e.shadowRoot.children].map(c=>c.innerText||'')); walk(e.shadowRoot); }
    } };
    walk(document);
    const starts=[name]; for (let n=stem.length; n>5; n--) starts.push(stem.slice(0,n)+'\u2026',stem.slice(0,n)+'...');
    return texts.join('\n').split('\n').map(s=>s.trim()).filter(s=>
        starts.some(start=>s.toLowerCase().includes(start.toLowerCase()))); }"""
# A file that is still on its way.
UNDER_WAY = re.compile(
    r"\b(?:uploading|en cours|wird (?:hochgeladen|geladen)|téléversement de|envoi de|chargement|"
    r"\d{1,2} ?%)", re.I)


async def lines_naming(frame: Frame, name: str) -> list[str]:
    return await frame.evaluate(_NAMED, [name, name.rpartition(".")[0]])


class StoredFile(TypedDict):
    """One choice of a list of files that the site keeps: see `STORED_FILES`."""

    node: int
    name: str
    checked: bool
    group: int


def entries_named(files: Iterable[StoredFile], name: str) -> int:
    return sum(entry["name"] == name for entry in files)
# The choices of a page that are named by a file, each with its number for the page reader.
STORED_FILES = r"""() => { const c = window.__jobpilotHarness; if (!c) return [];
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
REVEAL_UPLOAD = r"""([verb, word, other, byDialog]) => {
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
ASIDE = re.compile(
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
LATER = re.compile(r"\b(?:later|draft|plus tard|brouillon|später|entwurf)\b", re.I)
# A page can ask for the CV without a file input: it is made by the button or the drop area.
ASKS_FILE = re.compile(
    r"\b(?:attach|upload|add|drop|drag|choose|select|browse|joindre|joignez|ajoute[rz]|dépose[rz]|"
    r"glisse[rz]|télécharge[rz]|importe[rz]|hochladen|anhängen|ablegen|hinzufügen|ziehen)\b", re.I
)
OPTIONAL = re.compile(r"\b(?:optional|optionnel(?:le)?|facultati(?:f|ve)|freiwillig)\b", re.I)
UPLOAD_FAILED = re.compile(
    r"fail|could ?n[o']t|cannot|can't|unable|error|not (?:allowed|supported|accepted|valid)|invalid|"
    r"too (?:large|big)|exceed|reject|échec|échou|impossible|erreur|non (?:autorisé|valide|pris)|"
    r"trop (?:volumineu|gros|lourd)|dépasse|fehl(?:er|ge)|nicht (?:erlaubt|unterstützt|möglich)|"
    r"ungültig|zu groß|\bonly\b|\bseuls?\b|uniquement|\bnur\b|refus|pending", re.I
)
# Said only of a text that appeared after a value went in.
WRONG_VALUE = re.compile(
    UPLOAD_FAILED.pattern + r"|please|\bmust\b|required|incorrect|wrong|expected|\bformat|"
    r"\benter\b|\bvalide?\b|gültig|\bnot\b|\bpas\b|\bnicht\b|attendue?s?\b|erwartet|"
    r"\b(?:too|trop|zu) (?:long|short|court|lang|kurz)|veuillez|merci de|\bdoi(?:t|vent)\b|obligatoire|bitte|\bmuss\b|erforderlich|falsch", re.I
)
COUNTER = re.compile(r"\d.*\b(?:characters?|caractères?|zeichen|words?|mots|wörter)\b", re.I)
# The mark of a required field, or the note that explains the mark.
ONLY_REQUIRED = re.compile(
    r"^\W*(?:required|obligatoire|requis|pflichtfeld|erforderlich)?\W*$|"
    r"^\s*\*\W*(?:champs?\s+)?(?:required|obligatoires?|requis|pflicht(?:feld(?:er)?|angaben?)|"
    r"erforderlich)(?:\s+fields?)?\W*$", re.I)
# What a page says when it took a file, and what it says when only reading it for the form failed.
TOOK_FILE = re.compile(
    r"\b(?:added|attached|uploaded|received|saved|ajoutée?|jointe?|reçue?|téléversée?|enregistrée?|"
    r"hinzugefügt|hochgeladen|angehängt|gespeichert|erhalten|ready|prête?|bereit)\b", re.I
)
NOT = re.compile(r"\b(?:not|no|never|pas|non|nicht|kein\w*)\b|n't\b|n’t\b|\b(?:if|after|once|si|wenn)\b", re.I)
AUTOFILL = re.compile(r"\bauto-?\s?(?:read|fill)|\bpars(?:e|ed|ing)\b|pre-?fill|"
                       r"\b(?:read|extract|recogni[sz]e|lire|extraire|auslesen|erkennen)\b.{0,30}"
                       r"\b(?:fields?|details|information|champs|informations|felder|angaben)\b|"
                       r"\b(?:felder|angaben)\b.{0,40}\b(?:auslesen|ausgelesen|erkannt)\b", re.I)
# A page that thanks is the end, even when it holds a survey and its step bar moved.
FINISHED = re.compile(
    r"\bthank(?:s| you)\b|\bmerci\b(?! de\b)|\bdanke?\b|geschafft|félicitation|congratulation|"
    r"\ball (?:set|done)\b|c'est (?:fait|envoyé|parti)|\bbei uns\b|"
    r"(?:application|candidature|bewerbung|unterlagen|dossier)\b[^.]{0,30}\b(?:received|sent|"
    r"submitted|reçue?|envoyée?|transmise?|eingegangen|erhalten|gesendet|übermittelt)\b", re.I
)
CLEAR_SEND = re.compile(
    r"\b(?:submit|send|apply|envoyer|envoie|postule[rz]?|soumettre|transmettre|absenden|abschicken|"
    r"einreichen|senden|bewerben)\b", re.I
)
SURVEY = re.compile(r"feedback|survey|umfrage|enquête|\bavis\b|bewertung|newsletter|rating", re.I)
APPLICATION = re.compile(r"\b(?:application|candidature|dossier|bewerbung)\b", re.I)
# Buttons that neither send the form nor open another part of it.
NO_STEP = re.compile(
    r"\b(?:back|previous|cancel|reset|clear|help|add|remove|delete|edit|show|hide|print|"
    r"retour|précédente?|annuler|effacer|aide|ajouter|supprimer|modifier|afficher|imprimer|"
    r"zurück|abbrechen|löschen|hilfe|hinzufügen|entfernen|bearbeiten|anzeigen|drucken)\b", re.I
)
# Words a list of attached files may hold beside the name of the file.
FILE_LIST = re.compile(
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
EXAMPLE = re.compile(r"^\W*(?:format|e\.?g|ex|exemple|example|z\.?\s?b|beispiel)\b[.\s]*:", re.I)


def good_news(text: str):
    return bool(_GOOD_NEWS.search(text)) or bool(_VALID.search(text)) and not (
        _DEMANDS.search(text) or NOT.search(text) or UPLOAD_FAILED.search(text))


CONSENT = re.compile(
    r"^(?:accept(?: cookies)?|agree|got it|close|dismiss|accepter|j'accepte|fermer|"
    r"tout accepter|alle akzeptieren|schließen)$",
    re.I,
)
# Unfolds the text of a posting.
READ_MORE = re.compile(
    r"\W*(?:(?:read|see|show|view|learn)\s+(?:more|less|all|details)|(?:en\s+)?(?:voir|lire|savoir|afficher)\s+"
    r"(?:plus|moins|la suite)|mehr\s+(?:anzeigen|lesen|erfahren)|weiterlesen)\W*", re.I
)
UNFOLDS = re.compile(
    r"\W*(?:(?:read|see|show)\s+more|(?:voir|lire|afficher)\s+(?:plus|la suite)|"
    r"mehr\s+(?:anzeigen|lesen)|weiterlesen)\W*", re.I
)
# Closing something accepts nothing; the other words above do.
CLOSE = re.compile(r"^(?:got it|close|dismiss|fermer|schließen)$", re.I)
# The button that closes a dialog box. In a box that holds the form it is not offered to the
# model: live, the model pressed it first on every LinkedIn form, and the site then asked
# whether to discard the application (2026-12-30).
CLOSE_BOX = re.compile(r"^(?:close|dismiss|fermer|schließen|[x×✕])$", re.I)
APPLY = re.compile(r"\b(?:apply|postule[rz]?|bewerben|candidate[rz]?)\b", re.I)
# On a page without a form, one press of such a control can send a stored profile.
INTEREST = re.compile(r"\b(?:interested|intéressée?|interessiert)\b", re.I)
STORED_PROFILE = re.compile(
    r"\b(?:quick|easy|express|instant|rapide|simplifiée?|schnell\w*|(?:one|1)[\s-]?click|en (?:un|1) clic|"
    r"saved|stored|enregistrée?|gespeichert\w*|with|avec|mit|profil\w*)\b", re.I
)
# "Apply by hand": it opens the empty form, and sends no stored profile.
BY_HAND = re.compile(
    r"\b(?:manually|by hand|as (?:a )?guest|without (?:an )?account|manuellement|à la main|"
    r"sans compte|en tant qu['’]invité|manuell|ohne (?:konto|registrierung)|als gast)\b", re.I)
# The way of another company into a form: it would hand over the owner's account there.
PARTNER = re.compile(
    r"\b(?:(?:with|from|via|using|through|avec|depuis|par|de|mit|über|von|aus)\s+(?:my\s+|your\s+|"
    r"mon\s+|votre\s+)?|(?:use|import|utiliser|importer)\s+(?:my|your|mon|votre)\s+(?:profile?\s+)?)"
    r"(?:linked\s?in|indeed|xing|google|facebook|apple)\b", re.I)
# On a button that takes a file, the name alone tells whose way it is.
PARTNER_FILE = re.compile(
    r"\b(?:linked\s?in|indeed|xing|google|facebook|apple|dropbox|one\s?drive|monster|stepstone|glassdoor|icloud|viadeo|(?:via|from|depuis|von|aus) box|github)\b", re.I)
MAILBOX = re.compile(r"^(?:mail|webmail|outlook|messagerie)\.|(?:^|\.)outlook\.", re.I)
NON_SUBMIT_ROLES = {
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
CHOICE_ROLES = {"radio", "checkbox", "switch"}
SEARCH_FIELD = re.compile(
    r"\b(?:search|rechercher?|recherche par|suche|suchen|keywords?|mots?[\s-]clés?)\b", re.I
)
UPLOAD_TARGET = """e => ({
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
    })(),
    title: document.querySelector('h1')?.innerText || '',
    beside: (() => {  // what else can name the document, each text by itself
        const field='input:not([type=hidden]),textarea,select,[role=textbox]', root=e.getRootNode();
        const before=[...root.querySelectorAll('h2,h3,h4,h5,h6,legend,dt,th,[role=heading]')]
            .filter(h=>h.compareDocumentPosition(e) & 4).at(-1), form=e.closest('form');
        const texts=[before, form?.previousElementSibling, e.closest('tr'),
            ...['aria-describedby','aria-labelledby'].flatMap(a=>(e.getAttribute(a)||'').split(/\\s+/))
                .filter(Boolean).map(id=>root.getElementById?.(id))].map(n=>n?.innerText||'');
        const said=(box, until, from) => {  // the words of a box, without its buttons
            const walk=document.createTreeWalker(box, 5), found=[];
            for (let n=walk.nextNode(); n && n!==until; n=walk.nextNode()) {
                if (n.nodeType===1) { if (from && n.matches(field) && n.checkVisibility()) found.length=0; }
                else if (n.parentElement.checkVisibility() && !n.parentElement.closest('button,script,style,h1'))
                    found.push(n.data);
            }
            return found;
        };
        // From the field before this one, or the top of the form, down to this field.
        texts.push(...said(form || e.closest('main') || root.body || root, e, true));
        let box=e;
        while (box.parentElement && !box.nextElementSibling && !box.parentElement.matches('body,html,form,main'))
            box=box.parentElement;
        const next=box.nextElementSibling;
        if (next && !next.matches('button,'+field) && !next.querySelector(field)) texts.push(...said(next, null, false));
        for (let n=e.nextSibling; n; n=n.nextSibling) if (n.nodeType===3) texts.push(n.data);
        return texts.map(text=>text.trim()).filter(Boolean);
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
UPLOAD_LINES = (f"e => ({_BESIDE})(e).flatMap(n=>(n.innerText||'').split('\\n'))"
                 ".map(s=>s.trim()).filter(Boolean)")
# Each text beside a field, or that the field names as its description or error, and whether
# the page marks it as an error. A red text counts only when it is new: a brand can be red.
NOTES = r"""e => {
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


def markers(snap: Snapshot) -> str:
    """Everything the page reader saw in each frame, also below the screen."""
    return json.dumps([state and state["marker"] for state in snap["frames"]])


def _says_only_file(text: str):
    words = re.findall(r"[^\W\d_]{2,}", text.casefold())
    return not CV.search(text) and not LETTER.search(text) and set(words) <= _DROP_WORDS


def _upload_hint(target: UploadTarget) -> str:
    """The words that say which document an upload wants: its own, else those beside it."""
    named = " ".join(target.get(key, "") for key in ("full_label", "label")).strip()
    own = " ".join((named, target.get("name", ""), target.get("input_id", ""))).strip()
    around = target.get("nearby_text", "").strip()
    # Treat identifier separators as word boundaries (e.g. cover_letter).
    hint = (own or around).replace("_", " ")
    says = {w for w in re.findall(r"[^\W\d_]{4,}", own.casefold()) if w not in _FILE_WORDS}
    if around and not named and not says and not CV.search(hint):
        hint = around  # "x9f6" says nothing; the words beside the input do.
    if hint and _says_only_file(hint):
        # "Drop file here": the nearest box that says more names the document.
        hint = next((text for text in target.get("around", ()) if not _says_only_file(text)), hint)
    return hint


_ABOUT_FILES = _DROP_WORDS | set(
    "documents document attachments attachment pièces jointes unterlagen anhang anhänge dokumente application "
    "apply candidature postuler bewerbung bewerben my ma mes vos step étape schritt required obligatoire "
    "pflichtfeld please veuillez bitte".split())
_OTHER_DOCUMENT = re.compile(
    r"\b(?:identit\w*|id card|\w*ausweis|passe?port\w*|reisepass|photo\w*|foto|diplom\w*|degree|certificat\w*|"
    r"\w*zeugnis\w*|zertifikat\w*|permis|permit|licen[cs]e|f\u00fchrerschein|visa|titre|portfolio|samples?|"
    r"transcripts?|relev\u00e9s?|references?|attestation|payslips?|rib|proof|justificatif|address|domicile)\b", re.I)


def _names_no_document(target: UploadTarget, goal: str) -> bool:
    """Whether nothing near a file input says what it is for, so that it can only be for the CV.

    The title of the page may also be the title of the job, which the goal of the run names.
    """
    def words(text: str) -> set[str]:
        return set(re.findall(r"[^\W\d_]{2,}", text.casefold()))

    title = target.get("title", "")
    named = words(title) - _ABOUT_FILES
    texts = [_upload_hint(target), *target.get("around", ()), *target.get("beside", ())]
    return (not named or not _OTHER_DOCUMENT.search(title) and not LETTER.search(title)
            and any(len(word) > 4 for word in named & words(goal))) and all(
        words(text) <= _ABOUT_FILES for text in texts)


def document_for(target: UploadTarget, documents: Mapping[str, object], *, only_upload: bool = False,
                 default: str | bool | None = False, single_upload: bool = False,
                 goal: str = "") -> str | None:
    """*single_upload*: the page has one file input. *only_upload*: and no step before had one."""
    hint = _upload_hint(target)
    letter, cv = bool(LETTER.search(hint)), bool(CV.search(hint))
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
        or only_upload and target.get("required") and "image" not in target.get("accept", "")
        and _names_no_document(target, goal)
    ):
        kind = default if isinstance(default, str) and not cv else "cv"
    else:
        return None
    return kind if documents.get(kind) else None


def letter_alone(target: UploadTarget) -> bool:
    """Whether an upload asks for a letter of motivation, for nothing else, and takes a PDF.

    Stricter than `document_for`: a letter that the owner gave goes where the owner's words fit,
    a letter that JobPilot wrote goes only where exactly that is asked. The words are those of
    the label when there is one, else those `document_for` reads. An unknown word means no.
    """
    hint, accept = _upload_hint(target), target.get("accept", "").strip()
    named = " ".join(target.get(key, "") for key in ("full_label", "label")).strip()
    words = re.findall(r"[^\W\d_]+", (named or hint).casefold())
    asked = " ".join(word for word in words if word not in _SAYS_NOTHING)
    # A label that the reader gives twice (its own and the full one) names the letter twice.
    return bool(
        re.fullmatch(rf"(?:(?:{_LETTER_PHRASE.pattern})(?: |$))+", asked)
        and not CV.search(hint)
        and (not accept or re.search(r"pdf|\*/\*|application/\*", accept, re.I))
    )


def append_once[T](items: list[T], value: T) -> None:
    if value not in items:
        items.append(value)


def _numbers(text: str) -> set[float]:
    """The numbers a text can mean: "52.000" is 52000 for some readers and 52 for others."""
    text = re.sub(r"(?<=\d)[\s'’](?=\d{3}(?!\d))", "", text.strip())
    found = re.fullmatch(r"(?:[^\W\d_]{1,3}\b)?[^\w-]*(-?\d+(?:[.,]\d+)*)\D*", text)
    if not found:
        return set()
    digits = found[1]
    readings: set[float] = set()
    if re.fullmatch(r"-?\d+(?:[.,]\d+)?", digits):
        readings.add(float(digits.replace(",", ".")))
    whole = re.sub(r"[.,](?=\d{3}(?!\d))", "", digits)
    if re.fullmatch(r"-?\d+(?:[.,]\d+)?", whole):
        readings.add(float(whole.replace(",", ".")))
    return readings


def _phone(text: str) -> tuple[str, bool]:
    """The digits of a phone number, and whether they begin with the country code."""
    text = re.sub(r"\(\s*0\s*\)", "", text.strip())
    digits = re.sub(r"\D", "", text)
    if text.startswith("+") or digits.startswith("00"):
        return digits.removeprefix("00"), True
    return digits.removeprefix("0"), False


def same_phone(typed: str, shown: str) -> bool:
    (typed, abroad), (shown, shown_abroad) = _phone(typed), _phone(shown)
    if abroad == shown_abroad or typed == shown:
        return typed == shown
    full, national = (typed, shown) if abroad else (shown, typed)
    # What the national form leaves out is a country code, never a part of the number.
    return len(national) >= 6 and full.endswith(national) and 1 <= len(full) - len(national) <= 3


def value_kept(value: str, shown: str) -> bool:
    """Whether a field shows what was typed; a page may format it, not shorten or replace it."""
    value, shown = value.strip(), shown.strip()
    if re.fullmatch(r"\+?[\d\s()./-]+", value) and (
        value.startswith(("+", "00")) or len(re.sub(r"\D", "", value)) >= 9
    ):
        return same_phone(value, shown)
    if re.fullmatch(r"-?(?!0\d)[\d\s.,]*\d", value) and _numbers(value):
        return bool(_numbers(value) & _numbers(shown))
    decimals = r"(?<![\d.,])\d+[.,]\d{1,2}(?![\d.,])"
    if [_numbers(n) for n in re.findall(decimals, value)] != [
        _numbers(n) for n in re.findall(decimals, shown)
    ]:
        return False
    typed, shown = (re.sub(r"[\W_]", "", text).casefold() for text in (value, shown))
    return typed in shown if typed else bool(shown)


def link_words(action: Control):
    """The links of a control, as words and addresses."""
    return sorted((str(link.get("text", "")), str(link.get("href", "")))
                  for link in action.get("links") or ())


def click_labels(action: Reading):
    return ((action.get("full_label") or action.get("label", "")).strip(), action.get("full_text", "").strip())


def matches_words(action: Control, pattern: re.Pattern[str]):
    return any(pattern.search(label) for label in click_labels(action))


def about_cookies(action: Control):
    return _about_cookies(" ".join(click_labels(action)), action)


def goes_on(action: Control):
    """A button that opens another part of the form, judged by its words."""
    if advance_only(action):
        return True
    return (
        action.get("role") == "button" and "expanded" not in action
        and matches_words(action, ADVANCE_WORD) and not matches_words(action, ASIDE)
        and not matches_words(action, SUBMIT_PATTERN)
    )


def advance_only(action: Control):
    labels = [label for label in click_labels(action) if label]
    return bool(labels) and all(ADVANCE_PATTERN.fullmatch(label) for label in labels)


PLACEHOLDER = re.compile(
    r"^(?:(?:please )?(?:select|choose)|(?:veuillez )?(?:sélectionne|choisi)|"
    r"(?:bitte )?(?:aus)?w[äa]hlen)|^[-–—. …]+$", re.I
)


COOKIE_ACCEPT = re.compile(
    r"\b(?:accept\w*|allow\w*|agree|ok|okay|autoriser|j['’]accepte|akzept\w*|zustimm\w*|einverstanden)\b",
    re.I,
)


def name_of(action: Reading) -> str:
    """How to name a field to the owner: a choice by its question, another field by its label."""
    label = action.get("full_label") or action["label"]
    if action.get("role") in CHOICE_ROLES | {"button", "option"} or label == action.get("role"):
        near = action.get("full_nearby", "").strip()
        return _question(action) or (near[-80:] if near and label == action.get("role") else label)
    return label


def check_this_field(name: str, why: str | None = None) -> str:
    """What the owner reads about a field where the page changed or stopped what was typed.

    *why*: what is wrong there, when it is something else.
    """
    return f'the field "{name}" ' + (
        f"({why})" if why else "(the page interfered while JobPilot typed: check this field)")


def _clip(text: str, limit: int = 80) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def typed_and_shown(typed: str, shown: str | None) -> str:
    """What the owner reads beside the question of a field that the page changed."""
    now = "the field is gone from the page" if shown is None else (
        f'the page shows "{_clip(shown)}"' if shown else "the field is empty")
    return f'JobPilot typed "{_clip(typed)}", {now}: check this field'


def saved_question(entry: OpenQuestion) -> str:
    """An open question as it is stored: the question the page asks, and why it is open."""
    note = entry.get("note")
    return f"{entry['question']} ({note})" if note else entry["question"]


def target_of(action: Control):
    """The name of a step's control for the trace: never the answer that was given."""
    if action["kind"] == "select":
        return action["label"].split(" → ")[0]
    if action["kind"] == "click" and (
            action.get("role") in {"radio", "option", "menuitemradio"} or _answers(action)):
        return _question(action) or action.get("nearby") or "choice"
    if action["kind"] == "click" and action.get("role") in {"combobox", "listbox"}:
        return _question(action) or "list"  # A drawn list is often named by what it holds.
    return action.get("label", "")


def given_value(action: Control, text: str | None) -> str | None:
    """What a step put into the page, for its length alone."""
    if text is not None:
        return text
    if action["kind"] == "select" or action["kind"] == "click" and (
            action.get("role") in {"radio", "option", "menuitemradio"} or _answers(action)):
        return _option_text(action)
    return None


# The page without where it is scrolled to: its address, its words and what its fields hold.
# A sentence that makes every field of a form required, in English, French and German.
ALL_REQUIRED = (
    r"(?:tous les champs|all (?:the )?fields|every field|alle felder|champs ci-dessous|"
    r"champs suivants|fields below|following fields)[^*]{0,80}"
    r"(?:obligatoire|required|mandatory|compulsory|pflicht|erforderlich)"
)
# A sentence that marks only what may stay empty: then a field without a mark is required.
MARKS_OPTIONAL = (
    r"(?:optional|optionnel\w*|facultati\w*|freiwillig\w*|optionale?)\b.{0,40}"
    r"\b(?:marked|indicated|labell?ed|noted|marqu\w*|indiqu\w*|signal\w*|gekennzeichnet|markiert)|"
    r"without (?:a|any) (?:mark|star|asterisk).{0,40}\b(?:must|required|mandatory)|"
    r"(?:sauf|unless|except|otherwise|ausser|außer|sofern nicht)\b.{0,80}"
    r"\b(?:obligatoires?|required|mandatory|optional|facultati\w*|pflicht\w*|erforderlich)|"
    r"\b(?:obligatoires?|required|mandatory|erforderlich)\b.{0,20}"
    r"\b(?:sauf|unless|except|ausser|außer|sofern nicht)\b"
)

PAGE_MARK = r"""() => {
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


async def on_node(identity: Identity, script: str, arg: object = None) -> Any:
    """Run *script* (with `e`, its control, and `arg`); None when the page or the control is gone."""
    frame, document, node = identity
    try:
        return await frame.evaluate("""([document, node, arg]) => {
            const c=window.__jobpilotHarness; let e=c?.nodes.get(node);
            if (performance.timeOrigin!==document || !e?.isConnected) return null;
            """ + script + " }", [document, node, arg])
    except PlaywrightError:
        return None


HELD = "return 'value' in e ? String(e.value) : e.innerText || '';"
SHOW = "e.scrollIntoView({block:'center',behavior:'instant'}); return true;"


async def captcha_open(page: Page):
    for frame in page.frames:
        if frame.parent_frame is not None:
            try:
                host = await frame.frame_element()
                if not await host.is_visible():
                    continue
            except PlaywrightError:
                continue
        try:
            solved: list[ElementHandle] = []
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
OPTION_SHOWN = r"""(e, value) => {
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


def as_button(button: PageButton) -> Click:
    """A button of the page state, in the form the word checks expect."""
    return cast(Click, dict(
        kind="click", label=button["label"], full_label=button["label"],
        full_text=button["text"], role="link" if button["link"] else "button",
        **({"expanded": "false"} if button["expands"] else {})))
