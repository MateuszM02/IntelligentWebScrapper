
const cfg = __CFG__;
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const started = Date.now();
// Copy every JSON answer the page receives (its own "next page" requests): this is the most
// reliable source of the later pages, whatever the HTML looks like.
const captured = [];
let capturedBytes = 0;
const keep = (url, text) => {
  if (typeof text !== 'string' || text.length < 20 || text.length > 4e6 || capturedBytes + text.length > 3e7) return;
  const c = text.trimStart()[0];
  if (c !== '{' && c !== '[') return;
  captured.push({ url: String(url || ''), text }); capturedBytes += text.length;
};
try {
  const realFetch = window.fetch;
  if (realFetch) {
    window.fetch = function (...args) {
      const promise = realFetch.apply(this, args);
      promise.then((r) => { try { r.clone().text().then((t) => keep(r.url, t)).catch(() => {}); } catch (e) { /* ignore */ } }).catch(() => {});
      return promise;
    };
  }
  const realSend = XMLHttpRequest.prototype.send;
  XMLHttpRequest.prototype.send = function (...args) {
    this.addEventListener('load', () => {
      try { if (this.responseType === '' || this.responseType === 'text') keep(this.responseURL, this.responseText); } catch (e) { /* ignore */ }
    });
    return realSend.apply(this, args);
  };
} catch (e) { /* capturing is optional */ }
const norm = (s) => String(s || '').replace(/\s+/g, ' ').trim();
const height = () => Math.max(
  document.body ? document.body.scrollHeight : 0, document.documentElement.scrollHeight);
const top = (el) => el.getBoundingClientRect().top + window.scrollY;
const visible = (el) => {
  const r = el.getBoundingClientRect();
  const s = getComputedStyle(el);
  return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none';
};

// ---------------------------------------------------------------- the list items
// Either the schema's selector, or the biggest group of look-alike siblings that contain text.
let guessed = null;
const guessItems = () => {
  let best = null, bestScore = 0;
  for (const parent of document.body.querySelectorAll('*')) {
    if (parent.children.length < 5 || /^(SELECT|DATALIST|SCRIPT|STYLE|HEAD|NAV)$/.test(parent.tagName)) continue;
    const groups = new Map();
    for (const child of parent.children) {
      if (/^(SCRIPT|STYLE|LINK|META|OPTION|BR|HR|SVG)$/i.test(child.tagName)) continue;
      const key = child.tagName + '|' + child.className;
      if (!groups.has(key)) groups.set(key, []);
      groups.get(key).push(child);
    }
    for (const [key, members] of groups) {
      if (members.length < 5) continue;
      const lengths = members.map((m) => norm(m.innerText).length);
      const avg = lengths.reduce((a, b) => a + b, 0) / members.length;
      if (avg < 25) continue;                                  // page numbers, menu entries, tags
      const score = members.length * Math.min(avg, 400);
      if (score > bestScore) { bestScore = score; best = { parent, key }; }
    }
  }
  return best;
};
const items = () => {
  if (cfg.item) {
    try {
      const found = Array.from(document.querySelectorAll(cfg.item));
      if (found.length) return found;
    } catch (e) { /* bad selector: fall through to guessing */ }
  }
  if (!guessed || !guessed.parent.isConnected) guessed = guessItems();
  if (!guessed) return [];
  const found = Array.from(guessed.parent.children).filter((c) => c.tagName + '|' + c.className === guessed.key);
  if (found.length) return found;
  guessed = guessItems();
  return guessed ? Array.from(guessed.parent.children).filter((c) => c.tagName + '|' + c.className === guessed.key) : [];
};
const itemKey = (el) => {
  const a = el.querySelector('a[href]') || (el.tagName === 'A' ? el : null);
  return a ? a.href : norm(el.innerText).slice(0, 200);
};

// Pages that replace or virtualise their list lose items we have already seen: keep a copy of each.
const seen = new Map();          // key -> clone (insertion order = order of appearance)
const harvest = () => {
  let added = 0;
  for (const el of items()) {
    const key = itemKey(el);
    if (key && !seen.has(key)) { seen.set(key, el.cloneNode(true)); added++; }
  }
  return added;
};
const signature = () => {
  const list = items();
  return list.length + '|' + (list.length ? itemKey(list[0]) + '|' + itemKey(list[list.length - 1]) : '') +
    '|' + height() + '|' + captured.length + '|' + (document.body.textContent || '').length;
};

