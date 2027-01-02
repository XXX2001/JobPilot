# pyright: strict, reportPrivateUsage=false
"""Visible step evidence and progress during an owner's advance click."""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from typing import TypedDict

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Frame, Page

from backend.applier.site_policy import may_automate, site_of

from .page_types import Control, Target

_STEP = r"\b(?:step|étape|etape|schritt|page)\b"
STEP_PAIR = re.compile(
    _STEP + r"\s*(?:n°|no\.|:)?\s*(\d+)\s*(?:of|sur|von|de|/)\s*(\d+)\b(?!\s*/\s*\d)",
    re.I,
)
# "Part 1 of 3" says that more follows, but it is too vague to prove a button harmless.
_ANY_PAIR = re.compile(
    STEP_PAIR.pattern.replace("page)", "page|part|partie|teil|questions?|frage|section|abschnitt|"
                              "rubrique|phase)", 1), re.I,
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
    r"recruit|recrut|hiring|\bteam\b|équipe|review by|selection|sélection|auswahl|"
    r"rencontre|échange|\bmeet\b|kennenlern|gespräch",
    re.I,
)
# Prose that tells what happens one after the other describes a process, not parts of a form.
_SEQUENCE = re.compile(r"\b(?:puis|ensuite|then|afterwards|dann|danach|anschließend)\b", re.I)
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
    that disagrees removes the proof. ``place`` is the position of the current step in the step
    bar and the number of steps there.
    """

    texts: tuple[str, ...]
    later_steps: tuple[str, ...]
    current: str = ""
    others: tuple[str, ...] = ()
    place: tuple[int, int] | None = None
    # A progress bar below its end on LinkedIn or Indeed. Their forms number no steps, end with
    # a "Submit application" button, and show the bar at its end there. Nowhere else is a bar
    # proof: on another site its last screen can stand at 90 %.
    site_bar: bool = False


_BAR_STEP = re.compile(r"(current |completed )?step (\d+) of (\d+)", re.I)


def _numbered_bar(lines: Iterable[str]) -> tuple[int, int] | None:
    """The current step and the number of steps of a bar that writes a counter on every step.

    Seen live 2026-12-30: "current step 1 of 6", "step 2 of 6" and so on. Read one by one these
    contradict each other. Only a whole bar counts: the steps 1 to N once each and in order,
    exactly one of them current, no completed one after it, and no other counter beside it.
    """
    counted = [line for line in lines if STEP_PAIR.search(line)]
    steps = [m for m in (_BAR_STEP.fullmatch(line.strip()) for line in counted) if m]
    if len(steps) < 2 or len(steps) < len(counted):
        return None
    count = len(steps)
    if [(int(m[2]), int(m[3])) for m in steps] != [(n, count) for n in range(1, count + 1)]:
        return None
    marks = [(m[1] or "").strip().lower() for m in steps]
    if marks.count("current") != 1 or "completed" in marks[marks.index("current"):]:
        return None
    return marks.index("current") + 1, count


def _read_numbered_bar(evidence: StepEvidence) -> StepEvidence:
    """The evidence with such a bar read as one counter and the names of the steps after it."""
    bar = _numbered_bar(evidence.texts)
    if bar is None or evidence.later_steps or evidence.place or (
            evidence.others and _numbered_bar(evidence.others) != bar):
        return evidence
    texts: list[str] = []
    names, step = [""] * bar[1], 0
    for line in evidence.texts:
        if STEP_PAIR.search(line):
            step += 1
            if step != bar[0]:
                continue
        elif step and not names[step - 1]:
            names[step - 1] = line
        texts.append(line)
    return replace(evidence, texts=tuple(texts), others=(), place=bar,
                   current=names[bar[0] - 1], later_steps=tuple(names[bar[0]:]))


def _hiring_counter(texts: Sequence[str], pair: re.Pattern[str] = STEP_PAIR) -> bool:
    """Whether a counter, read with the lines after it, counts the steps of the recruitment.

    After the next two lines only short ones are read: a list of steps, not the text of the page.
    """
    return any(
        _HIRING.search(line) or _SEQUENCE.search(line)
        for i, counter in enumerate(texts) if pair.search(counter)
        for k, line in enumerate(texts[i:i + 7]) if k < 3 or len(line) <= 40
    )


def another_step_follows(evidence: StepEvidence) -> bool:
    matches = [(line, match) for line in evidence.texts for match in STEP_PAIR.finditer(line)]
    if _hiring_counter(evidence.texts):
        return False
    pairs = {(int(m[1]), int(m[2])) for _, m in matches}
    if len(pairs) > 1 or any(n < 1 or n >= total for n, total in pairs):
        return False
    others = {
        (int(m[1]), int(m[2])) for line in evidence.others for m in STEP_PAIR.finditer(line)
        if not m.group().lower().startswith("page")
    }
    if others - pairs:
        return False
    if evidence.place:
        position, count = evidence.place
        # A bar that stands at its end, or elsewhere than "step N of M" says, contradicts it.
        if position >= count > 1 or any(
            m - n != count - position or m == count and n != position for n, m in pairs
        ):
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
        named = _UNNAMED.sub("", STEP_PAIR.sub("", first))
        if (
            _CONTENT.search(named)
            and not _CONFIRMATION.search(first)
            and not any(int(m[1]) >= int(m[2]) for m in STEP_PAIR.finditer(first))
        ):
            return True
    if evidence.site_bar and not (evidence.later_steps or evidence.place or evidence.others) and (
        not any(_ANY_PAIR.search(line) for line in evidence.texts)
    ):
        return True  # Steps that are named or numbered count for themselves, below.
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
    const formPair=pattern('step|étape|etape|schritt');
    const anyPair=pattern('step|étape|etape|schritt|page|part|partie|teil|questions?|frage|'+
        'section|abschnitt|rubrique|phase');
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
    const foreign=e=>e.matches(beside) || e.matches(posting) &&
        !(button ? holds(e,button) : mode==='place' && fields(e).length);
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
    // A drawn checkbox or radio hides its input; the label is what a person sees and presses.
    const drawn=e=>['checkbox','radio'].includes(e.type) && [...(e.labels||[])].some(visible);
    const fields=root=>query(root,'input:not([type="hidden"]),textarea,select,[contenteditable]')
        .filter(e=>visible(e) || drawn(e));
    // Re-rendered fields keep their names; reused nodes get new ones.
    const fieldKeys=root=>fields(root).map(e=>JSON.stringify([e.type||'',
        e.name || e.id || (e.isContentEditable ? '' : cache?.guard(e)?.[2]) || '']));
    const apart=(e, root)=>{
        for (let p=e; p && p!==root; p=parent(p)) if (foreign(p)) return true;
        return false;
    };
    const steps=root=>query(root,'[aria-current="step"]')
        .filter(e=>visible(e) && !apart(e,root));
    // Where the page stands: each marked step with its position and the ones after it, and each
    // counter with the two lines that follow it.
    const place=root=>{
        const all=texts(root);
        const found={bars:steps(root).map(e=>{
            let item=closest(e,'li,[role="listitem"],[role="tab"]') || e;
            while (parent(item) && parent(item)!==root &&
                [...parent(item).children].filter(visible).length===1) item=parent(item);
            const row=[...parent(item).children].filter(e=>visible(e) && lines(e).length);
            const index=row.indexOf(item);
            return {name:lines(e).join(' '), index, count:row.length,
                later:item.matches('li,[role="listitem"],[role="tab"]') ?
                    row.slice(index+1).map(e=>lines(e).join(' ')) : []};
        }), counters:all.flatMap((line,i)=>anyPair.test(line) ? [all.slice(i,i+3)] : [])};
        // Weaker signs count only when no other is there, and only at the form itself.
        const atForm=e=>!apart(e,root) && (!!fields(closest(e,'form,dialog,[role="dialog"]') ||
            document.createElement('i')).length || [parent(e),parent(parent(e))]
            .some(p=>p && p!==document.body && fields(p).length));
        if (!found.counters.length) found.counters=query(root,'div,span,p,small,strong,b,li')
            .filter(e=>/^\d{1,2}\s*(?:\/|of|sur|von)\s*\d{1,2}$/i.test(e.textContent.trim()) &&
                !query(e,'*').slice(1).some(c=>c.textContent.trim()===e.textContent.trim()) &&
                visible(e) && atForm(e)).map(e=>['step '+e.textContent.trim()]);
        const token=(e,words)=>new RegExp('(?:^|[\\s_-])(?:'+words+')','i').test(e.getAttribute('class')||'');
        if (!found.bars.length) for (const list of query(root,'ol,ul,div')) {
            const row=[...list.children].filter(e=>visible(e) && lines(e).length);
            const marks=row.filter(e=>token(e,'(?:is-)?(?:active|current)(?![a-z])'));
            if (row.length<2 || marks.length!==1 || !visible(list) || !atForm(list) ||
                query(list,'input,select,textarea').length ||
                !(token(list,'step|wizard|progress') || row.every(e=>token(e,'step')))) continue;
            const index=row.indexOf(marks[0]);
            found.bars.push({name:lines(marks[0]).join(' '), index, count:row.length,
                later:row.slice(index+1).map(e=>lines(e).join(' '))});
            break;
        }
        const bar=query(root,'[role="progressbar"][aria-valuenow],progress[value]').find(e=>
            visible(e) && atForm(e) && !query(parent(e),'input[type="file"],input[type="password"]').length);
        const at=bar && [bar.getAttribute('aria-valuenow') ?? bar.value,
            bar.getAttribute('aria-valuemax') ?? bar.max ?? 100].map(Number);
        found.progress=at && at[0]<at[1] ? 'progress bar at '+Math.round(100*at[0]/at[1])+' %' : '';
        return found;
    };
    if (mode==='place') {
        button=cache?.nodes.get(node) || null;
        return place(document.body);
    }
    if (mode==='fields') return fieldKeys(document.body);
    // A clock that runs is not another step.
    const headings=root=>query(root,'h1,h2,h3,[role="heading"]').filter(visible)
        .map(e=>lines(e).join(' ').replace(/\d{1,2}(?::\d{2})+/g,''));
    if (mode==='changed') {
        const old=window.__jobpilotAdvance;
        if (!old || !old.control.isConnected || !visible(old.control)) return {changed:true};
        const root=scope(old.control), now=fieldKeys(root), shown=headings(root);
        // Validation may add a heading, and a press may relabel the button "Processing...":
        // only a heading that went away shows another step.
        return {place:place(root), changed:old.headings.some(text=>!shown.includes(text)) ||
            // A search box in the page header stays visible on every step.
            (old.fields.length ?
                2*old.fields.filter(key=>now.includes(key)).length<old.fields.length :
                now.length>0)};
    }
    const control=cache?.nodes.get(node);
    if (!control?.isConnected) return null;
    const root=scope(control);
    if (mode==='watch') {
        window.__jobpilotAdvance={control, headings:headings(root),
            fields:fieldKeys(root)};
        return place(root);
    }
    button=control;
    // The indicator must belong to the form that holds the button. Outside the form, it counts
    // only in a small wrapper: in the page body or beside a long text it may be about anything.
    const dialog=root!==document.body;
    const form=control.form || closest(control,'form');
    const inside=dialog ? root : form;
    const marked=e=>steps(e).length>0 || texts(e).some(line=>formPair.test(line));
    let own=inside, progress=[];
    if (!own || !marked(own)) {
        const size=e=>e ? lines(e,false).join(' ').length : 0;
        for (let p=dialog ? null : parent(form || control); p; p=parent(p)) {
            if (p===document.documentElement) break;
            if (form && p===document.body) {
                // Loose text in the page body may be about anything. A navigation element or a
                // marked current step says itself that it shows progress: beside the only form
                // of a page it is about that form.
                const others=query(p,'form').some(f=>f!==form && fields(f).length);
                const holders=[...query(p,'nav,[role="navigation"]'),
                    ...steps(p).map(e=>closest(e,'ol,ul,[role="list"],[role="tablist"]'))]
                    .filter(e=>e && !holds(form,e) && !apart(e,p) && marked(e) &&
                        !/profile? setup|setup|account|compte|konto|onboarding|tour\b/i
                            .test(e.getAttribute('aria-label')||''));
                progress=holders.filter((e,i)=>!holders.some((other,j)=>
                    other!==e ? holds(other,e) : j<i));
                if (!others && progress.length===1 && size(p)-size(form)<=400) own=p;
                break;
            }
            if (!marked(p)) continue;
            if (!form || size(p)-size(form)<=400) own=p;
            break;
        }
    }
    if (!own) return {texts:[], later_steps:[], current:'', others:[], place:null};
    const current=steps(own);
    let mark=current.length===1 ? current[0] : null;
    if (mark) mark=closest(mark,'li,[role="listitem"],[role="tab"]') || mark;
    while (mark && parent(mark) && parent(mark)!==own &&
        [...parent(mark).children].filter(visible).length===1) mark=parent(mark);
    const row=mark && mark!==own ? [...parent(mark).children].filter(e=>visible(e) &&
        lines(e).length) : [];
    const position=row.length>1 ? [row.indexOf(mark)+1, row.length] : null;
    let item=current.length===1 ? current[0] : null;
    while (item && item!==own && !item.matches('li,[role="listitem"],[role="tab"]'))
        item=parent(item);
    if (item===own) item=null;
    const later=[];
    if (item) for (let e=item.nextElementSibling; e; e=e.nextElementSibling)
        if (visible(e)) later.push(lines(e).join(' '));
    // "Page N of M" may count results or document pages: only inside the form itself.
    const proof=(own===document.body && progress.length ? progress : [own])
        .flatMap(e=>texts(e)).filter(line=>own===inside || !pageCount.test(line));
    return {texts:proof, later_steps:later, current:item ? lines(item).join(' ') : '',
        others:texts(root).filter(line=>formPair.test(line)), place:position};
}"""


