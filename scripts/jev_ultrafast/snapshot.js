((scopeSelector,markerOnly=false) => {
  if (!document.body) return null;
  const cache = window.__jevFast ||= {ids:new WeakMap(), nodes:new Map(), next:1};
  const identity = e => {
    if (!cache.ids.has(e)) cache.ids.set(e,cache.next++);
    const id=cache.ids.get(e); cache.nodes.set(id,e); return id;
  };
  for (const [id,e] of cache.nodes) if (!e.isConnected) cache.nodes.delete(id);
  let scope=null;
  if (scopeSelector !== undefined) {
    let matches;
    try {
      matches=document.querySelectorAll(scopeSelector);
    } catch (error) {
      if (error.name!=='SyntaxError') throw error;
      return {scope_error:'must be a valid CSS selector'};
    }
    if (matches.length!==1) return {scope_error:`must match exactly one element (found ${matches.length})`};
    scope=matches[0];
  }
  // Last DOM mutation time. Post-input waits read it to let transitions finish before the next decision.
  if (!cache.observer) {
    cache.changed=performance.now();
    cache.observer=new MutationObserver(()=>{cache.changed=performance.now()});
    cache.observer.observe(document,{subtree:true,childList:true,attributes:true,characterData:true});
  }
  // Walk open shadow roots explicitly; closed roots expose no DOM nodes to this page script.
  const roots=[scope || document];
  if (scope?.shadowRoot) roots.push(scope.shadowRoot);
  for (let i=0;i<roots.length;i++)
    for (const e of roots[i].querySelectorAll('*')) if (e.shadowRoot) roots.push(e.shadowRoot);
  cache.observedRoots ||= new WeakSet();
  for (const root of roots) if (root instanceof ShadowRoot && !cache.observedRoots.has(root)) {
    cache.observer.observe(root,{subtree:true,childList:true,attributes:true,characterData:true});
    cache.observedRoots.add(root);
  }
  const deepAll=selector=>roots.flatMap(root=>root===scope && root.matches(selector)
    ? [root,...root.querySelectorAll(selector)] : [...root.querySelectorAll(selector)]);
  const hitAt=(x,y)=>{
    let hit=document.elementFromPoint(x,y);
    while (hit?.shadowRoot) {
      const inner=hit.shadowRoot.elementFromPoint(x,y);
      if (!inner || inner===hit) break;
      hit=inner;
    }
    return hit;
  };
  cache.hitAt=hitAt;
  const composedParent=e=>e.parentElement || e.getRootNode().host || null;
  const closest=(e,selector)=>{
    for (let n=e;n;n=n.getRootNode().host) {
      const match=n.closest(selector);
      if (match) return match;
    }
    return null;
  };
  cache.contains=(e,h)=>{
    for (let n=h;n;n=composedParent(n)) if (n===e) return true;
    return false;
  };
  cache.inScope=e=>!scope || cache.contains(scope,e);
  cache.blocked=e=>!!closest(e,'[aria-disabled="true"],[inert]') || e.matches(':disabled');
  const safe = e => !['password','hidden'].includes(e.type) &&
    (e.type!=='file' || !!window.__jevAllowedUploadNames?.length);
  const visible = e => !closest(e,'[aria-hidden="true"],[inert]') &&
    e.checkVisibility({checkOpacity:true,checkVisibilityCSS:true});
  if (scope && !visible(scope)) return {scope_error:'matched element is not visible'};
  // A checkbox or radio styled away (opacity 0, 1 px, off-screen, under its label) is operated through its
  // visible label; clicking a label activates its control.
  cache.proxy = e => ['checkbox','radio'].includes(e.type)
    ? [...(e.labels||[])].find(label=>cache.inScope(label) && visible(label)) || null : null;
  // A viewport point where a click lands on e itself: its centre, the centres of its fragments (a link
  // wrapped over two lines has its box centre between them), then a small grid, plus `random` points.
  // The snapshot offers only controls with such a point and the executor clicks one, so a control clipped
  // by a scroll container or under a banner is not offered only to be refused at input time.
  cache.hit = (e,random=0) => {
    const r=e.getBoundingClientRect();
    if (!r.width || !r.height) return null;
    const cx=r.x+r.width/2, cy=r.y+r.height/2;
    if (cx>=0 && cy>=0 && cx<innerWidth && cy<innerHeight && lands(e,hitAt(cx,cy)))
      return {x:cx,y:cy};
    const pts=[];
    for (const q of e.getClientRects()) pts.push([q.x+q.width/2,q.y+q.height/2]);
    for (const fx of [0.2,0.5,0.8]) for (const fy of [0.25,0.75]) pts.push([r.x+r.width*fx,r.y+r.height*fy]);
    for (let i=0;i<random;i++) pts.push([r.x+Math.random()*r.width,r.y+Math.random()*r.height]);
    for (const [x,y] of pts)
      if (x>=0 && y>=0 && x<innerWidth && y<innerHeight && lands(e,hitAt(x,y))) return {x,y};
    return null;
  };
  // A click on h reaches e's widget: h is e or inside it, or h is e's own visual layer. Result rows often put
  // their visible content in a sibling above an accessible link and handle clicks on a shared container (Google
  // Flights). A layer counts only if it lies within e's box, shares an ancestor with e below <body>, and is not
  // part of another control; a banner, consent frame, or page column covering e fails at least one of these.
  const lands = (e,h) => {
    if (!h || !cache.inScope(h)) return false;
    if (cache.contains(e,h)) return true;
    if (h===document.body || h===document.documentElement) return false;
    const r=e.getBoundingClientRect(), q=h.getBoundingClientRect();
    if (q.left<r.left-2 || q.top<r.top-2 || q.right>r.right+2 || q.bottom>r.bottom+2) return false;
    let common=composedParent(h);
    while (common && !cache.contains(common,e)) common=composedParent(common);
    if (!common || common===document.body || common===document.documentElement) return false;
    const other=closest(h,selector);
    return !other || cache.contains(other,e);
  };
  cache.point = (e,random=0) => (visible(e) && cache.hit(e,random)) ||
    (cache.proxy(e) && cache.hit(cache.proxy(e),random)) || null;
  const name = (e,seen=new Set()) => {
    if (!e || seen.has(e)) return '';
    seen.add(e);
    const referenced=(e.getAttribute('aria-labelledby')||'').split(/\s+/)
      .map(id=>name(e.getRootNode().getElementById(id),seen)).filter(Boolean).join(' ');
    return referenced || e.getAttribute('aria-label') ||
      [...(e.labels||[])].map(l=>name(l,seen)).filter(Boolean).join(' ') ||
      (['button','submit','reset'].includes(e.type) ? e.value : '') || e.getAttribute('alt') ||
      (e.tagName==='INPUT' ? '' : [...e.childNodes].map(n=>n.nodeType===3 ? n.textContent :
        n.nodeType===1 && n.getAttribute('aria-hidden')!=='true' ? name(n,seen) : '').join(' ').trim()) ||
      e.getAttribute('title') || e.getAttribute('placeholder') || '';
  };
  const roles=['button','link','checkbox','radio','switch','tab','menuitem','menuitemradio',
    'option','gridcell','combobox','textbox','searchbox','spinbutton'];
  const selector='a[href],button,input,textarea,select,summary,[contenteditable="true"],'+
    roles.map(role=>'[role="'+role+'"]').join(',');
  // Chrome renders these as segmented spinners that ignore typed text; they take an ISO value (upstream #116).
  const formats={date:'YYYY-MM-DD',time:'HH:MM','datetime-local':'YYYY-MM-DDTHH:MM',month:'YYYY-MM',week:'YYYY-Www'};
  const role = e => {
    const explicit=e.getAttribute('role');
    if (roles.includes(explicit)) return explicit;
    if (e.tagName==='BUTTON' || e.tagName==='SUMMARY') return 'button';
    if (e.tagName==='A') return 'link';
    if (e.tagName==='SELECT') return 'combobox';
    if (e.tagName==='TEXTAREA' || e.isContentEditable) return 'textbox';
    if (e.tagName==='INPUT') {
      if (e.type==='file' && window.__jevAllowedUploadNames?.length) return 'button';
      if (['checkbox','radio'].includes(e.type)) return e.type;
      if (['button','submit','reset','image'].includes(e.type)) return 'button';
      if (e.type==='search') return 'searchbox';
      if (e.type==='number') return 'spinbutton';
      if (['text','email','url','tel'].includes(e.type) || e.type in formats) return 'textbox';
    }
    return null;
  };
  cache.pageKey=()=>[performance.timeOrigin,location.href,scrollX,scrollY,innerWidth,innerHeight,
    deepAll('input,textarea,select').filter(safe)
      .map(e=>[identity(e),e.value,e.checked,e.selectedIndex,e.disabled,e.readOnly,e.form ? identity(e.form) : null])];
  // A file input is usually hidden behind its label or drop zone. It is reachable only when it, a
  // label, or its parent is rendered; an input in a closed (display:none) dialog is not offered.
  const fileReachable=e=>visible(e) || [...(e.labels||[])].some(visible) ||
    (!!composedParent(e) && visible(composedParent(e)));
  // `form.innerText` is the form control *named* innerText when one exists; use the real getter.
  const innerText=Object.getOwnPropertyDescriptor(HTMLElement.prototype,'innerText').get;
  const hinted=new WeakSet();
  const shortHint=(value,limit)=>String(value||'').replace(/\s+/g,' ').replace(/→/g,'›').trim().slice(0,limit);
  const hintScope='article,li,tr,[role="listitem"],[role="row"],form,dialog,[role="dialog"]';
  const controlHint=e=>{
    const parts=[];
    const scope=closest(e,hintScope);
    const heading=scope?.querySelector('h1,h2,h3,h4,h5,h6,[role="heading"],th[scope="row"],[role="rowheader"],legend');
    const context=heading && visible(heading) ? shortHint(name(heading),64) : '';
    if (context) parts.push('in '+context);
    const icon=e.querySelector('svg');
    const symbol=icon?.querySelector('use');
    const iconName=icon?.getAttribute('data-icon') || icon?.id ||
      (symbol?.getAttribute('href') || symbol?.getAttribute('xlink:href') || '').split('#')[1];
    if (iconName && /^[\w-]{1,48}$/.test(iconName)) parts.push('icon:'+iconName);
    for (const attr of ['data-testid','name','id']) {
      const value=e.getAttribute(attr);
      if (value && /^[A-Za-z][\w-]{1,47}$/.test(value)) {
        parts.push(attr+':'+value);
        break;
      }
    }
    return parts.join('; ');
  };
  // Native .form also resolves controls associated by a form= attribute outside the subtree.
  // Record events, never field values or a claim that the application accepted the edit.
  const formEvents=cache.formEvents ||= new WeakMap(), watchedFields=cache.watchedFields ||= new WeakSet();
  const recordFormEvent=cache.recordFormEvent ||= event=>{
    const e=event.currentTarget;
    if (e!==event.target) return;
    const state=formEvents.get(event.type==='submit' ? e : e.form);
    if (!state || e.type==='password' || e.type==='hidden') return;
    state.version++;
    state.last=event.type==='submit' ? 'submit event observed' : 'edited; no submit observed since edit';
  };
  const forms=new Map();
  const isSubmit=e=>(e.tagName==='BUTTON' || e.tagName==='INPUT') && ['submit','image'].includes(e.type);
  const isField=e=>['INPUT','TEXTAREA','SELECT'].includes(e.tagName) && !e.readOnly &&
    !['button','reset','submit','image','file'].includes(e.type);
  const observeFormControl=e=>{
    const form=e.form;
    if (!form || (!isSubmit(e) && !isField(e))) return;
    if (!formEvents.has(form)) {
      formEvents.set(form,{version:0,last:''});
      EventTarget.prototype.addEventListener.call(form,'submit',recordFormEvent,true);
    }
    let group=forms.get(form);
    if (!group) forms.set(form,group={fields:[],submit:false});
    if (isSubmit(e)) group.submit=true;
    else {
      if (group.fields.length<3) group.fields.push(e);
      if (!watchedFields.has(e)) {
        e.addEventListener('input',recordFormEvent,true);
        watchedFields.add(e);
      }
    }
  };
  const formHint=e=>{
    const form=e.form, group=form && forms.get(form);
    if (!group?.submit || (!isSubmit(e) && !isField(e))) return '';
    const owner='form '+identity(form);
    const fields=isSubmit(e) ? group.fields.map(f=>shortHint(name(f)||role(f),40)).join(', ') : '';
    const last=formEvents.get(form).last;
    return (isSubmit(e) ? 'submit '+owner+(fields ? ' ('+fields+')' : '') : owner)+(last ? '; '+last : '');
  };
  cache.guard=(e,scopeTexts)=>{
    if (!e?.isConnected || cache.blocked(e) ||
        !(visible(e) || cache.proxy(e) || (e.type==='file' && safe(e) && fileReachable(e)))) return null;
    const scope=e.closest('form,dialog,[role="dialog"],article,li,tr,[role="row"]') || e.parentElement;
    // Many sibling controls share the same rendered context. Reuse it only within this
    // synchronous observation; pre-input guard calls must always read the live value.
    // A full snapshot sends the shared string once per scope, not once per
    // sibling over CDP. A single pre-input guard always returns the text itself.
    let scopeText=scopeTexts?.get(scope);
    if (scopeText===undefined) {
      const text=(scope instanceof HTMLElement ? innerText.call(scope) : '').slice(0,6000);
      if (scopeTexts) {
        scopeText=guardTexts.push(text)-1;
        scopeTexts.set(scope,scopeText);
      } else scopeText=text;
    }
    return [identity(e),role(e),name(e),e.value??null,e.checked??null,e.selectedIndex??null,
      e.readOnly??null,e.matches(':disabled'),e.getAttribute('aria-disabled'),
      e.getAttribute('aria-expanded'),e.getAttribute('aria-checked'),e.getAttribute('aria-selected'),
      e.getAttribute('aria-pressed'),e.getAttribute('href'),
      // Option meaning must not depend on the truncated scope text.
      e.tagName==='SELECT' ? [...e.options].map(o=>[o.value,o.label,o.disabled||!!o.closest('optgroup[disabled]')]) : null,
      e.type==='file' ? [e.accept,e.multiple,[...e.files].map(f=>[f.name,f.size,f.lastModified])] : null,
      e.tagName==='CANVAS' ? [e.width,e.height] : null,
      e.getAttribute('draggable'),e.getAttribute('aria-dropeffect'),e.getAttribute('data-dropzone'),
      hinted.has(e) ? controlHint(e) : null,
      e.form ? [identity(e.form),e.type,formEvents.get(e.form)?.version,formHint(e)] : null,scopeText];
  };
  const actions=[];
  const candidates=[], labelCounts=new Map();
  for (const e of deepAll(selector)) {
    if (!safe(e) || cache.blocked(e)) continue;
    const inView=q=>{const r=q.getBoundingClientRect(), x=r.x+r.width/2, y=r.y+r.height/2;
      return r.width>0 && r.height>0 && x>=0 && y>=0 && x<innerWidth && y<innerHeight};
    const box=e.type==='file' ? (fileReachable(e) ? e : null) :
      visible(e) && inView(e) ? e : cache.proxy(e) && inView(cache.proxy(e)) ? cache.proxy(e) : null;
    const rname=role(e);
    if (!box || !rname) continue;
    const r=box.getBoundingClientRect();
    if (rname==='gridcell' && e.querySelector('button,[role="button"]')) continue;
    const named=name(e).trim();
    const key=rname+'\0'+named.replace(/\s+/g,' ').toLowerCase();
    const base={node:identity(e),role:rname,label:named||(e.type==='file'?'file upload':rname),
      rect:{x:r.x,y:r.y,w:r.width,h:r.height}};
    // Occlusion is geometry: dropped from the offer after the marker, which compares meaning only.
    if (e.type!=='file' && !cache.point(e)) base.covered=true;
    candidates.push({e,base,key,named});
    if (!base.covered) {
      observeFormControl(e);
      labelCounts.set(key,(labelCounts.get(key)||0)+1);
    }
  }
  for (const {e,base,key,named} of candidates) {
    if (!base.covered && (!named || labelCounts.get(key)>1)) {
      const hint=controlHint(e);
      if (hint) {
        hinted.add(e);
        base.label+=' · '+hint;
      }
    }
    const form=formHint(e);
    if (form) base.label+=' · '+form;
    for (const key of ['checked','selected','expanded','pressed']) {
      const value=e.getAttribute('aria-'+key);
      if (value!==null) base[key]=value;
    }
    if (['checkbox','radio'].includes(e.type)) base.checked=String(e.checked);
    if (e.type==='file') {
      const rules=e.accept.split(',').map(rule=>rule.trim().toLowerCase()).filter(Boolean);
      const target=base.label;
      // Attached files are state the model must see, or it may attach the same file again.
      const attached=[...e.files].map(f=>f.name).join(', ');
      const matching=[];
      window.__jevAllowedUploadNames.forEach((file,index)=>{
        const mime=window.__jevAllowedUploadTypes?.[index] || '';
        if (!rules.length || rules.some(rule=>(rule.startsWith('.') && file.toLowerCase().endsWith(rule)) ||
            rule===mime || (rule.endsWith('/*') && mime.startsWith(rule.slice(0,-1))))) {
          matching.push(index);
          actions.push({...base,kind:'upload',file_index:index,value:attached,label:'Upload '+file+' to '+target});
        }
      });
      // Each setFileInputFiles replaces the selection, so a multi-file attach is one explicit choice.
      if (e.multiple && matching.length>1)
        actions.push({...base,kind:'upload',file_index:'all',file_indices:matching,value:attached,
          label:'Upload all '+matching.length+' authorized files ('+
            matching.map(i=>window.__jevAllowedUploadNames[i]).join(', ')+') to '+target});
    } else if (e.tagName==='SELECT') {
      for (const o of e.options) if (!o.selected && !o.disabled && !o.closest('optgroup[disabled]'))
        actions.push({...base,kind:'select',value:o.value,option_index:o.index+1,
          current_value:[...e.selectedOptions].map(o=>o.label).join(', '),label:base.label+' → '+o.label});
    } else {
      const editable=!e.readOnly && e.getAttribute('aria-readonly')!=='true' &&
        (['textbox','searchbox','spinbutton'].includes(base.role) ||
          (base.role==='combobox' && ['INPUT','TEXTAREA'].includes(e.tagName)));
      const value='value' in e ? String(e.value) :
        e.isContentEditable || base.role==='combobox' ? e.innerText.trim() : '';
      const format=e.tagName==='INPUT' && formats[e.type];
      actions.push({...base,kind:editable?'fill':'click',value,...(format ? {format} : {})});
      // A segmented control's calendar is browser UI, not DOM, so opening it would be a dead end.
      if (editable && !format) actions.push({...base,kind:'click',value,label:'Open '+base.label});
    }
  }
  // A nested scroller is an observed target even when its hidden children are not yet actionable.
  // The wheel point must be one whose nearest vertical scroller is this container, and never a form
  // control: a wheel over an inner list scrolls the inner list, and over a focused number field changes it.
  const scrollsY=e=>e.scrollHeight>e.clientHeight+2 &&
    ['auto','scroll'].includes(getComputedStyle(e).overflowY);
  cache.wheelPoint=e=>{
    if (!e?.isConnected || !visible(e) || !scrollsY(e)) return null;
    const r=e.getBoundingClientRect();
    const left=Math.max(0,r.left), right=Math.min(innerWidth,r.right);
    const top=Math.max(0,r.top), bottom=Math.min(innerHeight,r.bottom);
    if (right-left<2 || bottom-top<2) return null;
    for (const fy of [0.5,0.25,0.75,0.1,0.9]) for (const fx of [0.5,0.25,0.75]) {
      const x=left+(right-left)*fx, y=top+(bottom-top)*fy, hit=hitAt(x,y);
      if (!hit || !cache.contains(e,hit) || closest(hit,'input,textarea,select,[contenteditable]')) continue;
      let owner=hit;
      while (owner && owner!==e && !scrollsY(owner)) owner=composedParent(owner);
      if (owner===e) return {x,y};
    }
    return null;
  };
  // A step of three quarters of the visible height keeps context between screens; never past the end.
  cache.wheelStep=(e,direction)=>{
    const room=direction>0 ? e.scrollHeight-e.clientHeight-e.scrollTop : e.scrollTop;
    return direction*Math.max(1,Math.min(Math.round(room),Math.min(560,Math.max(120,Math.round(e.clientHeight*0.75)))));
  };
  const scrollables=[];
  for (const e of deepAll('*')) {
    if (e===document.body || e===document.documentElement || e.scrollHeight<=e.clientHeight+2) continue;
    if (!cache.wheelPoint(e)) continue;
    const r=e.getBoundingClientRect();
    const area=Math.max(0,Math.min(innerWidth,r.right)-Math.max(0,r.left))*
      Math.max(0,Math.min(innerHeight,r.bottom)-Math.max(0,r.top));
    const labelled=(e.getAttribute('aria-labelledby')||'').split(/\s+/)
      .map(id=>e.getRootNode().getElementById?.(id)?.textContent?.trim()).filter(Boolean).join(' ');
    const label=(labelled || e.getAttribute('aria-label') || e.getAttribute('title') || e.getAttribute('role') ||
      e.innerText?.trim().slice(0,60) || 'scroll area').replace(/\s+/g,' ').slice(0,80);
    scrollables.push({node:identity(e),label,area,top:e.scrollTop,height:e.scrollHeight,view:e.clientHeight,
      down:cache.wheelStep(e,1),up:cache.wheelStep(e,-1)});
  }
  // Keep the largest visible scroll areas; tiny incidental scrollers would crowd out real controls.
  scrollables.sort((a,b)=>b.area-a.area).splice(6);
  const words=[]; let length=0;
  const range=document.createRange();
  for (const root of roots) {
    const walker=document.createTreeWalker(root===document ? document.body : root,NodeFilter.SHOW_TEXT);
    let node;
    while ((node=walker.nextNode())) {
      const value=node.textContent.trim(), parent=node.parentElement;
      if (!value || !parent || parent.closest('script,style,noscript,template') || !visible(parent)) continue;
      range.selectNodeContents(node); const r=range.getBoundingClientRect();
      if (r.width>0 && r.height>0 && r.bottom>0 && r.top<innerHeight && r.right>0 && r.left<innerWidth) {
        words.push(value); length+=value.length+(words.length>1 ? 1 : 0);
        if (length>6000) break;
      }
    }
    if (length>6000) break;
  }
  // UTF-16 slice must not leave half of an emoji at the boundary of the UTF-8 model request.
  const text=words.join('\n').slice(0,6000).replace(/[\uD800-\uDBFF]$/, ''), height=document.documentElement.scrollHeight;
  // Only declared draggable nodes and observed drop zones; canvas pixels are not DOM targets.
  const sources=deepAll('[draggable="true"]').filter(e=>!cache.blocked(e) && visible(e) && cache.point(e));
  const destinations=deepAll('[ondrop],[aria-dropeffect],[data-dropzone]')
    .filter(e=>!cache.blocked(e) && visible(e) && cache.point(e));
  let omitted_actions=0, dragSlots=250;
  if (sources.length && destinations.length) {
    const drops=new Set(destinations);
    for (const source of sources) {
      // Bound the Cartesian product without letting unrelated buttons exhaust its slots or
      // silently exposing half the destinations for a source. Unseen pairs preclude DONE.
      const count=destinations.length-Number(drops.has(source));
      if (count>dragSlots) { omitted_actions+=count; continue; }
      dragSlots-=count;
      for (const destination of destinations) if (source!==destination)
        actions.push({node:identity(source),target_node:identity(destination),kind:'drag',
          role:'draggable',label:'Drag '+(name(source)||'item')+' → '+(name(destination)||'drop area')});
    }
  }
  // Bounded positional fallback. These are canvas regions, NOT recognized visual objects.
  const regionNames=['top-left','top-centre','top-right','middle-left','centre','middle-right',
    'bottom-left','bottom-centre','bottom-right'];
  cache.canvasPoint=(e,region)=>{
    if (e?.tagName!=='CANVAS' || !visible(e) || !Number.isInteger(region) || region<0 || region>8) return null;
    const r=e.getBoundingClientRect(), x=r.left+r.width*((region%3+0.5)/3),
      y=r.top+r.height*((Math.floor(region/3)+0.5)/3);
    return r.width && r.height && x>=0 && y>=0 && x<innerWidth && y<innerHeight &&
      hitAt(x,y)===e ? {x,y} : null;
  };
  for (const e of deepAll('canvas[aria-label],canvas[title]')) {
    if (e.getAttribute('role')==='button') continue;
    for (let region=0;region<9;region++) if (cache.canvasPoint(e,region))
      actions.push({node:identity(e),kind:'canvas_click',role:'canvas',region,
        label:(name(e)||'canvas')+' → '+regionNames[region]+' region (position only)'});
  }
  // Pixels the DOM cannot describe: canvases, plugins, and frames. The visual fallback may act only at a point
  // inside one of these observed elements, and only where a click lands on that element (cache.visualPoint).
  const visual_regions=[];
  for (const e of scope ? [] : deepAll('canvas,iframe,frame,embed,object')) {
    if (visual_regions.length>=12 || !visible(e)) continue;
    const r=e.getBoundingClientRect(), left=Math.max(0,r.left), top=Math.max(0,r.top);
    const w=Math.min(innerWidth,r.right)-left, h=Math.min(innerHeight,r.bottom)-top;
    if (w<48 || h<48) continue;
    visual_regions.push({node:identity(e),kind:e.tagName.toLowerCase(),
      label:(e.getAttribute('aria-label')||e.getAttribute('title')||'').slice(0,80),rect:{x:left,y:top,w,h}});
  }
  cache.visualPoint=(e,x,y)=>{
    if (!e?.isConnected || cache.blocked(e) || !visible(e) || !(x>=0 && y>=0 && x<innerWidth && y<innerHeight))
      return false;
    const r=e.getBoundingClientRect();
    if (x<r.left || y<r.top || x>=r.right || y>=r.bottom) return false;
    const h=hitAt(x,y);
    return !!h && cache.contains(e,h);
  };
  const page_key=cache.pageKey();
  // Compare meaning and identity. Geometry is always resolved and hit-tested just before input.
  const semantics=actions.map(({rect,covered,...action})=>action);
  const marker=[performance.timeOrigin,location.href,scrollX,scrollY,innerWidth,innerHeight,
    document.title,text,semantics,page_key[6],scrollables.map(({node,top,height,view})=>[node,top,height,view]),
    visual_regions.map(({node,kind})=>[node,kind]),scope ? identity(scope) : null];
  cache.offered=new Set();
  if (markerOnly) {
    // Focus redirection checks still need the current set of visible controls.
    for (const a of actions) if (!a.covered) cache.offered.add(a.node);
    return marker;
  }
  const guards={}, scopeTexts=new Map(), guardTexts=[];
  for (const a of actions) if (!(a.node in guards)) guards[a.node]=cache.guard(cache.nodes.get(a.node),scopeTexts);
  for (const a of actions) if (a.target_node && !(a.target_node in guards))
    guards[a.target_node]=cache.guard(cache.nodes.get(a.target_node),scopeTexts);
  for (const r of visual_regions) if (!(r.node in guards)) guards[r.node]=cache.guard(cache.nodes.get(r.node),scopeTexts);
  // Above the action cap, the host ranks whole observed nodes without exposing the caller's
  // goal to page JS. Reference the already-transmitted semantic rows instead of repeating them.
  const dense_rows=actions.length>250 ? [] : null;
  let kept=0;
  for (let i=0;i<actions.length;i++) {
    const a=actions[i];
    if (a.covered) continue;
    const id='e'+a.node+'_'+a.kind+
      (a.option_index ? '_'+a.option_index : a.target_node ? '_'+a.target_node :
        a.file_index!==undefined ? '_'+a.file_index : a.region!==undefined ? '_'+a.region : '');
    // Never follow redirected focus into an existing field just because the budget omitted it.
    cache.offered.add(a.node);
    if (dense_rows) dense_rows.push([i,id,a.rect]);
    else { a.id=id; actions[kept++]=a; }
  }
  actions.length=kept;
  if (!scope && scrollY+innerHeight<height-2) actions.push({id:'scroll_down',kind:'scroll',label:'Scroll down',delta:560});
  if (!scope && scrollY>0) actions.push({id:'scroll_up',kind:'scroll',label:'Scroll up',delta:-560});
  for (const s of scrollables) {
    if (s.top+s.view<s.height-2)
      actions.push({id:'scroll_'+s.node+'_down',kind:'scroll',node:s.node,label:'Scroll down '+s.label,delta:s.down});
    if (s.top>0)
      actions.push({id:'scroll_'+s.node+'_up',kind:'scroll',node:s.node,label:'Scroll up '+s.label,delta:s.up});
  }
  actions.push({id:'wait',kind:'wait',label:'Wait for the page to update'});
  // Document age lets the executor wait out post-load script churn only where it happens.
  const now=performance.now();
  return {url:location.href,title:document.title,w:innerWidth,h:innerHeight,text,age:Math.round(now),
    quiet_ms:Math.floor(now-cache.changed),
    scroll:{y:scrollY,height,containers:scrollables.map(({node,label,top,height,view})=>({node,label,top,height,view}))},
    actions,marker,page_key,guards,guardTexts,omitted_actions,...(dense_rows ? {dense_rows} : {}),
    text_truncated:length>6000,visual_regions,
    has_frames:!scope && deepAll('iframe,frame').length>0};
})