// ---------------------------------------------------------------- "show more" buttons
const MORE = new RegExp(
  '(show|load|see|view|display)\\s+(more|next|all)|more\\s+(jobs|offers|results|items|products|listings)' +
  '|expand(\\s+(all|list|results|offers))?\\s*$|poka[żz]\\s+(wi[ęe]cej|kolejne|nast[ęe]pne|wszystkie)' +
  '|zobacz\\s+(wi[ęe]cej|kolejne|wszystkie)|wy[śs]wietl\\s+wi[ęe]cej|wczytaj\\s+wi[ęe]cej' +
  '|za[łl]aduj\\s+(wi[ęe]cej|kolejne)|wi[ęe]cej\\s+(ofert|wynik)|rozwi[ńn](\\s+(list[ęe]|wyniki|wi[ęe]cej|ofert\\w*))?\\s*$' +
  '|mehr\\s+(anzeigen|laden)|weitere\\s+(laden|anzeigen)|afficher\\s+plus|voir\\s+plus|cargar\\s+m[áa]s' +
  '|ver\\s+m[áa]s|mostrar\\s+m[áa]s', 'i');
const BARE_MORE = /^(wi[ęe]cej|more|mehr|plus|m[áa]s|\+)\W*$/i;      // too vague unless it sits below the list
const textOf = (el) => norm(el.innerText || el.value || el.getAttribute('aria-label') || el.getAttribute('title'));
// Links with a real address are clickable too: pages that route on the client handle the click
// themselves; for the rest this guard cancels the navigation, which would destroy the script.
let clicking = false;
document.addEventListener('click', (e) => { if (clicking && !e.defaultPrevented) e.preventDefault(); });
const fire = (target, Type, type, r) => {
  try {
    target.dispatchEvent(new Type(type, {
      bubbles: true, cancelable: true, composed: true, view: window, button: 0,
      buttons: /down$/.test(type) ? 1 : 0, clientX: r.left + r.width / 2, clientY: r.top + r.height / 2,
      pointerId: 1, pointerType: 'mouse', isPrimary: true,
    }));
  } catch (e) { /* an engine without this event type */ }
};
const press = (el) => {
  const target = el.querySelector('a, button') || el;
  target.scrollIntoView({ block: 'center' });
  const r = target.getBoundingClientRect();
  clicking = true;
  try {
    // what a real mouse does before the click: some widgets listen to pointer events only
    for (const t of ['pointerover', 'pointerenter']) fire(target, PointerEvent, t, r);
    for (const t of ['mouseover', 'mouseenter']) fire(target, MouseEvent, t, r);
    fire(target, PointerEvent, 'pointerdown', r); fire(target, MouseEvent, 'mousedown', r);
    fire(target, PointerEvent, 'pointerup', r); fire(target, MouseEvent, 'mouseup', r);
    target.click();
  } finally { clicking = false; }
};
// The address a control would navigate to (same site, not this very page), or ''.
const linkOf = (el) => {
  const a = el.closest ? (el.closest('a[href]') || el.querySelector('a[href]')) : null;
  if (!a) return '';
  const raw = a.getAttribute('href') || '';
  if (!raw || raw.startsWith('#') || /^(javascript|mailto|tel):/i.test(raw)) return '';
  try {
    const u = new URL(a.href, location.href), here = new URL(location.href);
    if (!/^https?:$/.test(u.protocol) || u.origin !== here.origin) return '';
    u.hash = ''; here.hash = '';
    return u.href === here.href ? '' : u.href;
  } catch (e) { return ''; }
};
const isDisabled = (el) => {
  for (let node = el, i = 0; node && i < 3; node = node.parentElement, i++) {
    if (node.disabled || node.getAttribute('aria-disabled') === 'true') return true;
    if (/(^|[\s_-])(disabled|inactive)([\s_-]|$)/i.test(String(node.className || ''))) return true;
  }
  return false;
};
const findMore = () => {
  const list = items();
  const lastTop = list.length ? top(list[list.length - 1]) : null;
  const nodes = document.querySelectorAll('button, [role=button], input[type=button], input[type=submit], a, summary');
  let fallback = null;
  for (const el of nodes) {
    const text = textOf(el);
    if (!text || text.length > 60 || isDisabled(el) || !visible(el)) continue;
    const below = lastTop === null || top(el) >= lastTop - 150;           // a button for the list sits after it
    if (MORE.test(text)) { if (below) return el; fallback = fallback || el; }
    else if (BARE_MORE.test(text) && below && lastTop !== null) return el;
  }
  return fallback;
};