# One bar in the dialog that holds the button, or right above the form. A second bar, such as
# the one of a file that is being sent, or one beside the form, leaves the question open.
_SITE_BAR = """node => {
    const control=window.__jobpilotHarness?.nodes.get(node);
    const shown=e=>e.checkVisibility({checkOpacity:true,checkVisibilityCSS:true});
    const dialog=control?.closest('dialog,[role="dialog"]') || !control &&
        [...document.querySelectorAll('dialog,[role="dialog"]')].find(shown);
    const root=dialog || document.body;
    const bars=[...root.querySelectorAll('progress[value],[role="progressbar"][aria-valuenow]')]
        .filter(shown);
    if (bars.length!==1) return null;
    const near=[bars[0].parentElement, bars[0].parentElement?.parentElement].filter(e=>
        e && e!==document.body && e!==document.documentElement);
    if (bars[0].closest('aside,nav,footer,[role="complementary"]') || !dialog && !near.some(e=>
        control ? e.contains(control) : e.querySelector('button'))) return null;
    const now=Number(bars[0].getAttribute('aria-valuenow') ?? bars[0].value);
    return now/Number(bars[0].getAttribute('aria-valuemax') ?? bars[0].max ?? 100);
}"""


async def _site_bar(frame: Frame, node: int | None = None) -> float | None:
    """How far the form of LinkedIn or Indeed is, from 0 to 1; None on any other site."""
    if site_of(frame.url) not in {"linkedin", "indeed"} or not may_automate(frame.url):
        return None
    return await frame.evaluate(_SITE_BAR, node)


