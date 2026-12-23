/* KORA dashboard: languages.

   The dashboard is written in English. This file shows it in another language from a file of fixed, reviewed
   translations that ships with KORA (lang/<code>.json: English text -> translation). Nothing is translated by a
   service and nothing leaves the browser; a text without a translation stays English.

   It works on the page, not in the code that draws it: every text the dashboard puts on the page is looked up as
   it appears, so a new page needs no change here. Only whole texts of the dashboard are replaced. What people and
   systems wrote (answers, skill texts, names) is left as it is, and a translation is always put in as plain text,
   never as markup.

   Add a language: python tools/i18n.py new <code> "<name>", translate, python tools/i18n.py check <code>. */
(() => {
  'use strict';
  const KEEP = 'script,style,pre,code,textarea,svg,select#user,.answer,.mono,.code,.chip,.avatar,[data-keep]';   // never translated
  const NEVER = 'script,style,svg,[data-keep]';          // not even a hint or a label is translated in these
  const ATTRS = ['placeholder', 'title', 'aria-label'];
  const here = ((document.currentScript || {}).src || '').replace(/[^/]*$/, '');
  const norm = t => t.replace(/\s+/g, ' ').trim();
  const rx = t => t.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  const PH = /\{(\d+)\}/g;
  const I = {lang: 'en', names: {en: 'English'}, exact: new Map(), parts: new Map(), patterns: [], missed: new Set(), ready: null};

  function compile(catalog) {
    I.exact = new Map(); I.parts = new Map(); I.patterns = [];
    const doubt = new Set();
    for (const [key, value] of Object.entries(catalog || {})) {
      if (typeof value !== 'string' || !value.trim()) continue;
      const k = norm(key), v = norm(value), order = [...k.matchAll(PH)].map(m => m[1]);
      if (!order.length) { I.exact.set(k, v); continue; }
      const lits = k.split(/\{\d+\}/);
      I.patterns.push({re: new RegExp('^' + lits.map(rx).join('([^\\n]{1,300}?)') + '$'), order, value: v, weight: lits.join('').length, head: /[A-Za-z]{2}/.test(lits[0]) ? 1 : 0, max: k.length + 600});
      // the dashboard often puts a name in as an element of its own; the text around it then stands alone on the page
      const out = v.split(/\{\d+\}/), same = [...v.matchAll(PH)].map(m => m[1]).join() === order.join();
      if (same && out.length === lits.length) lits.forEach((lit, i) => {
        const a = norm(lit), b = norm(out[i]);
        if (!/[A-Za-z]{2}/.test(a) || !b) return;
        if (I.parts.has(a) && I.parts.get(a) !== b) doubt.add(a);
        I.parts.set(a, b);
      });
    }
    doubt.forEach(a => I.parts.delete(a));
    // the longest fixed text first; of two, the one that begins with its own words ("last 3 h ago" is "last {1}")
    I.patterns.sort((a, b) => (b.head - a.head) || (b.weight - a.weight));
  }

  // Data. The dashboard fences what came from the server or a person (esc() and data() in kora.js) with two private
  // characters. Such text is taken out before anything is looked up and put back unchanged afterwards, so a
  // description that says "Margin of a product" or a draft that says "Remove customer 4711?" is never read as a text
  // of the dashboard. The fences themselves are removed here, before anybody sees or reads them.
  const FENCED = /\uE000([^\uE000\uE001]*)\uE001/g, MARKS = /[\uE000-\uF8FF]/g, HAS = /[\uE000-\uF8FF]/;
  const SLOT = 0xE100;                         // one private character per piece of data while a text is looked up
  function translate(text) {
    if (!HAS.test(text)) return plain(text);
    const held = [];
    const frame = text.replace(FENCED, (_, v) => { held.push(v); return String.fromCharCode(SLOT + Math.min(held.length - 1, 1500)); })
      .replace(/[\uE000\uE001]/g, '');
    const back = t => t.replace(/[\uE100-\uF8FF]/g, c => held[c.charCodeAt(0) - SLOT] ?? '');
    if (held.length > 1500) return back(frame);                          // more data than slots: left as it is
    const out = /[A-Za-z]{2}/.test(frame.replace(MARKS, '')) ? plain(frame) : null;   // only data: nothing to look up
    return back(out === null ? frame : out);
  }

  const memo = new Map();
  function plain(text) {
    const t = norm(text);
    if (!t || !/[A-Za-z]{2}/.test(t)) return null;
    if (!memo.has(t)) { if (memo.size > 4000) memo.clear(); memo.set(t, lookup(t)); }
    const out = memo.get(t);
    return out === null ? null : text.replace(/^(\s*)[\s\S]*?(\s*)$/, (_, a, b) => a + out + b);
  }
  // what stands in a placeholder is a name or a number and stays, unless it is itself a text of the dashboard
  // in lower case or of several words ("never", "3 h ago")
  function inner(v) {
    const t = norm(v);
    if (!/^[a-z]|\s/.test(t)) return v;
    let out = I.exact.get(t);
    if (out === undefined) for (const p of I.patterns) {
      if (t.length > p.max || p.weight < 3) continue;
      const m = p.re.exec(t);
      if (m) { out = p.value.replace(PH, (_, n) => m[p.order.indexOf(n) + 1] ?? ''); break; }
    }
    return out === undefined ? v : out;
  }
  function lookup(t) {
    let out = I.exact.get(t);
    if (out === undefined) for (const p of I.patterns) {
      if (t.length > p.max || p.weight < 3) continue;
      const m = p.re.exec(t);
      if (m) { out = p.value.replace(PH, (_, n) => inner(m[p.order.indexOf(n) + 1] ?? '')); break; }
    }
    if (out === undefined) out = I.parts.get(t);
    if (out === undefined) { if (I.missed.size < 3000) I.missed.add(t); return null; }
    return out;
  }

  const kept = el => !el || (el.closest && el.closest(KEEP));
  const never = el => !el || (el.closest && el.closest(NEVER));
  const seen = new WeakMap();                  // text node -> what was put there, so it is not looked at twice
  function node(n) {
    if (n.nodeType === 3) {
      const v = n.nodeValue;
      if (seen.get(n) === v) return;
      if (kept(n.parentElement)) { if (HAS.test(v)) n.nodeValue = v.replace(MARKS, ''); return; }   // kept: fences out, nothing else
      const out = translate(v);
      if (out !== null && out !== v) n.nodeValue = out;
      seen.set(n, n.nodeValue);
    } else if (n.nodeType === 1) {
      if (!never(n)) for (const a of ATTRS) if (n.hasAttribute(a)) attr(n, a);
      for (const c of n.childNodes) node(c);
    }
  }
  const done = new WeakMap();
  function attr(el, a) {
    const have = el.getAttribute(a), was = done.get(el) || {};
    if (was[a] === have) return;
    const out = translate(have);
    if (out !== null && out !== have) el.setAttribute(a, out);
    done.set(el, {...was, [a]: el.getAttribute(a)});
  }
  // every attribute that carries fenced data (a value, a data-name, a class) gets it back without the fences
  function unfence(root) {
    const all = root.querySelectorAll ? [root, ...root.querySelectorAll('*')] : [];
    for (const el of all) for (const a of [...el.attributes]) {
      if (HAS.test(a.value) && !(ATTRS.includes(a.name) && !never(el))) el.setAttribute(a.name, a.value.replace(MARKS, ''));
    }
  }
  function sweep(root, fenced) {
    if (fenced) unfence(root);
    node(root);
  }
  // The dashboard writes its pages as markup. The fences must be gone before the code that wrote them goes on (it may
  // read a field it has just written), so the two ways it writes markup are followed by a sweep at once.
  function follow() {
    const inner = Object.getOwnPropertyDescriptor(Element.prototype, 'innerHTML'), outer = Object.getOwnPropertyDescriptor(Element.prototype, 'outerHTML');
    const adjacent = Element.prototype.insertAdjacentHTML;
    const safe = (el, html) => { try { if (document.body && document.body.contains(el)) sweep(el, typeof html === 'string' && HAS.test(html)); } catch (e) { /* the page is shown as written */ } };
    if (inner && inner.set) Object.defineProperty(Element.prototype, 'innerHTML', {...inner, set(html) { inner.set.call(this, html); safe(this, html); }});
    if (outer && outer.set) Object.defineProperty(Element.prototype, 'outerHTML', {...outer, set(html) { const up = this.parentElement; outer.set.call(this, html); if (up) safe(up, html); }});
    Element.prototype.insertAdjacentHTML = function (where, html) {
      adjacent.call(this, where, html);
      safe(/^(beforebegin|afterend)$/i.test(String(where)) && this.parentElement ? this.parentElement : this, html);
    };
  }

  function watch() {
    follow();
    window.KORA_MARK = true;                   // from here on kora.js fences data
    node(document.body);
    if (document.title) document.title = translate(document.title) || document.title;
    new MutationObserver(list => {
      for (const m of list) {
        if (m.type === 'characterData') node(m.target);
        else if (m.type === 'attributes') { if (!never(m.target)) attr(m.target, m.attributeName); }
        else m.addedNodes.forEach(n => sweep(n, n.nodeType === 1 && HAS.test(n.outerHTML)));
      }
    }).observe(document.body, {subtree: true, childList: true, characterData: true, attributes: true, attributeFilter: ATTRS});
  }

  function chooser() {
    const before = document.getElementById('theme');
    if (!before || Object.keys(I.names).length < 2 || document.getElementById('lang')) return;
    const s = document.createElement('select');
    s.id = 'lang'; s.className = 'lang-pick'; s.setAttribute('aria-label', 'Language'); s.setAttribute('data-keep', '');
    for (const [code, name] of Object.entries(I.names)) {
      const o = document.createElement('option');
      o.value = code; o.textContent = name; o.selected = code === I.lang;
      s.appendChild(o);
    }
    s.onchange = () => { try { localStorage.setItem('kora-lang', s.value); } catch (e) { /* private mode */ } location.reload(); };
    before.parentNode.insertBefore(s, before);
  }

  const given = window.KORA_LANG_DATA || null;    // a page that cannot fetch (the demo on the website) brings the files along
  async function load(name) {
    if (given) return name === 'index' ? given.index : (given.catalogs || {})[name] || null;
    try { const r = await fetch(here + 'lang/' + encodeURIComponent(name) + '.json', {cache: 'no-cache'}); return r.ok ? await r.json() : null; } catch (e) { return null; }
  }

  const page = document.documentElement.getAttribute('data-lang');   // a page in one language (the demo) says which
  let want = null;
  try { want = localStorage.getItem('kora-lang'); } catch (e) { /* private mode */ }
  const wishes = page ? [page] : [want, ...(navigator.languages || []).flatMap(l => [l, l.split('-')[0]])].filter(Boolean);

  async function start() {
    const index = await load('index');
    if (index && typeof index === 'object') for (const [code, name] of Object.entries(index)) if (typeof name === 'string') I.names[code] = name;
    I.lang = wishes.find(l => Object.prototype.hasOwnProperty.call(I.names, l)) || 'en';
    if (I.lang !== 'en') {
      const catalog = await load(I.lang);
      if (catalog && typeof catalog === 'object') { compile(catalog); document.documentElement.lang = I.lang; } else I.lang = 'en';
    }
    const go = () => { if (!page) chooser(); if (I.lang !== 'en') watch(); document.documentElement.classList.remove('lang-wait'); };
    if (document.body) go(); else document.addEventListener('DOMContentLoaded', go);
  }

  // English first for a moment would flicker: where another language is likely, the page stays blank until it is
  // there, at most a second
  if (wishes.length && wishes[0] !== 'en' && !wishes[0].startsWith('en-')) {
    document.documentElement.classList.add('lang-wait');
    setTimeout(() => document.documentElement.classList.remove('lang-wait'), 1200);
  }
  I.ready = start();
  window.KORA_I18N = {get lang() { return I.lang; }, ready: I.ready, missed: () => [...I.missed].sort(), t: text => translate(text) ?? text};
})();