// ---------------------------------------------------------------- pagers without links (buttons, <li>)
const NEXT_TEXT = /^(next|nast[ęe]pna|dalej|kolejna|weiter|suivante?|siguiente)(\s+(strona|page))?$/i;
const NEXT_SYMBOL = /^[›»→>▶►❯⟩]+$/;
const isCurrent = (el) => {
  for (let node = el, i = 0; node && i < 2; node = node.firstElementChild, i++) {
    if (['true', 'page', 'step', 'location'].includes(node.getAttribute('aria-current'))) return true;
    if (/(^|[\s_-])(active|current|selected)([\s_-]|$)/i.test(String(node.className || ''))) return true;
    if (node.getAttribute('aria-selected') === 'true') return true;
  }
  return false;
};
const pageNumber = (el) => {
  const text = norm(el.innerText);
  if (/^\d{1,4}$/.test(text)) return parseInt(text, 10);
  const m = norm(el.getAttribute('aria-label') || el.getAttribute('title')).match(/(?:page|strona|stron[ęe]|seite|p[áa]gina)\s*(\d{1,4})\b/i);
  return m && text.length < 12 ? parseInt(m[1], 10) : null;
};
const findPager = (viewed) => {
  const list = items();
  const firstTop = list.length ? top(list[0]) : 0;
  const clickable = Array.from(document.querySelectorAll('li, button, a, [role=button], span, div'))
    .filter((el) => visible(el) && top(el) >= firstTop);
  // numbered entries, grouped by their parent
  const groups = new Map();
  for (const el of clickable) {
    if (el.children.length > 1 || pageNumber(el) === null) continue;
    if (!groups.has(el.parentElement)) groups.set(el.parentElement, []);
    groups.get(el.parentElement).push(el);
  }
  let best = null;
  for (const [parent, els] of groups) {
    const nums = els.map(pageNumber);
    if (els.length >= 3 && Math.max(...nums) - Math.min(...nums) <= els.length + 2 && (!best || els.length > best.els.length)) {
      best = { parent, els, nums };
    }
  }
  if (best) {
    const idx = best.els.findIndex(isCurrent);
    const current = idx >= 0 ? best.nums[idx] : viewed;
    const nextNum = best.els.filter((e, i) => best.nums[i] > current && !isDisabled(e))
      .sort((a, b) => pageNumber(a) - pageNumber(b))[0];
    const exact = best.els.find((e, i) => best.nums[i] === current + 1 && !isDisabled(e));
    // the pager's arrow: a sibling or a neighbour of the number list
    const scope = best.parent.parentElement || best.parent;
    const arrow = Array.from(scope.querySelectorAll('li, button, a, [role=button], span, div'))
      .find((el) => !isDisabled(el) && visible(el) && el.children.length <= 1 && isNext(el));
    if (exact) return { el: exact, how: 'page ' + (current + 1) };
    if (arrow) return { el: arrow, how: 'next arrow' };
    if (nextNum) return { el: nextNum, how: 'page ' + pageNumber(nextNum) };
    return null;
  }
  // no numbers: a lone "Next" control
  const lone = clickable.find((el) => !isDisabled(el) && el.children.length <= 1 && isNext(el));
  return lone ? { el: lone, how: 'next arrow' } : null;
};
const isNext = (el) => {
  const label = norm(el.getAttribute('aria-label') || el.getAttribute('title') || '');
  const text = norm(el.innerText);
  if (/(prev|poprz|wstecz|back|zur[üu]ck|pr[ée]c)/i.test(label + ' ' + String(el.className || ''))) return false;
  if (NEXT_TEXT.test(text) || NEXT_SYMBOL.test(text) || NEXT_TEXT.test(label)) return true;
  if (/(^|\s)(next|nast[ęe]pna|kolejna)/i.test(label)) return true;
  return !text && /(^|[\s_-])(next|nast)/i.test(String(el.className || ''));
};