async def step_evidence(page: Page, action: Target) -> StepEvidence:
    try:
        if not 0 <= action["frame"] < len(page.frames):
            return StepEvidence((), ())
        frame = page.frames[action["frame"]]
        data = await frame.evaluate(_READ, {"node": action["node"], "mode": "evidence"})
        if data:
            bar = await _site_bar(frame, action["node"])
            return _read_numbered_bar(StepEvidence(
                tuple(data["texts"]), tuple(data["later_steps"]), data["current"],
                tuple(data["others"]), tuple(data["place"]) if data["place"] else None,
                bar is not None and bar < 1))
    except (IndexError, PlaywrightError):
        pass
    return StepEvidence((), ())


class _BarData(TypedDict):
    name: str
    index: int
    count: int
    later: list[str]


class _PlaceData(TypedDict):
    """What the page script says of the step indicators of a frame."""

    counters: list[list[str]]
    bars: list[_BarData]
    progress: str


@dataclass(frozen=True)
class StepPlace:
    """Where the step indicators of a frame stand. ``bars``: name, position, length, later steps."""

    pairs: frozenset[tuple[int, int]] = frozenset()
    bars: tuple[tuple[str, int, int, tuple[str, ...]], ...] = ()
    counters: tuple[tuple[str, ...], ...] = ()
    progress: str = ""  # a progress bar below its end
    site_bar: float | None = None  # how far the form of LinkedIn or Indeed is

    def last(self) -> bool:
        """Whether the current step is the last one."""
        return any(step >= count for step, count in self.pairs) or any(
            index == count - 1 for _, index, count, _ in self.bars)

    def follows(self, sends: bool) -> str:
        """The step that is still ahead, or "". ``sends``: the page has a button that sends."""
        for name, _, _, later in self.bars:
            if _WHOLE.search(name) or any(_HIRING.search(step) for step in later):
                continue
            # The last step may be the thank-you page, but only of a page that can send.
            for step in later:
                if not sends or not _CONFIRMATION.search(step):
                    return step
        found: dict[tuple[int, int], str] = {}
        for lines in self.counters:
            for match in _ANY_PAIR.finditer(lines[0]):
                if match.group().lower().startswith("page"):
                    continue
                pair = int(match[1]), int(match[2])
                found[pair] = lines[0]
                if (_hiring_counter(lines, _ANY_PAIR) or _ANNOUNCES.search(lines[0])
                        or _WHOLE.search(lines[0][match.end():])):
                    return ""
        if len(found) == 1:
            [((step, count), line)] = found.items()
            if step < count:
                return line
        return ""


