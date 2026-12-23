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

  const memo = new Map();
  function translate(text) {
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
  const seen = new WeakMap();                  // text node -> what was put there, so it is not looked at twice
  function node(n) {
    if (n.nodeType === 3) {
      if (seen.get(n) === n.nodeValue || kept(n.parentElement)) return;
      const out = translate(n.nodeValue);
      if (out !== null && out !== n.nodeValue) n.nodeValue = out;
      seen.set(n, n.nodeValue);
    } else if (n.nodeType === 1 && !kept(n)) {
      for (const a of ATTRS) if (n.hasAttribute(a)) attr(n, a);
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

  function watch() {
    node(document.body);
    if (document.title) document.title = translate(document.title) || document.title;
    new MutationObserver(list => {
      for (const m of list) {
        if (m.type === 'characterData') node(m.target);
        else if (m.type === 'attributes') { if (!kept(m.target)) attr(m.target, m.attributeName); }
        else m.addedNodes.forEach(node);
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