// ---------------------------------------------------------------- cookie banner
// Some pages keep their buttons inert (or covered) until the cookie question is answered.
// "Reject / only necessary" is preferred; otherwise "accept". Only buttons inside a banner count.
const REJECT = /^(odrzu[ćc](\s+wszystkie)?|tylko\s+(niezb[ęe]dne|wymagane|konieczne)|reject(\s+all)?|decline(\s+all)?|deny|(use\s+)?(only\s+)?(necessary|essential)(\s+only)?|refuse|ablehnen|refuser|rechazar)\s*$/i;
const ACCEPT = /^(akceptuj[ęe]?(\s+(wszystkie|wszystko))?(\s+cookies?)?|zaakceptuj(\s+wszystkie)?|zgadzam\s+si[ęe]|przyjmuj[ęe]|rozumiem|accept(\s+all)?(\s+cookies?)?|allow(\s+all)?(\s+cookies?)?|i\s+agree|got\s+it|ok|alle\s+akzeptieren|accepter|aceptar)\s*$/i;
const COOKIE_WORDS = /cookie|ciasteczk|consent|zgod[ay]|privacy|prywatno|rodo|gdpr/i;
const inBanner = (el) => {
  let wordy = false, floating = false;
  for (let n = el, i = 0; n && n !== document.body && i < 9; n = n.parentElement, i++) {
    const sig = (n.id || '') + ' ' + String(n.className || '') + ' ' + (n.getAttribute('aria-label') || '');
    if (COOKIE_WORDS.test(sig) || (n.innerText && n.innerText.length < 4000 && /cookie|ciasteczk/i.test(n.innerText))) wordy = true;
    const pos = getComputedStyle(n).position;
    if (pos === 'fixed' || pos === 'sticky' || n.getAttribute('role') === 'dialog' || n.tagName === 'DIALOG') floating = true;
  }
  return wordy && floating;
};
const dismissConsent = async () => {
  const buttons = Array.from(document.querySelectorAll('button, [role=button], a, input[type=button], input[type=submit]'))
    .filter((el) => visible(el) && textOf(el).length <= 40 && inBanner(el));
  const choice = buttons.find((b) => REJECT.test(textOf(b))) || buttons.find((b) => ACCEPT.test(textOf(b)));
  if (!choice) return '';
  const label = textOf(choice);
  clicking = true;
  try { choice.click(); } finally { clicking = false; }
  await sleep(500);
  return label;
};