def _place(data: _PlaceData) -> StepPlace:
    counters = tuple(tuple(lines) for lines in data["counters"])
    bar = _numbered_bar([lines[0] for lines in counters])
    if bar:
        counters = (counters[bar[0] - 1],)
    found = [m for lines in counters for m in _ANY_PAIR.finditer(lines[0])]
    steps = [m for m in found if not m.group().lower().startswith("page")]
    return StepPlace(
        frozenset((int(m[1]), int(m[2])) for m in steps or found),
        tuple((b["name"], b["index"], b["count"], tuple(b["later"])) for b in data["bars"]),
        counters,
        data["progress"],
    )


def moved_on(before: StepPlace, after: StepPlace) -> bool:
    """Whether the step number grew or another step is the current one.

    Only numbers, positions and names count: a clock or an error text in the same line does not.
    """
    if before.pairs and after.pairs and max(after.pairs)[0] > max(before.pairs)[0]:
        return True
    if before.site_bar is not None and after.site_bar is not None:
        return after.site_bar > before.site_bar
    if not (before.bars and after.bars):
        return False
    (old, was, length, _), (new, now, _, _) = before.bars[0], after.bars[0]
    if was != now:
        return True
    old, new = (re.sub(r"[\W\d_]", "", name).casefold() for name in (old, new))
    return length < 2 and old not in new and new not in old


