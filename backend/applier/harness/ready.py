# pyright: strict, reportPrivateUsage=false
"""Whether the form is complete: every field read from the page again, before a send."""

from __future__ import annotations

import asyncio
import time
from typing import TYPE_CHECKING, cast

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Frame

from .controls import (
    ASKS_FILE,
    CHOICE_ROLES,
    CV,
    OPTION_SHOWN,
    OPTIONAL,
    PLACEHOLDER,
    SEARCH_FIELD,
    UPLOAD,
    UPLOAD_FAILED,
    UPLOAD_TARGET,
    append_once,
    as_button,
    captcha_open,
    check_this_field,
    click_labels,
    document_for,
    good_news,
    letter_alone,
    name_of,
)
from .execute import (
    StalePage,
    act,
)
from .outcome import ReadyReport
from .page_types import (
    Identity,
    Key,
    PageButton,
    PageState,
    Reading,
    Snapshot,
    identity_of,
)
from .phone import (
    wrong_under,
)

if TYPE_CHECKING:
    from .agent import _Run

_UPLOAD_WAIT_S = 2.0
# What a searchable list of a common library shows as chosen while its input stays empty.
LIST_VALUE = r"""e => {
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
    // A menu of the site that holds nothing but a search or a language is no part of a form.
    const ofForm=e=>!c.ofSite(e) || query(target(e) || e,field).some(f=>!c.around(f));
    const unopened=[
        ...seen('details:not([open])').filter(holds).filter(ofForm)
            .map(e=>name(e.querySelector('summary')||e)),
        ...seen('button[aria-expanded=false],[role=button][aria-expanded=false]')
            .filter(e=>!e.hasAttribute('aria-haspopup') && (target(e) ? holds(target(e)) :
                inForm(e) && asks.test(name(e)))).filter(ofForm).map(name),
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


async def on_show(frame: Frame):
    """A frame the owner cannot see holds nothing to complete."""
    while frame.parent_frame is not None:
        if not await (await frame.frame_element()).is_visible():
            return False
        frame = frame.parent_frame
    return True


async def _left(frame: Frame, node: int, kind: str, value: str) -> str | bool | None:
    """What a field that JobPilot filled held when it left the page; None when nobody saw it."""
    return await frame.evaluate("""([node,kind,value]) => {
        const left=window.__jobpilotHarness?.left?.get(node);
        if(!left || kind==='option') return null;
        if(kind==='button') return left.button===value;
        if(kind==='choice') return left.checked;
        if(kind==='select') return left.selected===value;
        return left.value;
    }""", [node, kind, value])


async def _shows(frame: Frame, node: int, kind: str, value: str, label: str) -> str | bool:
    """What a field that JobPilot filled holds now: its text, or whether the choice is still made."""
    return await frame.evaluate(f"""([node,kind,value,label]) => {{
        const e=window.__jobpilotHarness?.nodes.get(node);
        if(!e?.isConnected) return 'gone';
        if(kind==='button') return window.__jobpilotHarness.buttonShows(e,label,value);
        const box=window.__jobpilotHarness.picker?.(e);
        // A search box of a list holds an answer only as its one chosen entry.
        if(kind==='option' && box) return box.chosen.length===1 && box.chosen[0]===value;
        if(kind==='option') return ({OPTION_SHOWN})(e,value);
        if(kind==='choice') return e.checked===true ||
            e.getAttribute('aria-checked')==='true' ||
            e.getAttribute('aria-pressed')==='true';
        if(kind==='select') return [...e.selectedOptions].map(o=>o.label).join(', ')===value;
        return e.value || e.innerText || '';
    }}""", [node, kind, value, label])


async def check_ready(run: _Run) -> ReadyReport:
    try:
        return await _check_ready(run)
    except PlaywrightError as exc:
        raise StalePage('A frame moved during the ready check') from exc


async def _check_ready(run: _Run) -> ReadyReport:
    readings: dict[Identity, tuple[Snapshot, Reading, bool]] = {}
    missing: list[str] = []
    invalid: list[str] = []
    not_read_back: list[str] = []
    omitted: dict[Identity, str] = {}
    # A page that sends the form with the file may need a moment to say so.
    if run.result.doubt.upload is not None:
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
    shown, snap = False, baseline
    for _ in range(31):
        snap = await run.observation()
        current = {f: s['page_key'][0] for f, s in zip(snap['_frame_refs'], snap['frames']) if s}
        holding = {run.page.main_frame, *(i[0] for i in [*readings, *run.read_back])}
        if snap['url'] != baseline['url'] or any(
            current.get(frame) != documents[frame] for frame in holding & set(documents)
        ):
            raise StalePage('The page moved during the ready check')
        shown |= run.shows_form(snap)
        omitted.update({identity_of(snap, item): item['label'] for item in snap['omitted']})
        for action in [*snap['covered'], *snap['actions'], *snap['uploads']]:
            if 'node' not in action or action.get('kind') == 'scroll':
                continue
            action = cast(Reading, action)
            identity = identity_of(snap, action)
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
            append_once(missing, label + ' (not read: too many controls)')
    run.ready_fields = readings
    # Fields JobPilot can still work on; what was left to the owner stays with him.
    problems: list[Identity] = []
    run.problems = problems
    groups: set[Key] = set()
    missing_groups: set[Key] = set()
    named: set[Identity] = set()
    left_empty: list[str] = []
    cv = None
    await run.settle_answered()
    for identity, (seen, action, covered) in readings.items():
        if identity in run.site_values and not action.get('prefilled') and not action.get(
                'current_value', action.get('value')):
            run.site_values.pop(identity)  # The site emptied it again.
        key, label = run.question_key(seen, action), name_of(action)
        left = key in run.questions and not run.questions[key][2]['settled']
        if left:
            label = run.questions[key][2]['question']
        if 'filled' in action:
            target = await identity[0].evaluate(
                f"node => ({UPLOAD_TARGET})(window.__jobpilotHarness.nodes.get(node))",
                identity[2])
            wanted = document_for(target, {'cv': True, 'letter': True},
                               single_upload=len(seen['uploads']) == 1)
            refusal = await run.upload_failed(identity, emptied=not action['filled'])
            if refusal:
                append_once(invalid, refusal)
            attached = (action['filled'] or await run.upload_shown(identity)) and not refusal
            if wanted == 'cv':
                cv = bool(cv or attached)
            elif not attached and await identity[0].evaluate("""node => {
                const c=window.__jobpilotHarness; return c.required(c.nodes.get(node));
            }""", identity[2]):
                why = run.letter_refused if letter_alone(target) else ''
                append_once(missing, action['label'] + (
                    f' (JobPilot attached no letter of its own: {why})' if why else ''))
                named.add(identity)
            continue
        if covered:
            # An input under its own selected item is still readable. Only a
            # selection bound to this exact node is checked again below.
            binding = run.read_back.get(identity)
            if binding and binding[0] == 'option' and action.get('value') == binding[1]:
                continue
            if action.get('required'):
                append_once(missing, label + ' (covered)')
                named.add(identity)
                if not left:
                    problems.append(identity)
            continue
        kind, role = action.get('kind'), action.get('role')
        value = action.get('current_value', action.get('value', ''))
        if action.get('required') and key not in groups:
            groups.add(key)
            empty = await run.unanswered(seen, action)
            if kind == 'select' and PLACEHOLDER.search(value):
                empty = True
            if empty and (role == 'combobox' or 'expanded' in action) and key in run.answers:
                answer = run.result.answers_used[run.answers[key][0]]['value']
                empty = not await identity[0].evaluate(
                    f"([node,value]) => ({OPTION_SHOWN})("
                    "window.__jobpilotHarness.nodes.get(node),value)",
                    [identity[2], answer])
            elif empty and 'expanded' in action and action.get('prefilled'):
                # A list built from a button shows its value as text, or its prompt.
                empty = not run.states(value)
            elif empty and role == 'combobox':
                chosen = await identity[0].evaluate(
                    f"node => ({LIST_VALUE})(window.__jobpilotHarness.nodes.get(node))",
                    identity[2])
                if chosen:
                    empty = False
                    await run.site_value(identity, f'{label}: {chosen}', False)
            if empty:
                run.site_values.pop(identity, None)
                missing_groups.add(key)
                append_once(missing, label)
                named.add(identity)
                if not left:
                    problems.append(identity)
        elif not action.get('required') and not left and action.get('typed') and not value:
            # Typed text in the search box of a list is no answer, and nobody can say what the
            # site makes of it.
            groups.add(key)
            append_once(missing, label + ' (text was typed and no entry is chosen)')
            named.add(identity)
            problems.append(identity)
        elif not action.get('required') and not left and key not in groups and (
            kind == 'fill' and action.get('role') != 'searchbox'
            and not SEARCH_FIELD.search(label) or kind == 'select' or role == 'radio'
        ):
            groups.add(key)
            if await run.unanswered(seen, action) or (
                kind == 'select' and PLACEHOLDER.search(value)
            ):
                append_once(left_empty, label)
        if action.get('invalid') and identity not in named:
            append_once(invalid, label)
            named.add(identity)
            if not left:
                problems.append(identity)
    page_state: list[tuple[Frame, PageState]] = []
    for frame, document in documents.items():
        if not await on_show(frame):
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
                placeholder = not item['value'] or PLACEHOLDER.search(item['value']) or (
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
                    append_once(left_empty, item['label'])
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
                append_once(missing if item['missing'] else invalid, item['label'])
                named.add(identity)
                if reading and run.question_key(reading[0], reading[1]) not in run.questions:
                    problems.append(identity)
    for identity, (kind, value, label) in run.read_back.items():
        frame, document, node = identity
        if documents.get(frame) != document:
            continue
        kept, wrong = await _shows(frame, node, kind, value, label), None
        if kept == 'gone':
            if kind == 'button' and identity not in run.passed:
                append_once(not_read_back, label)
                continue
            # An earlier step, or the site drew the field again: then the new one must agree.
            again = [] if identity in run.passed else [
                i[2] for i, (_, a, _) in readings.items() if i[:2] == identity[:2]
                and name_of(a) == label and (
                    kind == a.get('kind') if kind in {'fill', 'select'}
                    else kind == 'choice' and a.get('role') in CHOICE_ROLES
                    and value in click_labels(a))]
            if not again:
                # A script can change a value as its step leaves the page: what the field
                # held when it went must still be what JobPilot gave.
                left = await _left(frame, node, kind, value)
                if left is not None and not (
                        run.kept(value, left) if kind == 'fill' else left is True):
                    append_once(not_read_back, label)
                continue
            states = [(other, await _shows(frame, other, kind, value, label)) for other in again]
            kept = False
            for other, state in states:
                if kind != 'fill':
                    kept = state is True
                elif isinstance(state, str) and run.kept(value, state):
                    wrong = await wrong_under(frame, other, value, state)
                    kept = not wrong
                if kept:
                    break
        elif kind == 'fill':
            # A number beside a dialling code is the number only under its own code.
            held, kept = kept, run.kept(value, kept)
            if kept and isinstance(held, str):
                wrong = await wrong_under(frame, node, value, held)
                kept = not wrong
        if not kept:
            append_once(not_read_back, f'{label} ({wrong})' if wrong else label)
            problems.append(identity)
    for text in await run.complaints(readings, named):
        append_once(invalid, text)
    for question in run.result.open_questions:
        if not question.get('settled'):
            append_once(missing, question['question'])
    for name in run.result.interrupted:
        append_once(missing, check_this_field(name, run.result.field_issues.get(name)))
    if await captcha_open(run.page):
        append_once(missing, 'CAPTCHA')
    if not shown:
        append_once(missing, 'The form is no longer shown')
    labels: list[tuple[Frame, PageButton]] = []
    for frame, state in page_state:
        for name in state['unopened']:
            append_once(missing, f'"{name}" was not opened')
        for name in state['unlisted']:
            if not UPLOAD.search(name):  # What asks for a file is judged below.
                append_once(missing, name)
        for name in state['signatures']:
            append_once(missing, name)
        if state['loading']:
            append_once(missing, 'Part of the page is still loading')
        for text in state['alerts']:
            if (UPLOAD_FAILED.search(text) or not good_news(text)) and not any(
                name.casefold() in text.casefold() for name in [*missing, *invalid]
            ):
                append_once(invalid, text)
        if cv is None and 'cv' not in run.result.uploads and any(
            CV.search(text) and ASKS_FILE.search(text) and not OPTIONAL.search(text)
            for text in state['files']
        ):
            cv = False
        labels += [(frame, button) for button in state['buttons']]
    sending = [b for _, b in labels if not b['aside'] and (b['sends'] or run.sends(as_button(b)))]
    if sending and all(b['disabled'] for b in sending):
        append_once(missing, f'"{sending[-1]["label"]}" is still disabled')
    next_step = await run.what_follows(labels, [frame for frame, _ in page_state])
    await run.require_fresh(snap)
    run.ready_snapshot = snap
    run.note_site_values()
    filled = len(run.filled_fields) + len(run.result.uploads) + sum(
        text for _, text in run.site_values.values())
    ready = bool(filled and not (missing or invalid or not_read_back or next_step)
                 and cv is not False and not run.result.maybe_sent)
    return ReadyReport(ready, missing, invalid, not_read_back, filled, cv, next_step,
                       [name for name in left_empty if name not in [*missing, *invalid]])
