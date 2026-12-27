"""Visible step evidence and progress during an owner's advance click."""

import re
from dataclasses import dataclass

from playwright.async_api import Error as PlaywrightError

_STEP = r"\b(?:step|étape|etape|schritt|page)\b"
_PAIR = re.compile(
    _STEP + r"\s*(?:n°|no\.|:)?\s*(\d+)\s*(?:of|sur|von|de|/)\s*(\d+)\b(?!\s*/\s*\d)",
    re.I,
)
_DONE_WORDS = r"\b(?:completed?|done|terminée?|complétée?|validée?|abgeschlossen|erledigt)"
_DONE = re.compile(r"^[\s:,(–-]*" + _DONE_WORDS + r"\b", re.I)
_DONE_BEFORE = re.compile(_DONE_WORDS + r"[\s:,(–-]*$", re.I)
_CONFIRMATION = re.compile(
    r"confirm|done|thank|complete|finish|finali[sz]|termin|merci|fertig|abschluss|abgeschlossen|"
    r"bestätig|success|succès|erfolg|submi|soumi|envoi|envoy|send|sent|gesendet|senden|versand|"
    r"dank|received|receipt|reçu|acknowledg|accusé|eingang|apply|applied|transmi|enregistr|"
    r"postul|validat|félicitation|congratulation|next steps|prochaines étapes|status|statut|"
    r"\bfin\b|\bend\b|\bende\b", re.I,
)
# What an employer does with an application, not a part of the form to fill in.
_HIRING = re.compile(
    r"interview|entretien|vorstellungsgespräch|\boffer\b|\boffre\b|angebot|onboarding|intégration|"
    r"screening(?! questions?)|présélection|vorauswahl|\btests?\b|assessment|évaluation|"
    r"\bcalls?\b|\bappel\b|telefonat|decision|décision|entscheidung|\bhired?\b|embauche|"
    r"recruit|recrut|hiring|\bteam\b|équipe|review by|selection|sélection|auswahl",
    re.I,
)
# A step bar whose current step is the application as a whole shows the hiring process.
_WHOLE = re.compile(
    r"^\W*(?:\d+\W*)?(?:(?:your|online|my|votre|ihre?|online-)\s*)?"
    r"(?:application|apply|candidature|bewerbung|postuler)\W*$", re.I,
)
# Only a known part of a form proves that Next does not send: names of last steps are endless.
_CONTENT = re.compile(
    r"contact|coordonnées|kontakt|personal|personnel|persönlich|profil|identit|address|adresse|"
    r"anschrift|informations?\b|angaben|details|experience|expérience|erfahrung|employment|"
    r"emploi|work history|parcours|werdegang|education|formation|études|ausbildung|studium|"
    r"degree|diplôme|skills|compétences|kenntnisse|fähigkeiten|languages?|langues|sprachen|"
    r"documents?|dokumente|unterlagen|attachments?|pièces jointes|anhänge|upload|\bcv\b|resume|"
    r"résumé|lebenslauf|cover letter|lettre|motivation|anschreiben|questions?|questionnaire|"
    r"fragen|fragebogen|additional|complément|zusätzlich|availability|disponibilité|"
    r"verfügbarkeit|preferences|préférences|references|référence|referenzen|links|liens|"
    r"disclosures?|self.identif|\beeo\b|equal|diversity|diversité|vielfalt|salary|salaire|gehalt|"
    r"review|récapitulatif|vérification|relecture|überprüf|zusammenfassung|summary",
    re.I,
)
_ANNOUNCES = re.compile(
    r"\b(?:online application|apply online|application process|candidature en ligne|online-?bewerbung|"
    r"process|processus|prozess|verfahren|procédure)\b", re.I,
)
_UNNAMED = re.compile(
    _STEP + r"|\b(?:upcoming|pending|not started|locked|disabled|à venir|ausstehend)\b|\d+",
    re.I,
)


@dataclass(frozen=True)
class StepEvidence:
    """``texts`` and ``later_steps`` belong to the form that holds the button.

    ``others`` are step indicators elsewhere in the same scope: they prove nothing, but one
    that disagrees removes the proof.
    """

    texts: tuple[str, ...]
    later_steps: tuple[str, ...]
    current: str = ""
    others: tuple[str, ...] = ()