async def step_place(frame: Frame, node: int | None = None) -> StepPlace:
    """The step indicators of a frame; ``node`` is the button they are read for."""
    try:
        place = _place(await frame.evaluate(_READ, {"mode": "place", "node": node}))
        return replace(place, site_bar=await _site_bar(frame, node))
    except PlaywrightError:
        return StepPlace()


async def field_keys(page: Page) -> set[str]:
    """The visible fields of all frames, by name; those of a search or a newsletter left out."""
    found: set[str] = set()
    for frame in page.frames:
        try:
            keys = await frame.evaluate(_READ, {"mode": "fields"})
        except PlaywrightError:
            continue
        keys = [key for key in keys if json.loads(key)[0] not in {"search", "submit", "button"}]
        # One address box alone subscribes to something; it is no step of an application.
        if len(keys) == 1 and re.search(r"mail|newsletter", keys[0], re.I):
            continue
        found.update(keys)
    return found


async def watch_step(page: Page, action: Control):
    frame = page.frames[action["frame"]]
    url = page.url
    place = await frame.evaluate(_READ, {"node": action["node"], "mode": "watch"})
    place = _place(place) if place else StepPlace()
    return url, frame, replace(place, site_bar=await _site_bar(frame))


async def step_changed(page: Page, watch: tuple[str, Frame, StepPlace]) -> bool:
    url, frame, place = watch
    if page.url != url or frame not in page.frames:
        return True
    now = await frame.evaluate(_READ, {"mode": "changed"})
    if now["changed"]:
        return True
    # A step with neither a field nor a heading of its own moves only the bar of the site.
    after = replace(_place(now["place"]), site_bar=await _site_bar(frame))
    # An indicator that went away shows another part too, though not that the form went on.
    gone = place.pairs and not after.pairs or place.bars and not after.bars
    return bool(gone or moved_on(place, after))