// ---------------------------------------------------------------- main loop
let stable = 0, clicks = 0, rounds = 0, viewed = 1, pagerUsed = false;
let batches = 0;                                   // "show more" clicks that brought something: each is a page
let lastMore = null, follow = null, idleClicks = 0, linkIdle = 0;
let consent = '';
try { consent = await dismissConsent(); } catch (e) { /* never let the banner logic stop the run */ }
await sleep(Math.min(cfg.pause, 600));              // let the page finish starting up before the first click
harvest();
let prevTotal = seen.size, prevCaptured = 0;
const startTotal = seen.size;
const startText = (document.body.textContent || '').length;
let prevText = startText;
const enough = () => cfg.target > 0 && seen.size >= cfg.target;
for (; rounds < cfg.rounds; rounds++) {
  if (enough() || Date.now() - started > cfg.budget) break;
  guessed = null;                                  // look for the list again: the page may have re-rendered
  harvest();
  const before = signature();
  const known = seen.size;
  let acted = false;
  const room = viewed + batches < cfg.maxPages;    // pager pages and "show more" batches both count
  const more = room ? findMore() : null;
  let usedMore = false;
  let usedPager = false;
  if (more) {
    lastMore = { text: textOf(more).slice(0, 60), tag: more.tagName.toLowerCase(), href: linkOf(more), html: more.outerHTML.slice(0, 240) };
    press(more);
    clicks++; acted = true; usedMore = true; batches++;
  } else if (room) {
    const pager = findPager(viewed);
    if (pager) {
      press(pager.el);
      clicks++; acted = true; usedPager = true; pagerUsed = true; viewed++;
    }
  }
  if (!acted || !pagerUsed) window.scrollTo(0, height());
  // wait for the page to react (a pager usually fetches data first)
  const deadline = Date.now() + (acted ? cfg.pause * 4 : cfg.pause);
  await sleep(Math.min(cfg.pause, 400));
  while (Date.now() < deadline && signature() === before) await sleep(100);
  await sleep(Math.min(cfg.pause, 300));
  harvest();
  if (seen.size === known && signature() === before) {
    if (usedPager) viewed--;                         // the pager click changed nothing: not a new page
    if (++stable >= 3) break;
  } else { stable = 0; }
  const textNow = (document.body.textContent || '').length;
  if (usedMore) {
    // A click is productive when it brought new items, a JSON answer or a good amount of new text (new
    // items may land outside the list we are watching). Otherwise, for a LINK, the page expects a real
    // navigation (or its script is not running): give the address back instead of clicking in vain.
    const productive = seen.size > prevTotal || captured.length > prevCaptured || textNow - prevText > 200;
    if (productive) { idleClicks = 0; linkIdle = 0; }
    else { batches--; idleClicks++; if (lastMore.href) linkIdle++; }
    if (lastMore.href && linkIdle >= 2) { follow = lastMore; break; }
    if (idleClicks >= 12) break;
  }
  prevTotal = seen.size; prevCaptured = captured.length; prevText = textNow;
}
harvest();
if (!follow && lastMore && lastMore.href && seen.size === startTotal) follow = lastMore;
const endText = (document.body.textContent || '').length;      // before copied items are put back

// Hand the page back with every item present: put items that scrolled / paged away back into the list.
const live = new Map(items().map((el) => [itemKey(el), el]));
const missing = [...seen.keys()].filter((k) => !live.has(k));
if (missing.length) {
  const anchor = items()[0];
  const parent = anchor ? anchor.parentElement : document.body;
  const ordered = [...seen.keys()].map((k) => live.get(k) || seen.get(k));
  const holder = document.createDocumentFragment();
  ordered.forEach((el) => holder.appendChild(el));
  parent.appendChild(holder);
}
for (const c of captured) {
  const tag = document.createElement('script');
  tag.type = 'application/json';
  tag.setAttribute('data-mm-json', c.url);
  tag.textContent = c.text.replace(/<\/(script)/gi, '<\\/$1');
  document.body.appendChild(tag);
}
const describe = () => {
  const list = items();
  const first = list[0];
  const controls = Array.from(document.querySelectorAll('button, [role=button], a, li'))
    .filter((el) => visible(el) && el.children.length <= 2)
    .map((el) => norm(el.innerText || el.getAttribute('aria-label') || '').slice(0, 30))
    .filter((t) => t && t.length <= 30);
  return {
    items: list.length, selector: cfg.item || (guessed ? guessed.key.slice(0, 80) : ''),
    firstItem: first ? norm(first.innerText).slice(0, 80) : '',
    json: captured.length, controls: Array.from(new Set(controls)).slice(0, 45),
    more: lastMore, consent: consent, textGrowth: endText - startText,
  };
};
try { document.body.setAttribute('data-mm-report', JSON.stringify(describe())); } catch (e) { /* ignore */ }
if (follow) document.body.setAttribute('data-mm-follow', JSON.stringify({ url: follow.href, text: follow.text }));
document.body.setAttribute('data-mm-rounds', String(rounds));
document.body.setAttribute('data-mm-clicks', String(clicks));
document.body.setAttribute('data-mm-pages', String(viewed + batches));
document.body.setAttribute('data-mm-pager', pagerUsed ? '1' : '0');
document.body.setAttribute('data-mm-items', String(seen.size));
window.scrollTo(0, 0);
return { rounds: rounds, clicks: clicks, pages: viewed + batches, items: seen.size };