def another_step_follows(evidence) -> bool:
    matches = [(line, match) for line in evidence.texts for match in _PAIR.finditer(line)]
    pairs = {(int(m[1]), int(m[2])) for _, m in matches}
    if len(pairs) > 1 or any(n < 1 or n >= total for n, total in pairs):
        return False
    others = {
        (int(m[1]), int(m[2])) for line in evidence.others for m in _PAIR.finditer(line)
        if not m.group().lower().startswith("page")
    }
    if others - pairs:
        return False
    if any(
        _DONE.match(line[m.end():]) or _DONE_BEFORE.search(line[: m.start()])
        or _ANNOUNCES.search(line) or _WHOLE.search(line[m.end():])
        for line, m in matches
    ):
        return False
    if evidence.later_steps:
        if _WHOLE.search(evidence.current) or any(
            _HIRING.search(name) for name in evidence.later_steps
        ):
            return False
        first = evidence.later_steps[0]
        named = _UNNAMED.sub("", _PAIR.sub("", first))
        if (
            _CONTENT.search(named)
            and not _CONFIRMATION.search(first)
            and not any(int(m[1]) >= int(m[2]) for m in _PAIR.finditer(first))
        ):
            return True
    return any(
        len(line) <= 80 and int(m[1]) < int(m[2]) - 1 for line, m in matches
    )


