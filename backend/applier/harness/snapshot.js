// Adapted from browser-use/jev-ultrafast, jev_ultrafast/snapshot.js (MIT License).
// https://github.com/browser-use/jev-ultrafast
(limits => {
  if (!document.body) return null;
  const cache = window.__jobpilotHarness ||= {ids:new WeakMap(), nodes:new Map(), next:1};
  cache.touched ||= new WeakSet();
  cache.refused ||= new WeakSet();
  // Tells whether typing or choosing sent a form: listeners added by a page script cannot be read.
  cache.submitted ??= 0;
  cache.watched ||= new WeakSet();
  const watch = root => {
    if (cache.watched.has(root)) return;
    cache.watched.add(root);
    root.addEventListener('submit',()=>{cache.submitted++;},true);
  };
  watch(window);
  // Real key and mouse presses in this document, whoever made them; a script cannot fake these.
  if (cache.presses===undefined) {
    cache.presses=0;
    for (const kind of ['keydown','pointerdown'])
      window.addEventListener(kind,e=>{if (e.isTrusted) cache.presses++;},true);
  }
  const identity = e => {
    if (!cache.ids.has(e)) cache.ids.set(e,cache.next++);
    const id=cache.ids.get(e); cache.nodes.set(id,e); return id;
  };
  // What a field that JobPilot filled held when it left the page: a script can change it as
  // its step goes, and the field is then no longer there to be read.
  const clean = text => text.replace(/\s+/g,' ').trim();
  cache.left ||= new Map();
  for (const [id,e] of cache.nodes) if (!e.isConnected) {
    if (cache.touched.has(e)) cache.left.set(id,{
      value:'value' in e ? String(e.value) : e.textContent||'',
      button:e.matches('button[aria-haspopup=listbox]') ? clean(e.textContent||'') : null,
      checked:e.checked===true || ['aria-checked','aria-pressed'].some(a=>e.getAttribute(a)==='true'),
      selected:e.tagName==='SELECT' ? [...e.selectedOptions].map(o=>o.label).join(', ') : null});
    cache.nodes.delete(id);
  }
  const query = (root, selector) => {
    const found=[];
    for (const e of root.querySelectorAll('*')) {
      if (e.matches(selector)) found.push(e);
      if (e.shadowRoot) {
        watch(e.shadowRoot);  // A submit event does not leave its shadow root.
        found.push(...query(e.shadowRoot,selector));
      }
    }
    return found;
  };
  const closest = (e, selector) => {
    while (e) {
      const match=e.closest(selector);
      if (match) return match;
      e=e.getRootNode().host;
    }
    return null;
  };
  // query traverses the shadow roots of the descendants. A component can
  // also put the input and options in its own root or assign them to slots.
  const insideComponent = (host,selector) => host.shadowRoot ?
    [...query(host,selector),...query(host.shadowRoot,selector)] : query(host,selector);
  // A phone component takes the whole international number and displays its
  // national part. Its select options are not prefixes of the current number.
  cache.phoneHost = e => e?.matches('input[type=tel]') && closest(e,'spl-phone-field');
  cache.phoneData = e => {
    const host=cache.phoneHost(e);
    if (!host) return null;
    const codes=[host,...insideComponent(host,'*')].filter(n=>!closest(n,'spl-select-option,[role=option],option,[role=listbox]') &&
      n.checkVisibility({checkVisibilityCSS:true,checkOpacity:true})).flatMap(n=>
        [...n.childNodes].filter(t=>t.nodeType===3).flatMap(t=>
          [...t.data.matchAll(/(?:^|[\s(])\+(\d{1,4})(?=$|[\s)])/g)].map(m=>m[1])));
    try {
      const data=JSON.parse(host.getAttribute('value'));
      return [data.country,data.value,data.internationalFormat,[...new Set(codes)]];
    } catch { return []; }
  };
  const safe = e => !['password','file','hidden'].includes(e.type);
  // Whether a button stands in a dialog box that holds an application form: the button that
  // closes such a box takes the form away with it.
  const formBox = e => {
    const box=closest(e,'dialog,[role=dialog],[role=alertdialog]');
    if (!box) return false;
    const fields=[...box.querySelectorAll('input,select,textarea,[contenteditable="true"]')]
      .filter(f=>!['hidden','button','submit','reset','image','search'].includes(f.type));
    if (!fields.length || fields.some(f=>f.type==='password')) return false;  // a question, a sign-in
    return fields.some(f=>f.type==='file') ||
      fields.filter(f=>!['checkbox','radio'].includes(f.type)).length>1 ||  // not a consent box
      !!box.querySelector('progress,[role=progressbar]') ||
      [...box.querySelectorAll('h1,h2,h3')].some(h=>/apply|postuler|candidat|bewerb/i.test(h.textContent));
  };
  // The browser lets nobody press or fill what stands outside a dialog that it holds modal.
  // Only on a page that is read by its dialog (`site_policy.py#by_dialog`).
  const modals=[...document.querySelectorAll('dialog')].filter(d=>d.matches(':modal'));
  const behind = e => {
    if (!limits.byDialog || modals.length!==1) return false;
    for (let p=e; p; p=p.parentNode||p.host) if (p===modals[0]) return false;
    return true;
  };
  const visible = e => !closest(e,'[aria-hidden="true"],[inert]') && !behind(e) &&
    e.checkVisibility({checkOpacity:true,checkVisibilityCSS:true});
  // Styled forms often hide the native control by clipping it. Text keeps the wider `visible`.
  const shown = e => {
    if (!visible(e)) return false;
    const r=e.getBoundingClientRect(), style=getComputedStyle(e);
    if (!r.width || !r.height) return false;
    const clipped=style.clip.match(/^rect\((.*)\)$/)?.[1].split(/[,\s]+/).map(Number.parseFloat);
    if (clipped && (clipped[2]<=clipped[0] || clipped[1]<=clipped[3])) return false;
    const inset=style.clipPath.match(/^inset\(([^)]+)\)$/)?.[1].split(' round ')[0].split(/\s+/);
    if (inset) {
      const [top,right=top,bottom=top,left=right]=inset;
      const size=(v,n)=>parseFloat(v)*(v.endsWith('%') ? n/100 : 1);
      if (size(top,r.height)+size(bottom,r.height)>=r.height ||
          size(left,r.width)+size(right,r.width)>=r.width) return false;
    }
    return true;
  };
  const nonempty = r => r.width>0 && r.height>0;
  const parent = e => e.assignedSlot || e.parentElement || e.getRootNode().host;
  const ownLabels = e => [...(e.labels||[])].filter(shown);
  const labelAnchor = e => e.tagName==='INPUT' && ['radio','checkbox'].includes(e.type) &&
    !closest(e,'[aria-hidden="true"],[inert]') && ownLabels(e).find(l=>
      !query(l,'[role="radio"],[role="checkbox"],[role="switch"]').some(c=>shown(c) &&
        getComputedStyle(c).pointerEvents!=='none'));
  // A transparent native choice laid over its drawn text is what a click really reaches.
  const overlay = e => {
    if (e.tagName!=='INPUT' || !['radio','checkbox'].includes(e.type) || e.labels?.length ||
        closest(e,'[aria-hidden="true"],[inert]') || !parent(e) || !visible(parent(e)) ||
        !e.checkVisibility({checkVisibilityCSS:true})) return false;
    const r=e.getBoundingClientRect(), style=getComputedStyle(e);
    return r.width>4 && r.height>4 && style.pointerEvents!=='none' && style.clip==='auto' &&
      style.clipPath==='none';
  };
  const usable = e => shown(e) || !!labelAnchor(e) || overlay(e);
  const anchor = e => shown(e) ? e : labelAnchor(e)||e;
  const children = e => e.tagName==='SLOT' ? e.assignedNodes({flatten:true}) :
    (e.shadowRoot||e).childNodes;
  // A label that is tied to nothing names the one field of its row, which it stands before (live
  // 2027-01-02: "First name", "Resume"). With two fields or two such labels nobody can tell.
  const answerable='input:not([type=hidden],[type=button],[type=submit],[type=reset],[type=image]),' +
    'textarea,select,[contenteditable=true],[role=combobox],[role=textbox]';
  const rowLabel = e => {
    if (!e.matches('input,textarea,select') || !e.matches(answerable) ||
        ['radio','checkbox'].includes(e.type)) return null;
    for (let row=e.parentElement, up=0; row && up<5 && !row.matches('form,body'); row=row.parentElement, up++) {
      if (row.querySelectorAll(answerable).length!==1) return null;
      const loose=[...row.querySelectorAll('label:not([for])')].filter(l=>shown(l) && !l.control);
      if (loose.length) return loose.length===1 &&
        loose[0].compareDocumentPosition(e) & Node.DOCUMENT_POSITION_FOLLOWING ? loose[0] : null;
    }
    return null;
  };
  const name = (e,seen=new Set(),inside=false) => {
    if (!e || seen.has(e)) return '';
    seen.add(e);
    const content = () => e.tagName==='INPUT' ? '' : [...children(e)].map(n=>
      n.nodeType===3 ? n.textContent :
      n.nodeType===1 && n.getAttribute('aria-hidden')!=='true' ? name(n,seen,true) : '').join(' ').trim();
    // A link inside a sentence whose own name is its address ("Open https://…") is read as
    // the page shows it: the sentence is what the owner reads. Any other name says what the
    // link is, and stays.
    const shownText=inside && e.matches('a[href]') && !e.hasAttribute('aria-labelledby') &&
      /\bhttps?:\/\//i.test(e.getAttribute('aria-label')||'') ? content() : '';
    if (/\p{L}/u.test(shownText)) return shownText;
    const referenced=(e.getAttribute('aria-labelledby')||'').split(/\s+/)
      .map(id=>name(e.getRootNode().getElementById?.(id)||document.getElementById(id),seen))
      .filter(Boolean).join(' ');
    // Live 2027-01-02: 'Salary ?<a style="color: red;">*</a>' as the name, markup and all.
    const own=(e.getAttribute('aria-label')||'').replace(/<\/?[a-z][a-z0-9]*(?:\s[^<>]*)?>/gi,' ');
    return referenced || own.trim() ||
      [...(e.labels||[])].map(l=>name(l,seen)).filter(Boolean).join(' ') ||
      name(rowLabel(e),seen) ||
      (['button','submit','reset'].includes(e.type) ? e.value : '') || e.getAttribute('alt') ||
      shownText || content() ||
      e.getAttribute('title') || e.getAttribute('placeholder') || '';
  };
  const clip = value => value.replace(/\s+/g,' ').trim().slice(0,limits.label_chars);
  const roles=['button','link','checkbox','radio','switch','tab','menuitem','menuitemradio',
    'option','gridcell','combobox','textbox','searchbox','spinbutton'];
  const selector='a[href],button,input,textarea,select,summary,[contenteditable="true"],'+
    roles.map(role=>'[role="'+role+'"]').join(',');
  const viewportOverflow = () => {
    const overflow=getComputedStyle(document.documentElement).overflowY;
    return overflow==='visible' ? getComputedStyle(document.body).overflowY : overflow;
  };
  // Overflow has no effect on these boxes. Custom elements are inline by default.
  const boxless=/^(?:inline|contents|(?:inline-)?table|table-(?:row|column|(?:row|header|footer|column)-group))$/;
  const scroller = e => {
    const style=getComputedStyle(e);
    return e!==document.documentElement && ['auto','scroll'].includes(style.overflowY) &&
      !boxless.test(style.display) &&
      !(e===document.body && getComputedStyle(document.documentElement).overflowY==='visible');
  };
  // A modal dialog or open popover is drawn above the page: no ancestor clips it.
  const topLayer = e => e.matches(':modal,:popover-open');
  const scrollingAncestors = e => {
    const found=[];
    if (topLayer(e)) return found;
    let position=getComputedStyle(e).position;
    for (let p=parent(e); p; p=parent(p)) {
      const style=getComputedStyle(p);
      const contains=style.transform!=='none' || style.perspective!=='none' || style.filter!=='none';
      const top=topLayer(p);
      if (position==='fixed' && !contains) {
        if (top) break;
        continue;
      }
      if (position==='absolute' && style.position==='static' && !contains) continue;
      if (scroller(p)) found.push(p);
      if (top) break;
      position=style.position;
    }
    return found;
  };
  const windowClip = () => ({left:0,top:0,right:innerWidth,bottom:innerHeight});
  const intersect = (a,b) => ({left:Math.max(a.left,b.left),top:Math.max(a.top,b.top),
    right:Math.min(a.right,b.right),bottom:Math.min(a.bottom,b.bottom)});
  const paddingBox = e => {
    const r=e.getBoundingClientRect(), left=r.left+e.clientLeft, top=r.top+e.clientTop;
    return {left,top,right:left+e.clientWidth,bottom:top+e.clientHeight};
  };
  const ancestorClip = e => scrollingAncestors(e).reduce(
    (rect,p)=>intersect(rect,paddingBox(p)),windowClip());
  const scrollClip = e => intersect(paddingBox(e),ancestorClip(e));
  const inside = (r,x,y) => x>=r.left && x<r.right && y>=r.top && y<r.bottom;
  const points = r => {
    if (r.right<=r.left || r.bottom<=r.top) return [];
    const found=[];
    for (const y of [0.5,0.02,0.25,0.75,0.98])
      for (const x of [0.5,0.02,0.25,0.75,0.98])
        found.push({x:r.left+x*(r.right-r.left),y:r.top+y*(r.bottom-r.top)});
    return found;
  };
  const scrollContents = () => {
    const found=new Map();
    for (const e of query(document,selector+',iframe')) {
      if ((!safe(e) && e.type!=='file') || !(visible(e)||usable(e))) continue;
      for (const p of scrollingAncestors(anchor(e))) {
        if (!found.has(p)) found.set(p,[]);
        found.get(p).push(e);
      }
    }
    return found;
  };
  const scrollState = () => [...scrollContents().keys()].filter(e=>e.scrollTop!==0)
    .map(e=>[identity(e),e.scrollTop]);
  const role = e => {
    const explicit=e.getAttribute('role');
    if (roles.includes(explicit)) return explicit;
    if (cache.entries.has(e)) return 'option';
    if (e.tagName==='BUTTON' || e.tagName==='SUMMARY') return 'button';
    if (e.tagName==='A') return 'link';
    if (e.tagName==='SELECT') return 'combobox';
    if (e.tagName==='TEXTAREA' || e.isContentEditable) return 'textbox';
    if (e.tagName==='INPUT') {
      if (['checkbox','radio'].includes(e.type)) return e.type;
      if (['button','submit','reset','image'].includes(e.type)) return 'button';
      if (e.type==='search') return 'searchbox';
      if (e.type==='number') return 'spinbutton';
      if (['text','email','url','tel'].includes(e.type)) return 'textbox';
    }
    return null;
  };
  // A search box of a list: what is typed there is no answer. The page shows the entries that
  // are chosen in a list of its own beside the box ("items selected"), or their number.
  const chosenWords=/(?<!\p{L})(?:selected|sélectionn\p{L}*|ausgewählt\p{L}*)(?!\p{L})/iu;
  const chosenCount=new RegExp('^(\\d+) (?:items?|options?|entr(?:y|ies)|values?|éléments?|valeurs?|'+
    'elemente?|optionen|einträge?|werte?) (?:selected|sélectionnée?s?|ausgewählt)$','iu');
  const listName = l => l.getAttribute('aria-label') || references(l,'aria-labelledby')
    .map(n=>n.textContent).join(' ');
  const otherField='input:not([type=hidden]),textarea,select,[role=combobox],[aria-haspopup=listbox]';
  // Without a form model, and on account pages, there are no such boxes either.
  cache.readsPickers=limits.lists ?? cache.readsPickers ?? true;
  const picker = e => {
    // The own form of a job site that was read live (`by_dialog`) keeps its own reading.
    if (limits.byDialog || !cache.readsPickers || e?.tagName!=='INPUT' || !['text','search'].includes(e.type) ||
        e.getAttribute('role')==='combobox' || !(e.type==='search' || e.enterKeyHint==='search' ||
        /^\s*(?:search|recherch|such)/i.test(e.placeholder))) return null;
    let box=null;
    for (let p=parent(e), up=0; p && up<8 && !p.matches('form,body,html,dialog,[role="dialog"]');
        p=parent(p), up++) {
      if (query(p,otherField).some(f=>f!==e)) break;
      box=p;
    }
    if (!box) return null;
    const lists=query(box,'[role="listbox"]').filter(l=>chosenWords.test(listName(l)));
    const said=query(box,'*').filter(n=>!n.children.length).map(n=>clean(n.textContent))
      .find(text=>chosenCount.test(text));
    if (!lists.length && !said) return null;
    const chosen=lists.flatMap(l=>query(l,'[role="option"]')).map(o=>clean(o.innerText||'') ||
      clean(o.getAttribute('aria-label')||'').replace(/,\s*(?:press|appuyez|drücken)\b.*$/i,''));
    // A number without the entries: something is chosen, and nobody can tell what.
    if (!chosen.length && said && Number(said.match(/^\d+/)[0])>0) chosen.push(said);
    return {chosen,box,lists};
  };
  cache.picker=picker;
  cache.nameOf=e=>clean(name(e)) || clean(context(e).text);
  // The list that such a box opens may stand anywhere in the page, and its entries may have
  // no role. It is the one list that is shown since the box got the focus, or the one that
  // the box names. A list that stood there before, or that another control names, is not it.
  cache.entries ||= new WeakMap();
  cache.standing ||= new Map();
  const shownLists = () => {
    const lists=query(document,'[role="listbox"]').filter(l=>shown(l) &&
      !chosenWords.test(listName(l)));
    return lists.filter(l=>!lists.some(o=>o!==l && o.contains(l)));
  };
  const listButton = e => !limits.byDialog && cache.readsPickers &&
    e.matches('button[type=button][aria-haspopup=listbox]') && !cache.ofSite(e);
  cache.rememberLists=()=>{cache.standing=new Map(shownLists().map(l=>[l,l.textContent]));};
  cache.cityBox = e => e?.matches('input') && closest(e,'spl-autocomplete');
  // A selected chip may cover the whole input. Its own prompt icon opens the list
  // without deleting the selection. Both the icon and the detached popup name this widget.
  const widget = e => {
    const box=e.closest('[data-automation-id=multiSelectContainer]');
    return box?.id && box.id===e.getAttribute('data-uxi-multiselect-id') ? box : null;
  };
  cache.promptIcon = e => {
    const box=widget(e);
    if (!box || !picker(e) || !cache.usable(e) || e.readOnly || e.matches(':disabled,[aria-disabled=true]'))
      return null;
    const icons=query(box,'span[data-automation-id=promptIcon]').filter(i=>widget(i)===box);
    const i=icons[0], control='input,select,textarea,button,a,label,[role=button],[role=link],[role=option]';
    return icons.length===1 && !i.closest(control) && !i.querySelector(control) &&
      !cache.entrySubmits(i) && i.checkVisibility({checkOpacity:true,checkVisibilityCSS:true}) ? i : null;
  };
  cache.openList = (owner=cache.lastPicker) => {
    // The suggestions belong to this component even across an open shadow root.
    const host=cache.cityBox(owner);
    if (owner?.isConnected && host && insideComponent(host,'input').length===1) {
      const options=insideComponent(host,'spl-select-option').filter(shown);
      return options.length ? host : null;
    }
    if (!owner?.isConnected || !(picker(owner) || listButton(owner))) return null;
    const lists=shownLists(), named=['aria-controls','aria-owns'].flatMap(a=>references(owner,a));
    const binding=l=>l.closest('[data-associated-widget]')?.getAttribute('data-associated-widget');
    const box=widget(owner);
    if (box) {
      const bound=lists.filter(l=>binding(l)===box.id);
      return bound.length===1 ? bound[0] : null;
    }
    const own=lists.filter(l=>named.some(n=>n===l || n.contains(l)));
    if (own.length) return own.length===1 ? own[0] : null;
    if (listButton(owner) && (owner.matches('[aria-controls],[aria-owns]') ||
        owner.getAttribute('aria-expanded')==='false' || query(document,'[aria-expanded=true]').some(
        e=>e!==owner && e.matches('[aria-haspopup=listbox],[role=combobox]')))) return null;
    const free=lists.filter(l=>!binding(l) && cache.standing.get(l)!==l.textContent &&
      !query(document,'[aria-controls],[aria-owns]').some(c=>c!==owner &&
        ['aria-controls','aria-owns'].some(a=>references(c,a).some(n=>n===l || n.contains(l)))));
    return free.length===1 ? free[0] : null;
  };
  cache.rows = list => {
    if (list.matches('spl-autocomplete')) return insideComponent(list,'spl-select-option').filter(shown);
    const named=query(list,'[role="option"]').filter(shown);
    if (named.length) return named;
    const texts=query(list,'*').filter(e=>!e.matches('script,style') && shown(e) &&
      [...e.childNodes].some(n=>n.nodeType===3 && clean(n.data)));
    return texts.filter(e=>!texts.some(o=>o!==e && o.contains(e)));
  };
  if (!cache.focusWatched) {
    cache.focusWatched=true;
    document.addEventListener('focusin',event=>{
      const e=event.composedPath()[0];
      if (e?.nodeType!==1) return;
      if (cache.picker(e)) cache.lastPicker=e;
      else if (e.matches('input,textarea,select,button,a[href],[role=combobox]') &&
        !e.closest('[role="listbox"]')) cache.lastPicker=null;
    },true);
  }
  const submitPattern=new RegExp(limits.submit_pattern,'i');
  // Only inline handlers can be read; addEventListener leaves no trace.
  const sends = handlers => handlers
    .some(handler=>/\b(?:requestSubmit|submit)\s*\(/.test(String(handler||'')));
  // Input events bubble, so a handler of the form or of any element around the field counts too.
  const inputSubmits = e => {
    const events=['change','input','blur','focusout','keyup','keydown','keypress','beforeinput'];
    if (e.tagName==='INPUT' && ['button','submit','reset','image'].includes(e.type) ||
        !(['INPUT','TEXTAREA','SELECT'].includes(e.tagName) || e.isContentEditable)) return false;
    if (['radio','checkbox'].includes(e.type)) events.push('click');
    for (let p=e; p; p=parent(p))
      if (sends(events.flatMap(name=>[p['on'+name],p.getAttribute('on'+name)]))) return true;
    return false;
  };
  // A choice built from a button or a link: its click handler can send the form as well.
  const clickSubmits = e => {
    if (!['button','link','radio','checkbox','switch','option','menuitemradio'].includes(role(e)))
      return false;
    for (let p=e; p; p=parent(p)) if (sends([p.onclick,p.getAttribute('onclick')])) return true;
    return false;
  };
  const submitType = e => (e.tagName==='INPUT' && ['submit','image'].includes(e.type)) ||
    (e.tagName==='BUTTON' && e.type==='submit' && !!e.form);
  const submits = e => submitType(e) ||
    inputSubmits(e) || clickSubmits(e) ||
    (['button','link'].includes(role(e)) &&
      (submitPattern.test(name(e)) || submitPattern.test(e.innerText||'')));
  const formControl = e => e.type==='file' || e.tagName==='IFRAME' || submits(e) ||
    ['combobox','textbox','searchbox','spinbutton'].includes(role(e)) ||
    !!closest(e,'form,dialog,[role="dialog"]');
  const files = e => [...(e.files||[])].map(f=>[f.name,f.size,f.lastModified]);
  // An entry of a list can be a button of the form, or hold or stand in one: it sends.
  cache.entrySubmits=e=>[e,...query(e,'*')].some(submits) || !!submits(closest(e,'button,a')||e);
  // A field that is parked beside the page (left:-5000px) is out of reach for a person too.
  const reachable = e => {
    let {right,bottom}=anchor(e).getBoundingClientRect();
    for (let p=parent(anchor(e)); p; p=parent(p)) { right+=p.scrollLeft; bottom+=p.scrollTop; }
    return right>0 && bottom>0;
  };
  cache.pageKey=()=>[performance.timeOrigin,location.href,scrollX,scrollY,innerWidth,innerHeight,
    query(document,'input,textarea,select').filter(e=>safe(e)||e.type==='file')
      .map(e=>[identity(e),e.value,e.checked,e.selectedIndex,e.disabled,e.readOnly,files(e)]),
    scrollState()];
  cache.guard=(e,upload=false)=>{
    if (!e?.isConnected || (upload ? e.type!=='file' : !safe(e)||!usable(e))) return null;
    const scope=closest(e,'form,dialog,[role="dialog"],article,li,tr,[role="row"]') ||
      e.parentElement || e.getRootNode().host;
    return [identity(e),role(e),name(e),e.value??null,e.checked??null,e.selectedIndex??null,
      e.readOnly??null,e.matches(':disabled'),e.getAttribute('aria-disabled'),
      e.getAttribute('aria-expanded'),e.getAttribute('aria-checked'),e.getAttribute('aria-selected'),
      e.getAttribute('href'),scope?.innerText?.slice(0,6000)||'',submits(e),files(e),
      e.tagName==='SELECT' ? [...e.options].map(o=>[o.value,o.label,o.disabled,
        !!o.closest('optgroup[disabled]')]) : null, e.innerText||'',
      field(e)||yesNo(e) ? context(e).text : '', picker(e)?.chosen ?? null,
      affirmation(e) ? linksOf(e,context(e)) : null];
  };
  cache.visible=visible;
  cache.usable=usable;
  cache.anchor=anchor;
  cache.closest=closest;
  cache.ancestorClip=ancestorClip;
  const deepestHit = (x,y) => {
    let hit=document.elementFromPoint(x,y);
    while (hit?.shadowRoot) {
      const inner=hit.shadowRoot.elementFromPoint(x,y);
      if (!inner || inner===hit) break;
      hit=inner;
    }
    return hit;
  };
  cache.hitTest=(e,x,y)=>{
    let hit=deepestHit(x,y);
    while (hit) {
      if (e===hit || e.contains(hit)) return true;
      hit=parent(hit);
    }
    return false;
  };
  const choice = e => ['radio','checkbox','switch'].includes(role(e));
  const centre = r => ({x:r.left+r.width/2,y:r.top+r.height/2});
  // The chosen entry sometimes sits directly on its search input. Never press the
  // entry or its delete icon. The input itself can still receive focus.
  cache.underSelection=e=>{
    const pick=picker(e);
    if (pick?.chosen.length!==1 || !shown(e) || e.readOnly || e.matches(':disabled') ||
        closest(e,'[aria-disabled=true],[aria-readonly=true]') || submits(e)) return false;
    const {x,y}=centre(e.getBoundingClientRect());
    return inside(ancestorClip(e),x,y) && pick.lists.some(l=>l.contains(deepestHit(x,y)));
  };
  cache.clickPoint=e=>{
    const labels=ownLabels(e), isChoice=choice(e);
    const accepts = ({x,y}, target) => {
      if (!inside(windowClip(),x,y) || !inside(ancestorClip(target),x,y)) return false;
      for (let hit=deepestHit(x,y); hit; hit=parent(hit)) {
        if (hit===e) return true;
        if (labels.includes(hit)) return true;
        if (hit.matches(selector) && (isChoice || !e.contains(hit))) return false;
      }
      return false;
    };
    const rect=e.getBoundingClientRect();
    if (nonempty(rect)) {
      const candidates=[centre(rect),...[...e.getClientRects()].filter(nonempty).map(centre)];
      const found=candidates.find(p=>accepts(p,e));
      if (found) return found;
    }
    if (!isChoice) return picker(e) ?
      points(rect).find(({x,y})=>inside(ancestorClip(e),x,y) && deepestHit(x,y)===e) || null : null;
    if (e.tagName!=='INPUT' && query(e,selector).length) {
      const found=points(rect).find(p=>accepts(p,e));
      if (found) return found;
    }
    for (const label of labels) {
      const candidates=[...label.getClientRects()].flatMap(points);
      const walk = node => {
        for (const child of children(node)) {
          if (child.nodeType===1 && !child.matches(selector)) walk(child);
          else if (child.nodeType===3 && child.textContent.trim()) {
            const range=document.createRange(); range.selectNodeContents(child);
            candidates.push(...[...range.getClientRects()].filter(nonempty).map(centre));
          }
        }
      };
      walk(label);
      const found=candidates.find(p=>accepts(p,label));
      if (found) return found;
    }
    return null;
  };
  cache.scrollPoints=e=>points(e ? scrollClip(e) : windowClip()).filter(({x,y})=>{
    let hit=deepestHit(x,y);
    if (!hit) return false;
    while (hit && !(scroller(hit) && hit.scrollHeight>hit.clientHeight+2)) hit=parent(hit);
    return (hit||null)===(e||null);
  });
  const plain=s=>String(s||'').normalize('NFD').replace(/[\u0300-\u036f]/g,'').toLowerCase();
  // A text box that only a robot fills in. A person leaves it empty, and so does JobPilot.
  const isTrap=e=>e.tagName==='INPUT' && ['text','email','tel','url'].includes(e.type) && !e.required &&
    new RegExp(limits.trap,'i').test(plain([name(e),e.name,e.id,e.placeholder,
      e.getAttribute('data-automation-id')].join(' ')));
  const allControls=query(document,selector).filter(e=>!isTrap(e));
  // A password shown as text, or a code, stays private; a field that was one is remembered.
  cache.secret ||= new WeakSet();
  const secretName=/passw|pwd|passcode|kennwort|mot[\s_-]*de[\s_-]*passe|\bmdp\b|\botp\b|one[\s_-]?time|(?:verification|security|confirmation|sms|2fa)[\s_-]?code|code[\s_-]de[\s_-](?:v[ée]rification|s[ée]curit[ée]|confirmation)|(?:best[äa]tigungs|sicherheits)code/i;
  const secret = e => {
    if (e.tagName!=='INPUT' || ['checkbox','radio','button','submit','reset','image','file','hidden']
        .includes(e.type)) return false;
    if (e.type==='password') cache.secret.add(e);
    return cache.secret.has(e) ||
      /\b(?:current-password|new-password|one-time-code)\b/.test(e.autocomplete||'') ||
      secretName.test([e.name,e.id,name(e)].join(' '));
  };
  // A link that leads to another address.
  const leads = e => e.tagName==='A' && /^https?:/.test(e.href) && !e.hasAttribute('download') &&
    e.href.split('#')[0]!==location.href.split('#')[0];
  const field = e => ['TEXTAREA','SELECT'].includes(e.tagName) ||
    e.tagName==='INPUT' && !['button','submit','reset','image'].includes(e.type) || choice(e) ||
    ['combobox','textbox','searchbox','spinbutton','option'].includes(role(e)) ||
    // A toggle that is a link, "Save this job", answers nothing.
    e.hasAttribute('aria-pressed') && !leads(e) || e.getAttribute('aria-haspopup')==='listbox';
  const fields=allControls.filter(e=>safe(e) && field(e));
  const radioSet = e => e.tagName==='INPUT' && e.type==='radio' && e.name ?
    fields.filter(c=>c.tagName==='INPUT' && c.type==='radio' && c.name===e.name &&
      c.form===e.form && c.getRootNode()===e.getRootNode()) : [e];
  const fieldKey = e => radioSet(e)[0];
  // The words of a radio button or checkbox that has no label: those in the smallest box that
  // holds nothing else to operate, or right after it in a row of choices.
  const options=new Map();
  const option = e => {
    if (!options.has(e)) options.set(e,findOption(e));
    return options.get(e);
  };
  const findOption = e => {
    if (e.tagName!=='INPUT' || !['radio','checkbox'].includes(e.type)) return null;
    // A choice that carries the name of its question says beside it which answer it is: the
    // words beside it are its own, and its name is the question. The name is the question
    // when the title before the group says the same, or when another answer has it too.
    const asked=clean(name(e)), refs=asked ? references(e,'aria-labelledby') : [];
    if (asked && !(refs.length && e.type==='radio' && (titleBefore(e,asked) ||
        radioSet(e).some(c=>c!==e &&
          c.getAttribute('aria-labelledby')===e.getAttribute('aria-labelledby'))))) return null;
    for (let p=parent(e); p && !p.matches('td,th,tr,fieldset,form,body,[role="group"],[role="radiogroup"]');
        p=parent(p)) {
      if (allControls.some(c=>c!==e && p.contains(c))) break;
      if (refs.some(r=>r.contains(p) || p.contains(r))) break;
      const text=textWithoutControls(p);
      if (text) return text.length<=200 ? {text,box:p,asked} : null;
    }
    if (asked) return null;
    const first=[...children(parent(e))].find(n=>n.nodeType===1 || clean(n.textContent||''));
    if (first?.nodeType!==1 || !first.matches(selector)) return null;
    let text='';
    for (let n=e.nextSibling; n && !(n.nodeType===1 &&
        (n.matches(selector) || query(n,selector).length)); n=n.nextSibling)
      if (n.nodeType===3 || n.nodeType===1 && rendered(n)) text+=' '+n.textContent;
    text=clean(text);
    return text && text.length<=200 ? {text,box:null} : null;
  };
  const within = (root,e) => {
    const box=closest(e,'label')?.contains(e) ? closest(e,'label') : option(e)?.box;
    return box && root.contains(box) ? box : e;
  };
  const pseudo = (e,kind) => {
    // The text after a slash is the alternative one: "*" / "".
    const text=getComputedStyle(e,kind).content.replace(/\s+\/\s+(["']).*\1$/,'');
    return text==='none' || text==='normal' ? '' : text.replace(/^['"]|['"]$/g,'');
  };
  // The option text after an earlier control is not a question for the next one.
  const otherLabel = n => n.tagName==='LABEL' && n.control &&
    !!(n.control.compareDocumentPosition(n)&Node.DOCUMENT_POSITION_FOLLOWING) &&
    !n.contains(n.control);
  const requiredNote=/^\s*\*.*(?:required|mandatory|obligatoire|pflicht|erforderlich)/i;
  const rendered = n => getComputedStyle(n).display==='contents' ||
    n.checkVisibility({checkOpacity:true,checkVisibilityCSS:true});
  const textWithoutControls = (root,range=null,raw=false) => {
    const parts=[];
    const walk = e => {
      if (raw && (!range || range.intersectsNode(e))) parts.push(pseudo(e,'::before'));
      for (const n of children(e)) {
        if (n.nodeType===3 && (!range || range.intersectsNode(n))) parts.push(n.textContent);
        else if (n.nodeType===1 && !n.matches(selector+',script,style') && !(range && otherLabel(n)) &&
            !requiredNote.test(n.textContent) &&
            (raw || n.getAttribute('aria-hidden')!=='true') && rendered(n)) walk(n);
      }
      if (raw && (!range || range.intersectsNode(e))) parts.push(pseudo(e,'::after'));
    };
    walk(root); return clean(parts.join(' '));
  };
  const before = (root,e,raw=false) => {
    const end=within(root,e), range=document.createRange();
    range.selectNodeContents(root);
    const previous=allControls.filter(c=>root.contains(c) && c!==e &&
      !end.contains(c) && (c.compareDocumentPosition(end)&Node.DOCUMENT_POSITION_FOLLOWING)).at(-1);
    if (previous) range.setStartAfter(within(root,previous));
    range.setEndBefore(end);
    return textWithoutControls(root,range,raw);
  };
  const yesNo = e => e.tagName==='BUTTON' && /^(?:yes|no|oui|non|ja|nein)$/i.test(clean(name(e)));
  // First control of a run of similar choices with no text between them.
  const heads=new Map();
  const runHead = e => {
    if (!heads.has(e)) heads.set(e,findHead(e));
    return heads.get(e);
  };
  const findHead = e => {
    const kind = c => yesNo(c) ? 'yesno' : role(c);
    let first=radioSet(e)[0];
    for (let i=allControls.indexOf(first)-1; i>=0; i--) {
      const previous=allControls[i];
      if (kind(previous)!==kind(e) || e.type==='radio' && e.name && previous.name!==e.name) break;
      let root=parent(within(first.getRootNode(),first));
      while (root && !root.contains(previous)) root=parent(root);
      if (!root || before(root,first)) break;
      first=previous;
    }
    return first;
  };
  const references = (e,attr) => (e.getAttribute(attr)||'').split(/\s+/).filter(Boolean)
    .map(id=>e.getRootNode().getElementById?.(id)||document.getElementById(id)).filter(Boolean);
  const groupName = e => {
    const refs=references(e,'aria-labelledby');
    if (refs.length) return {text:refs.map(n=>name(n)).join(' '),sources:refs};
    if (e.getAttribute('aria-label')) return {text:e.getAttribute('aria-label'),sources:[e]};
    const legend=[...e.children].find(c=>c.tagName==='LEGEND');
    if (legend) return {text:name(legend),sources:[legend]};
    const first=allControls.find(c=>e.contains(c));
    return {text:e.matches('[role="group"],[role="radiogroup"]') && first ? before(e,first) : '',
      mark:first ? before(e,first,true) : '',sources:[]};
  };
  const rowName = row => {
    const header=row.querySelector('th[scope="row"],[role="rowheader"]') ||
      [...row.children].find(c=>c.matches('td,th,[role="cell"],[role="gridcell"]') &&
        !allControls.some(e=>c.contains(e)));
    return {text:header ? name(header) : '',sources:header ? [header] : []};
  };
  // A bare affirmation needs a statement of its own. An explicit description
  // or a single title and checkbox in one block can supply it. Do not search
  // the form for a privacy link, or skip intervening controls.
  const affirmation = e => ['checkbox','switch'].includes(role(e)) &&
    /^\s*(?:j['’]accepte|i agree|ich stimme zu)[\s*.!]*$/i.test(clean(name(e)));
  const statementOf = e => {
    const ids=(e.getAttribute('aria-describedby')||'').trim().split(/\s+/).filter(Boolean);
    let sources=references(e,'aria-describedby');
    if (ids.length!==sources.length) return null;
    if (!ids.length) {
      const row=e.closest('label') || e, box=row.parentElement;
      if (!box || box.matches('body,form,footer,nav,aside') ||
          query(box,selector).some(n=>n!==e && !n.matches('a[href]'))) return null;
      const label=e.labels?.length===1 && e.labels[0]===row.nextElementSibling ? e.labels[0] : null;
      const title=row.previousElementSibling;
      if (!title?.matches('p,div,span,strong,h1,h2,h3,h4,h5,h6,a[href],[role=heading]') ||
          [...box.childNodes].some(n=>n!==row && n!==title && n!==label &&
            (n.nodeType===1 && rendered(n) || n.nodeType===3 && clean(n.data)))) return null;
      sources=[title];
    }
    if (sources.some(n=>!shown(n) || n.contains(e) || closest(n,'footer,nav,aside,[aria-hidden=true]') ||
        query(n,selector).some(c=>!c.matches('a[href]')))) return null;
    const text=clean(sources.map(n=>n.innerText).join(' '));
    return text && text.length<=2000 ? {text,sources} : null;
  };
  const context = e => {
    const owner=cache.entries.get(e);
    if (owner?.isConnected) return {text:name(owner) || context(owner).text,sources:[],skipped:[]};
    const skipped=[], isChoice=choice(e)||e.hasAttribute('aria-pressed')||yesNo(e);
    if (['option','menuitem','menuitemradio'].includes(role(e))) {
      const list=closest(e,role(e)==='option' ? '[role="listbox"]' : '[role="menu"]');
      // Lists drawn one after the other can share an id: the control that is open owns the list.
      const named=list ? allControls.filter(c=>['aria-controls','aria-owns'].some(attr=>
        references(c,attr).includes(list))) : [];
      const isOpen=c=>c.getAttribute('aria-expanded')==='true';
      const open=allControls.filter(c=>isOpen(c) && !list?.contains(c) &&
        (role(c)==='combobox' || c.hasAttribute('aria-haspopup')) &&
        // One that names another list does not own this one.
        !['aria-controls','aria-owns'].some(attr=>references(c,attr).some(l=>
          l!==list && l.id!==list?.id)));
      const owner=named.find(isOpen) || (open.length===1 && named.every(c=>
        c.getAttribute('aria-expanded')==='false') ? open[0] : named[0]);
      const text=list && (references(list,'aria-labelledby').map(n=>name(n)).join(' ') ||
        list.getAttribute('aria-label') || list.getAttribute('title')) || (owner ? name(owner) : '');
      return {text,sources:[],skipped};
    }
    const own=option(e);
    if (own?.asked) return {text:own.asked,mark:titleBefore(e,own.asked),
      sources:references(e,'aria-labelledby'),skipped};
    for (let p=parent(e); p; p=parent(p)) {
      let candidate;
      if (p.matches('fieldset,[role="group"],[role="radiogroup"]')) {
        candidate=groupName(p);
        const members=fields.filter(c=>p.contains(c)), count=new Set(members.map(fieldKey)).size;
        const mixed=members.some(c=>fieldKey(c)!==fieldKey(e) &&
          (!choice(c) || !choice(e) || c.type==='radio' && !radioSet(e).includes(c)));
        // Two radio sets or two Yes/No pairs under one legend are two questions.
        const several=!p.matches('[role="radiogroup"]') && (yesNo(e) ?
          allControls.some(c=>p.contains(c) && yesNo(c) && runHead(c)!==runHead(e)) :
          e.type==='radio' && members.some(c=>c.type==='radio' && runHead(c)!==runHead(e)));
        if (several || count>3 && (!isChoice || mixed)) { skipped.push(candidate); continue; }
      } else if (p.matches('tr,[role="row"]') && (isChoice || !name(e))) candidate=rowName(p);
      if (candidate?.text) return {...candidate,skipped};
    }
    if (affirmation(e)) {
      const own=statementOf(e);
      return {...(own || {text:'',sources:[]}),skipped};
    }
    if (role(e)==='radio' || yesNo(e)) {
      const first=runHead(e);
      let root=parent(within(first.getRootNode(),first));
      while (root && !before(root,first)) root=parent(root);
      return {text:root ? before(root,first) : '',mark:root ? before(root,first,true) : '',
        sources:[],skipped};
    }
    return {text:'',sources:[],skipped};
  };
  // The title drawn before a group of choices, when it repeats their question: with or
  // without a mark, and the mark counts.
  const titleNode = e => {
    const group=closest(e,'fieldset,[role="group"],[role="radiogroup"]');
    const title=group && sibling(group,'previousSibling');
    return title && title.nodeType===1 && !query(title,'input,select,textarea,button').length ?
      title : null;
  };
  const titleBefore = (e,asked) => {
    const title=titleNode(e);
    if (!title) return '';
    const bare=text=>text.replace(/\s+/g,''), said=bare(title.textContent);
    const rest=said.slice(bare(asked).length);
    return said.startsWith(bare(asked)) && (!rest || markOnly.test(rest)) ?
      clean(title.textContent) : '';
  };
  // The pages that the words of a choice link to, and what each link says besides the words
  // it shows: its name for a reader, its tooltip, its description. One more than the 20 that
  // anybody judges, so that a longer list is seen.
  const linksOf = (e,ctx) => {
    const links=[...new Set([e,...(e.labels||[]),...references(e,'aria-labelledby'),
      ...ctx.sources,...(option(e)?.box ? [option(e).box] : []),
      ...(ctx.mark && option(e)?.asked ? [titleNode(e)] : [])].flatMap(n=>n.matches('a[href]') ? [n] : query(n,'a[href]')))]
      .map(a=>({text:clean(a.textContent),href:a.href,
        said:[a.getAttribute('aria-label')||'',a.getAttribute('title')||'',
          ...references(a,'aria-describedby').map(n=>n.textContent)].map(clean).filter(Boolean)}));
    // The title before a group repeats the links of its question: each one is listed once.
    const seen=new Set();
    return links.filter(link=>!seen.has(JSON.stringify(link)) && seen.add(JSON.stringify(link)))
      .slice(0,21);
  };
  const columnName = e => {
    const cell=closest(e,'td,th'), table=cell && closest(cell,'table');
    const row=table && (table.tHead?.rows[0] || table.rows[0]);
    return row?.cells[cell.cellIndex] ? name(row.cells[cell.cellIndex]) : '';
  };
  const nearby = (e,ctx) => {
    let container=parent(e);
    while (container && (container.matches('label') || !textWithoutControls(container)))
      container=parent(container);
    const members=container ? fields.filter(c=>container.contains(c)) : [];
    let text='';
    if (container && choice(e)) {
      const first=runHead(e);
      while (container && !(container.contains(first) && before(container,first)))
        container=parent(container);
      text=container ? before(container,first) : '';
    } else if (container)
      text=members.length>1 ? before(container,e) : textWithoutControls(container);
    return clean([...references(e,'aria-describedby').filter(rendered).map(n=>n.textContent),
      ...ctx.skipped.map(c=>c.text),text].filter(Boolean).join(' ')).slice(0,2000);
  };
  // What a button belongs to: "Accept" on a cookie banner is not "Accept" on a notice.
  const surround = e => {
    let box=closest(e,'dialog,[role="dialog"],[role="alertdialog"],[aria-modal="true"]') || parent(e);
    while (box && box!==document.documentElement && !textWithoutControls(box)) box=parent(box);
    if (!box || box===document.documentElement) return {};
    const named=closest(e,'fieldset,[role="group"],dialog,[role="dialog"],[role="alertdialog"]');
    return {surround:clean((named ? groupName(named).text : '')+' '+textWithoutControls(box)).slice(0,2000),
      surround_fields:allControls.some(c=>box.contains(c) && c.type!=='hidden' &&
        ['textbox','searchbox','spinbutton','combobox'].includes(role(c)) || c.type==='file' && box.contains(c)),
      surround_links:allControls.filter(c=>box.contains(c) && c!==e && role(c)==='link').slice(0,20)
        .map(c=>clean(name(c))).join(', ').slice(0,1000)};
  };
  const decorated = e => {
    return pseudo(e,'::before')+[...children(e)].map(n=>n.nodeType===3 ? n.textContent :
      n.nodeType===1 && !n.matches(selector) ? decorated(n) : '').join(' ')+pseudo(e,'::after');
  };
  const star='[*＊✱∗\uf069]';  // The last one is the asterisk of icon fonts.
  const must='(?:this field is |champ |ce champ est |angabe |(?:à )?(?:renseigner|remplir|compléter) )?'+
    '(?:obligatoirement|required|mandatory|obligatoire|requise?|'+
    'pflicht(?:feld|angaben?)?|erforderlich)(?: field)?';
  // A star at either end, "(required)" at the end, or nothing but such a word.
  const marked=new RegExp('^\\s*'+star+'|'+star+'\\s*(?:\\([^)]*\\)\\s*)?:?\\s*$|(?:[(\\[]|\\s[–—:-])\\s*'+
    must+'\\s*[)\\]]?\\s*:?\\s*$|^\\W*'+must+'\\W*$','i');
  const markOnly=new RegExp('^\\s*(?:'+star+'|\\W*'+must+'\\W*)\\s*$','i');
  const starred = text => marked.test(text);
  // A mark that is a part of its own in the label: a word for screen readers, a picture, an icon.
  const markInside = n => query(n,'span,small,em,i,b,strong,abbr,sup,img,svg').some(p=>p!==n &&
    (markOnly.test(p.getAttribute('alt') || p.getAttribute('aria-label') || p.getAttribute('title') ||
      clean(p.textContent)) || !clean(p.textContent) && /asterisk/i.test(p.getAttribute('class')||'')));
  const saidLast=new RegExp('(?<!(?:not|non|pas|nicht) )\\b'+must+'\\s*$','i');
  // A note about the marks, or the title of a group of fields; neither is a field.
  const aboutFields=new RegExp('(?=.*(?:fields?|questions?|champs?|felder|angaben|fragen)\\b)'+
    '.*(?:required|mandatory|obligatoire|pflicht|erforderlich|requis)','i');
  const optional=/(?:^|[^\p{L}])(?:optional|optionnel(?:le)?|facultati(?:f|ve)|freiwillig)(?!\p{L})/iu;
  const sibling = (n,side) => {
    do n=n[side]; while (n && !(n.nodeType===1 && rendered(n)) && !(n.nodeType===3 && clean(n.data)));
    return n;
  };
  // A star drawn next to a label or a field instead of inside the label.
  const starBeside = n => {
    while (n && parent(n) && !sibling(n,'nextSibling') && !sibling(n,'previousSibling') &&
      parent(n)!==document.body) n=parent(n);
    const next=n && sibling(n,'nextSibling'), previous=n && sibling(n,'previousSibling');
    const near=n=>n && [...children(parent(n))].find(c=>c.nodeType===1 && rendered(c) &&
      (markOnly.test(c.textContent) || c.matches('label,'+selector)));
    // Where the row begins with a star, each star belongs to the label after it.
    const leads=n && near(n);
    if (leads && markOnly.test(leads.textContent)) return !!previous && markOnly.test(previous.textContent);
    return !!next && markOnly.test(next.textContent) ||
      !!previous && markOnly.test(previous.textContent) && !sibling(previous,'previousSibling');
  };
  // "All fields are required" holds for its form, or outside any form for the page.
  const everyField=new RegExp('(?<!(?:not|nicht|pas) )(?:all|tous les|toutes les|alle)\\s+(?:\\p{L}+\\s+)?'+
    '(?:fields|questions|information|champs|rubriques|informations|felder|angaben|fragen)\\s+(?:(?!with\\b|mark|mit\\b|avec\\b|marqu|suivi|indiqu|gekenn)\\p{L}+\\s+){0,3}(?:is|are|sont|sind)\\s+'+
    '(?!not\\b|pas\\b|nicht\\b)(?:\\p{L}+\\s+)?(?:required|mandatory|compulsory|obligatoires|requis(?:es)?|'+
    'pflicht|erforderlich|notwendig|auszufüllen|à remplir)|'+
    // "Please complete every field", but not "every field marked with *".
    '\\b(?:complete|answer|fill (?:in|out)|complétez|compléter|remplissez|remplir|renseignez|renseigner|'+
    'répondez à|füllen sie(?: bitte)?|beantworten sie(?: bitte)?)\\s+(?:every|all(?: the| of the)?|tous les|'+
    'toutes les|chaque|alle)\\s+(?:fields?|questions?|champs?|rubriques?|informations?|felder|angaben|fragen)'+
    '(?![^.!?]{0,60}(?:\\*|mark|star|asterisk|required|relevant|appl|marqu|astérisque|obligatoire|stern|gekenn|pflicht))','iu');
  const everyScopes = (() => {
    if (!everyField.test(clean(document.body.textContent||'')) &&
        !query(document,'*').some(e=>e.shadowRoot && everyField.test(clean(e.shadowRoot.textContent||''))))
      return [];
    const notes=query(document,'*').filter(e=>!e.matches('script,style,template,noscript') &&
      everyField.test(clean(e.textContent)) && rendered(e));
    return notes.filter(e=>!notes.some(other=>other!==e && e.contains(other)))
      .map(e=>closest(e,'form,dialog,[role="dialog"]'));
  })();
  // The page around the frame may say it for the form inside, as far as it can be read from here.
  try {
    for (let w=window; w!==w.parent; w=w.parent) if ([...w.parent.document.body.querySelectorAll('*')]
      .some(e=>!e.matches('script,style,template') && !e.closest('form,aside,footer,header,nav') &&
        everyField.test(clean([...e.childNodes].filter(n=>n.nodeType===3).map(n=>n.data).join(' '))) &&
        e.checkVisibility())) everyScopes.push(null);
  } catch {}
  // A newsletter in the footer is not a part of the application, when that stands elsewhere.
  cache.apart=e=>{
    const area=closest(e,'footer,aside,[role="contentinfo"],[role="complementary"]'), form=closest(e,'form');
    return !!area && !!form && area.contains(form) && fields.some(c=>!area.contains(c) && rendered(c));
  };
  const underNote = (e,ctx,label) => everyScopes.length>0 && !['checkbox','switch','searchbox'].includes(role(e)) &&
    !optional.test([label,ctx.text,nearby(e,ctx),e.placeholder||''].join(' ')) &&
    everyScopes.some(scope=>scope ? scope.contains(e) :
      !closest(e,'aside,footer,header,nav,[role="search"]'));
  // A mark that only a style sheet draws: the class of the field, of its label or of a box
  // that holds this field alone says it ("required", "form-group is-required").
  const classWord=/(?:^|[\s_-])(?:required|mandatory|obligatoire|pflichtfeld|pflicht)(?=$|[\s_-])/i;
  const classNot=/(?:not|non|un|no)[_-]?required|optional|required[_-]?(?:note|notice|hint|text|message|error|legend|info|fields|mark|star|indicator)/i;
  const byClass = n => {
    const words=String(n?.getAttribute?.('class')||'');
    return classWord.test(words) && !classNot.test(words);
  };
  const classMarked = (e,ctx) => {
    if ([e,anchor(e),...(e.labels||[]),...references(e,'aria-labelledby'),...ctx.sources].some(byClass))
      return true;
    const mine=radioSet(e);
    for (let p=parent(anchor(e)), up=0; p && up<4 && !p.matches('form,body,html'); p=parent(p), up++) {
      if (fields.some(f=>f!==e && !mine.includes(f) && p.contains(f))) return false;
      if (byClass(p)) return true;
    }
    return false;
  };
  // The site's own header, menu, search and footer. What stands there is no sign of a form.
  cache.ofSite=e=>{
    const area=closest(e,'nav,footer,search,[role="banner"],[role="navigation"],[role="contentinfo"],[role="search"]') ||
      closest(e,'header:not(:is(main,article,section,form,dialog,[role="dialog"]) header)');
    return !!area && !closest(parent(area),'form,dialog,[role="dialog"]');
  };
  const typed=c=>['textbox','searchbox','spinbutton','combobox','listbox'].includes(role(c));
  // A form with one password, at most one name beside it and nothing else to fill in, that
  // says it signs in: one e-mail and one password can also open an account or apply.
  const signInWord=/\b(?:sign in|log ?in|log on|(?:se |me )?connecter|connexion|s.identifier|anmelden|einloggen)\b/;
  const signInBox=e=>{
    const form=closest(e,'form'), inside=form ? allControls.filter(c=>form.contains(c) && field(c)) : [];
    const secrets=inside.filter(c=>c.type==='password');
    return secrets.length===1 && !/new-password/.test(secrets[0].autocomplete||'') &&
      (/current-password/.test(secrets[0].autocomplete||'') ||
        allControls.some(c=>form.contains(c) && !field(c) && c.tagName!=='A' && signInWord.test(plain(name(c)||c.value||'')))) &&
      inside.filter(c=>c!==secrets[0] && typed(c)).length<=1 && inside.every(c=>c===secrets[0] ||
        c.tagName==='INPUT' && ['text','email','tel','checkbox','hidden'].includes(c.type));
  };
  // The part of the page that searches the jobs of the site: key words and a search button,
  // without a file, a person's address or a button that does anything else.
  const searchWord=/\b(?:search|rechercher?|suchen?|suchbegriff\w*|keywords?|mots?[\s-]cles?|stichwort\w*)\b/;
  const searchButton=/^\W*(?:search|(?:lancer (?:la |ma |une )?)?recherche[r]?|trouver|suchen?|finden|voir les offres)\b.{0,25}$/;
  const siteSearch=e=>{
    for (let p=parent(e), up=0; p && up<12 && !p.matches('body,html'); p=parent(p), up++) {
      const inside=allControls.filter(c=>p.contains(c));
      if (inside.some(c=>['file','password','email','tel'].includes(c.type) || c.tagName==='TEXTAREA')) return false;
      const buttons=inside.filter(c=>submitType(c));
      if (buttons.some(c=>!searchButton.test(plain(name(c))))) return false;
      if (buttons.length && inside.some(c=>typed(c) && searchWord.test(plain(name(c))))) return true;
    }
    return false;
  };
  cache.around=e=>!cache.touched.has(e) && e.type!=='file' && field(e) &&
    (signInBox(e) || !cache.required(e) && (cache.ofSite(e) || siteSearch(e)));
  // A box over the page that asks for nothing to be typed: a notice, a hint, an offer.
  const layers=new Map();
  const layer = e => {
    let box=parent(e);
    while (box && !box.matches('body,html,dialog,[role="dialog"],[role="alertdialog"],[aria-modal="true"]') &&
      getComputedStyle(box).position!=='fixed') box=parent(box);
    if (!box || box.matches('body,html')) return null;
    if (!layers.has(box)) {
      const within=c=>{ for (let p=c;p;p=parent(p)) if (p===box) return true; return false; };
      const inside=allControls.filter(c=>within(c) && (c.type==='file' || rendered(c))), text=(box.innerText||'').split('\n').map(clean).filter(Boolean).join('\n');
      layers.set(box,text.length>6000 || [...box.querySelectorAll('iframe')].some(rendered) || inside.some(c=>c.type==='file' || c.matches('select') || typed(c) ||
        role(c)==='radio') ? null :
        {text,names:inside.filter(c=>['button','link'].includes(role(c))).slice(0,30).map(c=>clean(name(c)))});
    }
    return layers.get(box);
  };
  const required = (e,ctx,label) => !cache.apart(e) && isRequired(e,ctx,label);
  const isRequired = (e,ctx,label) => !!e.required || e.getAttribute('aria-required')==='true' ||
    closest(e,'[role="radiogroup"]')?.getAttribute('aria-required')==='true' ||
    radioSet(e).some(c=>c.required) || [label,ctx.text,ctx.mark||'',e.placeholder||'',
      clean(name(e)) || !field(e) ? '' : nearby(e,ctx),
      ...references(e,'aria-describedby').filter(rendered).map(n=>n.textContent),
      ...[...(e.labels||[]),...references(e,'aria-labelledby'),...ctx.sources]
        .map(decorated)].some(starred) || saidLast.test(e.getAttribute('aria-label')||'') ||
    [...(e.labels||[]),...references(e,'aria-labelledby'),...ctx.sources].some(markInside) ||
    field(e) && [...(e.labels||[]),...references(e,'aria-labelledby'),...ctx.sources,anchor(e)]
      .some(starBeside) || field(e) && underNote(e,ctx,label) ||
    field(e) && !optional.test([label,e.placeholder||''].join(' ')) && classMarked(e,ctx);
  cache.required=e=>required(e,context(e),clean(name(e)));
  // "Reference *: ROB-123" shows one value and offers nothing to press.
  const shownValue = (box,n) => {
    const rest=[...children(box)].filter(c=>!c.contains(n) && (c.nodeType===1 ? rendered(c) : c.nodeType===3) &&
      clean(c.textContent));
    return rest.length===1 && !placeholder.test(clean(rest[0].textContent).replace(/^:\s*/,'')) &&
      !/^(?:pick|yes|no|oui|non|ja|nein)\b/i.test(clean(rest[0].textContent)) &&
      (rest[0].nodeType===3 || [rest[0],...query(rest[0],'*')].every(c=>!c.onclick && !c.isContentEditable &&
        getComputedStyle(c).cursor!=='pointer' &&
        ![...c.attributes].some(a=>/^(?:tabindex|role|aria-|on)/.test(a.name))));
  };
  // Labels marked as required that belong to no field this reader lists, such as a drawn list.
  // A drop zone shows the name of the file and "change your file *" beside its hidden input:
  // the smallest box around the words that holds a control holds file inputs only, and little
  // text. The file itself is judged where files are judged.
  // The words must speak of a file, and the box may hold nothing that looks like a list that
  // is drawn without a role ("Choose…").
  const fileWords=/\b(?:cv|resume|r[ée]sum[ée]|curriculum|lebenslauf|files?|fichiers?|datei(?:en)?|pdf)\b|upload|t[ée]l[ée]charg|t[ée]l[ée]vers|d[ée]pos|drop|glisse|hochladen|joindre|attach/i;
  const dropZoneOf = (box, text) => {
    if (!fileWords.test(text)) return false;
    for (let p=parent(box); p && !p.matches('form,dialog,[role="dialog"],body,html'); p=parent(p)) {
      const controls=query(p,'input,textarea,select,[role="combobox"],[role="radio"],'+
        '[role="checkbox"],[role="switch"],[contenteditable="true"],canvas')
        .filter(c=>c.type!=='hidden');
      if (!controls.length) continue;
      return controls.every(c=>c.type==='file') && clean(p.textContent).length<=300 &&
        !query(p,'[role="listbox"],[role="textbox"],[role="option"],[aria-haspopup],[aria-expanded]').length &&
        !query(p,'div,span,p,button,a').some(n=>{
          const own=clean([...n.childNodes].filter(c=>c.nodeType===3).map(c=>c.data).join(' '));
          return placeholder.test(own) && !fileWords.test(own);
        });
    }
    return false;
  };
  cache.unlisted=()=>{
    const found=[];
    const own=n=>clean([...n.childNodes].filter(c=>c.nodeType===3).map(c=>c.data).join(' '));
    const candidates=query(document,'label,legend,div,span,p,strong,b,dt').filter(n=>rendered(n) &&
      !closest(n,'[aria-hidden="true"],a,button,option,select,[role="option"]') && (n.matches('label,legend') ||
        own(n) && closest(n,'form,dialog,[role="dialog"]') && !closest(n,'label,legend')));
    for (const n of candidates) {
      const text=clean(n.textContent), bare=clean(text.replace(new RegExp(star,'g'),''));
      if (text.length>200 || !/\p{L}/u.test(bare) || markOnly.test(text) || requiredNote.test(text) ||
          aboutFields.test(text) ||
          !(starred(text) || starred(decorated(n)) || n.matches('label') && starBeside(n)) ||
          n.control || query(n,selector).length) continue;
      if (fields.some(c=>references(c,'aria-labelledby').includes(n) ||
          [name(c),context(c).text,clean(name(c)) ? '' : nearby(c,context(c))].some(t=>clean(t).includes(bare)))) continue;
      let box=parent(n);
      while (box && clean(box.textContent)===text) box=parent(box);
      if (!box || query(box,selector+',canvas').some(c=>c.type==='file' || field(c) || yesNo(c) ||
          c.tagName==='CANVAS') || shownValue(box,n) || cache.apart(n)) continue;
      if (dropZoneOf(box, text)) continue;
      found.push(text);
    }
    return [...new Set(found)];
  };
  const userInvalid=CSS.supports('selector(:user-invalid)');
  const invalid = e => e.getAttribute('aria-invalid')==='true' || userInvalid && e.matches(':user-invalid') ||
    !!(e.validity && !e.validity.valid && Object.keys(ValidityState.prototype)
      .some(key=>key!=='valid' && key!=='valueMissing' && e.validity[key]));
  const visibleText = e => (e.innerText??e.textContent).trim();
  // A link that may accept something, or that opens another page and does nothing else.
  const accepting=/agree|accept|consent|allow|autoris|akzept|zustimm|einverst|^\W*(?:ok|okay|yes|oui|ja)\b/i;
  // A button of no form that names an address of this site itself (live 2026-12-30: "Postuler"
  // of a job system opens a menu, and its own href is the form that the menu leads to).
  const addressOf = e => {
    if (leads(e)) return e.href;
    if (e.tagName!=='BUTTON' || e.form || !e.getAttribute('href')) return '';
    const to=URL.parse(e.getAttribute('href'), document.baseURI);
    return to && /^https?:$/.test(to.protocol) && to.origin===location.origin &&
      to.href.split('#')[0]!==location.href.split('#')[0] ? to.href : '';
  };
  const menuLink = e => leads(e) && e.matches('[aria-haspopup=true][aria-expanded],[aria-haspopup=menu]');
  const opens = e => leads(e) && !menuLink(e) &&
    !e.onclick && !e.onmousedown && !e.onmouseup && !e.onpointerdown;
  const placeholder=new RegExp('^(?:(?:please )?(?:select|choose)|(?:veuillez )?(?:s[ée]lectionne|choisi)|'+
    '(?:bitte )?(?:aus)?w[äa]hlen)|^[-–—]+$|(?:\\.\\.\\.|…)$','i');
  // Accessible names such as "Country France Required" include the displayed
  // value. Only remove that suffix when it really is on the button.
  cache.listQuestion = e => {
    const label=clean(name(e)), value=clean(visibleText(e));
    const text=label.replace(/\s+(?:required|mandatory|obligatoire|erforderlich|pflichtfeld)\W*$/i,'');
    if (value && text.endsWith(' '+value)) return text.slice(0,-value.length).trim();
    if (text!==value && !placeholder.test(text)) return text;
    const box=parent(e);
    return box && !box.matches('form,body,html') && fields.filter(f=>box.contains(f)).length===1 ?
      clean(before(box,e)) : '';
  };
  cache.buttonShows = (e,question,value) => e.matches('button[type=button][aria-haspopup=listbox]') &&
    cache.listQuestion(e)===question && clean(e.innerText)===value && !invalid(e);
  const prefilled = e => field(e) && !radioSet(e).some(c=>cache.touched.has(c)) &&
    (picker(e) ? picker(e).chosen.length>0 : e.tagName==='SELECT' ? !!e.value && (e.selectedIndex>0 ||
      e.options[0].defaultSelected && !placeholder.test(clean(e.options[0].label))) :
      choice(e) ? (e.checked===true || e.getAttribute('aria-checked')==='true') :
      e.hasAttribute('aria-pressed') ? e.getAttribute('aria-pressed')==='true' :
      !!(e.value || (e.isContentEditable || role(e)==='combobox' ||
        e.getAttribute('aria-haspopup')==='listbox') && visibleText(e) &&
        !placeholder.test(visibleText(e))));
  const rectOf = e => {
    const r=e.getBoundingClientRect(); return {x:r.x,y:r.y,w:r.width,h:r.height};
  };
  // `covered` holds on-screen fields JobPilot cannot operate: hidden by something, or a choice
  // that did not react to a click. `observed` also holds covered controls: a moving cover alone does not make a decision stale,
  // because act() tests the point again just before input.
  const pickers=query(document,'input').map(picker).filter(Boolean);
  if (!cache.lastPicker) cache.rememberLists();
  const openList=cache.openList(), rows=openList ? cache.rows(openList) : [];
  for (const row of rows) cache.entries.set(row,cache.lastPicker);
  // The entries that a box shows as chosen are its value; a press on one takes it out.
  const chosenEntry = e => role(e)==='option' && pickers.some(p=>p.box.contains(e)) &&
    chosenWords.test(listName(closest(e,'[role="listbox"]')||e));
  // `beyond` holds the fields that the page requires or refuses and that cannot be operated
  // where they stand now, most of them outside the visible part.
  const observed=[], beyond=[], uploads=[], covered=[], more_options={}, privateRects=[];
  for (const e of query(document,'input')) {
    if (!secret(e) || !visible(e) || !nonempty(e.getBoundingClientRect())) continue;
    const r=intersect(e.getBoundingClientRect(),ancestorClip(e));
    if (r.right>r.left && r.bottom>r.top)
      privateRects.push({x:r.left,y:r.top,w:r.right-r.left,h:r.bottom-r.top});
  }
  for (const e of [...query(document,selector),...rows.filter(r=>!r.matches(selector))]) {
    if (e.type==='file') {
      uploads.push({node:identity(e),label:clip(name(e)||e.parentElement?.innerText||e.name||e.id||'File'),
        own:clip(name(e)),name:e.name||'',input_id:e.id||'',accept:e.accept||'',filled:!!e.files?.length,
        submits:inputSubmits(e)});
      continue;
    }
    if (isTrap(e) || !safe(e) || !usable(e) || e.matches(':disabled') || closest(e,'[aria-disabled="true"]')) continue;
    if (chosenEntry(e)) continue;
    const target=anchor(e), r=target.getBoundingClientRect(), rname=role(e);
    // The reader lists no date or time field, so nobody was offered this one.
    if (!rname && !limits.byDialog && cache.readsPickers && !e.value && !e.readOnly && cache.required(e) &&
        ['date','month','week','time','datetime-local'].includes(e.type))
      beyond.push({node:identity(e),role:'unlisted',kind:'unlisted',label:clip(cache.nameOf(e)),
        full_label:cache.nameOf(e),required:true,value:''});
    if (!rname || !nonempty(r)) continue;
    if (rname==='gridcell' && e.querySelector('button,[role="button"]')) continue;
    const point=cache.refused.has(e) ? null : cache.clickPoint(e);
    const full_label=option(e)?.asked ? option(e).text : clean(name(e)) || option(e)?.text || '';
    const label=full_label || (choice(e) ? columnName(e) : '') || rname;
    const isChoice=choice(e) || yesNo(e);
    const ctx=field(e) || yesNo(e) || rname.startsWith('menuitem') ? context(e) : {text:'',sources:[],skipped:[]};
    const needed=required(e,ctx,label), c=ancestorClip(target), pick=picker(e);
    const away=!point && !limits.byDialog && cache.readsPickers && field(e) && reachable(e) && rname!=='option' && (needed || invalid(e));
    let out=false;
    if (!point) {
      const {x,y}=centre(r);
      out=!inside(windowClip(),x,y) || !inside(c,x,y);
      if (out && !away) continue;
      if (!out && field(e)) covered.push({node:identity(e),label:clip(label),required:needed,
        ...(pick && !invalid(e) && !e.value && cache.underSelection(e) ? {value:pick.chosen[0]} : {})});
    }
    const base={node:identity(e),role:rname,label:clip(label),full_label,
      submits:cache.entries.has(e) ? cache.entrySubmits(e) : submits(e),
      submit_type:submitType(e),
      ...(rname==='button' && formBox(e) ? {form_box:true} : {}),
      ...(cache.around(e) ? {around:true} : {}),
      ...(layer(e) ? {layer:layer(e)} : {}),
      ...(pick ? {picker:true,typed:String(e.value)} : {}),
      ...(listButton(e) && !cache.around(e) ? {list_question:cache.listQuestion(e)} : {}),
      ...(cache.entries.get(e)?.isConnected ? {owner:identity(cache.entries.get(e))} : {}),
      rect:rectOf(target),point,clip:c,required:needed,invalid:invalid(e),prefilled:prefilled(e),
      ...(ctx.text ? {question:clip(ctx.text),full_question:clean(ctx.text)} : {}),
      ...(e.tagName==='TEXTAREA' || e.isContentEditable ? {multiline:true} : {}),
      ...(rname==='button' || rname==='link' && accepting.test(full_label) ? surround(e) : {}),
      // A link stays a link when the page gives it the role of a button (live: "Apply" on a
      // job page was <a href role="button">): what a press does is the link's, not the role's.
      ...(['link','tab'].includes(rname) || rname==='button' && e.tagName==='A'
        ? {opens_page:opens(e)} : {}),
      // Where a link leads, also when a script of the page runs on its press.
      ...(menuLink(e) ? {opens_menu:true} : {}),
      ...(addressOf(e) ? {link_to:addressOf(e)} : {})};
    if (isChoice) {
      // Every answer to one question shares the group, with or without a question text.
      const head=runHead(e);
      base.group=identity(head);
      base.group_size=allControls.filter(c=>(choice(c) || yesNo(c)) && runHead(c)===head).length;
      const links=choice(e) ? linksOf(e,ctx) : [];
      if (links.length) base.links=links;
    }
    if (field(e)) {
      base.full_nearby=nearby(e,ctx);
      base.nearby=base.full_nearby.slice(0,limits.nearby_chars);
    }
    for (const key of ['checked','selected','expanded']) {
      const value=e.getAttribute('aria-'+key);
      if (value!==null) base[key]=value;
    }
    if (['checkbox','radio'].includes(e.type)) base.checked=String(e.checked);
    if (e.hasAttribute('aria-haspopup') && !['false',''].includes(e.getAttribute('aria-haspopup')))
      base.expanded ??= 'false';
    if (away) {
      const list=e.tagName==='SELECT', typed=['INPUT','TEXTAREA'].includes(e.tagName);
      beyond.push({...base,kind:list ? 'select' : typed && !choice(e) ? 'fill' : 'click',
        value:pick ? pick.chosen.join(', ') : list ? [...e.selectedOptions].map(o=>o.label)
          .join(', ') : typed ? (secret(e) ? '•' : e.value) : visibleText(e)});
    }
    if (out) continue;
    if (e.tagName==='SELECT') {
      delete base.selected;
      base.options_total=e.options.length;
      const options=[...e.options].filter(o=>!o.selected && !o.disabled && !o.closest('optgroup[disabled]'));
      const offered=options.map(o=>{
        const optLabel=clip(o.label).slice(0,limits.label_chars-3);
        return {...base,kind:'select',value:o.value,option_label:o.label,
          current_value:[...e.selectedOptions].map(o=>o.label).join(', '),
          label:base.label.slice(0,limits.label_chars-3-optLabel.length)+' → '+optLabel};
      });
      observed.push(...offered.slice(0,limits.max_select_options));
      if (point && offered.length>limits.max_select_options)
        more_options[base.node]={offered:offered.slice(limits.max_select_options),
          others:[...e.options].filter(o=>!options.includes(o)).map(o=>o.label)};
    } else {
      const editable=!e.readOnly && e.getAttribute('aria-readonly')!=='true' &&
        (['textbox','searchbox','spinbutton'].includes(rname) ||
          (rname==='combobox' && ['INPUT','TEXTAREA'].includes(e.tagName)));
      const dropdown=!['INPUT','TEXTAREA','SELECT'].includes(e.tagName) &&
        (rname==='combobox' || e.getAttribute('aria-haspopup')==='listbox');
      const value=secret(e) ? '' : pick ? pick.chosen.join(', ') : dropdown ? visibleText(e) : 'value' in e ? String(e.value) :
        e.isContentEditable ? visibleText(e) : '';
      // Guards need the entire accessible name, including an actually empty name.
      // These unclipped guard fields stay local: decide.build_request uses a whitelist.
      const full_text=e.innerText ||
        (e.tagName==='INPUT' && ['button','submit','reset','image'].includes(e.type) ?
          e.value||e.alt||'' : '');
      observed.push({...base,kind:editable?'fill':'click',value,
        ...(!editable ? {full_label,full_text} : {})});
      if (editable) observed.push({...base,kind:'click',value,full_label,full_text,
        label:clip('Open '+base.label)});
    }
  }
  const words=[], range=document.createRange(); let length=0, text_cut=false;
  const walk = root => {
    for (const node of children(root)) {
      if (length>=limits.text_chars) { text_cut=true; break; }
      if (node.nodeType===1) {
        if (node.matches('script,style,noscript,template')) continue;
        walk(node);
      } else if (node.nodeType===3) {
        const value=node.textContent.trim();
        let parent=node.parentElement||node.getRootNode().host;
        while (parent?.tagName==='SLOT') parent=parent.parentElement||parent.getRootNode().host;
        if (!value || !parent || !visible(parent)) continue;
        range.selectNodeContents(node); const r=range.getBoundingClientRect();
        if (r.width>0 && r.height>0 && r.bottom>0 && r.top<innerHeight && r.right>0 && r.left<innerWidth) {
          words.push(value); length+=value.length;
        }
      }
    }
  };
  walk(document.body);
  const joined=words.join('\n');
  text_cut=text_cut || joined.length>limits.text_chars;
  const text=joined.slice(0,limits.text_chars), height=document.documentElement.scrollHeight;
  const actions=observed.filter(a=>a.point);
  const page_key=cache.pageKey(), guards={};
  for (const a of actions) if (!(a.node in guards)) guards[a.node]=cache.guard(cache.nodes.get(a.node));
  for (const u of uploads) guards[u.node]=cache.guard(cache.nodes.get(u.node),true);
  // Compare meaning and identity. Geometry is resolved and hit-tested just before input.
  const semantics=observed.map(({rect,point,clip,...action})=>action);
  const marker=[performance.timeOrigin,location.href,scrollX,scrollY,innerWidth,innerHeight,
    document.title,text,semantics,page_key[6],uploads,page_key[7]];
  // Fields cut from the list: nobody may take them for filled.
  const cut=actions.splice(limits.max_actions), listed=new Set(actions.map(a=>a.node));
  const omitted=[...new Map(cut.filter(a=>!listed.has(a.node) && field(cache.nodes.get(a.node)))
    .map(a=>[a.node,{node:a.node,label:a.question||a.full_label||a.label}])).values()];
  actions.forEach((a,i)=>a.id='e'+(i+1));
  const depth = e => { let n=0; for (; e; e=parent(e)) n++; return n; };
  const order=new Map(query(document,'*').map((e,i)=>[e,i]));
  const panels=[...scrollContents()].sort(([a],[b])=>depth(b)-depth(a)||order.get(a)-order.get(b));
  for (const [e,controls] of panels) {
    const rect=scrollClip(e), sampled=points(rect).filter(({x,y})=>cache.hitTest(e,x,y));
    if (!sampled.length) continue;
    const delta=Math.round(Math.min(560,Math.max(40,0.7*(rect.bottom-rect.top))));
    // Link lists outside a form must not use up the completion scrolls.
    const wanted=controls.filter(c=>role(c)!=='link' || closest(c,'form,dialog,[role="dialog"]'));
    const below=wanted.filter(c=>{
      const r=anchor(c).getBoundingClientRect();
      return (c.tagName==='IFRAME' ? r.bottom : r.y+r.height/2)>=rect.bottom;
    });
    const above=wanted.filter(c=>{
      const r=anchor(c).getBoundingClientRect();
      return (c.tagName==='IFRAME' ? r.top : r.y+r.height/2)<rect.top;
    });
    // Form panels come before the document (rank 1); other button lists come after it.
    const rank=hidden=>hidden.some(formControl) ? 0 : 2;
    if (below.length && e.scrollHeight-e.clientHeight-e.scrollTop>2)
      actions.push({id:'scroll_down',kind:'scroll',label:'Scroll down',node:identity(e),delta,
        points:sampled,rank:rank(below)});
    if (above.length && e.scrollTop>2)
      actions.push({id:'scroll_up',kind:'scroll',label:'Scroll up',node:identity(e),delta:-delta,
        points:sampled,rank:rank(above)});
  }
  if (!['hidden','clip'].includes(viewportOverflow())) {
    if (scrollY+innerHeight<height-2) actions.push({id:'scroll_down',kind:'scroll',label:'Scroll down',delta:560,rank:1});
    if (scrollY>0) actions.push({id:'scroll_up',kind:'scroll',label:'Scroll up',delta:-560,rank:1});
  }
  actions.push({id:'wait',kind:'wait',label:'Wait for the page to update'});
  // The fields that the page says are wrong, wherever they stand, with its own words for it.
  cache.refusedFields=()=>{
    const found=new Map();
    for (const n of query(document,'[aria-invalid="true"]')) {
      const e=field(n) ? n : query(n,selector).find(field);
      if (!e || !safe(e) || !usable(e) || cache.apart(e) || found.has(e)) continue;
      const error=['aria-errormessage','aria-describedby'].flatMap(a=>[...references(n,a),
        ...references(e,a)]).filter(rendered).map(r=>clean(r.textContent)).filter(Boolean);
      found.set(e,{node:identity(e),name:clean(name(e)) && !choice(e) ? clean(name(e)) :
        clean(context(e).text) || clean(name(e)) || role(e),
        error:[...new Set(error)].join(' ').slice(0,160)});
    }
    return [...found.values()];
  };
  return {url:location.href,title:document.title,w:innerWidth,h:innerHeight,text,text_cut,beyond,
    scroll:{y:scrollY,height,nested:page_key[7]},actions,uploads,covered,more_options,
    private:privateRects,marker,page_key,guards,omitted,submitted:cache.submitted,presses:cache.presses,
    narrowed:!!limits.byDialog && modals.length===1};
})