_READ = r"""({node, mode}) => {
    const cache=window.__jobpilotHarness;
    const parent=e=>e.assignedSlot || e.parentElement || e.getRootNode().host;
    const closest=(e, selector)=>{
        for (; e; e=parent(e)) if (e.matches(selector)) return e;
        return null;
    };
    const children=e=>e.tagName==='SLOT' ?
        (e.assignedNodes({flatten:true}).length ? e.assignedNodes({flatten:true}) : e.childNodes) :
        (e.shadowRoot || e).childNodes;
    const visible=e=>{
        while (e && getComputedStyle(e).display==='contents') e=parent(e);
        return !!e?.checkVisibility({checkOpacity:true,checkVisibilityCSS:true});
    };
    const query=(root, selector)=>{
        const found=[];
        const walk=e=>{
            if (e.nodeType!==1) return;
            if (e.matches(selector)) found.push(e);
            for (const child of children(e)) walk(child);
        };
        walk(root);
        return found;
    };
    const count=String.raw`\s*(?:n°|no\.|:)?\s*\d+\s*(?:of|sur|von|de|/)\s*\d+` +
        String.raw`(?![\p{L}\p{N}_]|\s*/\s*\d)`;
    const pattern=words=>new RegExp(
        String.raw`(?<![\p{L}\p{N}_])(?:${words})(?![\p{L}\p{N}_])` + count, 'iu');
    const pair=pattern('step|étape|etape|schritt|page');
    const formPair=pattern('step|étape|etape|schritt');
    const pageCount=pattern('page');
    const pageOnly=/^page\s*(?:n°|no\.|:)?\s*\d+\s*(?:of|sur|von|de|\/)\s*\d+\s*$/i;
    const ignored='script,style,noscript,template,textarea,select,title,[contenteditable]';
    const viewer='nav,[role="navigation"],[class*="pagination" i],'+
        '[class*="pdf" i],[class*="viewer" i]';
    // A help or profile wizard beside the form says nothing about the form.
    const beside='aside,footer,[role="complementary"],[role="contentinfo"]';
    // Neither does a job posting, a results list or the timeline of the hiring process.
    const posting='article,[role="article"],[role="feed"],'+['posting','description','result',
        'listing','recruit','timeline'].map(word=>'[class*="'+word+'" i]').join(',');
    let button=null;
    const foreign=e=>e.matches(beside) || e.matches(posting) && !(button && holds(e,button));
    const holds=(e, inner)=>{
        for (; inner; inner=parent(inner)) if (inner===e) return true;
        return false;
    };
    const lines=(root, filter=true)=>{
        const parts=[];
        const walk=e=>{
            if (e.nodeType===3) {
                if (visible(parent(e))) parts.push(e.textContent, ' ');
                return;
            }
            if (e.nodeType!==1 || e.matches(ignored)) return;
            if (filter && foreign(e)) return;
            if (filter && e.matches(viewer) && !query(e,'[aria-current="step"]').length &&
                !lines(e,false).some(line=>formPair.test(line))) return;
            const display=getComputedStyle(e).display;
            const block=display!=='contents' && !display.startsWith('inline');
            if (block || e.tagName==='BR') parts.push('\n');
            for (const child of children(e)) walk(child);
            if (block) parts.push('\n');
        };
        walk(root);
        return parts.join('').split('\n').map(s=>s.replace(/\s+/g,' ').trim()).filter(Boolean);
    };
    const scope=e=>closest(e,'dialog,[role="dialog"],[aria-modal="true"]') || document.body;
    const texts=root=>{
        const all=lines(root);
        // Pages of a document preview, drawn or as pictures.
        return query(root,'canvas,embed,object,img').some(e=>visible(e) &&
            (e.tagName!=='IMG' || e.getBoundingClientRect().height>=200)) ?
            all.filter(line=>!pageOnly.test(line)) : all;
    };
    const fields=root=>query(root,'input:not([type="hidden"]),textarea,select,[contenteditable]')
        .filter(visible);
    // Re-rendered fields keep their names; reused nodes get new ones.
    const fieldKeys=root=>fields(root).map(e=>JSON.stringify([e.type||'',
        e.name || e.id || (e.isContentEditable ? '' : cache?.guard(e)?.[2]) || '']));
    const headings=root=>query(root,'h1,h2,h3,[role="heading"]').filter(visible)
        .map(e=>lines(e).join(' '));
    const markers=root=>[
        query(root,'[aria-current="step"]').filter(visible).map(e=>lines(e).join(' ')),
        texts(root).filter(line=>pair.test(line)),
    ];
    if (mode==='changed') {
        const old=window.__jobpilotAdvance;
        if (!old || !old.control.isConnected || !visible(old.control)) return true;
        const root=scope(old.control), now=fieldKeys(root), shown=headings(root);
        // Validation may add a heading, and a press may relabel the button "Processing...":
        // only a heading that went away shows another step.
        return JSON.stringify(markers(root))!==old.markers ||
            old.headings.some(text=>!shown.includes(text)) ||
            // A search box in the page header stays visible on every step.
            (old.fields.length ?
                2*old.fields.filter(key=>now.includes(key)).length<old.fields.length :
                now.length>0);
    }
    const control=cache?.nodes.get(node);
    if (!control?.isConnected) return null;
    const root=scope(control);
    if (mode==='watch') {
        window.__jobpilotAdvance={control, headings:headings(root),
            fields:fieldKeys(root), markers:JSON.stringify(markers(root))};
        return true;
    }
    button=control;
    const steps=root=>query(root,'[aria-current="step"]').filter(e=>{
        if (!visible(e)) return false;
        for (let p=e; p && p!==root; p=parent(p)) if (foreign(p)) return false;
        return true;
    });
    // The indicator must belong to the form that holds the button. Outside the form, it counts
    // only in a small wrapper: in the page body or beside a long text it may be about anything.
    const dialog=root!==document.body;
    const form=control.form || closest(control,'form');
    const inside=dialog ? root : form;
    const marked=e=>steps(e).length>0 || texts(e).some(line=>formPair.test(line));
    let own=inside;
    if (!own || !marked(own)) {
        const size=e=>e ? lines(e,false).join(' ').length : 0;
        for (let p=dialog ? null : parent(form || control); p; p=parent(p)) {
            if (form && p===document.body || p===document.documentElement) break;
            if (!marked(p)) continue;
            if (!form || size(p)-size(form)<=400) own=p;
            break;
        }
    }
    if (!own) return {texts:[], later_steps:[], current:'', others:[]};
    const current=steps(own);
    let item=current.length===1 ? current[0] : null;
    while (item && item!==own && !item.matches('li,[role="listitem"],[role="tab"]'))
        item=parent(item);
    if (item===own) item=null;
    const later=[];
    if (item) for (let e=item.nextElementSibling; e; e=e.nextElementSibling)
        if (visible(e)) later.push(lines(e).join(' '));
    // "Page N of M" may count results or document pages: only inside the form itself.
    const proof=texts(own).filter(line=>own===inside || !pageCount.test(line));
    return {texts:proof, later_steps:later, current:item ? lines(item).join(' ') : '',
        others:texts(root).filter(line=>formPair.test(line))};
}"""


async def step_evidence(page, action) -> StepEvidence:
    try:
        if not 0 <= action["frame"] < len(page.frames):
            return StepEvidence((), ())
        frame = page.frames[action["frame"]]
        data = await frame.evaluate(_READ, {"node": action["node"], "mode": "evidence"})
        if data:
            return StepEvidence(tuple(data["texts"]), tuple(data["later_steps"]),
                                data["current"], tuple(data["others"]))
    except (IndexError, PlaywrightError):
        pass
    return StepEvidence((), ())


async def watch_step(page, action):
    frame = page.frames[action["frame"]]
    url = page.url
    await frame.evaluate(_READ, {"node": action["node"], "mode": "watch"})
    return url, frame


async def step_changed(page, watch) -> bool:
    url, frame = watch
    return page.url != url or frame not in page.frames or bool(
        await frame.evaluate(_READ, {"mode": "changed"})
    )
