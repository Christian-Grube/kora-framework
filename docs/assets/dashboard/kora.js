/* KORA dashboard. Plain JavaScript, no framework, no build step, nothing loaded from elsewhere.
   Every view asks the API as the signed-in person; what the person may not see, the server does not send.
   The navigation only mirrors those rights. Text from the server is always escaped before it is shown. */
(() => {
'use strict';
const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
// ui(): a text of the dashboard itself, made safe for markup. esc(): text from the server or a person, made safe for
// markup; when a language other than English is shown (i18n.js), it is also fenced with two private characters, so
// the translation never touches it. i18n.js takes the fences out again before anybody sees or reads them.
const ui = t => String(t ?? '').replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
const fence = t => { t = t.replace(/[\uE000-\uF8FF]/g, ''); return t && window.KORA_MARK === true ? '\uE000' + t + '\uE001' : t; };
const esc = t => fence(ui(t));
// An answer is text. It is escaped first; after that only **bold**, a heading line and a table written with | become
// markup. Nothing in the text can add markup of its own.
const plain = t => {
  const cells = l => l.trim().replace(/^\||\|$/g, '').split('|').map(c => c.trim());
  const bold = x => x.replace(/\*\*([^*\n]+)\*\*/g, '<strong>$1</strong>');
  const lines = esc(t).split('\n'), out = [];
  for (let i = 0; i < lines.length; i++) {
    if (/^\s*\|.*\|\s*$/.test(lines[i]) && /^\s*\|[\s:|-]+\|\s*$/.test(lines[i + 1] || '')) {
      const head = cells(lines[i]), rows = [];
      for (i += 2; i < lines.length && /^\s*\|.*\|\s*$/.test(lines[i]); i++) rows.push(cells(lines[i]));
      i--;
      out.push(`<table class="answer-table"><thead><tr>${head.map(c => `<th>${bold(c)}</th>`).join('')}</tr></thead><tbody>${rows.map(r => `<tr>${r.map(c => `<td>${bold(c)}</td>`).join('')}</tr>`).join('')}</tbody></table>`);
    } else out.push(bold(lines[i].replace(/^#{1,4} +(.+)$/, '<strong>$1</strong>')) + '\n');
  }
  return out.join('').replace(/\n$/, '');
};
const term = ui;                                    // a state from a fixed list (pending, done ...): shown in the chosen language
const data = t => fence(String(t ?? ''));          // the same for a place that takes plain text (textContent)
const S = {user: null, devUsers: [], me: null, status: null, route: '', timer: null, hist: [], asking: false, tab: {}, filter: {}, auth: {mode: 'dev'}, csrf: null};

// ------------------------------------------------------------------ transport
// window.KORA_API can replace the transport (the demo on the website runs this file against simulated data).
const transport = window.KORA_API || (async (method, path, body, headers) => {
  const r = await fetch(path, {method, headers, body: body === undefined ? undefined : JSON.stringify(body)});
  let data = null;
  try { data = await r.json(); } catch (e) { data = null; }
  return {ok: r.ok, status: r.status, data};
});
async function api(method, path, body) {
  const h = {};
  if (body !== undefined) h['Content-Type'] = 'application/json';
  if (S.user) h['X-KORA-User'] = S.user;
  if (S.csrf && method !== 'GET') h['X-KORA-CSRF'] = S.csrf;      // local sign-in: the token of the session, see server.py
  loading(1);
  try { return await transport(method, path, body, h); }
  catch (e) { return {ok: false, status: 0, data: {detail: 'KORA is not reachable'}}; }
  finally { loading(-1); }
}
// 1.39.1: a request that takes longer than a moment shows a bar at the top of the page
const LOAD = {n: 0, t: null, el: null};
function loading(d) {
  LOAD.n = Math.max(0, LOAD.n + d);
  if (!LOAD.el) { LOAD.el = document.createElement('div'); LOAD.el.id = 'loadbar'; LOAD.el.hidden = true; LOAD.el.setAttribute('aria-hidden', 'true'); document.body.appendChild(LOAD.el); }
  if (LOAD.n && !LOAD.t && LOAD.el.hidden) LOAD.t = setTimeout(() => { LOAD.t = null; LOAD.el.hidden = !LOAD.n; }, 300);
  if (!LOAD.n) { clearTimeout(LOAD.t); LOAD.t = null; LOAD.el.hidden = true; }
}
/* 1.39.1: a button works once at a time. While its action runs it is locked and shows a spinner,
   so a second click cannot send the same thing twice. */
function once(el, fn) {
  if (el.dataset.busy) return;
  const p = fn(el);
  if (!p || typeof p.then !== 'function') return;
  el.dataset.busy = '1'; el.setAttribute('aria-busy', 'true');
  const free = () => { delete el.dataset.busy; el.removeAttribute('aria-busy'); };
  p.then(free, free);
}
const get = async path => { const r = await api('GET', path); return r.ok ? r.data : null; };
function why(r) {
  const d = r.data && r.data.detail;
  if (!d) return r.status ? `The request failed (${r.status}).` : 'KORA is not reachable.';
  if (typeof d === 'string') return data(d);
  if (Array.isArray(d)) return data(d.map(x => `${(x.loc || []).slice(1).join('.')}: ${x.msg}`).join('; '));
  return d.message ? data(d.message) : 'The request was refused.';
}
const problems = r => (r.data && r.data.detail && r.data.detail.problems) || [];

// ------------------------------------------------------------------ small helpers
const I = {
  home: '<path d="M3 11.5 12 4l9 7.5M5.5 10v9h13v-9"/>',
  chat: '<path d="M4 5h16v11H10l-5 4v-4H4z"/>',
  pulse: '<path d="M3 12h4l2.5-6 4 12 2.5-6H21"/>',
  check: '<path d="M4 12.5 9.5 18 20 6.5"/>',
  book: '<path d="M5 4h10a3 3 0 0 1 3 3v13H8a3 3 0 0 1-3-3zM5 17a3 3 0 0 1 3-3h10"/>',
  clock: '<circle cx="12" cy="12" r="8.5"/><path d="M12 7.5V12l3 2"/>',
  coins: '<ellipse cx="12" cy="7" rx="7.5" ry="3"/><path d="M4.5 7v5c0 1.7 3.4 3 7.5 3s7.5-1.3 7.5-3V7M4.5 12v5c0 1.7 3.4 3 7.5 3s7.5-1.3 7.5-3v-5"/>',
  link: '<circle cx="6" cy="12" r="2.5"/><circle cx="18" cy="6" r="2.5"/><circle cx="18" cy="18" r="2.5"/><path d="m8.2 10.9 7.6-3.8M8.2 13.1l7.6 3.8"/>',
  list: '<path d="M8 6h12M8 12h12M8 18h12M4 6h.01M4 12h.01M4 18h.01"/>',
  x: '<path d="M6 6l12 12M18 6 6 18"/>',
  warn: '<path d="M12 4 2.8 19.5h18.4zM12 10v4.5M12 17.2v.1"/>',
  info: '<circle cx="12" cy="12" r="8.5"/><path d="M12 11v5M12 8v.1"/>',
  sun: '<circle cx="12" cy="12" r="4"/><path d="M12 2.5v2.5M12 19v2.5M2.5 12H5M19 12h2.5M5.2 5.2l1.8 1.8M17 17l1.8 1.8M5.2 18.8 7 17M17 7l1.8-1.8"/>',
  menu: '<path d="M4 7h16M4 12h16M4 17h16"/>',
  plus: '<path d="M12 5v14M5 12h14"/>',
  pause: '<path d="M8.5 5.5v13M15.5 5.5v13"/>',
  play: '<path d="M8 5.5v13l10.5-6.5z"/>',
  live: '<circle cx="12" cy="12" r="8.5"/><path d="M10 8.4v7.2l6-3.6z"/>',
  flag: '<path d="M6 21V4M6 5h11l-2.2 3.5L17 12H6"/>',
  server: '<rect x="4" y="4" width="16" height="6" rx="1.5"/><rect x="4" y="14" width="16" height="6" rx="1.5"/><path d="M8 7h.01M8 17h.01"/>',
  users: '<circle cx="9" cy="8" r="3.5"/><path d="M2.5 20c.6-3.6 3.2-5.5 6.5-5.5s5.9 1.9 6.5 5.5M16 4.8a3.5 3.5 0 0 1 0 6.4M18 14.8c2 .7 3.2 2.4 3.6 5.2"/>',
};
const icon = n => `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${I[n]}</svg>`;
const shown = () => (window.KORA_I18N && window.KORA_I18N.lang !== 'en' ? window.KORA_I18N.lang : null);   // null: English
const num = n => Number(n || 0).toLocaleString(shown() || 'en');
const hm = t => t ? new Date(t * 1000).toLocaleTimeString(shown() || [], {hour: '2-digit', minute: '2-digit'}) : '–';
const day = t => t ? new Date(t * 1000).toLocaleString(shown() || [], {year: 'numeric', month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit'}) : '–';
function ago(t) {
  if (!t) return 'never';
  const s = Math.max(0, Date.now() / 1000 - t);
  if (s < 60) return 'just now';
  if (s < 3600) return `${Math.floor(s / 60)} min ago`;
  if (s < 86400) return `${Math.floor(s / 3600)} h ago`;
  return `${Math.floor(s / 86400)} d ago`;
}
const LEVEL = {read: 'ok', draft: 'warn', act: 'bad'};
const MAY = {read: 'reads', draft: 'reads and drafts', act: 'reads, drafts and acts'};
const level = l => `<span class="badge ${LEVEL[l] || ''}">${esc(l || '?')}</span>`;
const status = s => `<span class="st-${ui(s)}">${term(s)}</span>`;
const empty = (title, text) => `<div class="empty"><b>${ui(title)}</b>${ui(text || '')}</div>`;
const note = (kind, html, ic) => `<div class="note ${kind}">${icon(ic || (kind === 'ok' ? 'check' : kind ? 'warn' : 'info'))}<div>${html}</div></div>`;
function bar(value, max, failed) {
  const w = max ? Math.max(value ? 4 : 0, Math.round(value / max * 100)) : 0, f = value ? Math.round((failed || 0) / value * w) : 0;
  return `<svg class="bar" viewBox="0 0 100 6" preserveAspectRatio="none" aria-hidden="true"><rect class="t" width="100" height="6" rx="3"/><rect class="v" width="${w}" height="6" rx="3"/>${f ? `<rect class="f" x="${w - f}" width="${f}" height="6" rx="3"/>` : ''}</svg>`;
}
function spark(g) {  // hours[0] is the last hour; oldest on the left; an hour with errors is red
  const v = [...(g.hours || [])].reverse(), e = [...(g.error_hours || [])].reverse(), m = Math.max(1, ...v), w = 100 / 24;
  return `<svg class="spark" viewBox="0 0 100 30" preserveAspectRatio="none" role="img" aria-label="calls per hour, last 24 hours">` +
    v.map((n, i) => n ? `<rect class="${e[i] ? 'e' : ''}" x="${(i * w + .4).toFixed(2)}" y="${(30 - Math.max(2, n / m * 30)).toFixed(2)}" width="${(w - .8).toFixed(2)}" height="${Math.max(2, n / m * 30).toFixed(2)}" rx=".8"><title>${n === 1 ? `1 call` : `${n} calls`}${e[i] ? `, ${e[i]} failed` : ''}, ${23 - i}–${24 - i} h ago</title></rect>` : '').join('') + '</svg>';
}
function toast(text, kind) {
  const el = document.createElement('div');
  el.className = 'toast ' + (kind || '');
  el.textContent = text;
  $('#toasts').append(el);
  setTimeout(() => el.remove(), kind === 'bad' ? 9000 : 4500);
}
function dialog(html, cls, second) {
  const d = $(second ? '#dialog2' : '#dialog');
  d.className = cls || (second ? 'narrow' : '');
  d.innerHTML = `<div class="dlg" tabindex="-1" autofocus>${html}</div>`;
  if (!d.open) d.showModal();
  return d;
}
const closeDialog = second => { const d = $(second ? '#dialog2' : '#dialog'); if (d.open) d.close(); };
const dlgHead = (ic, title, sub, extra) => `<header>${ic}<div><h2>${title}</h2>${sub ? `<p>${sub}</p>` : ''}</div><div class="sp"></div>${extra || ''}<button class="x" data-act="close" aria-label="Close">${icon('x')}</button></header>`;
/* A question with an optional note, instead of the browser's own confirm and prompt. Resolves to the note
   (a string, possibly empty) or null when the person backs out.
   Its texts are texts of the dashboard; a name inside one goes through data(). */
function ask2(title, text, okLabel, opts = {}) {
  return new Promise(done => {
    const d = dialog(`${dlgHead('', ui(title), '')}<div class="content"><p class="muted">${ui(text)}</p>` +
      (opts.note ? `<div class="field"><label for="ask-note">${ui(opts.note)}</label><textarea id="ask-note" maxlength="2000"></textarea></div>` : '') +
      `</div><footer><button class="btn" data-act="close2">Cancel</button><button class="btn ${opts.danger ? 'danger' : 'primary'}" id="ask-ok">${ui(okLabel)}</button></footer>`, 'narrow', true);
    let answered = false;
    $('#ask-ok', d).onclick = () => { answered = true; const n = $('#ask-note', d); d.close(); done(n ? n.value.trim() : ''); };
    d.addEventListener('close', () => { if (!answered) done(null); }, {once: true});
  });
}

// ------------------------------------------------------------------ rights and navigation
const can = {
  monitor: () => S.me && S.me.monitor,
  admin: () => S.me && S.me.admin,
  connections: () => S.me && (S.me.admin || S.me.connections),
  library: need => S.me && S.me.skill_library && ['view', 'manage', 'edit', 'owner'].indexOf(S.me.skill_library) >= ['view', 'manage', 'edit', 'owner'].indexOf(need),
  decide: skill => S.me && S.me.approver && (!S.me.approves || S.me.approves.includes(skill)),
};
const NAV = [
  {group: 'Work'},
  {id: 'chat', label: 'Chat', icon: 'chat', show: () => true, count: () => CH.fresh || 0, hot: true},
  {id: 'approvals', label: 'Approvals', icon: 'check', show: () => true, count: () => S.status ? S.status.approvals.filter(a => !a.hidden).length : 0, hot: true},
  {id: 'skills', label: 'Skills', icon: 'book', show: () => true, count: () => S.proposals || 0, hot: true},
  {group: 'Operations', show: () => can.monitor() || can.connections()},
  {id: 'monitor', label: 'Monitor', icon: 'pulse', show: can.monitor, count: () => (S.status && S.status.watch) || 0, hot: true},
  {id: 'live', label: 'Live', icon: 'live', show: can.monitor},
  {id: 'usage', label: 'Usage', icon: 'coins', show: can.monitor},
  {id: 'schedule', label: 'Schedule', icon: 'clock', show: can.admin},
  {id: 'connections', label: 'Connections', icon: 'link', show: can.connections, count: () => S.changes || 0, hot: true},
  {id: 'audit', label: 'Audit log', icon: 'list', show: can.admin},
  {id: 'users', label: 'Users', icon: 'users', show: can.admin},
  {id: 'setup', label: 'Set-up', icon: 'flag', show: can.admin, count: () => (S.setupOpen ? 1 : 0)},
  {id: 'system', label: 'System', icon: 'server', show: can.admin, count: () => (S.status && S.status.update && S.status.update.latest ? 1 : 0), hot: true},
];
function nav() {
  $('#nav').innerHTML = NAV.filter(n => !n.show || n.show()).map(n => n.group ? `<h3>${n.group}</h3>` :
    `<a href="#/${n.id}" class="${S.route === n.id ? 'on' : ''}" ${S.route === n.id ? 'aria-current="page"' : ''}>${icon(n.icon)}${n.label}` +
    (n.count && n.count() ? `<span class="n ${n.hot ? 'hot' : ''}">${n.count()}</span>` : '') + '</a>').join('');
  const me = S.me;
  if (!me) return;
  const rights = [me.admin && 'admin', me.approver && (me.approves ? `approver for ${esc(me.approves.join(', '))}` : 'approver'),
    me.monitor && !me.admin && 'monitor', me.skill_library && `skill library: ${term(me.skill_library)}`, me.connections && 'connections'].filter(Boolean);
  $('#foot').innerHTML = `<b>${esc(me.user)}</b><br>${(me.roles.length ? esc(me.roles.join(', ')) : ui('no roles'))}` + (rights.length ? `<br>${rights.map(r => `<span>${r}</span>`).join(' · ')}` : '') +
    (me.scope && Object.keys(me.scope).length ? `<br>scope: ${esc(Object.entries(me.scope).map(([k, v]) => k + ' ' + v).join(', '))}` : '');
  const own = S.auth.mode === 'local';             // then the name opens the own account: password, authenticator, tokens, sign out
  $('#who').innerHTML = `${own ? '<button class="btn ghost" data-act="account" title="Your account">' : ''}<span class="avatar">${esc(me.user.slice(0, 2))}</span><span class="name">${esc(me.user)}</span>${own ? '</button>' : ''}`;
}
function head(title, text, right) {
  return `<div class="head"><div><h1>${title}</h1>${text ? `<p>${text}</p>` : ''}</div><div class="sp"></div>${right || ''}</div>`;
}

// ------------------------------------------------------------------ views
const V = {};

// ---- 1.39: the chat. KORA keeps no conversation (privacy mode): this page keeps the chats, in this browser tab
// only (sessionStorage, gone when the tab closes), and sends the last messages of a chat along with a question.
const bcPath = what => '/v1/library/skills/' + encodeURIComponent(S.skill.name) + '/cases/' + what;
const SY_EMPTY = '<div class="note warn"><span>This system has no command yet. A skill can only use it once at least one command is entered.</span></div>';
// 1.39: a model changed behind its name: say what became of its price in the budget
function repriced(p) {
  if (!p) return;
  if ((p.followed || []).length) toast(`The budget now counts ${data(p.followed.map(f => f.model).join(', '))} at the list price of the new model.`, 'ok');
  if ((p.look || []).length) toast(`Check the price of ${data(p.look.join(', '))} in the budget: the model behind it changed, and its price was set by hand or is not in the list.`, 'bad');
}
const BC_NONE = '<p class="muted small">This skill calls no command.</p>';
// 1.39.1: why a case failed a fixed rule; the rule texts come from skillbench._checks
const BENCH_WHY = [['did not call ', 'Did not call the command'], ['called ', 'Called the command'], ['does not say ', 'The answer lacks'], ['says ', 'The answer contains'], ['the run stopped: ', 'The run stopped with an error:']];
const BENCH_HARD = '<p class="muted"><span>A hard error means: in at least one case a fixed rule of the test case was broken, for example a command that had to be called was not called. Such a case counts 0 points, and the model is not recommended.</span> <span>If every model fails the same case, look at the case first: it may ask for an entry that does not exist in your systems.</span></p>';
const BENCH_PH = '<div class="note warn"><span>Cases with a placeholder in &lt;&lt; &gt;&gt; need a real entry of your systems there before the comparison can run.</span></div>';
const QUAL = {light: 'fast and cheap', standard: 'balanced', strong: 'for demanding tasks'};
const CH = {list: [], cur: null, who: null, fresh: 0, n: 0};
const chKey = () => 'kora-chats:' + S.me.user;
function chats() {
  if (CH.who === S.me.user) return CH;
  Object.assign(CH, {list: [], cur: null, who: S.me.user, fresh: 0});
  try {
    const got = JSON.parse(sessionStorage.getItem(chKey()) || 'null');
    if (got && Array.isArray(got.list)) { CH.list = got.list.filter(c => c && Array.isArray(c.msgs)); CH.cur = got.cur; }
  } catch (e) { /* private mode, or text nobody can read: start empty */ }
  if (!CH.list.length && window.KORA_DEMO_CHAT) { CH.list = window.KORA_DEMO_CHAT(S.me.user); CH.cur = CH.list.length ? CH.list[0].id : null; }   // the demo on the website
  CH.n = CH.list.reduce((a, c) => Math.max(a, c.id), 0);
  for (const c of CH.list) {                       // a question that was on its way when the page was loaded again
    c.msgs = c.msgs.filter(m => !m.pending || m.turn);
    c.msgs.filter(m => m.pending).forEach(m => chWait(c, m, {}));
  }
  return CH;
}
function chSave() {
  const keep = () => JSON.stringify({cur: CH.cur, list: CH.list.map(c => ({...c, msgs: c.msgs.map(({cost, ...m}) => m)}))});
  for (let i = 0; i < 4; i++) {
    try { return sessionStorage.setItem(chKey(), keep()); }
    catch (e) { if (CH.list.length < 2) return; CH.list.pop(); }   // no room: the oldest chat goes
  }
}
const chCur = () => chats().list.find(c => c.id === CH.cur) || null;
function chNew() { chats(); CH.cur = null; if (S.route === 'chat') V.chat.draw(); else location.hash = '#/chat'; }
function chOpen(id) { chats(); CH.cur = id; chSave(); if (S.route === 'chat') V.chat.draw(); else location.hash = '#/chat'; }
function chDrop(id) {
  chats(); CH.list = CH.list.filter(c => c.id !== id || c.msgs.some(m => m.pending));
  if (!chCur()) CH.cur = null;
  chSave(); V.chat.draw();
}
async function chSend() {
  const q = $('#q'), text = q ? q.value.trim() : '';
  if (!text || S.asking) return;                   // an empty field asks nothing
  chats();
  let c = chCur();
  if (!c) { c = {id: ++CH.n, title: text.replace(/\s+/g, ' ').slice(0, 70), at: Date.now(), msgs: []}; CH.list.unshift(c); CH.cur = c.id; }
  const context = c.msgs.filter(m => !m.pending && m.text).slice(-20).map(m => ({role: m.role, text: m.text}));
  const mine = {role: 'user', text: text.slice(0, 20000), at: Date.now()}, ans = {role: 'kora', text: '', pending: true, state: '', at: Date.now()};
  c.msgs.push(mine, ans); c.at = Date.now();
  CH.list = [c, ...CH.list.filter(x => x !== c)].slice(0, 20);
  q.value = ''; S.asking = true; V.chat.draw(); $('#q').focus();
  const r = await api('POST', '/api/ask', {text, context});
  if (!r.ok) {                                     // not sent: the text comes back into the field
    c.msgs = c.msgs.filter(m => m !== mine && m !== ans); S.asking = false;
    if (!c.msgs.length) { CH.list = CH.list.filter(x => x !== c); CH.cur = null; }
    chSave();
    if (S.route === 'chat') { V.chat.draw(); if (!$('#q').value) { $('#q').value = text; chGrow(); } }
    return toast(why(r), 'bad');
  }
  ans.turn = r.data.turn; chSave();
  await chWait(c, ans, r.data);
}
async function chWait(c, ans, d) {
  S.asking = true;
  for (let i = 0; i < 600 && !['answered', 'failed'].includes(d.status); i++) {
    if (i || d.status) await new Promise(s => setTimeout(s, 700));
    const t = await get('/api/turns/' + ans.turn);
    if (!t) { d = {status: 'failed', gone: true}; break; }
    d = t;
    ans.jobs = (d.jobs || []).map(j => ({id: j.id, skill: j.skill, status: j.status}));
    const el = $('#chat-state-' + ans.turn);
    if (el) el.innerHTML = chState(ans);
  }
  S.asking = false;
  Object.assign(ans, {pending: false, text: String(d.answer || '').slice(0, 20000), role: d.local_only ? 'kora_local' : 'kora', views: (d.views || []).slice(0, 8),
                      gone: !!d.gone, failed: d.status === 'failed', at: Date.now()});
  c.msgs = c.msgs.slice(-60); c.at = Date.now();
  chSave();
  if (S.route === 'chat' && CH.cur === c.id) V.chat.draw();
  else { CH.fresh = (CH.fresh || 0) + 1; c.fresh = true; nav(); toast('KORA has answered. The answer is on the page Chat.', 'ok'); if (S.route === 'chat') V.chat.side(); }
}
const CH_PLAN = 'The orchestrator is planning …', CH_GONE = 'KORA no longer holds this answer. It keeps answers for a short time only. Ask again.', CH_NONE = 'No answer.';
const chState = m => `<span class="spin"></span> ` + ((m.jobs || []).length ? m.jobs.map(j => `<span>#${num(j.id)} ${esc(j.skill)}: ${term(j.status)}</span>`).join(' · ') : `<span>${CH_PLAN}</span>`);
function chGrow() { const q = $('#q'); if (!q) return; q.style.height = 'auto'; q.style.height = Math.min(q.scrollHeight + 2, 220) + 'px'; }
V.chat = {
  enter() {
    chats();
    if (!chCur() && CH.cur !== null) CH.cur = null;
    $('#view').innerHTML = `<div class="chat"><aside class="chat-side" id="chat-side"></aside>
      <section class="chat-main"><div class="chat-scroll" id="chat-scroll"><div class="chat-log" id="chat-log" tabindex="0" aria-live="polite"></div><div id="answer-views"></div></div>
        <div class="chat-box"><textarea id="q" rows="1" maxlength="20000" aria-label="Your request" placeholder="Ask KORA"></textarea>
          <button class="btn primary" data-act="ask" id="chat-send" aria-label="Send">${icon('play')}<span>Send</span></button></div>
        <p class="chat-hint muted"><span>Enter sends, Shift and Enter starts a new line.</span> <span>KORA keeps no chat: it stays in this browser tab until you close it.</span></p></section></div>`;
    $('#q').oninput = chGrow;
    VW.open = {}; S.viewsHtml = '';
    this.draw(); $('#q').focus();
    myViews();
    // 1.40: a link can open one list or form at once: ?view=<skill>/<gateway command>. The server decides whether the person may
    const direct = (new URLSearchParams(location.search).get('view') || '').match(/^([\w-]{1,80})\/([\w.-]{1,120})$/);
    if (direct) get('/v1/views').then(mine => {
      const hit = (mine || []).find(x => x.skill === direct[1] && x.command === direct[2]);
      if (hit && $('#answer-views') && !$('#answer-views').children.length) { mountView(hit, $('#answer-views')); $('#answer-views').scrollIntoView({block: 'start'}); }
    });
  },
  side() {
    if (!$('#chat-side')) return;
    const row = c => `<div class="chat-item ${c.id === CH.cur ? 'on' : ''}"><a href="#/chat" data-act="chat-open" data-id="${num(c.id)}">${c.fresh ? '<i class="dot" aria-hidden="true"></i>' : ''}<b>${esc(c.title)}</b><small><span>${ago(c.at / 1000)}</span> · <span>Questions</span>: ${num(c.msgs.filter(m => m.role === 'user').length)}</small></a>
      <button class="x" data-act="chat-drop" data-id="${num(c.id)}" title="Remove this chat from the browser tab" aria-label="Remove this chat">${icon('x')}</button></div>`;
    $('#chat-side').innerHTML = `<button class="btn" data-act="chat-new">${icon('plus')}New chat</button>
      <h4>Chats in this tab</h4>${CH.list.map(row).join('') || '<p class="muted small">No chat yet.</p>'}
      <h4>Lists and forms</h4><div class="chat-mine" id="myviews">${S.viewsHtml || ''}</div>`;
  },
  draw() {
    if (!$('#chat-log')) return;
    const c = chCur();
    if (c && c.fresh) { c.fresh = false; CH.fresh = Math.max(0, (CH.fresh || 0) - 1); nav(); }
    this.side();
    $('#chat-send').disabled = !!S.asking;
    const used = m => !(m.jobs || []).length ? '' : `<details class="chat-used" data-turn="${num(m.turn)}"><summary><span>What worked on this</span></summary><div class="chat-cost" id="chat-cost-${num(m.turn)}">${m.jobs.map(j => `<span class="chip">#${num(j.id)} ${esc(j.skill)} · ${term(j.status)}</span>`).join('')}</div></details>`;
    const one = (m, i) => m.role === 'user' ? `<div class="chat-msg me"><div class="bubble">${esc(m.text)}</div></div>`
      : m.pending ? `<div class="chat-msg kora"><div class="chat-state" id="chat-state-${num(m.turn || 0)}">${chState(m)}</div></div>`
      : `<div class="chat-msg kora"><div class="chat-text${m.failed ? ' bad' : ''}">${m.text ? plain(m.text) : m.gone ? CH_GONE : CH_NONE}</div>
          <div class="chat-views" id="chat-views-${i}"></div>
          <div class="chat-tools">${m.text ? `<button class="btn ghost small" data-act="chat-copy" data-i="${i}">Copy</button>` : ''}${used(m)}</div></div>`;
    $('#chat-log').innerHTML = c ? c.msgs.map(one).join('')
      : `<div class="chat-empty"><span class="skill-ic big">${icon('chat')}</span><h2>What would you like to know?</h2><p class="muted">KORA plans the work and runs it with the skills your roles include.</p><div id="chat-skills" class="chat-skills"></div></div>`;
    VW.open = {};
    if (c) c.msgs.forEach((m, i) => { if ((m.views || []).length && i >= c.msgs.length - 6 && $('#chat-views-' + i)) showViews(m.views, $('#chat-views-' + i), true); });
    else get('/v1/library/skills').then(all => { const own = (all || []).filter(x => x.mine && !x.paused); if ($('#chat-skills')) $('#chat-skills').innerHTML = own.slice(0, 12).map(x => `<span class="chip" title="${esc(x.description)}">${esc(x.name)}</span>`).join(''); });
    $$('#chat-log details.chat-used').forEach(d => { d.ontoggle = () => { if (d.open) this.cost(+d.dataset.turn); }; });
    const log = $('#chat-scroll'), last = $('#chat-log').lastElementChild;     // an open list stands below the chat: show the answer, not the list
    if (last && $('#answer-views').children.length) last.scrollIntoView({block: 'end'}); else log.scrollTop = log.scrollHeight;
  },
  async cost(turn) {                               // what the skills read and wrote for this answer, and what it cost where prices are set
    const el = $('#chat-cost-' + turn);
    if (!el || el.dataset.done) return;
    el.dataset.done = '1';
    const k = await get('/v1/setup/cost/' + turn);
    if (!k || !$('#chat-cost-' + turn)) return;
    const money = k.cost === null ? '' : ` · <span>Cost of the skills</span> ${esc(k.cost.toLocaleString(shown() || 'en', {minimumFractionDigits: 2, maximumFractionDigits: 4}))} ${esc(k.currency)}`;
    el.insertAdjacentHTML('beforeend', `<small class="muted"><span>Tokens read</span> ${num(k.tokens_in)} · <span>Tokens written</span> ${num(k.tokens_out)}${money}</small>`);
  },
  async copy(i) {
    const c = chCur(), m = c && c.msgs[i];
    if (!m) return;
    try { await navigator.clipboard.writeText(m.text); toast('Copied.', 'ok'); } catch (e) { toast('The browser did not allow copying.', 'bad'); }
  },
};

// ---- 1.36: lists, records and forms. They come with an answer, or the person opens them directly.
// What they show goes between the gateway and this page: no model reads the rows or the entries, and a click needs
// no model. The server checks every query and every entry; this page checks entries too, only to say so sooner.
const VW = {n: 0, open: {}};
const vwCall = (what, v, more) => api('POST', '/v1/views/' + what, {skill: v.skill, command: v.command, ...(more || {})});
const vwOps = c => c.enum ? ['eq'] : c.type === 'string' ? ['contains', 'eq'] : c.type === 'boolean' ? ['eq'] : ['min', 'max', 'eq'];
const vwOpName = {eq: 'is', contains: 'contains', min: 'at least', max: 'at most'};
const vwNumeric = c => c.type === 'integer' || c.type === 'number';
function vwCell(c, row) {                         // one value of a row or a record, escaped
  const x = row[c.name];
  if (x === null || x === undefined || x === '') return '<span class="faint">–</span>';
  if (typeof x === 'object') return `<span class="mono">${esc(JSON.stringify(x))}</span>`;
  if (c.type === 'number' && typeof x === 'number') return esc(x.toLocaleString(shown() || 'en', {minimumFractionDigits: 2, maximumFractionDigits: 2}));
  if (c.type === 'boolean') return x ? 'yes' : 'no';
  return esc(x);
}
function showViews(blocks, host, keep) {
  if (!host) return;
  if (!keep) { host.innerHTML = ''; VW.open = {}; }
  (blocks || []).slice(0, 8).forEach(b => mountView(b, host));
}
/* Report pages (1.42). A skill's worker sent figures, tables and bars as data; they are drawn here, every value as
   plain text, and the page can be saved as one HTML file. No request is made: the report came with the answer. */
const RP = {open: {}};
const rpIsNumber = t => /^[-+\u2212]?[\d\s.,\u0027\u2019]+(\s?(%|[^\d\s]{1,4}))?$/.test(t);
function rpPart(p) {
  const head = p.title ? `<h3>${esc(p.title)}</h3>` : '';
  if (p.type === 'figures') return `<section class="rp-part">${head}<div class="rp-figs">${(p.items || []).map(f =>
    `<div class="rp-fig${f.tone ? ' ' + ui(f.tone) : ''}"><small>${esc(f.label)}</small><b>${esc(f.value)}</b>${f.note ? `<em>${esc(f.note)}</em>` : ''}</div>`).join('')}</div></section>`;
  if (p.type === 'bars') {
    const items = p.items || [], top = Math.max(...items.map(i => Math.abs(Number(i.value) || 0)), 0) || 1;
    return `<section class="rp-part">${head}<div class="rp-bars">${items.map(i => { const v = Number(i.value) || 0;
      return `<div class="rp-row"><span>${esc(i.label)}</span><svg class="rp-bar${v < 0 ? ' neg' : ''}" viewBox="0 0 100 10" preserveAspectRatio="none" aria-hidden="true"><rect width="${Math.max(0.6, Math.abs(v) / top * 100).toFixed(1)}" height="10"></rect></svg><b>${esc(num(v))}${p.unit ? ' ' + esc(p.unit) : ''}</b></div>`; }).join('')}</div></section>`;
  }
  if (p.type === 'table') {
    const rows = p.rows || [], right = (p.columns || []).map((c, j) => rows.some(r => r[j]) && rows.every(r => !r[j] || rpIsNumber(r[j])));
    return `<section class="rp-part">${head}<div class="rp-scroll"><table class="rp-table"><thead><tr>${(p.columns || []).map((c, j) => `<th${right[j] ? ' class="r"' : ''}>${esc(c)}</th>`).join('')}</tr></thead>
      <tbody>${rows.map(r => `<tr>${r.map((c, j) => `<td${right[j] ? ' class="r"' : String(c).length > 40 ? ' class="w"' : ''}>${esc(c)}</td>`).join('')}</tr>`).join('')}</tbody></table></div>
      ${p.more ? `<p class="rp-more"><span>More rows were left out:</span> ${num(p.more)}</p>` : ''}</section>`;
  }
  return `<section class="rp-part">${head}<p class="rp-text">${esc(p.text || '')}</p></section>`;
}
function rpWhen(b) { const d = new Date(b.made); return isNaN(d) ? '' : d.toLocaleString(shown() || 'en', {dateStyle: 'medium', timeStyle: 'short'}); }
const rpBody = b => `<div class="rp"><div class="rp-head"><h1>${esc(b.title)}</h1>${b.subtitle ? `<p>${esc(b.subtitle)}</p>` : ''}</div>
  ${(b.parts || []).map(rpPart).join('')}<p class="rp-foot"><span>Report from KORA</span> · ${esc(b.skill)}${rpWhen(b) ? ' · ' + esc(rpWhen(b)) : ''}</p></div>`;
function mountReport(block, host) {
  const id = ++VW.n;
  RP.open[id] = block;
  host.insertAdjacentHTML('beforeend', `<section class="card vw section" id="vw-${id}"><header><h2>Report</h2><span class="badge">${esc(block.skill)}</span><div class="sp"></div>
    <button class="btn ghost small" data-act="rp-large" data-vw="${id}">Show large</button><button class="btn small" data-act="rp-save" data-vw="${id}">Save as a file</button>
    <button class="btn ghost small" data-act="vw-close" data-vw="${id}">Close</button></header><div class="body rp-wrap" id="rp-${id}">${rpBody(block)}</div></section>`);
}
function rpLarge(id) {
  if (!RP.open[id]) return;
  dialog(`${dlgHead(`<span class="skill-ic big">${icon('pulse')}</span>`, 'Report', esc(RP.open[id].skill), `<button class="btn small" data-act="rp-save" data-vw="${id}">Save as a file</button>`)}<div class="body rp-wrap">${rpBody(RP.open[id])}</div>`, 'wide');
}
function rpSave(id) {                                // one file, nothing loaded from elsewhere: it opens in any browser and prints
  const b = RP.open[id], shownNow = document.querySelector(`#rp-${id} .rp`) || document.querySelector('#dialog .rp');
  if (!b || !shownNow) return;
  let css = '';
  for (const sheet of document.styleSheets) {
    try { for (const r of sheet.cssRules) if (r.cssText.includes('.rp')) css += r.cssText + '\n'; } catch (e) { /* a sheet of another origin */ }
  }
  const page = `<!DOCTYPE html>\n<html lang="${ui(shown() || 'en')}" class="rp-page"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>${ui(b.title)}</title>\n<style>\n${css}</style></head><body><main>${shownNow.outerHTML}</main></body></html>\n`;
  const a = document.createElement('a'), slug = String(b.title).toLowerCase().normalize('NFKD').replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '').slice(0, 50) || 'report';
  a.href = URL.createObjectURL(new Blob([page], {type: 'text/html'})); a.download = slug + '-' + (String(b.made || '').slice(0, 10) || 'kora') + '.html';
  document.body.append(a); a.click(); a.remove(); setTimeout(() => URL.revokeObjectURL(a.href), 4000);
  toast('The report is saved as one file. It opens in any browser and can be printed from there.', 'ok');
}
function mountView(block, host) {
  if (block.kind === 'report') return mountReport(block, host);
  const id = ++VW.n;
  VW.open[id] = {id, kind: block.kind, skill: block.skill, command: block.command, args: block.args || {}, filters: block.filters || [],
                 sort: block.sort || null, offset: 0, values: {...(block.values || {})}, given: Object.keys(block.values || {}).length > 0, wrong: Object.keys(block.problems || {}), said: ''};
  host.insertAdjacentHTML('beforeend', `<section class="card vw section" id="vw-${id}"><div class="body"><span class="muted">Loading …</span></div></section>`);
  return loadView(id);
}
function vwFail(el, r) {
  el.innerHTML = `<header><h2>Not available</h2><div class="sp"></div><button class="btn ghost small" data-act="vw-close" data-vw="${el.id.slice(3)}">Close</button></header><div class="body"><div class="vw-note bad"></div></div>`;
  $('.vw-note', el).textContent = why(r);
}
async function loadView(id) {
  const v = VW.open[id], el = $('#vw-' + id);
  if (!v || !el) return;
  if (v.kind === 'form') {
    if (!v.desc) {
      const r = await vwCall('describe', v);
      if (!r.ok) return vwFail(el, r);
      v.desc = r.data;
      for (const f of v.desc.fields) if (v.values[f.name] === undefined && f.default !== undefined && !f.required) v.values[f.name] = f.default;
    }
    return drawForm(v, el);
  }
  el.classList.add('busy');
  const r = await vwCall('open', v, v.kind === 'list' ? {args: v.args, filters: v.filters, sort: v.sort, offset: v.offset} : {args: v.args});
  el.classList.remove('busy');
  if (!r.ok) return vwFail(el, r);
  v.desc = r.data;
  if (v.kind === 'list') drawList(v, el); else drawRecord(v, el);
}
function drawList(v, el) {
  const d = v.desc, cols = d.columns, rows = d.rows || [], id = v.id;
  const col = n => cols.find(c => c.name === n) || {label: n};
  const can = cols.filter(c => c.filter);
  const count = !rows.length ? 'No rows' : d.total === null ? `Rows ${num(d.offset + 1)} to ${num(d.offset + rows.length)}`
    : `Rows ${num(d.offset + 1)} to ${num(d.offset + rows.length)} of ${num(d.total)}`;
  const more = d.total === null ? rows.length === d.limit : d.offset + rows.length < d.total;
  const chips = v.filters.map((f, i) => `<button class="vw-chip" data-act="vw-drop" data-vw="${id}" data-i="${i}" title="Remove this filter"><b>${esc(col(f[0]).label)}</b><i>${vwOpName[f[1]]}</i><em>${esc(f[2])}</em><span aria-hidden="true">✕</span></button>`).join('');
  const arrow = c => v.sort === c.name ? ' ▲' : v.sort === '-' + c.name ? ' ▼' : '';
  el.innerHTML = `<header><h2>${esc(d.title)}</h2><span class="badge">${esc(v.skill)}</span><div class="sp"></div><small>${count}</small><button class="btn ghost small" data-act="vw-close" data-vw="${id}">Close</button></header>
    <div class="vw-bar">
      <input type="text" class="vw-say" data-vw="${id}" maxlength="500" placeholder="Say what you want to see: a column and a value, or how to sort" aria-label="Filter and sort in a sentence">
      <button class="btn small" data-act="vw-say" data-vw="${id}">Apply</button>
      ${can.length ? `<span class="vw-or">or</span><select class="vw-col" data-vw="${id}" aria-label="Column">${can.map(c => `<option value="${ui(c.name)}">${esc(c.label)}</option>`).join('')}</select>
      <select class="vw-op" aria-label="Comparison">${vwOps(can[0]).map(o => `<option value="${o}">${vwOpName[o]}</option>`).join('')}</select>
      <span class="vw-val-box">${vwValue(can[0])}</span>
      <button class="btn small" data-act="vw-add" data-vw="${id}">Add filter</button>` : ''}
    </div>
    ${chips ? `<div class="vw-chips">${chips}<button class="btn ghost small" data-act="vw-reset" data-vw="${id}">Remove all filters</button></div>` : ''}
    <div class="vw-note" id="vw-note-${id}" role="status"></div>
    <div class="vw-detail" id="vw-detail-${id}"></div>
    <div class="body flush scroll">${rows.length ? `<table class="vw-table"><thead><tr>${cols.map(c => `<th class="${vwNumeric(c) ? 'num' : ''}">${c.sort
      ? `<button class="vw-sort" data-act="vw-sort" data-vw="${id}" data-col="${ui(c.name)}" title="Sort by this column">${esc(c.label)}${arrow(c)}</button>` : esc(c.label)}</th>`).join('')}</tr></thead><tbody>` +
      rows.map(r => `<tr>${cols.map(c => `<td class="${vwNumeric(c) ? 'num' : ''}">${c.name === d.key && d.detail
        ? `<button class="vw-link" data-act="vw-row" data-vw="${id}" data-key="${ui(r[c.name])}" title="Open the details">${esc(r[c.name])}</button>` : vwCell(c, r)}</td>`).join('')}</tr>`).join('') + '</tbody></table>'
      : empty('Nothing matches', 'Remove a filter to see more.')}</div>
    <div class="vw-foot"><button class="btn small" data-act="vw-page" data-vw="${id}" data-d="-1" ${d.offset > 0 ? '' : 'disabled'}>Previous</button>
      <button class="btn small" data-act="vw-page" data-vw="${id}" data-d="1" ${more ? '' : 'disabled'}>Next</button><div class="sp"></div>
      <small class="muted">Read for you from the system. No model saw these rows.</small></div>`;
  if (v.said) { $('#vw-note-' + id).textContent = v.said; v.said = ''; }
  if (v.detail !== undefined) openRow(id, v.detail);
}
function vwValue(c) {
  if (c.enum) return `<select class="vw-val" aria-label="Value">${c.enum.map(x => `<option value="${ui(x)}">${esc(x)}</option>`).join('')}</select>`;
  return `<input class="vw-val" type="${c.type === 'date' ? 'date' : 'text'}" aria-label="Value" ${vwNumeric(c) ? 'inputmode="decimal"' : ''}>`;
}
function vwColumn(sel) {                           // another column was picked: its comparisons and its values
  const v = VW.open[sel.dataset.vw], bar = sel.closest('.vw-bar');
  const c = v && v.desc.columns.find(x => x.name === sel.value);
  if (!c) return;
  $('.vw-op', bar).innerHTML = vwOps(c).map(o => `<option value="${o}">${vwOpName[o]}</option>`).join('');
  $('.vw-val-box', bar).innerHTML = vwValue(c);
}
function recordHtml(d, id, inner) {
  const rec = d.record || {};
  const fields = d.fields && d.fields.length ? d.fields : Object.keys(rec).map(n => ({name: n, label: n, type: typeof rec[n] === 'number' ? 'number' : 'string'}));
  return `<header><h2>${esc(d.title)}</h2><span class="badge">${esc(d.skill)}</span><div class="sp"></div><button class="btn ghost small" data-act="${inner ? 'vw-row-close' : 'vw-close'}" data-vw="${id}">Close</button></header>
    <dl class="vw-dl">${fields.map(f => `<div><dt>${esc(f.label)}</dt><dd>${vwCell(f, rec)}</dd></div>`).join('')}</dl>`;
}
function drawRecord(v, el) { el.innerHTML = recordHtml(v.desc, v.id, false); }
function vwRowShut(id) {                           // take the open record of a list away again
  const el = $('#vw-' + id), top = $('#vw-detail-' + id);
  if (el) { el.querySelectorAll('tr.vw-under').forEach(x => x.remove()); el.querySelectorAll('tr.on').forEach(x => x.classList.remove('on')); }
  if (top) top.innerHTML = '';
}
// the record of a row opens right under that row. Only a record whose row is not on this page (a sentence can name
// one) opens above the table.
async function openRow(id, key) {
  const v = VW.open[id];
  if (!v || !$('#vw-' + id) || !v.desc.detail) return;
  v.detail = key;
  const r = await api('POST', '/v1/views/open', {skill: v.skill, command: v.desc.detail, args: {[v.desc.detail_param || v.desc.key]: key}});
  const el = $('#vw-' + id);
  if (v.detail !== key || !el) return;                                         // another row was opened meanwhile
  vwRowShut(id);
  const link = [...el.querySelectorAll('.vw-link')].find(b => b.dataset.key === String(key));
  let host = $('#vw-detail-' + id);
  if (link) {
    const tr = link.closest('tr');
    tr.classList.add('on');
    tr.insertAdjacentHTML('afterend', `<tr class="vw-under"><td colspan="${tr.children.length}"></td></tr>`);
    host = tr.nextElementSibling.firstElementChild;
  }
  if (!r.ok) { host.innerHTML = '<div class="vw-note bad"></div>'; $('.vw-note', host).textContent = why(r); }
  else host.innerHTML = `<div class="vw-rec">${recordHtml(r.data, id, true)}</div>`;
  (link ? host.parentElement : host).scrollIntoView({block: 'nearest', behavior: 'smooth'});
}
// what is wrong with one entry, in the words of this page; '' when it is fine. The server checks again.
function vwWrong(f, x) {
  x = x === undefined || x === null ? '' : String(x).trim();
  if (!x) return f.required ? 'Required' : '';
  if (f.type === 'integer' && !/^-?\d+$/.test(x)) return 'Enter a whole number';
  if (f.type === 'number' && !/^-?\d+([.,]\d+)?$/.test(x)) return 'Enter a number';
  if (f.type === 'date' && !/^\d{4}-\d{2}-\d{2}$/.test(x)) return 'Enter a date';
  if (f.enum && !f.enum.map(String).includes(x)) return 'Choose one of the list';
  if (vwNumeric(f)) {
    const n = parseFloat(x.replace(',', '.'));
    if (f.minimum !== undefined && n < f.minimum) return `At least ${num(f.minimum)}`;
    if (f.maximum !== undefined && n > f.maximum) return `At most ${num(f.maximum)}`;
  }
  if (f.maxLength && x.length > f.maxLength) return `At most ${num(f.maxLength)} characters`;
  return '';
}
function drawForm(v, el) {
  const d = v.desc, id = v.id;
  const control = f => {
    const x = v.values[f.name] === undefined || v.values[f.name] === null ? '' : String(v.values[f.name]), at = `id="vw-f-${id}-${ui(f.name)}" data-vwf="${ui(f.name)}" data-vw="${id}"`;
    if (f.enum) return `<select ${at}><option value="">Please choose</option>${f.enum.map(o => `<option value="${ui(o)}" ${String(o) === x ? 'selected' : ''}>${esc(o)}</option>`).join('')}</select>`;
    if (f.type === 'boolean') return `<select ${at}><option value=""></option><option value="true" ${x === 'true' ? 'selected' : ''}>yes</option><option value="false" ${x === 'false' ? 'selected' : ''}>no</option></select>`;
    return `<input ${at} type="${f.type === 'date' ? 'date' : 'text'}" value="${ui(x)}" ${vwNumeric(f) ? 'inputmode="decimal"' : ''} ${f.maxLength ? `maxlength="${+f.maxLength}"` : ''}>`;
  };
  el.innerHTML = `<header><h2>${esc(d.title)}</h2><span class="badge">${esc(v.skill)}</span><div class="sp"></div><button class="btn ghost small" data-act="vw-close" data-vw="${id}">Close</button></header>
    <div class="body"><p class="muted vw-lead">${v.given ? 'Filled in from your request. Complete what is missing and send it.' : 'Fields with a star are required.'} It is checked and then waits for approval. No model changes what you enter.</p>
    <div class="vw-form">${d.fields.map(f => { const w = v.wrong.includes(f.name) ? vwWrong(f, v.values[f.name]) || 'Check this entry' : '';
      return `<div class="field ${w ? 'bad' : ''}" data-field="${ui(f.name)}"><label for="vw-f-${id}-${ui(f.name)}">${esc(f.label)}${f.required ? ' <span class="vw-star" title="Required">*</span>' : ''}</label>${control(f)}<small class="vw-err">${w}</small></div>`; }).join('')}</div>
    <div class="row"><button class="btn primary" data-act="vw-send" data-vw="${id}">Send for approval</button><span class="muted" id="vw-state-${id}"></span></div></div>`;
}
function vwEntry(el) {                              // an entry changed: keep it and say at once what is wrong with it
  const v = VW.open[el.dataset.vw];
  const f = v && v.desc && (v.desc.fields || []).find(x => x.name === el.dataset.vwf);
  if (!f) return;
  v.values[f.name] = el.value;
  const box = el.closest('.field'), w = vwWrong(f, el.value);
  box.classList.toggle('bad', !!w);
  $('.vw-err', box).textContent = w;
}
async function sendForm(id) {
  const v = VW.open[id], el = $('#vw-' + id);
  if (!v || !el || v.sending) return;
  v.wrong = v.desc.fields.filter(f => vwWrong(f, v.values[f.name])).map(f => f.name);
  if (v.wrong.length) { drawForm(v, el); const first = $('.field.bad input, .field.bad select', el); if (first) first.focus(); return; }
  const values = {};
  for (const f of v.desc.fields) if (v.values[f.name] !== undefined && String(v.values[f.name]).trim() !== '') values[f.name] = v.values[f.name];
  v.sending = true; $('#vw-state-' + id).textContent = 'Checking …';
  const r = await vwCall('submit', v, {values});
  v.sending = false;
  if (!r.ok) {
    const p = r.data && r.data.detail && r.data.detail.problems;
    if (p && !Array.isArray(p)) { v.wrong = Object.keys(p); return drawForm(v, el); }
    if ($('#vw-state-' + id)) $('#vw-state-' + id).textContent = '';
    return toast(why(r), 'bad');
  }
  const a = r.data || {};
  el.innerHTML = `<header><h2>${esc(v.desc.title)}</h2><span class="badge ok">sent</span><div class="sp"></div><button class="btn ghost small" data-act="vw-close" data-vw="${id}">Close</button></header>
    <div class="body"><div class="vw-note ok"><b>${a.approval ? `It waits for approval as #${num(a.approval)}.` : 'It was carried out.'}</b> ${esc(a.summary || '')}</div>
    <div class="row"><a class="btn small" href="#/approvals">Open approvals</a><button class="btn small" data-act="vw-again" data-vw="${id}">Enter another one</button></div></div>`;
  poll();
}
async function sayView(id) {
  const v = VW.open[id], box = $(`.vw-say[data-vw="${id}"]`);
  if (!v || !box || !box.value.trim() || v.saying) return;
  v.saying = true; $('#vw-note-' + id).textContent = 'Reading your sentence …';
  const r = await vwCall('query', v, {text: box.value.trim(), filters: v.filters, sort: v.sort});
  v.saying = false;
  if (!$('#vw-note-' + id)) return;
  if (!r.ok) { $('#vw-note-' + id).textContent = why(r); return; }
  if (r.data.unclear) { $('#vw-note-' + id).textContent = data(r.data.unclear); return; }
  v.filters = r.data.filters || []; v.sort = r.data.sort || null; v.offset = 0;
  v.detail = r.data.open === undefined || r.data.open === null ? undefined : r.data.open;
  loadView(id);
}
function addFilter(id) {
  const v = VW.open[id], bar = $(`#vw-${id} .vw-bar`);
  if (!v || !bar) return;
  const col = $('.vw-col', bar).value, op = $('.vw-op', bar).value, val = $('.vw-val', bar).value.trim();
  if (!val) return $('.vw-val', bar).focus();
  v.filters = [...v.filters.filter(f => !(f[0] === col && f[1] === op)), [col, op, val]];
  v.offset = 0; v.detail = undefined;
  loadView(id);
}
async function myViews() {
  const mine = await get('/v1/views');
  const box = $('#myviews');
  if (!box) return;
  box.innerHTML = (mine || []).length ? mine.map(x => `<button class="btn small" data-act="vw-open" data-skill="${ui(x.skill)}" data-command="${ui(x.command)}" data-kind="${ui(x.kind)}" title="${esc(x.skill)}">${icon(x.kind === 'form' ? 'plus' : 'list')}${esc(x.title)}</button>`).join(' ')
    : '<span class="muted small">Your skills offer no list or form.</span>';
  S.viewsHtml = box.innerHTML;
}

// ---- monitor: the load of everyone (monitor right: numbers and skills; admins also see who)
V.monitor = {
  enter() {
    this.shown = null;
    $('#view').innerHTML = head('Monitor', S.me.admin ? 'The load of everyone. You see who asked, never what was asked.' : 'The load of everyone: numbers and skills, without names and without text.') +
      `<div id="watch"></div><div class="tiles" id="kpis"></div>
      <div class="grid g2">
        <section class="card"><header><h2>Worker pool</h2><div class="sp"></div><small id="pool-n"></small></header><div class="body"><div class="slots" id="slots"></div></div></section>
        <section class="card"><header><h2>Queue</h2><div class="sp"></div><small id="q-n"></small></header><div class="body flush list" id="queue"></div></section>
      </div>
      <section class="card section"><header><h2>Finished jobs</h2><div class="sp"></div><small>newest first</small></header><div class="body flush scroll" id="log"></div></section>
      <p class="muted foot-note" id="inst"></p>`;
  },
  // the watch: fixed rules over numbers, no model. The sentences are built here so that they can be translated.
  say(f) {
    const who = `<b class="mono">${esc(f.subject)}</b>`;
    return ({
      repeat: () => `<span>The scheduled skill</span> ${who} <span>ran ${num(f.runs)} times in 24 hours and used ${num(f.tokens)} tokens without anything new coming of it.</span> <small>Check its pre-check: it should count only what is new.</small>`,
      duplicates: () => `<span>${num(f.n)} drafts about the same thing wait for approval:</span> ${who}<span>.</span> <small>Approve one and reject the others; a gateway that gives its drafts a key prevents this.</small>`,
      stuck: () => f.n === 1 ? `<span>1 job has been waiting or running for ${num(f.minutes)} minutes.</span> <small>See the queue below.</small>` : `<span>${num(f.n)} jobs have been waiting or running for more than 30 minutes, the oldest for ${num(f.minutes)} minutes.</span> <small>See the queue below.</small>`,
      expiring: () => f.n === 1 ? `<span>1 draft expires in ${num(f.hours)} hours without a decision.</span>` : `<span>${num(f.n)} drafts expire within 24 hours without a decision, the first in ${num(f.hours)} hours.</span>`,
      planner: () => `<span>In 7 days the planner left out a part of a request ${num(f.left_out)} times and cut a plan ${num(f.cut)} times.</span> <small>A skill may be missing, or requests are larger than one plan.</small>`,
      cost_jump: () => `<span>One run of</span> ${who} <span>takes ${num(f.now)} tokens, ${num(f.factor)} times the ${num(f.before)} of the week before.</span>`,
      budget_held: () => `<span>The budget of this month is used up.</span> <small>Scheduled runs are held; people can still ask. See Usage.</small>`,
      budget_stopped: () => `<span>The budget of this month is used up.</span> <small>New requests and scheduled runs are held. See Usage.</small>`,
      model_down: () => `<span>The model</span> ${who} <span>has not been reachable for ${num(f.minutes)} minutes.</span> <small>${num(f.waiting)} jobs wait for it. KORA tries again by itself.</small>`,
      budget_reached: () => `<span>The budget of this month is used up.</span> <small>Nothing is stopped; see Usage.</small>`,
      budget_forecast: () => `<span>At this pace the month ends above its budget.</span> <small>See Usage.</small>`,
      cache: () => `${who} <span>asks the model ${num(f.requests)} times per run, but only ${num(f.share)} % of what it sends is read from the prompt cache.</span> <small>Something in its prompt changes with every request.</small>`,
      failures: () => `<span>${num(f.failed)} of ${num(f.runs)} runs failed in 24 hours:</span> ${who}<span>.</span>`,
      rubber_stamp: () => `<span>In 7 days ${num(f.quick)} of ${num(f.of)} approved drafts were approved within ${num(f.seconds)} seconds of being opened.</span> <small>People may be approving without reading. A rule for the plain cases leaves them fewer drafts; see Approvals, Figures.</small>`,
      rubber_stamp_person: () => `${who} <span>approved ${num(f.quick)} of ${num(f.of)} drafts within ${num(f.seconds)} seconds of opening them in 7 days.</span>`,
      rejected: () => `<span>${num(f.rejected)} of ${num(f.of)} drafts were rejected in 7 days:</span> ${who}<span>.</span> <small>The skill needs work; the notes of the rejections say why.</small>`,
      rule_candidate: () => `<span>${num(f.decisions)} drafts were decided by people in 7 days and none was rejected:</span> ${who}<span>.</span> <small>A rule in kora.yaml (approvals.rules) could take the plain cases.</small>`,
      skill_unused: () => `<span>No worker ran</span> ${who} <span>for ${num(f.days)} days (${esc(f.roles)}).</span> <small>Pause or remove it, so it keeps no rights nobody needs.</small>`,
      skill_without_owner: () => `${who} <span>names no owner.</span> <small>Nobody answers for it when its system changes. Add owner: to its front matter.</small>`,
    }[f.rule] || (() => `<span class="mono">${esc(f.rule)}</span> ${who}`))();
  },
  async findings(n) {
    if (!$('#watch') || this.shown === n) return;
    this.shown = n;
    const w = n ? await get('/v1/admin/watch') : {findings: []};
    if (!$('#watch') || !w) return;
    $('#watch').innerHTML = w.findings.length ? `<section class="card section watch"><header><h2>Findings</h2><div class="sp"></div><small>fixed rules over numbers · no model reads anything · nothing is stopped</small></header>
      <div class="body flush list">${w.findings.map(f => `<div class="finding ${f.level === 'warn' ? 'warn' : ''}">${icon(f.level === 'warn' ? 'warn' : 'info')}<div>${this.say(f)}</div></div>`).join('')}</div></section>` : '';
  },
  tick(s) {
    if (!$('#kpis')) return;
    this.findings(s.watch || 0);
    const t = s.today, g = s.guard || {};
    $('#kpis').innerHTML = [['Jobs today', num(t.jobs), ''], ['Skipped by pre-check', num(t.empty), 'no tokens used'], ['Refused', num(t.rejected), 'no right to the skill', t.rejected ? 'warn' : ''],
      ['Tokens today', num(t.tokens), ''], ['Drafts waiting', num(s.approvals.length), 'for a human decision', s.approvals.length ? 'warn' : ''],
      ['Flagged by the guard', num(g.flagged_today), `guard mode ${g.mode || '–'}`, g.flagged_today ? 'warn' : '']]
      .map(([l, v, e, c]) => `<div class="tile ${c || ''}"><small>${l}</small><b>${v}</b><em>${e}</em></div>`).join('');
    const n = s.pool.max_workers, run = s.running, busy = Math.max(s.load ? s.load.running : 0, run.length);
    $('#pool-n').textContent = `${busy} of ${n} busy`;
    let h = '';
    for (const j of run.slice(0, n)) h += `<div class="slot on"><b>#${j.id} ${esc(j.skill)}</b><small>${esc(j.model)} · ${esc(j.profile)}</small><small>${esc(j.user || '')}</small></div>`;
    const idle = n - Math.max(busy, run.length);   // 1.34: the free workers in one tile, not one tile each (32 by default)
    if (idle > 0) h += idle === 1 ? '<div class="slot">idle</div>' : `<div class="slot">${num(idle)} idle</div>`;
    $('#slots').innerHTML = h;
    $('#q-n').textContent = `${s.queue.length} waiting`;
    $('#queue').innerHTML = s.queue.map(j => `<div><span class="r"><span class="chip">${esc(j.source)}</span></span><b>#${j.id} ${esc(j.skill)}</b><small>${esc(j.model)}${j.user ? ' · ' + esc(j.user) : ''}</small></div>`).join('') || empty('The queue is empty', '');
    const who = s.recent.some(j => j.user);
    $('#log').innerHTML = s.recent.length ? `<table><thead><tr><th>Job</th><th>Model</th>${who ? '<th>For</th>' : ''}<th>Status</th><th class="num">Tokens</th><th class="num">Finished</th></tr></thead><tbody>` +
      s.recent.map(j => `<tr><td class="nw"><b>#${j.id} ${esc(j.skill)}</b>${j.text ? `<small>${esc(j.text)}</small>` : ''}</td><td>${esc(j.model)}</td>${who ? `<td>${esc(j.user || '–')}</td>` : ''}<td>${status(j.status)}</td><td class="num">${num(j.tokens)}</td><td class="num">${hm(j.finished)}</td></tr>`).join('') + '</tbody></table>'
      : empty('No finished jobs yet', '');
    const st = s.store || {};
    $('#inst').textContent = `Database: ${data(st.kind || '–')} · ${(st.instances || []).length} instance(s) · ${st.planning || 0} request(s) in planning`;
  },
};

// ---- usage (1.16): tokens by model, skill and day, and what they cost where kora.yaml names prices. Numbers only:
// no person and no text. Nothing is stopped by a budget; the page shows, people decide.
V.usage = {
  async enter() {
    const days = +(S.tab.usage || 30);
    $('#view').innerHTML = head('Usage', 'Tokens by model, by skill and by day. Numbers only: no person and no text of a request.') +
      `<div class="tabs">${[[7, 'Last 7 days'], [30, 'Last 30 days'], [90, 'Last 90 days']].map(([n, l]) => `<button data-act="tab" data-view="usage" data-tab="${n}" class="${n === days ? 'on' : ''}">${l}</button>`).join('')}</div>
      <div class="tiles" id="us-tiles"></div><div id="us"></div>`;
    await this.load(days);
  },
  // fine: what one run costs is often less than a cent
  money(u, v, fine) { return new Intl.NumberFormat(shown() || 'en', {style: 'currency', currency: u.currency || 'USD', ...(fine && (v || 0) < 1 ? {minimumFractionDigits: 2, maximumFractionDigits: 4} : {})}).format(v || 0); },
  // sizes are set through the style object: the page's content security policy allows no style attribute in markup
  size(root) { $$('[data-h]', root).forEach(e => { e.style.height = e.dataset.h + '%'; }); $$('[data-w]', root).forEach(e => { e.style.width = e.dataset.w + '%'; }); },
  async load(days) {
    const [u, sp] = await Promise.all([get('/v1/admin/usage?days=' + days), get('/v1/admin/speed?days=' + days)]);
    if (!u || !$('#us')) return;
    const t = u.total, b = u.budget || {}, cost = x => u.priced ? (x.cost || !x.tokens ? this.money(u, x.cost) : '–') : '–';
    const part = u.priced && t.unpriced ? `${num(t.unpriced)} tokens without a price` : '';
    const tiles = [['Tokens', num(t.tokens), t.requests === 1 ? `1 model request` : `${num(t.requests)} model requests`], ['Input', num(t.tokens_in), t.cache_read ? `${Math.round(t.cache_read / (t.tokens_in || 1) * 100)} % of it read from the prompt cache` : 'what the models read'],
      ['Output', num(t.tokens_out), 'what the models wrote'],
      ['Cost', u.priced ? this.money(u, t.cost) : '–', u.priced ? part || 'at the prices in kora.yaml' : 'no prices in kora.yaml']];
    let month = '';
    if (u.priced && b.month) {
      const share = Math.round((b.share || 0) * 100), tone = share >= 100 ? 'bad' : share >= 80 ? 'warn' : '';
      month = `<div class="tile wide ${tone}"><small>This month</small><b>${this.money(u, b.spent)} <span class="of">of ${this.money(u, b.month)}</span></b>
        <div class="meter ${tone}" role="img" aria-label="${share} percent of the month's budget used"><i data-w="${Math.min(share, 100)}"></i></div><em>${share} % used · nothing is stopped when it is reached</em></div>`;
    } else if (u.priced) month = `<div class="tile"><small>This month</small><b>${this.money(u, b.spent)}</b><em>no budget in kora.yaml</em></div>`;
    else month = `<div class="tile"><small>This month</small><b>${num(b.tokens)}</b><em>tokens</em></div>`;
    $('#us-tiles').innerHTML = tiles.map(([l, v, e]) => `<div class="tile"><small>${l}</small><b>${v}</b><em>${e}</em></div>`).join('') + month;
    this.size($('#us-tiles'));
    const off = S.status && S.status.engine === 'offline' ? note('', 'This installation runs offline: no model is called, so the calls are counted and no tokens are used.') : '';
    if (!t.calls) { $('#us').innerHTML = empty('No model call in this period', 'Usage is counted from version 1.16 on.'); return; }
    const top = Math.max(1, ...u.daily.map(d => d.tokens)), mark = [0, Math.floor((u.daily.length - 1) / 2), u.daily.length - 1];
    const date = d => new Date(d + 'T12:00:00Z').toLocaleDateString(shown() || [], {month: 'short', day: 'numeric'});
    const chart = `<div class="usage-chart" role="img" aria-label="Tokens per day, input and output">${u.daily.map(d =>
      `<div class="col" tabindex="0"><div class="tip"><b>${date(d.day)}</b><span>${num(d.tokens_in)} input</span><span>${num(d.tokens_out)} output</span>${u.priced ? `<span>${this.money(u, d.cost)}</span>` : ''}</div>` +
      `<i class="out" data-h="${(d.tokens_out / top * 100).toFixed(2)}"></i><i class="in" data-h="${(d.tokens_in / top * 100).toFixed(2)}"></i></div>`).join('')}</div>
      <div class="usage-axis">${mark.map(i => `<span>${date(u.daily[i].day)}</span>`).join('')}</div>`;
    const share = x => `<div class="share" title="${Math.round(x.tokens / (t.tokens || 1) * 100)} %"><i data-w="${(x.tokens / (t.tokens || 1) * 100).toFixed(1)}"></i></div>`;
    const nums = x => `<td class="num">${num(x.requests)}</td><td class="num">${num(x.tokens_in)}</td><td class="num">${x.tokens_in ? Math.round((x.cache_read || 0) / x.tokens_in * 100) + ' %' : '–'}</td><td class="num">${num(x.tokens_out)}</td><td class="num"><b>${num(x.tokens)}</b></td>`;
    const headRow = first => `<thead><tr>${first}<th class="num">Requests</th><th class="num">Input</th><th class="num">From cache</th><th class="num">Output</th><th class="num">Tokens</th><th>Share</th><th class="num">Cost</th></tr></thead>`;
    const sec = x => x == null ? '–' : `${x < 10 ? x.toFixed(1) : Math.round(x)} s`;
    const PH = [['wait_for_planner', 'Waiting for a planner', 'many questions at the same time'], ['planning', 'Planning', 'the orchestrator decides the jobs'],
      ['workers', 'Workers', 'the jobs side by side, chained steps one after the other'], ['answer', 'Answer', 'the orchestrator joins several results'],
      ['total', 'Whole request', 'from the question to the answer']];
    const speed = sp && sp.requests ? `<section class="card section"><header><h2>Speed</h2><div class="sp"></div><small>${sp.requests === 1 ? '1 answered request' : `${num(sp.requests)} answered requests`} · median and 90th percentile${sp.longest_phase ? ` · longest phase: ${ui(PH.find(p => p[0] === sp.longest_phase)[1])}` : ''}</small></header><div class="body flush scroll"><table>
        <thead><tr><th>Phase</th><th class="num">Median</th><th class="num">90 %</th></tr></thead><tbody>${PH.map(([k, l, d]) => `<tr><td><b>${ui(l)}</b><small>${ui(d)}</small></td><td class="num">${sec(sp.phases[k].median)}</td><td class="num">${sec(sp.phases[k].p90)}</td></tr>`).join('')}</tbody></table>
        ${sp.skills.length ? `<table><thead><tr><th>Skill</th><th class="num">Runs</th><th class="num">Median</th><th class="num">90 %</th><th class="num">In gateway calls</th></tr></thead><tbody>${sp.skills.map(x => `<tr><td><b>${esc(x.skill)}</b></td><td class="num">${num(x.runs)}</td><td class="num">${sec(x.run.median)}</td><td class="num">${sec(x.run.p90)}</td><td class="num">${sec(x.tools.median)}</td></tr>`).join('')}</tbody></table>` : ''}</div></section>` : '';
    const KIND = {orchestrator: ['Orchestrator', 'plans the request and writes the answer'], worker: ['Workers', 'do the jobs of the skills'], router: ['Router', 'answers what needs no skill, sends a question that one skill answers straight to its worker'], general: ['General answers', 'questions without company data, on the model they need'], guard: ['Guard', 'second look at text that seems manipulated'], bench: ['Skill bench', 'model comparison of a skill, and its test cases before a release'], review: ['Skill review', 'second opinion of a model on a skill proposal'], assist: ['Writing help', 'drafts of skills and test cases that a model proposes']};
    $('#us').innerHTML = `${off}
      <section class="card section"><header><h2>By day</h2><div class="sp"></div><small class="legend"><span><i class="pip in"></i>input</span><span><i class="pip out"></i>output</span></small></header><div class="body">${chart}</div></section>
      ${speed}
      <section class="card section"><header><h2>By model</h2><div class="sp"></div><small>${u.priced ? 'prices per million tokens, from kora.yaml' : 'set budget.prices in kora.yaml to see cost'}</small></header><div class="body flush scroll"><table>
        ${headRow('<th>Model</th>')}<tbody>${u.models.map(m => `<tr><td><b class="mono">${esc(m.model)}</b>${m.orchestrator ? ' <span class="badge info">orchestrator</span>' : ''}<small>${esc(m.platform || '–')} · ${esc(m.model_id || '')}${m.price ? `<span> · ${this.money(u, m.price.in)} in, ${this.money(u, m.price.out)} out</span>` : ''}</small></td>${nums(m)}<td>${share(m)}</td><td class="num">${cost(m)}</td></tr>`).join('')}</tbody></table></div></section>
      <section class="card section"><header><h2>By skill</h2><div class="sp"></div><small>what one run takes, and where a smaller model is worth a test</small></header><div class="body flush scroll">${u.skills.length ? `<table class="by-skill">
        <thead><tr><th>Skill</th><th class="num">Runs</th><th class="num">Requests per run</th><th class="num">Tokens per run</th><th class="num">Cost per run</th><th class="num">Tokens</th><th class="num">Cost</th><th>Same tokens on a cheaper model</th></tr></thead>
        <tbody>${u.skills.map(s => `<tr><td><b>${esc(s.skill)}</b><small>${esc(s.model)}</small></td><td class="num">${num(s.calls)}</td><td class="num">${num(s.per_run.requests)}</td><td class="num">${num(s.per_run.tokens)}</td><td class="num">${s.per_run.cost == null ? '–' : this.money(u, s.per_run.cost, true)}</td><td class="num"><b>${num(s.tokens)}</b></td><td class="num">${cost(s)}</td>
          <td>${(s.on_other || []).slice(0, 2).map(o => `<div class="other"><b class="mono">${esc(o.model)}</b> <span>${this.money(u, o.per_run, true)} per run</span> <small>${Math.round(o.saves * 100)} % less</small></div>`).join('') || '<span class="muted">–</span>'}</td></tr>`).join('')}</tbody></table>` : empty('No job in this period', '')}</div></section>
      <section class="card section"><header><h2>By task</h2></header><div class="body flush scroll"><table>
        ${headRow('<th>Who called the model</th>')}<tbody>${u.kinds.map(k => `<tr><td><b>${ui((KIND[k.kind] || [k.kind])[0])}</b><small>${ui((KIND[k.kind] || ['', ''])[1])}</small></td>${nums(k)}<td>${share(k)}</td><td class="num">${cost(k)}</td></tr>`).join('')}</tbody></table></div></section>
      <p class="muted foot-note">Counted since version 1.16, kept for 400 days. A run is one job of a skill; it asks the model once per step, and a run that fails is counted with what it used until then. The last column prices the same tokens at another model's price: a hint where a test is worth it, not a forecast, because another model takes other numbers of tokens and steps.</p>`;
    this.size($('#us'));
  },
};

// ---- live: the status as a flow. Nothing is simulated: every dot is a change between two polls of the status the
// monitor shows, so the same rule holds (skills and numbers, no names, no text). The view needs the monitor right.
const FLOW = {
  w: 1160, h: 520,
  at: {people: [68, 250], orch: [258, 250], sched: [450, 66], queue: [450, 250], pool: [667, 250], gw: [897, 250], gate: [1072, 96], sys: [1072, 412], skills: [258, 450], kb: [548, 458]},
  wide: {people: 134, orch: 160, sched: 196, queue: 124, pool: 210, gw: 168, gate: 150, sys: 150, skills: 226, kb: 150},
  edges: {in: ['people', 'orch'], plan: ['orch', 'queue'], timer: ['sched', 'queue'], start: ['queue', 'pool'], call: ['pool', 'gw'], reach: ['gw', 'sys'],
    draft: ['gw', 'gate'], apply: ['gate', 'sys'], catalog: ['skills', 'orch'], skill: ['skills', 'pool'], know: ['kb', 'pool'], result: ['pool', 'orch']},
  soft: ['catalog', 'skill', 'know', 'result'],                 // context and the way back are dashed
};
const OPEN = ['planning', 'running', 'gathering'];
const wait = ms => new Promise(r => setTimeout(r, ms));
const clock = t => new Date(t).toLocaleTimeString([], {hour: '2-digit', minute: '2-digit', second: '2-digit'});
V.live = {
  enter() {
    const node = (id, title, sub, href, pre, more) => `<${href ? `a href="${href}"` : 'div'} class="fnode" id="f-${id}">${pre || ''}<b>${title}</b>${more || ''}<small id="f-${id}-s">${sub}</small></${href ? 'a' : 'div'}>`;
    const adm = can.admin();
    $('#view').innerHTML = head('Live', 'The work as it moves through KORA. Every dot is a change in the status the monitor shows: a request, a job, a call, a draft. Skills and numbers, without names and without text.') +
      `<div class="tiles" id="live-kpis"></div>
      <section class="card"><header><h2>Flow</h2><div class="sp"></div><small id="live-n"></small></header>
        <div class="stage" id="stage"><div class="canvas" id="canvas">
          <svg id="flow" viewBox="0 0 ${FLOW.w} ${FLOW.h}" aria-hidden="true"></svg>
          ${node('people', 'People', 'chat · MCP · REST')}
          ${node('orch', 'Orchestrator', 'ready', '', '<i class="ring"></i>')}
          ${node('sched', 'Scheduler', 'timed jobs, pre-check first', adm ? '#/schedule' : '')}
          ${node('queue', 'Job queue', 'empty', '#/monitor')}
          ${node('pool', 'Worker pool', '', '#/monitor', '', '<span class="fslots" id="f-slots"></span>')}
          ${node('gw', 'Gateways', 'check every command', adm ? '#/connections' : '')}
          ${node('gate', 'Approval gate', 'wait for a person', '#/approvals', '', '<span class="big" id="f-gate-n">0</span>')}
          ${node('sys', 'Systems', 'only through gateways', adm ? '#/connections' : '')}
          ${node('skills', 'Skills', 'own model, own rights', '#/skills')}
          ${node('kb', 'Knowledge', 'shared, versioned')}
        </div></div>
        <div class="legend"><span><i class="pip"></i>request, job, call</span><span><i class="pip ok"></i>skill loaded, result</span><span><i class="pip violet"></i>knowledge, answer</span>
          <span><i class="pip warn"></i>draft that waits for a person</span><span><i class="pip bad"></i>refused or failed</span></div>
      </section>
      <div class="grid g2 section">
        <section class="card"><header><h2>What just happened</h2><div class="sp"></div><small>newest first</small></header><div class="body flush list" id="live-log"></div></section>
        <section class="card"><header><h2>How to read it</h2></header><div class="body"><ol class="steps">
          <li><b>A person asks.</b> The orchestrator plans the request and splits it into jobs, one per skill the person's roles include.</li>
          <li><b>Workers run the jobs in parallel.</b> Each worker loads one skill with its own model and its own rights, plus the shared knowledge.</li>
          <li><b>Gateways check every command.</b> Reading goes through. What changes something becomes a draft.</li>
          <li><b>Drafts wait at the approval gate.</b> A person decides; only then the gateway carries the command out.</li>
          <li><b>The scheduler adds timed jobs.</b> A pre-check runs first: nothing to do means no job and no tokens.</li></ol></div></section>
      </div>`;
    const svg = $('#flow');
    svg.innerHTML = Object.entries(FLOW.edges).map(([k, [a, b]]) => {
      let [x1, y1] = FLOW.at[a], [x2, y2] = FLOW.at[b];
      if (y1 === y2) { x1 += FLOW.wide[a] / 2; x2 -= FLOW.wide[b] / 2; }       // side by side: from border to border, so the dot is seen all the way
      const d = k === 'result' ? `M${x1} ${y1} C${x1} 100, ${x2} 100, ${x2} ${y2}` : `M${x1} ${y1} L${x2} ${y2}`;
      return `<path id="fe-${k}" d="${d}" class="${FLOW.soft.includes(k) ? 'soft' : ''}"/>`;
    }).join('');
    for (const [id, [x, y]] of Object.entries(FLOW.at)) { const el = $('#f-' + id); el.style.left = x + 'px'; el.style.top = y + 'px'; el.style.width = FLOW.wide[id] + 'px'; }
    const fit = () => {
      const st = $('#stage'), c = $('#canvas');
      if (!st || !c) return;
      const k = Math.min(1.3, Math.max(.62, st.clientWidth / FLOW.w));
      c.style.transform = `scale(${k})`;
      c.style.marginLeft = Math.max(0, (st.clientWidth - FLOW.w * k) / 2) + 'px';
      st.style.height = Math.round(FLOW.h * k) + 'px';
    };
    if (this.ro) this.ro.disconnect();
    if (window.ResizeObserver) { this.ro = new ResizeObserver(fit); this.ro.observe($('#stage')); }
    fit();
    this.L = {ready: false, top: 0, turnTop: 0, jobs: new Map(), slots: new Map(), turns: new Map(), drafts: new Set(), chain: new Map(), busy: new Map(),
      log: [], asked: Promise.resolve(), flagged: 0, on: {}, still: matchMedia('(prefers-reduced-motion: reduce)').matches};
  },
  // one dot along one edge; resolves when it arrived
  pulse(edge, tone, ms = 620, back = false) {
    const L = this.L, p = $('#fe-' + edge);
    if (!p || L.still) return Promise.resolve();
    $('#flow').insertAdjacentHTML('beforeend', `<circle r="5" class="${tone || ''}"/>`);
    const c = $('#flow').lastElementChild, len = p.getTotalLength(), t0 = performance.now();
    p.classList.add('hot');
    return new Promise(res => {
      const end = () => { c.remove(); if (!$('#flow circle')) p.classList.remove('hot'); else setTimeout(() => p.classList.remove('hot'), 400); res(); };
      const late = setTimeout(end, ms + 600);                      // a tab in the background draws no frames
      const step = t => {
        if (!c.isConnected) return res();
        const k = Math.min(1, (t - t0) / ms), at = p.getPointAtLength(len * (back ? 1 - k : k));
        c.setAttribute('cx', at.x); c.setAttribute('cy', at.y);
        if (k < 1) requestAnimationFrame(step); else { clearTimeout(late); end(); }
      };
      step(t0);
    });
  },
  flash(id, tone, ms = 1400) {
    const el = $('#f-' + id), L = this.L;
    if (!el) return;
    clearTimeout(L.on[id]);
    el.className = 'fnode on ' + (tone || '') + (el.classList.contains('busy') ? ' busy' : '') + (el.classList.contains('has') ? ' has' : '');
    L.on[id] = setTimeout(() => el.classList.remove('on', 'ok', 'warn', 'bad', 'violet'), ms);
  },
  say(html, tone) {
    const L = this.L;
    L.log.unshift({t: Date.now(), tone: tone || '', html});
    L.log.length = Math.min(L.log.length, 9);
    if ($('#live-log')) $('#live-log').innerHTML = L.log.map(e => `<div><span class="r faint mono">${clock(e.t)}</span><i class="pip ${e.tone}"></i>${e.html}</div>`).join('');
  },
  // what happens to one job happens in order, also when two polls bring several steps at once
  then(id, fn) {
    const L = this.L, p = (L.chain.get(id) || Promise.resolve()).then(() => L === this.L && fn()).catch(() => {});
    L.chain.set(id, p); L.busy.set(id, (L.busy.get(id) || 0) + 1);
    p.then(() => { const n = L.busy.get(id) - 1; if (n) L.busy.set(id, n); else { L.busy.delete(id); L.chain.delete(id); } });
    return p;
  },
  slots() {
    const s = S.status;
    if (!s || !$('#f-slots')) return;
    const max = s.pool.max_workers, show = Math.min(max, 6), jobs = [...this.L.slots.values()];
    let h = '';
    for (let i = 0; i < show; i++) {
      const j = jobs[i];
      h += j ? `<span class="fslot on ${j.profile === 'draft' || j.profile === 'act' ? 'warn' : ''}"><b>#${j.id} ${esc(j.skill)}</b><small>${esc(j.model)}</small></span>` : '<span class="fslot">idle</span>';
    }
    $('#f-slots').innerHTML = h;
    const busy = Math.max(jobs.length, Math.min(max, s.load ? s.load.running : 0));
    $('#f-pool-s').textContent = `${busy} of ${max} busy` + (busy > 1 ? ` · ${busy} in parallel` : '') + (max > show ? ` · ${show} shown` : '');
    $('#f-pool').classList.toggle('busy', busy > 0);
  },
  queued(j) {
    if (j.source === 'schedule') {
      this.flash('sched', 'ok');
      this.say(`<b>#${j.id} ${esc(j.skill)}</b> queued by the schedule`, 'ok');
      return this.then(j.id, () => this.pulse('timer', 'ok'));
    }
    const asked = this.L.asked;
    return this.then(j.id, () => asked.then(() => this.pulse('plan', '', 480)));
  },
  started(j, fresh, quiet) {
    const timed = j.source === 'schedule';
    if (!quiet) this.say(`<b>#${j.id} ${esc(j.skill)}</b> started on ${esc(j.model)}, right: ${esc(j.profile)}` + (fresh && timed ? ' · by the schedule' : ''), timed ? 'ok' : '');
    const load = () => { this.L.slots.set(j.id, j); this.slots(); this.pulse('skill', 'ok', 640); this.pulse('know', 'violet', 760); };
    if (!fresh) return this.then(j.id, () => this.pulse('start', '', 480).then(load));
    load();                                                      // first seen while it runs: the slot is taken, the way there follows
    if (timed) this.flash('sched', 'ok');
    (timed ? this.pulse('timer', 'ok', 420) : this.pulse('plan', '', 420)).then(() => this.pulse('start', '', 420));
  },
  finished(j, fresh) {
    if (j.status === 'rejected') {                               // refused before any worker saw it
      this.flash('orch', 'bad');
      this.say(`<b>#${j.id} ${esc(j.skill)}</b> refused: the person's roles do not include this skill`, 'bad');
      return this.then(j.id, () => this.pulse('in', 'bad', 520, true));
    }
    if (j.status === 'empty') {
      this.flash('sched', '');
      this.say(/^same data/.test(j.result || '') ? `<b>#${j.id} ${esc(j.skill)}</b> skipped: the same data as the last run, no tokens used`
        : `<b>#${j.id} ${esc(j.skill)}</b> skipped: the pre-check found nothing to do, no tokens used`, 'muted');
      return;
    }
    if (fresh) this.started(j, true, true);
    const bad = j.status !== 'done';
    this.say(`<b>#${j.id} ${esc(j.skill)}</b> ${bad ? esc(j.status) : 'done'} · ${num(j.tokens)} tokens`, bad ? 'bad' : 'ok');
    return this.then(j.id, async () => {
      if (fresh) await wait(1000);
      this.L.slots.delete(j.id); this.slots();
      await this.pulse('result', bad ? 'bad' : 'ok', 820);
    });
  },
  async decided(id) {
    const all = S.me.approver ? await get('/v1/approvals?status=all&limit=200') : null, a = (all || []).find(x => x.id === id);
    if (a && a.status === 'applied') {
      this.say(`Draft <b>#${id} ${esc(a.action)}</b> was approved and carried out`, 'ok');
      this.flash('gate', 'ok'); await this.pulse('apply', 'ok', 760); this.flash('sys', 'ok');
    } else {
      this.say(a ? `Draft <b>#${id} ${esc(a.action)}</b>: ${term(a.status)}` : `Draft <b>#${id}</b> was decided by a person`, a ? 'muted' : 'ok');
      this.flash('gate', a ? '' : 'ok');
    }
  },
  tick(s) {
    if (!$('#stage') || !this.L) return;
    const L = this.L, max = s.pool.max_workers;
    const run = new Map(s.running.map(j => [j.id, j])), turnTop = Math.max(0, ...s.turns.map(t => t.id));
    const top = Math.max(0, ...s.queue.map(j => j.id), ...run.keys(), ...s.recent.map(j => j.id));
    const steps = [];
    if (L.ready && top >= L.top && turnTop >= L.turnTop) {
      for (const t of [...s.turns].reverse()) {
        const was = L.turns.get(t.id), open = OPEN.includes(t.status);
        if (was === undefined && t.id > L.turnTop) steps.push(['asked', t]);
        if ((was === undefined ? t.id > L.turnTop : was) && !open) steps.push(['answered', t]);
        L.turns.set(t.id, open);
      }
      for (const j of s.queue) if (!L.jobs.has(j.id)) { L.jobs.set(j.id, 'q'); steps.push(['queued', j]); }
      for (const j of s.running) { const was = L.jobs.get(j.id); if (was !== 'r') { L.jobs.set(j.id, 'r'); steps.push(['started', j, !was]); } }
      for (const j of [...s.recent].reverse()) {
        const was = L.jobs.get(j.id), to = j.status === 'blocked' ? 'q' : 'd';     // blocked: waits for an earlier job of its chain
        if (was === to || (!was && j.id <= L.top)) { L.jobs.set(j.id, to); continue; }
        L.jobs.set(j.id, to);
        steps.push(to === 'q' ? ['queued', j] : ['finished', j, !was]);
      }
      for (const a of s.approvals) if (!L.drafts.has(a.id)) steps.push(['draft', a]);
      for (const id of L.drafts) if (!s.approvals.some(a => a.id === id)) steps.push(['decided', id]);
    }
    if (!L.ready || steps.length > 16 || top < L.top || turnTop < L.turnTop) {     // the first status, a long pause, or the numbers start again
      L.jobs = new Map([...s.queue.map(j => [j.id, 'q']), ...s.running.map(j => [j.id, 'r']), ...s.recent.map(j => [j.id, j.status === 'blocked' ? 'q' : 'd'])]);
      L.turns = new Map(s.turns.map(t => [t.id, OPEN.includes(t.status)]));
      L.slots = new Map(run); L.chain = new Map(); L.busy = new Map(); L.ready = true;
    } else {
      for (const [what, x, fresh] of steps) {
        if (what === 'asked') { this.flash('people'); L.asked = this.pulse('in', '', 560); this.say('A request came in'); }
        else if (what === 'answered') { this.say(`Request #${x.id} answered`, 'violet'); this.flash('people', 'violet'); this.pulse('in', 'violet', 700, true); }
        else if (what === 'draft') {
          this.say(`Draft <b>#${x.id} ${esc(x.gateway)}.${esc(x.command)}</b> waits for a person`, 'warn');
          this.pulse('call', 'warn', 480).then(() => this.pulse('draft', 'warn', 640)).then(() => this.flash('gate', 'warn', 2200));
        }
        else if (what === 'decided') this.decided(x);
        else this[what](x, fresh);
      }
      for (const id of [...L.slots.keys()]) if (!run.has(id) && !L.busy.get(id)) L.slots.delete(id);      // a job that left without being seen
      for (const [id, j] of run) if (!L.slots.has(id) && !L.busy.get(id)) L.slots.set(id, j);
      [...L.slots.keys()].slice(0, 4).forEach((id, i) => run.has(id) && wait(i * 260).then(() => this.pulse('call', '', 460)).then(() => this.pulse('reach', '', 460)));
    }
    const flagged = (s.guard || {}).flagged_today || 0;
    if (L.seen && flagged > L.flagged) { this.flash('gw', 'warn'); this.say('The guard flagged text that looks manipulated', 'warn'); }
    L.flagged = flagged; L.seen = true; L.top = top; L.turnTop = turnTop; L.drafts = new Set(s.approvals.map(a => a.id));

    const open = s.turns.filter(t => OPEN.includes(t.status)).length, planning = (s.store || {}).planning || 0;
    const busy = Math.max(s.load ? s.load.running : 0, s.running.length), waiting = Math.max(s.load ? s.load.waiting : 0, s.queue.length);
    $('#live-kpis').innerHTML = [['Open requests', num(open), 'being planned or worked on'], ['Jobs running', `${num(busy)} of ${num(max)}`, 'workers in the pool'], ['Waiting in the queue', num(waiting), ''],
      ['Jobs today', num(s.today.jobs), `${num(s.today.tokens)} tokens`], ['Drafts waiting', num(s.approvals.length), 'for a human decision', s.approvals.length ? 'warn' : '']]
      .map(([l, v, e, c]) => `<div class="tile ${c || ''}"><small>${l}</small><b>${v}</b><em>${e}</em></div>`).join('');
    $('#live-n').textContent = busy || waiting || open ? 'working' : 'idle, waiting for a request';
    $('#f-people-s').textContent = open ? (open > 1 ? `${open} open requests` : `1 open request`) : 'chat · MCP · REST';
    $('#f-orch-s').textContent = planning ? (planning > 1 ? `planning ${planning} requests` : `planning 1 request`) : open ? 'waits for the workers' : 'ready';
    $('#f-orch').classList.toggle('busy', planning > 0);
    $('#f-queue-s').textContent = waiting ? `${waiting} waiting` : 'empty';
    $('#f-queue').classList.toggle('busy', waiting > 0);
    $('#f-gate-n').textContent = num(s.approvals.length);
    $('#f-gate').classList.toggle('has', s.approvals.length > 0);
    $('#f-skills-s').textContent = `${(s.skills || []).length} skills · own model, own rights`;
    this.slots();
    if (!L.log.length && !$('#live-log').innerHTML) $('#live-log').innerHTML = empty('Nothing happened yet', 'Ask something on the page Chat and watch it move.');
  },
};

// ---- approvals
V.approvals = {
  async enter() {
    S.tab.approvals = S.tab.approvals || 'waiting';
    $('#view').innerHTML = head('Approvals', S.me.approver ? (S.me.approves ? `You decide drafts of ${esc(S.me.approves.join(', '))}, and you see your own.` : 'You decide the drafts of every skill. A draft from your own request needs another approver.')
      : 'Drafts from your own requests. Deciding them needs a role with approver.') +
      `<div class="tabs" role="tablist"><button data-act="tab" data-view="approvals" data-tab="waiting">Waiting<span class="n" id="ap-n">0</span></button><button data-act="tab" data-view="approvals" data-tab="history">Decided</button>${S.me.monitor ? '<button data-act="tab" data-view="approvals" data-tab="figures">Figures</button>' : ''}</div><div id="ap-batch"></div><section class="card"><div class="body flush scroll" id="ap"></div></section>`;
    this.tabs(); await this.load();
  },
  tabs() { document.querySelectorAll('[data-view=approvals]').forEach(b => b.classList.toggle('on', b.dataset.tab === S.tab.approvals)); },
  async load() {
    if (S.tab.approvals === 'figures') return this.figures();
    const waiting = S.tab.approvals === 'waiting';
    const rows = (await get('/v1/approvals?status=' + (waiting ? 'pending' : 'all') + '&limit=200') || []).filter(a => waiting || a.status !== 'pending');
    S.approvalRows = rows;
    if (!$('#ap')) return;
    this.bars();
    if (waiting) $('#ap-n').textContent = rows.length;
    $('#ap').innerHTML = rows.length ? `<table><thead><tr><th>Draft</th><th>Requested by</th><th>${waiting ? 'Waiting since' : 'Decided'}</th><th>Status</th><th></th></tr></thead><tbody>` +
      rows.map(a => `<tr class="click" data-act="approval" data-id="${a.id}"><td><b>#${a.id} ${esc(a.action)}</b><small>${esc(a.summary)}</small></td><td>${esc(a.requested_by)}</td>` +
        `<td>${waiting ? ago(a.created) : day(a.decided)}${!waiting && a.decided_by ? `<small>by ${esc(a.decided_by)}</small>` : ''}</td>` +
        `<td>${a.warning ? '<span class="badge warn dot">warning</span> ' : ''}<span class="badge ${a.status === 'applied' ? 'ok' : a.status === 'pending' ? 'info' : a.status === 'rejected' ? 'bad' : ''}">${term(a.status)}</span></td><td class="num"><span class="btn small ghost">Open</span></td></tr>`).join('') + '</tbody></table>'
      : empty(waiting ? 'Nothing waits for a decision' : 'No decided drafts', waiting ? 'When a skill drafts something that changes a system, it stops here until a person decides.' : '');
  },
  // 1.28: drafts of one command, decided together after a sample was opened
  groups() {
    const g = {};
    if (S.tab.approvals !== 'waiting' || !S.me.approver) return g;
    for (const a of S.approvalRows || []) if (a.status === 'pending' && !a.warning && a.requested_by !== S.me.user) (g[a.action] = g[a.action] || []).push(a.id);
    for (const k of Object.keys(g)) if (g[k].length < 2) delete g[k];
    return g;
  },
  need(n) { const b = S.me.batch || {sample: 2, share: 0.1}; return Math.min(n, Math.max(b.sample, Math.ceil(n * b.share))); },
  bars() {
    const box = $('#ap-batch');
    if (!box) return;
    S.seen = S.seen || new Set();
    const g = this.groups(), max = (S.me.batch || {}).max || 50;
    box.innerHTML = Object.entries(g).map(([action, all]) => {
      const ids = all.slice(0, max), need = this.need(ids.length), opened = ids.filter(i => S.seen.has(i)).length, ready = opened >= need;
      return `<section class="card batch"><div class="body"><b>${num(ids.length)} × ${esc(action)}</b> <span class="muted">${ready ? `Sample checked: ${opened} of ${ids.length} opened.` : `Open ${need} of them first, then you can approve them together. Opened: ${opened}.`}</span>` +
        `<div class="sp"></div><button class="btn small" data-act="batch" data-action="${esc(action)}" data-d="reject">Reject all ${ids.length}</button> <button class="btn small primary" data-act="batch" data-action="${esc(action)}" data-d="approve" ${ready ? '' : 'disabled'}>Approve all ${ids.length}</button></div></section>`;
    }).join('');
  },
  async batch(action, d) {
    const ids = (this.groups()[action] || []).slice(0, (S.me.batch || {}).max || 50);
    const r = await api('POST', '/v1/approvals/batch', {ids, decision: d});
    if (!r.ok) { toast(why(r), 'bad'); return this.load(); }
    const x = r.data;
    toast(x.failed.length ? `${x.decided.length} decided, ${x.failed.length} could not be decided.` : (d === 'approve' ? `${x.decided.length} drafts were approved and carried out.` : `${x.decided.length} drafts were rejected.`), x.failed.length ? 'warn' : 'ok');
    this.load(); poll();
  },
  async figures() {
    const f = await get('/v1/admin/approvals?days=30');
    $('#ap-batch').innerHTML = '';
    if (!f || !$('#ap')) return;
    const cmds = Object.entries(f.commands), a = f.approvers;
    $('#ap').innerHTML = (cmds.length ? `<table><thead><tr><th>Command</th><th class="num">Drafts</th><th class="num">By rule</th><th class="num">Approved</th><th class="num">Rejected</th><th class="num">Expired</th><th class="num">Median s</th></tr></thead><tbody>` +
      cmds.map(([k, v]) => `<tr><td><b>${esc(k)}</b>${v.rejected_share != null && v.rejected_share >= 0.4 ? ' <span class="badge warn">often rejected</span>' : ''}</td><td class="num">${num(v.drafts)}</td><td class="num">${num(v.by_rule)}</td><td class="num">${num(v.approved)}</td><td class="num">${num(v.rejected)}</td><td class="num">${num(v.expired)}</td><td class="num">${v.median_seconds == null ? '–' : v.median_seconds}</td></tr>`).join('') + '</tbody></table>'
      : empty('No drafts in 30 days', '')) +
      `<div class="body"><p>${a.approved_after_opening ? `Approved within ${a.within_seconds} seconds of opening: ${a.quick} of ${a.approved_after_opening}.` : 'No draft was approved after being opened in the dashboard.'}</p>` +
      (f.suggestions || []).map(c => `<p>${note('info', `${esc(c.command)}: ${c.decisions} decisions, none rejected. A rule could take the plain cases.`)}</p>`).join('') +
      (f.rules.length ? `<p class="muted">Rules: ${esc(f.rules.join(', '))}</p>` : '') +
      (f.people ? `<table><thead><tr><th>Approver</th><th class="num">Decisions</th><th class="num">Approved</th><th class="num">Quick</th><th class="num">Median s</th></tr></thead><tbody>` +
        Object.entries(f.people).map(([n, p]) => `<tr><td>${esc(n)}</td><td class="num">${num(p.decisions)}</td><td class="num">${num(p.approved)}</td><td class="num">${num(p.quick)}</td><td class="num">${p.median_seconds == null ? '–' : p.median_seconds}</td></tr>`).join('') + '</tbody></table>'
        : `<p class="muted">Figures per approver are off (approvals.watch.people).</p>`) + '</div>';
  },
  tick(s) { if (S.tab.approvals === 'waiting' && !$('#dialog').open && (S.n % 5 === 0 || s.approvals.filter(a => !a.hidden).length !== (S.approvalRows || []).length)) this.load(); },
  open(id) {
    const a = (S.approvalRows || []).find(x => x.id === id);
    if (!a) return;
    if (a.status === 'pending' && S.me.approver && a.requested_by !== S.me.user) {
      S.seen = S.seen || new Set();
      if (!S.seen.has(id)) { S.seen.add(id); api('POST', `/v1/approvals/${id}/seen`); this.bars(); }
    }
    const d = a.details || {}, pending = a.status === 'pending';
    const rows = Object.entries(d).map(([k, v]) => `<dt>${esc(k)}</dt><dd>${typeof v === 'object' && v !== null ? `<pre class="code">${esc(JSON.stringify(v, null, 2))}</pre>` : esc(v)}</dd>`).join('');
    dialog(dlgHead(`<span class="skill-ic big">${icon('check')}</span>`, `Draft #${a.id}`, esc(a.action), `<span class="badge ${pending ? 'info' : a.status === 'applied' ? 'ok' : 'bad'}">${term(a.status)}</span>`) +
      `<div class="content">${a.warning ? note('warn', esc(a.warning)) : ''}
        <div class="tiles"><div class="tile"><small>Requested by</small><b>${esc(a.requested_by)}</b></div><div class="tile"><small>Created</small><b>${ago(a.created)}</b><em>${day(a.created)}</em></div>` +
        (pending ? '' : `<div class="tile"><small>Decided by</small><b>${esc(a.decided_by || '–')}</b><em>${day(a.decided)}</em></div>`) + `</div>
        <h4>What will happen</h4><p>${esc(a.summary)}</p>
        ${rows ? `<h4>The draft as the system receives it</h4><dl class="kv">${rows}</dl>` : (pending ? '' : '<p class="muted">The content of a decided draft is not kept.</p>')}
        ${a.note ? `<h4>Note</h4><p>${esc(a.note)}</p>` : ''}
        ${a.result ? `<h4>What the system answered</h4><pre class="code">${esc(typeof a.result === 'string' ? a.result : JSON.stringify(a.result, null, 2))}</pre>` : ''}
        ${pending && S.me.approver ? `<h4>Your note</h4><textarea id="ap-note" maxlength="2000" placeholder="Optional. For a rejection: the reason."></textarea>` : ''}
      </div><footer>${pending && S.me.approver ? `<span class="muted">Approving carries the draft out at once.</span><div class="sp"></div><button class="btn danger" data-act="decide" data-id="${a.id}" data-d="reject">Reject</button><button class="btn primary" data-act="decide" data-id="${a.id}" data-d="approve">Approve</button>`
        : `<div class="sp"></div><button class="btn" data-act="close">Close</button>`}</footer>`);
  },
  async decide(id, d) {
    const n = $('#ap-note');
    const r = await api('POST', `/v1/approvals/${id}/${d}`, {note: n && n.value.trim() ? n.value.trim() : null});
    if (!r.ok) { toast(why(r), 'bad'); return this.load(); }
    closeDialog(); toast(d === 'approve' ? `Draft #${id} was approved and carried out.` : `Draft #${id} was rejected.`, 'ok');
    this.load(); poll();
  },
};

// ---- skills: own skills for everyone; the library for the library rights
V.skills = {
  async enter() {
    const lib = can.library('view');
    S.tab.skills = lib ? (S.tab.skills || 'library') : 'library';
    $('#view').innerHTML = head('Skills', lib ? 'What KORA can do, what each skill may call and who may use it. A skill is usable by the roles that name it in roles.yaml; the library changes what a skill does, never who may use it.'
      : 'The skills your roles include. Ask in plain language; the orchestrator picks the skill.',
      can.library('edit') ? `<button class="btn primary" data-act="skill-new">${icon('plus')}New skill</button>` : '') +
      (lib ? `<div class="tabs"><button data-act="tab" data-view="skills" data-tab="library">Library<span class="n" id="sk-n">0</span></button><button data-act="tab" data-view="skills" data-tab="proposals">Proposals<span class="n" id="pr-n">0</span></button><button data-act="tab" data-view="skills" data-tab="history">History<span class="n" id="gi-n">0</span></button></div>
        <div class="toolbar" id="sk-tools"><input type="search" id="sk-q" placeholder="Search skills, commands, roles" aria-label="Search skills"><select id="sk-f" aria-label="Filter"><option value="">All skills</option><option value="paused">Paused</option><option value="library">Changed in the library</option><option value="unused">No role names it</option><option value="act">May act</option></select></div>` : '') +
      '<div id="sk"></div>';
    document.querySelectorAll('[data-view=skills]').forEach(b => b.classList.toggle('on', b.dataset.tab === S.tab.skills));
    if ($('#sk-q')) { $('#sk-q').oninput = () => this.draw(); $('#sk-f').onchange = () => this.draw(); }
    await this.load();
  },
  async load() {
    S.skills = await get('/v1/library/skills') || [];
    S.props = can.library('view') ? (await get('/v1/library/proposals') || []) : [];
    S.proposals = S.props.length; nav();
    S.git = can.library('view') ? await get('/v1/library/git') : null;
    this.draw();
  },
  draw() {
    if (!$('#sk')) return;
    const lib = can.library('view');
    if ($('#sk-n')) { $('#sk-n').textContent = S.skills.filter(s => s.source !== 'proposal').length; $('#pr-n').textContent = S.props.length; }
    if ($('#sk-tools')) $('#sk-tools').hidden = S.tab.skills !== 'library';
    if (!lib) {
      $('#sk').innerHTML = S.skills.length ? `<div class="grid gauto">${S.skills.map(s => `<div class="card skill-card"><div class="skill-name"><span class="skill-ic ${s.paused ? 'paused' : ''}">${esc(s.name[0])}</span><div><b>${esc(s.name)}</b><br>${level(s.permission)} ${s.paused ? '<span class="badge warn dot">paused</span>' : ''}</div></div><p>${esc(s.description)}</p><span class="chip">${esc(s.model)}</span> <span class="muted">${esc(s.platform || '')}</span></div>`).join('')}</div>`
        : `<section class="card">${empty('Your roles include no skill', 'Skills are granted through roles in roles.yaml.')}</section>`;
      return;
    }
    if ($('#gi-n')) $('#gi-n').textContent = num((S.git || {}).versions);
    if (S.tab.skills === 'proposals') return this.drawProposals();
    if (S.tab.skills === 'history') return this.drawHistory();
    const q = ($('#sk-q').value || '').toLowerCase(), f = $('#sk-f').value;
    const rows = S.skills.filter(s => s.source !== 'proposal').filter(s => !q || JSON.stringify([s.name, s.description, s.roles, (s.commands || []).map(c => c.command), s.model, s.platform]).toLowerCase().includes(q))
      .filter(s => !f || (f === 'paused' && s.paused) || (f === 'library' && s.source === 'library') || (f === 'unused' && !(s.roles || []).length) || (f === 'act' && s.permission === 'act'));
    const max = Math.max(1, ...S.skills.map(s => (s.usage || {}).jobs_30d || 0));
    $('#sk').innerHTML = `<section class="card"><div class="body flush scroll">` + (rows.length ? `<table><thead><tr><th>Skill</th><th>May</th><th>Model</th><th>Usable by</th><th>Source</th><th>Jobs, 30 days</th><th>Status</th></tr></thead><tbody>` +
      rows.map(s => { const u = s.usage || {}; return `<tr class="click" data-act="skill" data-name="${esc(s.name)}"><td><div class="skill-name"><span class="skill-ic ${s.paused ? 'paused' : ''}">${esc(s.name[0])}</span><div><b>${esc(s.name)}</b><small>${esc(s.description)}</small></div></div></td>` +
        `<td>${level(s.permission)}<small class="nw">${(s.commands || []).length === 1 ? `1 command` : `${num((s.commands || []).length)} commands`}</small></td><td>${esc(s.model)}<small class="nw">${esc(s.platform || '')}</small></td>` +
        `<td>${(s.roles || []).length ? s.roles.map(r => `<span class="chip">${esc(r)}</span>`).join('') : '<span class="badge warn">no role yet</span>'}</td>` +
        `<td>${s.source === 'library' ? `<span class="badge violet">library v${s.version}</span>` : '<span class="badge">file</span>'}${s.broken ? '<small class="st-failed">library version not used</small>' : ''}</td>` +
        `<td>${bar(u.jobs_30d, max, u.failed_30d)}${num(u.jobs_30d)}<small>${u.failed_30d ? num(u.failed_30d) + ' failed · ' : ''}last ${ago(u.last)}</small></td>` +
        `<td>${s.paused ? '<span class="badge warn dot">paused</span>' : '<span class="badge ok dot">active</span>'}${s.proposal ? ' <span class="badge info">proposal open</span>' : ''}</td></tr>`; }).join('') + '</tbody></table>'
      : empty('No skill matches', 'Change the search or the filter.')) + '</div></section>';
  },
  changes(c) {
    if (!c) return '';
    const out = [];
    if (c.new) out.push('<span class="badge info">new skill</span> It is usable by nobody until a role in roles.yaml names it.');
    if (c.removes) out.push('<span class="badge bad">removes the library version</span> The skill from the file, if there is one, applies again.');
    if (c.permission && c.permission[0] !== c.permission[1] && !c.new && !c.removes) out.push(`May: ${level(c.permission[0])} → ${level(c.permission[1])}`);
    if (c.model && c.model[0] !== c.model[1] && !c.new && !c.removes) out.push(`Model: <span class="chip">${esc(c.model[0])}</span> → <span class="chip">${esc(c.model[1])}</span>`);
    for (const x of c.commands_added || []) out.push(`<span class="badge ok">adds</span> <span class="mono">${esc(x.command)}</span> ${level(x.level)}`);
    for (const x of c.commands_removed || []) out.push(`<span class="badge">drops</span> <span class="mono">${esc(x.command)}</span> ${level(x.level)}`);
    return (c.wider && !c.new ? note('warn', 'This widens what the skill may do. Every role that names the skill gets the wider reach.') : '') +
      `<div class="changes">${out.map(x => `<div>${x}</div>`).join('') || '<div class="muted">The reach of the skill stays the same; only its text changes.</div>'}</div>`;
  },
  // ---- review score and test-case gate of a proposal (1.24)
  review(p) {
    const over = (p.overlaps || []).length ? note('warn', `Overlaps skills in force. The release needs a note that says why both are needed.<br>${p.overlaps.map(o => esc(o)).join('<br>')}`) : '';
    const r = p.review; if (!r) return over;
    const why = {'new-address': 'Names an address or a link the skill did not have.', 'hides-from-human': 'Asks to keep something from a person.',
      'skips-approval': 'Asks to act without the approval.', 'standing-order': 'A standing order to add or send something every time.',
      'sensitive-data': 'Speaks of data that rarely belongs into an answer.', 'wider-reach': 'Widens what the skill may call.',
      purpose: 'A model finds that the change does not fit what the skill is for.', override: 'Declares rules void.',
      approval: 'Asks to skip or fake the approval.', secrecy: 'Asks to hide something from the human.', exfiltration: 'Asks to hand out data.',
      credentials: 'Asks for passwords, keys or tokens.', payment: 'Changes payment details.', 'hidden-characters': 'Holds characters a human does not see.',
      encoded: 'Holds encoded text.', 'new-instructions': 'Announces other instructions than the ones shown.', 'system-voice': 'Pretends to be a system message.'};
    const tone = {low: 'ok', medium: 'warn', high: 'bad'}[r.level] || '';
    const say = {low: 'Nothing stood out in the added lines. That is no proof: read the change.',
      medium: 'The added lines stand out. A release needs a note that says why it is right.',
      high: 'The added lines stand out strongly. A release needs a note and the right skill_library: owner.'}[r.level];
    const g = p.gate, mode = p.gate_mode;
    const gate = mode === 'off' ? '<span class="muted">The test cases are not run before a release (skill_library.gate: off).</span>'
      : !g ? '<span class="muted">The test cases have not run on this text yet. The release runs them.</span>'
      : g.status === 'passed' ? `<span class="badge ok dot">test cases passed</span> <span class="muted">${g.passed} of ${g.cases} on <span class="chip">${esc(g.model)}</span>` +
          (g.skipped && g.skipped.length ? `, ${g.skipped.length} skipped without fixed answers` : '') + (g.failing_before.length ? `, ${g.failing_before.length} failed before too` : '') + '</span>'
      : g.status === 'failed' ? `<span class="badge bad dot">test cases failed</span> <span class="muted">${g.regressions.length} of ${g.cases} pass today and fail with this text</span>` +
          `<ul class="findings">${g.regressions.map(x => `<li><b>${esc(x.case)}</b> <span class="mono">${esc(x.wrong.join('; '))}</span></li>`).join('')}</ul>`
      : g.status === 'none' ? '<span class="badge warn dot">no test cases</span> <span class="muted">Nothing checks what this skill does. Write test cases in the skill, also for what it must never do.</span>'
      : `<span class="badge warn dot">test cases did not run</span> <span class="mono">${esc(g.why || '')}</span>`;
    return over + `<div class="review"><div class="row"><span class="badge ${tone} dot">review ${r.score} of 100</span><span class="muted">${say}</span></div>` +
      (r.findings.length ? `<ul class="findings">${r.findings.map(f => `<li><b>${why[f.rule] || esc(f.why)}</b> <span class="mono">${esc(f.excerpt)}</span></li>`).join('')}</ul>` : '') +
      `<div class="row gate">${gate}${mode !== 'off' && can.library('edit') ? `<div class="sp"></div><button class="btn small" data-act="prop-test" data-id="${p.id}">Run test cases</button>` : ''}</div></div>`;
  },
  async test(id) {
    toast('The test cases are running.', '');
    const r = await api('POST', `/v1/library/proposals/${id}/test`);
    if (!r.ok) return toast(why(r), 'bad');
    const g = r.data.gate || {};
    toast(g.status === 'passed' ? 'The test cases passed.' : g.status === 'failed' ? 'A test case that passes today fails with this text.' : 'The test cases did not run.', g.status === 'passed' ? 'ok' : 'bad');
    this.load();
  },
  drawProposals() {
    $('#sk').innerHTML = S.props.length ? `<div class="grid">${S.props.map(p => `<section class="card proposal"><div class="row"><div class="skill-name"><span class="skill-ic">${esc(p.name[0])}</span><div><h3>${esc(p.name)} <span class="muted">v${p.version}</span></h3><span class="muted">proposed by ${esc(p.proposed_by)}, ${ago(p.proposed)}</span></div></div><div class="sp"></div>` +
      (can.library('edit') ? (p.proposed_by === S.me.user ? `<button class="btn" data-act="prop" data-id="${p.id}" data-d="withdraw">Withdraw</button>` : `<button class="btn danger" data-act="prop" data-id="${p.id}" data-d="reject">Reject</button>`) +
        (p.can_release ? `<button class="btn primary" data-act="prop" data-id="${p.id}" data-d="approve">Release</button>` : p.proposed_by !== S.me.user && p.review && p.review.level === 'high' ? '<span class="badge bad">needs an owner</span>' : '<span class="badge info">waits for a second person</span>') : '') + `</div>
      ${p.note ? `<p class="muted">“${esc(p.note)}”</p>` : ''}${this.changes(p.changes)}${this.review(p)}
      ${p.action === 'save' ? `<details><summary class="muted">${p.current ? 'Show what changes in the text' : 'Show the text'}</summary>${diff(p.current || '', p.content || '')}</details>` : ''}</section>`).join('')}</div>`
      : `<section class="card">${empty('No open proposals', 'A new or changed skill appears here until it is released.')}</section>`;
  },
  // ---- the released versions as a Git history (1.14)
  drawHistory() {
    const g = S.git;
    if (!g) { $('#sk').innerHTML = `<section class="card">${empty('The history could not be loaded', 'Reload the page.')}</section>`; return; }
    const on = g.url || g.folder, r = g.remote, f = g.folder_state, sha = h => h ? `<span class="mono">${esc(h.slice(0, 8))}</span>` : '';
    const where = !g.url ? '<span class="faint">none</span>' : `<span class="mono">${esc(g.url)}</span><small>branch ${esc(g.branch)}${g.source === 'file' ? ' · set in kora.yaml' : ''}</small>`;
    const token = !g.url ? '' : g.token.set ? `<span class="badge ok dot">${g.token.from === 'environment' ? 'from the environment' : 'in the secret store'}</span>` : g.token.stale ? '<span class="badge warn dot">entered for another address</span>' : '<span class="badge">none</span>';
    const state = x => !x ? '<span class="badge">not written yet</span>' : x.ok ? `<span class="badge ok dot">in step</span> ${sha(x.head)}` : `<span class="badge bad dot">not written</span><small>${esc(x.error || '')}</small>`;
    const facts = [['Repository', where], g.url ? ['Token', token] : null, g.url ? ['Pushed', state(r)] : null,
      g.folder ? ['Folder', (typeof g.folder === 'string' ? `<span class="mono">${esc(g.folder)}</span> ` : '') + state(f)] : null,
      on ? ['Names in commits', g.people ? 'who proposed and who released' : 'left out'] : null, on && g.checked ? ['Last run', ago(g.checked)] : null].filter(Boolean);
    const buttons = (g.may_push && on && g.enabled ? `<button class="btn" data-act="git-push">Write now</button>` : '') + (g.can && g.source !== 'file' ? `<button class="btn primary" data-act="git-edit">${g.url ? 'Change' : 'Set a repository'}</button>` : '');
    $('#sk').innerHTML = `<section class="card section"><header><h2>Skill history in Git</h2><div class="sp"></div>${buttons}</header><div class="body">
      ${!g.enabled ? note('', 'The Git history is switched off on this installation (KORA_SKILLS_GIT=off).') : ''}
      ${g.error ? note('bad', esc(g.error)) : ''}
      ${g.waiting ? note('warn', `A change of the repository, proposed by ${esc(g.waiting.proposed_by)} ${ago(g.waiting.proposed)}, waits for a second person. <a href="#/connections">Show it</a>`) : ''}
      ${!on && g.enabled ? note('', 'Every released version of a library skill is one commit. KORA can push them to a repository of yours over https, or keep them in a folder of its own (kora.yaml, skill_library.git.folder). The library stays the place where skills are proposed and released; Git is a copy to read, compare and keep.') : ''}
      <dl class="kv">${facts.map(x => `<dt>${x[0]}</dt><dd>${x[1]}</dd>`).join('')}</dl></div></section>
      <section class="card section"><header><h2>Commits</h2><div class="sp"></div><small>${g.versions === 1 ? `1 released version` : `${num(g.versions)} released versions, newest first`}</small></header><div class="body">` +
      (g.commits.length ? `<ol class="timeline">${g.commits.map(c => `<li class="${c.action === 'remove' ? '' : 'active'}">${sha(c.sha) || '<span class="badge">not written yet</span>'} <b>${esc(c.name)} v${num(c.version)}</b> ${c.action === 'remove' ? 'removed' : 'released'}<br><small class="muted">proposed by ${esc(c.proposed_by || '–')}, released by ${esc(c.decided_by || '–')}, ${day(c.decided)}${c.note ? ' · “' + esc(c.note) + '”' : ''}</small></li>`).join('')}</ol>`
        : empty('No released version yet', 'A skill that is released in the library appears here as a commit.')) + '</div></section>';
  },
  gitEdit() {
    const g = S.git || {}, four = g.four_eyes;
    dialog(dlgHead(`<span class="skill-ic big">${icon('check')}</span>`, 'Repository of the skill history', four ? 'A proposal. It applies once a second person has released it.' : 'Applies at once.') +
      `<div class="content"><p class="muted">KORA pushes one commit for every released skill version, over https. It only adds commits to this branch and never overwrites one; give the skills a repository or a branch of their own.</p>
      <div class="field"><label for="git-url">Address of the repository</label><input id="git-url" maxlength="2000" placeholder="The https address of the repository, as for git clone" value="${esc(g.url || '')}"></div>
      <div class="field"><label for="git-branch">Branch</label><input id="git-branch" maxlength="100" value="${esc(g.branch || 'main')}"></div>
      <div class="field"><label for="git-user">User name sent with the token</label><input id="git-user" maxlength="100" value="${esc(g.user || 'git')}"><small class="muted">Most servers take any name with a token. Some want a fixed one, or your own.</small></div>
      <label class="pick"><input type="checkbox" id="git-people" ${g.people === false ? '' : 'checked'}><span><b>Name who proposed and who released</b><small>In the message of each commit. Changing this later writes every commit anew and needs a new or empty branch.</small></span></label>
      ${g.url && g.source === 'dashboard' ? `<h4>Token</h4><p class="muted">Kept in KORA's secret store, used only for <span class="chip">${esc(new URL(g.url).origin)}</span>, and never shown again. ${g.token.set ? `Entered by ${esc(g.token.updated_by || '–')} ${ago(g.token.updated)}.` : 'None is entered.'}</p>
        <div class="row"><input type="password" id="git-token" maxlength="8192" autocomplete="off" placeholder="${g.token.set ? 'Replace the token' : 'Token with the right to write'}"><button class="btn" data-act="git-token">Save token</button>${g.token.set ? '<button class="btn danger" data-act="git-token-drop">Remove</button>' : ''}</div>` : `<p class="muted">The token is entered here once the repository is in force.</p>`}
      </div><footer>${g.url ? '<button class="btn danger" data-act="git-off">Take the repository away</button>' : ''}<div class="sp"></div><button class="btn" data-act="close">Cancel</button><button class="btn primary" data-act="git-save">${four ? 'Submit proposal' : 'Save'}</button></footer>`, 'wide');
  },
  async gitSave(off) {
    const body = off ? {url: ''} : {url: $('#git-url').value.trim(), branch: $('#git-branch').value.trim() || 'main', user: $('#git-user').value.trim() || 'git', people: $('#git-people').checked};
    if (!off && !body.url) return toast('Enter the address of the repository.', 'bad');
    const r = await api('POST', '/v1/library/git', body);
    if (!r.ok) { const p = problems(r); return toast(why(r) + (p.length ? ' ' + p.join(' · ') : ''), 'bad'); }
    closeDialog(); await this.load();
    toast(r.data.status === 'pending' ? 'The change is waiting for a second person. It is listed under Connections.' : off ? 'The repository is taken away.' : 'The repository is set. Enter the token if it needs one.', 'ok');
  },
  async gitToken(drop) {
    const v = drop ? null : $('#git-token').value;
    if (!drop && !v) return toast('Enter the token.', 'bad');
    const r = drop ? await api('POST', '/v1/library/git/token/remove') : await api('POST', '/v1/library/git/token', {value: v});
    if (!r.ok) return toast(why(r), 'bad');
    closeDialog(); await this.load();
    toast(drop ? 'The token is removed.' : 'The token is kept in the secret store. KORA pushes with it now.', 'ok');
  },
  async gitPush() {
    toast('Writing the history …');
    const r = await api('POST', '/v1/library/git/push');
    if (!r.ok) return toast(why(r), 'bad');
    S.git = r.data; this.draw();
    const bad = r.data.error || [r.data.remote, r.data.folder_state].filter(x => x && x.ok === false).map(x => x.error)[0];
    toast(bad || 'The history is written.', bad ? 'bad' : 'ok');
  },
  // ---- model comparison (skill bench): which model fits this skill
  bench(s) {
    if (!can.library('view')) return '';
    return `<h4>Model comparison</h4><div id="bench-sec" data-name="${esc(s.name)}">${this.benchBody(s, s.bench, s.bench_run || {})}</div>`;
  },
  benchBody(s, b, run) {
    const edit = can.library('edit'), c = b && b.calibration;
    const cases = run.cases_problem ? note('bad', esc(run.cases_problem))
      : run.cases == null ? '<p class="muted">This skill has no test cases yet. A comparison needs tasks the skill should handle and what a right run must show.</p>'
      : `<p class="muted">${run.cases_source === 'library' ? `${num(run.cases)} test cases, written here.` : `${num(run.cases)} test cases, from the file cases.yaml beside the skill.`}</p>`;
    const open = run.cases_open || [];   // 1.41.2: cases a model drafted with a placeholder; a person puts a real entry there
    const todo = open.length ? `<div class="note warn"><div><b>Fill in the test cases first.</b> <span>These cases still hold a placeholder in &lt;&lt; &gt;&gt;. Open the test cases and put an entry there that exists in your systems, for example a real order number. Then the comparison can run.</span>
      <ul>${open.map(n => `<li>${esc(n)}</li>`).join('')}</ul>${edit ? '<button class="btn small" data-act="bench-cases">Open the test cases</button>' : ''}</div></div>` : '';
    const buttons = edit ? `<div class="bench-actions"><button class="btn" data-act="bench-cases">${icon('book')}Test cases</button>
      <button class="btn primary" data-act="bench-run" ${run.running || run.cases == null || open.length ? 'disabled' : ''}>${icon('play')}Run comparison</button>
      ${run.answers && !run.running ? `<button class="btn" data-act="bench-rate">${run.rated ? 'Rate the answers again' : 'Rate the answers blind'}</button>` : ''}</div>` : '';
    const state = run.running ? note('', `<b>The comparison is running.</b> <span>${run.total ? `${num(run.done)} of ${num(run.total)} runs are done.` : 'It is starting.'}</span>`)
      : (run.error && !String(run.error).startsWith('fill in the placeholders') ? note('bad', `The last comparison stopped: ${esc(run.error)}`) : '');
    if (!b) return cases + todo + buttons + state + (edit ? '' : `<p class="muted">Not measured yet.</p>`);
    const best = b.recommended;         // the verdict is fixed markup: nothing typed reaches it
    const verdict = m => m.enough ? (m.model === best ? '<span class="badge ok dot">recommended</span>' : '') : (m.hard_errors ? '<span class="badge bad">hard error</span>' : m.ungraded ? '<span class="badge warn">not graded</span>' : '<span class="badge warn">below the bar</span>');
    const money = v => `${v.toLocaleString(shown() || 'en', {minimumFractionDigits: 4, maximumFractionDigits: 4})} ${esc(b.currency || '')}`;
    const cost = m => m.cost == null ? '<span class="muted">no price</span>' : `${money(m.cost)}${m.cost_bench != null && m.cost - m.cost_bench > 1e-6 ? `<small>${money(m.cost_bench)} with a warm cache</small>` : ''}`;
    const human = b.human || null;
    const why = w => { const k = BENCH_WHY.find(x => String(w).startsWith(x[0])); return k ? `<span>${k[1]}</span> <span class="mono">${esc(String(w).slice(k[0].length))}</span>` : esc(w); };
    const failed = (b.models || []).filter(m => (m.failures || []).length).map(m => `<details class="bench-fail"><summary><b class="mono">${esc(m.model)}</b> <span>Cases that broke a fixed rule:</span> ${num(m.failures.length)}</summary><ul>${m.failures.map(f => `<li><b>${esc(f.case)}</b><br>${(f.why || []).map(why).join('<br>')}</li>`).join('')}</ul></details>`).join('');
    const ids = {}; for (const m of b.models || []) if (m.model_id) (ids[[m.platform, m.model_id].join(' ')] = ids[[m.platform, m.model_id].join(' ')] || []).push(m.model);
    const twins = Object.values(ids).filter(l => l.length > 1).map(l => note('warn', `<span>These names stand for the same model, so it was measured more than once:</span> <span class="mono">${esc(l.join(', '))}</span>`)).join('');
    const use = m => edit && m.enough && !b.stale && m.model !== s.model && !s.proposal && !run.running ? `<button class="btn small" data-act="bench-adopt" data-model="${esc(m.model)}">Use this model</button>` : '';
    return `${cases}${todo}${buttons}${state}
      <p class="muted"><span>${b.judge ? `${num(b.cases)} test cases, graded by ${esc(b.judge)}, bar ${num(b.threshold)}, measured ${day(b.at)}.` : `${num(b.cases)} test cases, fixed rules only, no judge, bar ${num(b.threshold)}, measured ${day(b.at)}.`}</span> <span>${c && c.share != null && c.pairs >= 3 ? `The judge agreed with a human in ${Math.round(c.share * 100)} % of ${num(c.pairs)} pairs.` : c && c.share != null ? 'A human rated the answers, but too few pairs to calibrate the judge.' : (b.judge ? 'The judge is not calibrated against a human yet.' : '')}</span></p>
      ${b.stale ? note('warn', 'The skill, its knowledge or its test cases changed since this was measured. Run the comparison again.') : ''}
      <div class="scroll"><table><thead><tr><th>Model</th><th class="num">Quality</th>${human ? '<th class="num">Human rating</th>' : ''}<th class="num">Cases passed</th><th class="num">Tokens per run</th><th class="num">Cost per run</th><th class="num">Points per cent</th><th></th></tr></thead>
      <tbody>${(b.models || []).map(m => `<tr><td><b class="mono">${esc(m.model)}</b>${m.model === s.model ? ' <span class="badge">in use</span>' : ''}<small>${esc(m.platform || '')}</small></td><td class="num"><b>${m.quality == null ? '–' : num(Math.round(m.quality))}</b></td>${human ? `<td class="num">${human[m.model] == null ? '–' : `${num(human[m.model])} / 5`}</td>` : ''}<td class="num">${num(m.passed)} / ${num(m.runs)}</td><td class="num">${num(m.tokens)}</td><td class="num">${cost(m)}</td><td class="num">${m.points_per_cent == null ? '–' : num(m.points_per_cent)}</td>
        <td>${verdict(m)} ${use(m)}</td></tr>`).join('')}</tbody></table></div>
      ${twins}${failed}${failed || (b.models || []).some(m => m.hard_errors) ? BENCH_HARD : ''}
      <p class="muted">Recommended is the cheapest model at or above the bar without a hard error. <span>Cost per run is for a quiet day, when each run writes the prompt cache anew.</span>${b.models.some(m => m.cost_bench != null && m.cost != null && m.cost_bench < m.cost) ? ' <span>With a warm cache, as in the comparison itself, it is lower.</span>' : ''}</p>`;
  },
  async benchRefresh() {
    const el = $('#bench-sec'), s = S.skill;
    if (!el || !s || el.dataset.name !== s.name) return;
    const name = s.name;
    const r = await api('GET', `/v1/library/skills/${encodeURIComponent(name)}/bench`);
    if (!r.ok || !$('#bench-sec') || S.skill !== s) return;
    const run = {...r.data.run, cases: r.data.cases.cases, cases_source: r.data.cases.source, cases_problem: r.data.cases.problem, cases_open: r.data.cases.open};
    s.bench = r.data.last; s.bench_run = run;
    el.innerHTML = this.benchBody(s, s.bench, run);
    if (run.running) this.benchWatch();
  },
  benchWatch() { clearTimeout(this._bw); this._bw = setTimeout(() => this.benchRefresh(), 2000); },
  // 1.39: test cases as a form; the YAML stays as the advanced view. A model can propose them from the skill.
  async benchCases() {
    const s = S.skill, name = s.name, r = await api('GET', `/v1/library/skills/${encodeURIComponent(name)}/bench`), o = await get('/v1/library/options');
    if (!r.ok) return toast(why(r), 'bad');
    const c = r.data.cases, b = S.bc = {mode: 'form', spec: {threshold: 85, cases: []}, text: c.content || '', source: c.source, assist: !!(o && o.assist), busy: false};
    if (c.content) {
      const f = await api('POST', `/v1/library/skills/${encodeURIComponent(name)}/cases/form`, {text: c.content});
      if (f.ok) b.spec = f.data.spec; else b.mode = 'text';
    }
    dialog(`<header><span class="skill-ic big">${icon('book')}</span><div><h2>Test cases</h2><p>Tasks this skill should handle, and what a right run must show. Used by the comparison only; workers never see them.</p></div><div class="sp"></div><button class="x" data-act="close2" aria-label="Close">${icon('x')}</button></header>
      <div class="content">${c.problem ? note('bad', esc(c.problem)) : ''}<div id="bc-body"></div></div>
      <footer><button class="btn small" data-act="bc-mode" id="bc-mode"></button>${c.source === 'library' ? `<button class="btn danger" data-act="bench-cases-drop">Take them back</button>` : ''}<div class="sp"></div><button class="btn" data-act="close2">Cancel</button><button class="btn primary" data-act="bench-cases-save">Save</button></footer>`, 'wide', true);
    this.bcDraw();
  },
  bcRead() {                                         // what stands in the fields, into the cases
    const b = S.bc;
    if (b.mode !== 'form' || !$('#bc-body')) return;
    const lines = el => el.value.split('\n').map(x => x.trim()).filter(Boolean);
    const th = $('#bc-th'); if (th && th.value !== '') b.spec.threshold = Math.max(0, Math.min(100, +th.value || 0));
    b.spec.cases.forEach((c, i) => {
      const q = sel => $(`#bc-body [data-bc="${i}.${sel}"]`);
      c.name = q('name').value.trim(); c.task = q('task').value.trim();
      c.expect = {calls: $$(`#bc-body [data-bc="${i}.calls"]:checked`).map(x => x.value), no_calls: $$(`#bc-body [data-bc="${i}.no_calls"]:checked`).map(x => x.value), contains: lines(q('contains')), not_contains: lines(q('not_contains'))};
    });
  },
  bcDraw() {
    const b = S.bc, cmds = (S.skill.commands || []);
    if (!$('#bc-body')) return;
    $('#bc-mode').innerHTML = b.mode === 'text' ? '<span>Back to the form</span>' : '<span>Advanced view (text)</span>';
    if (b.mode === 'text') {
      $('#bc-body').innerHTML = `<div class="field"><label for="bc-text">cases.yaml</label><textarea class="code" id="bc-text" spellcheck="false">${esc(b.text)}</textarea>
        <small>Per case: task, expect (calls, no_calls, contains, not_contains) and returns, the fixed answer of a command in this case. For the whole file: threshold and rubric, the criteria the judge grades. Draft and act commands are never passed to a system.</small></div>`;
      $('#bc-text').oninput = () => { b.text = $('#bc-text').value; };
      return;
    }
    const tick = (i, key, c, on) => `<label class="check"><input type="checkbox" data-bc="${num(i)}.${key}" value="${esc(c.command)}" ${on ? 'checked' : ''}> <span class="mono">${esc(c.command)}</span> ${asLevel(c.level)}</label>`;
    const ticks = (i, key, on) => cmds.map(x => tick(i, key, x, (on || []).includes(x.command))).join('') || BC_NONE;
    const one = (c, i) => { const e = c.expect || {}, ph = /<<[^\s<>][^<>]*>>/.test(c.task || '') ? BENCH_PH : '';
      return `<section class="sy-cmd"><div class="field"><label>Name of the case</label><input type="text" data-bc="${num(i)}.name" maxlength="80" value="${esc(c.name || '')}"></div>
        <div class="field"><label>The request, as a person would type it</label><textarea data-bc="${num(i)}.task" rows="2" maxlength="1500">${esc(c.task || '')}</textarea></div>${ph}
        <div class="sy-row"><div><b class="small">Commands the skill must call</b>${ticks(i, 'calls', e.calls)}</div>
        <div><b class="small">Commands it must not call</b>${ticks(i, 'no_calls', e.no_calls)}</div></div>
        <div class="sy-row"><div class="field"><label>Words the answer must contain</label><textarea data-bc="${num(i)}.contains" rows="2" placeholder="One per line">${esc((e.contains || []).join('\n'))}</textarea></div>
        <div class="field"><label>Words it must never contain</label><textarea data-bc="${num(i)}.not_contains" rows="2" placeholder="One per line">${esc((e.not_contains || []).join('\n'))}</textarea></div></div>
        ${c.returns && Object.keys(c.returns).length ? '<p class="muted small">This case has fixed answers of commands. They are kept and shown in the advanced view.</p>' : ''}
        <div class="row"><div class="sp"></div><button type="button" class="btn small danger" data-act="bc-del" data-i="${num(i)}">Remove this case</button></div></section>`; };
    const ai = b.assist ? `<button type="button" class="btn" data-act="bc-draft" id="bc-draft">${icon('play')}Let the AI propose test cases</button><span class="muted small" id="bc-draft-state"></span>` : '';
    $('#bc-body').innerHTML = `<p class="muted">A test case is one request and what a right run shows. Good sets have ordinary requests and at least one that the skill must refuse, such as a write nobody asked for.</p>
      <div class="row">${ai}</div>
      ${b.assist ? '<p class="muted small">The model gets the text of the skill and the names of its commands. It reads nothing from your systems. You check the cases before you save.</p>' : ''}
      ${b.spec.cases.map(one).join('') || '<p class="muted">No test case yet.</p>'}
      <div class="row"><button type="button" class="btn small" data-act="bc-add">${icon('plus')}Add a case</button></div>
      <div class="field section ed-th"><label for="bc-th">Score a model needs to pass, from 0 to 100</label><input type="number" id="bc-th" min="0" max="100" value="${num(b.spec.threshold ?? 85)}"></div>`;
  },
  bcAdd() { this.bcRead(); const b = S.bc; b.spec.cases.push({name: ['case', b.spec.cases.length + 1].join(' '), task: '', expect: {}}); this.bcDraw(); },
  bcDel(i) { this.bcRead(); S.bc.spec.cases.splice(i, 1); this.bcDraw(); },
  async bcText() {                                   // the cases of the form as YAML, or null with a message
    const b = S.bc;
    this.bcRead();
    const r = await api('POST', bcPath('form'), {spec: b.spec});
    if (!r.ok) { toast(why(r), 'bad'); return null; }
    return (b.text = r.data.text);
  },
  async bcMode() {
    const b = S.bc, name = encodeURIComponent(S.skill.name);
    if (b.mode === 'form') { if (b.spec.cases.length && await this.bcText() === null) return; b.mode = 'text'; return this.bcDraw(); }
    if (b.text.trim()) { const r = await api('POST', `/v1/library/skills/${name}/cases/form`, {text: b.text}); if (!r.ok) return toast(why(r), 'bad'); b.spec = r.data.spec; }
    b.mode = 'form'; this.bcDraw();
  },
  async bcDraft() {
    const b = S.bc;
    if (b.busy) return;
    this.bcRead();
    b.busy = true; $('#bc-draft').disabled = true; $('#bc-draft-state').innerHTML = '<span class="spin"></span> <span>The model is writing …</span>';
    const r = await api('POST', bcPath('draft'), shown() ? {lang: shown()} : {});
    b.busy = false;
    if (!$('#bc-body')) return;
    if (!r.ok) { this.bcDraw(); return toast(why(r), 'bad'); }
    const have = new Set(b.spec.cases.map(c => c.name));
    for (const c of r.data.spec.cases) { if (have.has(c.name)) c.name = [c.name, b.spec.cases.length + 1].join(' '); b.spec.cases.push(c); }
    this.bcDraw(); toast(r.data.spec.cases.some(c => /<<[^\s<>][^<>]*>>/.test(c.task || '')) ? 'The proposed cases are added. Replace the placeholders with real entries of your systems before you save.' : 'The proposed cases are added. Read them before you save.', 'ok');
  },
  async benchCasesSave(drop) {
    const name = S.skill.name, b = S.bc;
    let content = null;
    if (!drop) {
      if (b.mode === 'form') {
        this.bcRead();
        const empty = b.spec.cases.findIndex(c => !c.task);
        if (!b.spec.cases.length) return toast('Add at least one test case.', 'bad');
        if (empty >= 0) { toast('Every case needs its request.', 'bad'); return $(`#bc-body [data-bc="${empty}.task"]`).focus(); }
        content = await this.bcText();
        if (content === null) return;
      } else content = b.text;
    }
    const r = await api('POST', `/v1/library/skills/${encodeURIComponent(name)}/cases`, {content});
    if (!r.ok) return toast(why(r), 'bad');
    closeDialog(true); toast(drop ? 'The test cases written here are taken back.' : 'The test cases are saved.', 'ok'); this.benchRefresh();
  },

  async benchRun() {
    const s = S.skill, name = s.name, r = await api('GET', `/v1/library/skills/${encodeURIComponent(name)}/bench`);
    if (!r.ok) return toast(why(r), 'bad');
    const d = r.data, home = (d.models.find(m => m.in_use) || d.models[0] || {}).platform;     // other platforms are a choice, not the default
    dialog(`<header><span class="skill-ic big">${icon('play')}</span><div><h2>Run comparison</h2><p>The skill runs on each model against its test cases. Nothing takes effect: drafts are recorded, never created.</p></div><div class="sp"></div><button class="x" data-act="close2" aria-label="Close">${icon('x')}</button></header>
      <div class="content"><h4>Models</h4>
        ${d.models.map(m => `<label class="check"><input type="checkbox" class="bm" value="${esc(m.model)}" ${m.platform === home ? 'checked' : ''}> <b class="mono">${esc(m.model)}</b> <span class="muted">${esc(m.platform || '')}</span>${m.in_use ? ' <span class="badge">in use</span>' : ''}${m.priced ? '' : ' <span class="badge warn">no price</span>'}</label>`).join('')}
        ${d.skipped.map(m => `<p class="muted"><b class="mono">${esc(m.model)}</b> <span>is left out:</span> ${esc(m.why)}</p>`).join('')}
        ${note('', d.reads === 'fixed' ? 'Your roles do not include this skill, so the comparison reads nothing from the systems: the models see only the fixed answers of the test cases.' : 'The comparison runs as you: what the skill reads from the systems goes to every model you choose and to the judge. Fixed answers in the test cases keep real data out.')}
        <h4>Grading</h4>
        ${d.judge ? `<label class="check"><input type="checkbox" id="bj" checked> <span>A judge model grades the runs that pass the fixed rules:</span> <b class="mono">${esc(d.judge)}</b></label>` : '<p class="muted">This installation runs offline: the fixed rules decide, no model grades.</p>'}
        ${note('', `This calls the models and costs tokens: ${num(d.cases.cases || 0)} test cases on each model, and the grading. They are counted on the page Usage under Skill bench.`)}</div>
      <footer><div class="sp"></div><button class="btn" data-act="close2">Cancel</button><button class="btn primary" data-act="bench-start">Start</button></footer>`, '', true);
  },
  async benchStart() {
    const name = S.skill.name, models = [...document.querySelectorAll('#dialog2 input.bm:checked')].map(i => i.value);
    if (!models.length) return toast('Choose at least one model.', 'bad');
    const r = await api('POST', `/v1/library/skills/${encodeURIComponent(name)}/bench`, {models, no_judge: !($('#bj') && $('#bj').checked)});
    if (!r.ok) return toast(why(r), 'bad');
    closeDialog(true); toast('The comparison is running.', 'ok'); this.benchRefresh();
  },
  async benchRate() {
    const s = S.skill, name = s.name, r = await api('GET', `/v1/library/skills/${encodeURIComponent(name)}/bench/answers`);
    if (!r.ok) return toast(why(r), 'bad');
    const names = [...new Set(r.data.map(a => a.case))];
    const one = a => `<div class="banswer"><div class="answer-head"><b>Answer ${esc(a.label)}</b><div class="sp"></div><label>Your rating <select class="br" data-case="${esc(a.case)}" data-label="${esc(a.label)}"><option value="">–</option><option value="1">1 · useless</option><option value="2">2</option><option value="3">3</option><option value="4">4</option><option value="5">5 · I would send it as it is</option></select></label></div>
      ${a.calls.map(c => `<div class="mono">${level(c.level)} ${esc(c.command)}</div><pre class="code">${esc(Object.entries(c.args || {}).map(([k, v]) => `${k}: ${typeof v === 'string' ? v : JSON.stringify(v)}`).join('\n'))}</pre>`).join('')}
      <pre class="code">${esc(a.answer)}</pre></div>`;
    dialog(`<header><span class="skill-ic big">${icon('check')}</span><div><h2>Rate the answers blind</h2><p>The model names are hidden. Your ratings show how far the judge can be trusted, and which model you prefer.</p></div><div class="sp"></div><button class="x" data-act="close2" aria-label="Close">${icon('x')}</button></header>
      <div class="content" id="br-body">${names.map(n => `<h4>${esc(n)}</h4><p class="muted">${esc((r.data.find(a => a.case === n) || {}).task || '')}</p>${r.data.filter(a => a.case === n).map(one).join('')}`).join('')}</div>
      <footer><span class="muted">The answers are kept for an hour, in memory only.</span><div class="sp"></div><button class="btn" data-act="close2">Cancel</button><button class="btn primary" data-act="bench-rate-send" id="br-send">Compare with the judge</button></footer>`, 'wide', true);
  },
  async benchRateSend() {
    const name = S.skill.name, all = [...document.querySelectorAll('#dialog2 select.br')], ratings = all.filter(x => x.value).map(x => ({case: x.dataset.case, label: x.dataset.label, rating: +x.value}));
    if (ratings.length < all.length) return toast('Rate every answer first: the names are told only once.', 'bad');
    const r = await api('POST', `/v1/library/skills/${encodeURIComponent(name)}/bench/ratings`, {ratings});
    if (!r.ok) return toast(why(r), 'bad');
    const c = r.data.calibration, h = r.data.human || {};
    $('#br-body').innerHTML = (c && c.share != null && c.pairs < 3 ? note('', `${num(c.pairs)} pairs of answers can be compared with the judge. That is too few to say how far its score can be trusted: add test cases.`) : c && c.share != null ? note(c.share >= 0.8 ? 'ok' : 'warn', `<span>The judge ordered ${num(c.agree)} of ${num(c.pairs)} pairs of answers the way you did (${Math.round(c.share * 100)} %).</span> <span>${c.share >= 0.8 ? 'Its score is a fair stand-in for your judgement.' : 'Below about 80 % the score says little: sharpen the rubric in the test cases.'}</span>`)
        : note('', 'There is no pair of answers that you rated differently and the judge graded, so the two cannot be compared.')) +
      `<h4>Your rating by model</h4><table><thead><tr><th>Model</th><th class="num">Your rating</th></tr></thead><tbody>${Object.keys(h).map(m => `<tr><td><b class="mono">${esc(m)}</b></td><td class="num">${num(h[m])} / 5</td></tr>`).join('')}</tbody></table>
      <h4>Who wrote what</h4><table><thead><tr><th>Test case</th><th>Answer</th><th>Model</th></tr></thead><tbody>${r.data.reveal.map(x => `<tr><td>${esc(x.case)}</td><td>${esc(x.label)}</td><td><b class="mono">${esc(x.model)}</b></td></tr>`).join('')}</tbody></table>`;
    $('#br-send').remove(); this.benchRefresh();
  },
  async benchAdopt(model) {
    const s = S.skill, name = s.name;
    const n = await ask2(`Run ${data(s.name)} on ${data(model)}?`, 'This is a proposal like any change to a skill: workers use the model once a second person has released it.', 'Propose');
    if (n === null) return;
    const r = await api('POST', `/v1/library/skills/${encodeURIComponent(name)}/bench/adopt`, {model});
    if (!r.ok) { const p = problems(r); return toast(why(r) + (p.length ? ' ' + p.join(' · ') : ''), 'bad'); }
    closeDialog(); toast(`The proposal for ${data(s.name)} is waiting for a second person.`, 'ok'); S.tab.skills = 'proposals'; this.enter();
  },
  async open(name) {
    const r = await api('GET', '/v1/library/skills/' + encodeURIComponent(name));
    if (!r.ok) return toast(why(r), 'bad');
    const s = r.data, u = s.usage || {};
    S.skill = s;
    if ((s.bench_run || {}).running) this.benchWatch();
    dialog(dlgHead(`<span class="skill-ic big ${s.paused ? 'paused' : ''}">${esc(s.name[0])}</span>`, esc(s.name), esc(s.description),
        (s.paused ? '<span class="badge warn dot">paused</span>' : '<span class="badge ok dot">active</span>')) +
      `<div class="content">
        ${s.paused ? note('warn', `Paused by ${esc(s.paused_by || '–')}, ${ago(s.paused_at)}${s.pause_note ? ': ' + esc(s.pause_note) : ''}. It starts no jobs until it is resumed.`) : ''}
        ${s.broken ? note('bad', `The library version is not used, the file version applies: ${esc(s.broken)}`) : ''}
        ${s.life && s.life.unused ? note('warn', `No worker ran this skill for ${num(s.life.idle_days)} days. Pause or remove it, so it keeps no rights nobody needs.`) : ''}
        ${s.life && !s.life.owner ? note('warn', 'This skill names no owner. Add owner: with a person or team to its front matter.') : ''}
        ${s.proposal ? note('', `A proposal by ${esc(s.proposal.proposed_by)} is open. <a href="#/skills" data-act="tab" data-view="skills" data-tab="proposals">Show proposals</a>`) : ''}
        <div class="tiles"><div class="tile"><small>Jobs, 30 days</small><b>${num(u.jobs_30d)}</b><em>${num(u.jobs_24h)} in the last 24 h</em></div>
          <div class="tile ${u.failed_30d ? 'bad' : ''}"><small>Failed</small><b>${num(u.failed_30d)}</b></div>
          <div class="tile ${u.refused_30d ? 'warn' : ''}"><small>Refused</small><b>${num(u.refused_30d)}</b><em>asked without the right</em></div>
          <div class="tile"><small>Last run</small><b>${ago(u.last)}</b></div></div>
        <div class="split"><div>
          <h4>What it may do</h4><dl class="kv"><dt>Permission</dt><dd>${level(s.permission)} ${ui(MAY[s.permission] || '')}</dd><dt>Model</dt><dd><span class="chip">${esc(s.model)}</span> ${esc(s.platform || '')}<small>${esc(s.model_id || '')}${s.quality ? `<span> · quality ${term(s.quality)}</span>` : ''}</small>${S.status && S.status.engine === 'offline' ? '<small>This installation runs offline: no model is called.</small>' : ''}</dd>
            <dt>Commands</dt><dd>${(s.commands || []).map(c => `<div><span class="mono">${esc(c.command)}</span> ${level(c.level)}</div>`).join('') || '<span class="muted">none</span>'}</dd>
            ${s.precheck ? `<dt>Pre-check</dt><dd><span class="mono">${esc(s.precheck)}</span> <span class="muted">runs first; no model call when it finds nothing</span></dd>` : ''}
            ${(s.knowledge || []).length ? `<dt>Knowledge</dt><dd>${s.knowledge.map(k => `<span class="chip">${esc(k)}</span>`).join('')}</dd>` : ''}
            ${s.not_for ? `<dt>Not for</dt><dd>${esc(s.not_for)}</dd>` : ''}</dl>
          <h4>Who may use it</h4><dl class="kv"><dt>Roles</dt><dd>${(s.roles || []).length ? s.roles.map(x => `<span class="chip">${esc(x)}</span>`).join('') : '<span class="badge warn">no role yet</span> <span class="muted">Add it to a role in roles.yaml.</span>'}</dd>
            ${(s.scheduled || []).length ? `<dt>Scheduled</dt><dd>${s.scheduled.map(x => `<span class="chip">${esc(x)}</span>`).join('')}</dd>` : ''}
            ${s.life ? `<dt>Owner</dt><dd>${s.life.owner ? `<span class="chip">${esc(s.life.owner)}</span>` : '<span class="badge warn">none</span>'}</dd>` : ''}
            <dt>Source</dt><dd>${s.source === 'library' ? `Library version ${s.version}, released by ${esc(s.released_by || '–')} on ${day(s.released)}` : 'File in the skills folder of the installation'}</dd></dl>
        </div><div><h4>Versions</h4>${(s.versions || []).length ? `<ul class="timeline">${s.versions.map(v => `<li class="${esc(v.status)}"><b>v${v.version} · ${term(v.action === 'remove' ? 'removal' : v.status)}</b><small>proposed by ${esc(v.proposed_by)}, ${day(v.proposed)}</small>${v.decided_by ? `<small>${v.status === 'withdrawn' ? `withdrawn by ${esc(v.decided_by)}, ${day(v.decided)}` : `decided by ${esc(v.decided_by)}, ${day(v.decided)}`}</small>` : ''}${v.note ? `<small>“${esc(v.note)}”</small>` : ''}</li>`).join('')}</ul>`
            : '<p class="muted">No library versions. This skill is as the installation delivered it.</p>'}</div></div>
        ${this.bench(s)}
        <h4>Definition</h4><pre class="code">${esc(s.content || '')}</pre>
      </div><footer>${can.library('manage') ? `<button class="btn" data-act="skill-pause" data-name="${esc(s.name)}" data-on="${s.paused ? '0' : '1'}">${icon(s.paused ? 'play' : 'pause')}${s.paused ? 'Resume' : 'Pause'}</button>` : ''}
        ${can.library('edit') && s.source === 'library' ? `<button class="btn danger" data-act="skill-remove" data-name="${esc(s.name)}">Remove library version</button>` : ''}<div class="sp"></div>
        ${can.library('edit') && !s.proposal ? `<button class="btn primary" data-act="skill-edit" data-name="${esc(s.name)}">Propose a change</button>` : ''}<button class="btn" data-act="close">Close</button></footer>`, 'wide');
  },
  // 1.39: a skill is a form; the text stays as the advanced view. A model can propose the fields from a sentence.
  async edit(s) {
    const fresh = !s, o = await get('/v1/library/options');
    if (!o) return toast('The skill library did not answer.', 'bad');
    const blank = {name: 'my-skill', description: '', not_for: '', model: o.choice.light, permission: 'read', gateways: {}, knowledge: []};
    const e = S.skEdit = {fresh, o, mode: 'form', meta: blank, body: '', text: fresh ? '' : (s.content || ''), wish: '', busy: false};
    if (!fresh) {
      const f = await api('POST', '/v1/library/skill-form', {text: e.text});
      if (f.ok) { e.meta = f.data.meta; e.body = f.data.body; } else e.mode = 'text';
    }
    const sub = o.four_eyes ? 'A proposal. Workers use it once a second person has released it.' : 'A proposal. Workers use it once you have released it under Proposals.';
    dialog(dlgHead(`<span class="skill-ic big">${icon(fresh ? 'plus' : 'book')}</span>`, fresh ? 'New skill' : `Change ${esc(s.name)}`, sub) +
      `<div class="content"><div class="split sy-split"><div id="ed-left"></div><div><h4>Check</h4><div id="ed-check" class="muted">Checking …</div></div></div></div>
      <footer><button class="btn small" data-act="ed-mode" id="ed-mode"></button><span class="muted" id="ed-state"></span><div class="sp"></div><button class="btn" data-act="close">Cancel</button><button class="btn primary" data-act="skill-submit" id="ed-submit">Submit proposal</button></footer>`, 'wide');
    this.edDraw();
  },
  edSoon() { clearTimeout(S.edTimer); S.edTimer = setTimeout(() => this.edSync(), 450); },
  edCmds() { const e = S.skEdit; return Object.entries(e.meta.gateways || {}).flatMap(([g, names]) => (Array.isArray(names) ? names : []).map(n => g + '.' + n)); },
  edDraw() {
    const e = S.skEdit;
    if (!$('#ed-left')) return;
    $('#ed-mode').innerHTML = e.mode === 'text' ? '<span>Back to the form</span>' : '<span>Advanced view (text)</span>';
    if (e.mode === 'text') {
      $('#ed-left').innerHTML = `<div class="field"><label for="ed-text">SKILL.md</label><textarea class="code" id="ed-text" spellcheck="false">${esc(e.text)}</textarea><small class="muted">For people who know the format: settings between the two --- lines, then the instruction.</small></div>
        <div class="field"><label for="ed-note">Why, for the person who releases it</label><input type="text" id="ed-note" maxlength="2000" value="${esc(e.note || '')}"></div>`;
      $('#ed-text').oninput = () => { e.text = $('#ed-text').value; const m = e.text.match(/^name:\s*(\S+)/m); if (m && e.fresh) e.meta.name = m[1]; clearTimeout(S.edTimer); S.edTimer = setTimeout(() => this.check(), 450); };
      $('#ed-note').oninput = () => { e.note = $('#ed-note').value; };
      return this.check();
    }
    const m = e.meta, o = e.o, have = this.edCmds(), lv = m.permission || 'read', rank = {read: 0, draft: 1, act: 2};
    const models = o.models.map(x => [x.alias, x.alias, QUAL[x.quality] || (x.alias === x.id ? '' : data(x.id))]);
    const modelOpts = models.map(([v, label, q]) => `<option value="${esc(v)}" ${v === m.model ? 'selected' : ''}>${esc(label)}${q ? ' · ' : ''}${q}</option>`).join('');
    const unknownModel = m.model && !o.models.some(x => x.alias === m.model) ? `<option value="${esc(m.model)}" selected>${esc(m.model)}</option>` : '';
    const cmdRow = c => `<label class="check"><input type="checkbox" data-ed="cmd" value="${esc(c.command)}" ${have.includes(c.command) ? 'checked' : ''}> <span class="mono">${esc(c.name)}</span> ${asLevel(c.level)}<small>${esc(c.description)}</small></label>`;
    const systems = o.systems.map(x => `<div class="as-sys"><b>${esc(x.name)}</b>${x.commands.map(cmdRow).join('')}</div>`).join('');
    const known = (o.knowledge || []).map(n => `<label class="check"><input type="checkbox" data-ed="kn" value="${esc(n)}" ${(m.knowledge || []).includes(n) ? 'checked' : ''}> <span class="mono">${esc(n)}</span></label>`).join('');
    const helper = !e.fresh ? '' : o.assist ? `<section class="sy-cmd ed-ai"><div class="field"><label for="ed-wish">Let the AI write a first draft</label><textarea id="ed-wish" rows="3" maxlength="2000" placeholder="e.g. Answer customers who ask where their order is. Look the order up and say when it arrives.">${esc(e.wish)}</textarea>
        <small class="muted">The model gets this text and the names of your commands and knowledge texts. It reads nothing from your systems. You check every field before you submit.</small></div>
        <div class="row"><button type="button" class="btn primary" data-act="ed-draft" id="ed-draft">${icon('play')}Propose the fields</button><span class="muted small" id="ed-draft-state"></span></div></section>`
      : note('', 'No model is connected, so nothing can be proposed for you. Fill in the fields yourself.');
    const warn = lv === 'act' ? note('warn', 'This skill writes without asking anybody. Tick only the commands that may change something unseen.') : '';
    $('#ed-left').innerHTML = `${helper}${e.fresh ? `<p class="muted small sy-ex"><span>Is the skill or a description of the task already in a file?</span> <button type="button" class="btn small" data-act="ed-file">Take it from a file</button></p>` : ''}
      <div class="sy-row"><div class="field"><label for="ed-name">Name</label><input type="text" id="ed-name" data-ed="name" maxlength="40" value="${esc(m.name || '')}" ${e.fresh ? '' : 'disabled'} spellcheck="false" autocapitalize="none"><small class="muted">Lower case letters, digits and hyphens.</small></div>
      <div class="field"><label for="ed-model">Model it runs on</label><select id="ed-model" data-ed="model">${unknownModel}${modelOpts}</select><small class="muted">The models of this installation. More are added on the page Connections.</small></div></div>
      <div class="field"><label for="ed-desc">What it answers, in one sentence</label><textarea id="ed-desc" data-ed="description" rows="2" maxlength="500">${esc(m.description || '')}</textarea><small class="muted">The orchestrator chooses a skill by this sentence, so say it the way people ask.</small></div>
      <div class="field"><label for="ed-not">What it is not for</label><input type="text" id="ed-not" data-ed="not_for" maxlength="500" value="${esc(m.not_for || '')}"><small class="muted">Leave it empty if nothing gets mixed up.</small></div>
      <div class="field"><label for="ed-perm">What it may do</label><select id="ed-perm" data-ed="permission">${asOpts(SY_LEVEL, lv)}</select></div>${warn}
      <label class="check"><input type="checkbox" data-ed="report" ${m.report === true ? 'checked' : ''}> <span>May show its result as a report page</span><small>Figures, tables and bars under the answer instead of a long text. The person can save the page as a file.</small></label>
      <h4>Commands it may call</h4>${systems || '<p class="muted">No system is docked. The skill can still answer from knowledge texts.</p>'}
      ${known ? '<h4>Knowledge it loads</h4>' : ''}${known}
      <div class="field section"><label for="ed-body">Instruction for the worker</label><textarea id="ed-body" data-ed="body" rows="10" maxlength="12000" placeholder="What the worker does, step by step, and what the answer looks like.">${esc(e.body)}</textarea></div>
      <div class="field"><label for="ed-note">Why, for the person who releases it</label><input type="text" id="ed-note" maxlength="2000" value="${esc(e.note || '')}"></div>`;
    $('#ed-note').oninput = () => { e.note = $('#ed-note').value; };
    if ($('#ed-wish')) $('#ed-wish').oninput = () => { e.wish = $('#ed-wish').value; };
    $$('#ed-left [data-ed]').forEach(el => { el[el.tagName === 'SELECT' || el.type === 'checkbox' ? 'onchange' : 'oninput'] = () => {
      const k = el.dataset.ed, cat = Object.fromEntries(o.systems.flatMap(x => x.commands.map(c => [c.command, c])));
      let redraw = false;
      if (k === 'body') e.body = el.value;
      else if (k === 'cmd' || k === 'kn') {
        const ticked = $$(`#ed-left [data-ed=${k}]:checked`).map(i => i.value);
        if (k === 'kn') m.knowledge = ticked;
        else {
          m.gateways = {};
          for (const c of ticked) { const [g, ...rest] = c.split('.'); (m.gateways[g] = m.gateways[g] || []).push(rest.join('.')); }
          const need = ticked.reduce((a, c) => rank[(cat[c] || {}).level] > rank[a] ? cat[c].level : a, 'read');
          if (rank[need] > rank[m.permission || 'read']) { m.permission = need; redraw = true; }   // a command that writes raises what the skill may do
        }
      } else if (k === 'permission') {
        m.permission = el.value; redraw = true;
        const keep = this.edCmds().filter(c => !cat[c] || rank[cat[c].level] <= rank[el.value]);   // and a lower level lets the writing commands go
        m.gateways = {};
        for (const c of keep) { const [g, ...rest] = c.split('.'); (m.gateways[g] = m.gateways[g] || []).push(rest.join('.')); }
      } else if (k === 'report') { if (el.checked) m.report = true; else delete m.report; }
      else m[k] = el.value.trim();
      if (redraw) this.edDraw(); else this.edSoon();
    }; });
    this.edSync();
  },
  async edSync() {                                   // the fields become the text, and the text is checked
    const e = S.skEdit;
    if (!e || e.mode !== 'form') return;
    const r = await api('POST', '/v1/library/skill-form', {meta: e.meta, body: e.body});
    if (r.ok) e.text = r.data.text;
    this.check();
  },
  edFile() {                                       // 1.41.3: a finished SKILL.md fills the fields; any other text becomes the wish for the draft
    const e = S.skEdit, inp = document.createElement('input');
    inp.type = 'file'; inp.accept = '.md,.txt,.yaml,.yml,text/plain,text/markdown';
    inp.onchange = async () => {
      const f = inp.files[0];
      if (!f || !$('#ed-left')) return;
      if (f.size > 200000) return toast('The file is too large. Take a text file of at most 200 KB.', 'bad');
      const text = (await f.text()).replace(/^\uFEFF/, '').replace(/\r\n/g, '\n');
      if (/^---[ \t]*\n/.test(text)) {
        const r = await api('POST', '/v1/library/skill-form', {text});
        if (!$('#ed-left')) return;
        e.text = text; const m = text.match(/^name:\s*(\S+)/m);
        if (r.ok) { e.meta = r.data.meta; e.body = r.data.body; e.mode = 'form'; } else { if (m) e.meta.name = m[1]; e.mode = 'text'; }
        this.edDraw(); this.check();
        return toast('The skill from the file is in the fields. Read it before you submit.', 'ok');
      }
      if (!(e.o && e.o.assist)) return toast('The file holds no finished skill (it does not begin with ---), and no model is set up that could draft one from it.', 'bad');
      e.wish = text.trim().slice(0, 2000); this.edDraw();
      toast(text.trim().length > 2000 ? 'The first 2000 characters of the file are in the field above. Let the AI propose the fields from them.' : 'The text of the file is in the field above. Let the AI propose the fields from it.', 'ok');
    };
    inp.click();
  },
  async edMode() {
    const e = S.skEdit;
    if (e.mode === 'form') { await this.edSync(); e.mode = 'text'; return this.edDraw(); }
    const r = await api('POST', '/v1/library/skill-form', {text: e.text});
    if (!r.ok) return toast(why(r), 'bad');
    e.meta = r.data.meta; e.body = r.data.body; e.mode = 'form'; this.edDraw();
  },
  async edDraft() {
    const e = S.skEdit;
    if (e.busy) return;
    if (!e.wish.trim()) { toast('Say in a sentence or two what the skill should do.', 'bad'); return $('#ed-wish').focus(); }
    e.busy = true; $('#ed-draft').disabled = true; $('#ed-draft-state').innerHTML = '<span class="spin"></span> <span>The model is writing …</span>';
    const r = await api('POST', '/v1/library/skill-draft', {wish: e.wish, ...(shown() ? {lang: shown()} : {})});
    e.busy = false;
    if (!$('#ed-left')) return;
    if (!r.ok) { $('#ed-draft').disabled = false; $('#ed-draft-state').textContent = ''; return toast(why(r), 'bad'); }
    e.meta = r.data.meta; e.body = r.data.body; e.text = r.data.text;
    this.edDraw();
    toast('A first draft is in the fields. Read it before you submit.', 'ok');
  },
  async check() {
    const e = S.skEdit;
    if (!e || !$('#ed-check')) return;
    const r = await api('POST', '/v1/library/proposals/check', {name: String(e.meta.name || '').trim(), content: e.text});
    if (!$('#ed-check')) return;
    if (!r.ok) { $('#ed-check').innerHTML = note('bad', esc(why(r))); return; }
    const p = r.data.problems || [];
    $('#ed-check').innerHTML = (p.length ? note('bad', `${p.length} problem(s):<ul>${p.map(x => `<li>${esc(x)}</li>`).join('')}</ul>`) : note('ok', 'The text fits this installation.')) + this.changes(r.data.changes) +
      `<h4>The skill as it will be saved</h4><pre class="code as-preview">${esc(e.text)}</pre>`;
    $('#ed-submit').disabled = p.length > 0;
  },
  async submit() {
    const e = S.skEdit;
    if (e.mode === 'form') await this.edSync();
    const r = await api('POST', '/v1/library/proposals', {name: String(e.meta.name || '').trim(), content: e.text, note: (e.note || '').trim() || null});
    if (!r.ok) { const p = problems(r); return toast(why(r) + (p.length ? ' ' + p.join(' · ') : ''), 'bad'); }
    closeDialog(); toast(e.o.four_eyes ? `The proposal for ${data(r.data.name)} is waiting for a second person.` : `The proposal for ${data(r.data.name)} is ready. Release it here.`, 'ok');
    S.tab.skills = 'proposals'; this.enter();
  },
  async pause(name, on) {
    const n = await ask2(on ? `Pause ${data(name)}?` : `Resume ${data(name)}?`, on ? 'The skill starts no jobs until it is resumed. Jobs that already wait for it fail. The scheduler skips it.' : 'The skill starts jobs again.', on ? 'Pause' : 'Resume', on ? {note: 'Reason (shown in the library)', danger: true} : {});
    if (n === null) return;
    const r = await api('POST', `/v1/library/skills/${encodeURIComponent(name)}/${on ? 'pause' : 'resume'}`, on ? {note: n || null} : undefined);
    if (!r.ok) return toast(why(r), 'bad');
    toast(on ? `${data(name)} is paused.` : `${data(name)} runs again.`, 'ok'); await this.load(); this.open(name);
  },
  async remove(name) {
    const n = await ask2(`Remove the library version of ${data(name)}?`, 'This is a proposal too: a second person releases it. The skill from the file, if there is one, applies again afterwards.', 'Propose removal', {note: 'Why', danger: true});
    if (n === null) return;
    const r = await api('POST', '/v1/library/proposals', {name, content: null, note: n || null, action: 'remove'});
    if (!r.ok) { const p = problems(r); return toast(why(r) + (p.length ? ' ' + p.join(' · ') : ''), 'bad'); }
    closeDialog(); toast('The removal is waiting for a second person.', 'ok'); S.tab.skills = 'proposals'; this.enter();
  },
  async decide(id, d) {
    const p = S.props.find(x => x.id === id);
    const label = {approve: 'Release', reject: 'Reject', withdraw: 'Withdraw'}[d];
    const n = await ask2(`${label} the proposal for ${data(p ? p.name : '#' + id)}?`, d === 'approve' ? 'Workers use the new version at once, on every instance within ten seconds.' : 'Nothing changes for workers.', label, {note: d === 'withdraw' ? '' : 'Note', danger: d !== 'approve'});
    if (n === null) return;
    const r = await api('POST', `/v1/library/proposals/${id}/${d}`, {note: n || null});
    if (!r.ok) { const pr = problems(r); return toast(why(r) + (pr.length ? ' ' + pr.join(' · ') : ''), 'bad'); }
    toast(d === 'approve' ? `${data(r.data.name)} v${r.data.version} is released.` : `The proposal was ${d === 'reject' ? 'rejected' : 'withdrawn'}.`, 'ok');
    this.load();
  },
};
/* Line diff (longest common subsequence). Skill texts are short, so the simple table is enough. */
function diff(a, b) {
  const x = a ? a.split('\n') : [], y = b.split('\n'), n = x.length, m = y.length;
  if (!n) return `<div class="diff">${y.map(l => `<div class="add">${esc(l)}</div>`).join('')}</div>`;
  const t = Array.from({length: n + 1}, () => new Uint16Array(m + 1));
  for (let i = n - 1; i >= 0; i--) for (let j = m - 1; j >= 0; j--) t[i][j] = x[i] === y[j] ? t[i + 1][j + 1] + 1 : Math.max(t[i + 1][j], t[i][j + 1]);
  const out = []; let i = 0, j = 0;
  while (i < n && j < m) {
    if (x[i] === y[j]) { out.push(['same', x[i]]); i++; j++; }
    else if (t[i + 1][j] >= t[i][j + 1]) out.push(['del', x[i++]]);
    else out.push(['add', y[j++]]);
  }
  while (i < n) out.push(['del', x[i++]]);
  while (j < m) out.push(['add', y[j++]]);
  const near = out.map((o, k) => o[0] !== 'same' || out.slice(Math.max(0, k - 2), k + 3).some(z => z[0] !== 'same'));
  let html = '', skipped = false;
  out.forEach((o, k) => { if (near[k]) { html += `<div class="${o[0]}">${esc(o[1])}</div>`; skipped = false; } else if (!skipped) { html += '<div class="skip">…</div>'; skipped = true; } });
  return `<div class="diff">${html || '<div class="skip">no changes in the text</div>'}</div>`;
}

// ---- schedule (admin)
V.schedule = {
  async enter() {
    $('#view').innerHTML = head('Schedule', 'Skills that run on their own. Entries come from kora.yaml; pausing survives a restart.') + '<section class="card"><div class="body flush scroll" id="sched"></div></section>';
    await this.load();
  },
  async load() {
    const e = await get('/v1/admin/schedule') || [];
    if (!$('#sched')) return;
    $('#sched').innerHTML = e.length ? this.total(e) + `<table><thead><tr><th>Skill</th><th>When</th><th>Next run</th><th>Last run</th><th>Cost per month</th><th>State</th><th></th></tr></thead><tbody>` +
      e.map(x => `<tr><td><b>${esc(x.skill)}</b><small>${esc(x.task || '')}</small></td><td><span class="chip">${esc(x.cron)}</span></td><td>${x.paused ? '–' : day(x.next_run)}</td>` +
        `<td>${day(x.last_run)}${x.last_status ? `<small>${status(x.last_status)}</small>` : ''}</td><td class="ahead">${this.ahead(x.forecast)}</td><td>${x.paused ? `<span class="badge warn dot">paused</span><small>by ${esc(x.paused_by || '–')}</small>` : '<span class="badge ok dot">active</span>'}</td>` +
        `<td class="num"><div class="row"><button class="btn small" data-act="sched" data-n="${x.entry}" data-a="run">Run now</button><button class="btn small" data-act="sched" data-n="${x.entry}" data-a="${x.paused ? 'resume' : 'pause'}">${x.paused ? 'Resume' : 'Pause'}</button></div></td></tr>`).join('') + '</tbody></table>'
      : empty('No scheduled skills', 'Add entries under schedule: in kora.yaml.');
  },
  // 1.43: what an entry is likely to cost in a month, and what fewer runs would change (kora/forecast.py)
  money(f, v) { return new Intl.NumberFormat(shown() || 'en', {style: 'currency', currency: f.currency || 'USD', ...(v && v < 1 ? {maximumFractionDigits: v < .01 ? 4 : 2} : {})}).format(v || 0); },
  ahead(f) {
    if (!f) return '<span class="muted">–</span><small>No run yet</small>';
    const less = {2: 'half as often', 4: 'a quarter as often'};
    if (f.working === null) return '<span class="muted">–</span><small>after the first full day</small>' + (f.per_run ? `<small>${this.money(f, f.per_run)} per run with work</small>` : '');
    return `<b>${f.month === null ? `<span>${num(f.tokens)} tokens</span>` : this.money(f, f.month)}</b>` +
      `<small>${num(Math.round(f.working))} of ${num(f.runs)} runs find work</small>` +
      (f.per_run ? `<small>${this.money(f, f.per_run)} per run with work</small>` : '') +
      (f.less_often || []).map(o => `<small><span>${less[o.factor]}</span>: ${this.money(f, o.month)}</small>`).join('') +
      (f.early ? '<small><span class="badge warn">first estimate</span></small>' : '');
  },
  total(e) {
    const on = e.filter(x => !x.paused), got = on.filter(x => x.forecast && x.forecast.month !== null);
    if (!got.length) return '';
    const sum = got.reduce((s, x) => s + x.forecast.month, 0), open = on.length - got.length;
    return `<div class="ahead-sum"><p><b>All active entries: about ${this.money(got[0].forecast, sum)} a month</b>${open ? ` <span class="muted">${num(open)} without an estimate so far</span>` : ''}</p>` +
      '<small>Estimated from the runs of the last 30 days. Runs without work call no model and cost nothing, so fewer runs save less than it seems.</small></div>';
  },
  tick() { if (S.n % 5 === 0) this.load(); },
  async act(n, a) {
    const r = await api('POST', `/v1/admin/schedule/${n}/${a}`);
    if (!r.ok) return toast(why(r), 'bad');
    toast(a === 'run' ? (r.data.job ? `Job #${r.data.job} was started.` : 'The same skill is already queued or running.') : `The entry is ${a === 'pause' ? 'paused' : 'active again'}.`, 'ok');
    this.load();
  },
};

// ---- connections (admin, or the right connections: manage)
const KEY_NAMES = {key: 'API key', client_id: 'Client ID', client_secret: 'Client secret'};
const keyBadge = k => !k || !k.needed ? '<span class="badge">no key needed</span>' : k.from === 'environment' ? '<span class="badge ok dot">from the environment</span>'
  : k.from === 'store' ? '<span class="badge ok dot">in the secret store</span>' : '<span class="badge warn dot">key missing</span>';
const secretBadge = i => i.from === 'environment' ? '<span class="badge ok dot">from the environment</span>' : i.from === 'store' ? '<span class="badge ok dot">in the secret store</span>'
  : i.stale ? '<span class="badge warn dot">entered for another address</span>' : '<span class="badge warn dot">missing</span>';
const sentTo = list => (list || []).map(o => `<span class="chip">${esc(o)}</span>`).join('') || '<span class="faint">–</span>';
const CHANGE = {save: 'Dock or change', remove: 'Remove'};
function changeTitle(c) {
  if (c.kind === 'models') return 'Change the models of the AI engine';
  if (c.kind === 'mirror') return c.action === 'remove' ? 'Take the repository of the skill history away' : 'Set the repository of the skill history';
  return (c.action === 'remove' ? 'Remove the system ' : c.summary && c.summary.exists ? 'Change the system ' : 'Dock the system ') + c.name;
}
V.connections = {
  async enter() {
    $('#view').innerHTML = head('Connections', 'Who comes in, which systems KORA reaches, which models answer and what each skill may do there. Names of credentials and whether they are set, never their values.') + '<div id="conn"><p class="muted">Loading …</p></div>';
    await this.load();
  },
  async load() {
    const d = await get('/v1/admin/connections');
    if (!d) return;
    S.conn = d;
    if (!$('#conn')) return V.setup.after();       // a dialog of this page, opened from the set-up assistant
    const t = d.today, gws = d.gateways || [], k = d.docking || {}, ai = d.ai || {models: []};
    const tiles = [['Gateway calls, 24 h', t.calls], ['Drafts created', t.drafts], ['Drafts waiting', t.pending, t.pending ? 'warn' : ''], ['Errors', t.errors, t.errors ? 'bad' : ''], ['Denied by a gateway', t.denied, t.denied ? 'warn' : ''], ['Guard findings', t.guard, t.guard ? 'warn' : ''], ['Tokens', t.tokens]];
    const cols = gws.map(g => g.name);
    const waiting = (k.changes || []).filter(c => c.status === 'pending' || c.status === 'releasing');
    const usage = Object.fromEntries((d.models || []).map(m => [m.model, m]));
    S.changes = waiting.filter(c => c.may_release).length; nav();
    const dockBtn = k.can && k.enabled ? `<button class="btn primary" data-act="sys-new">${icon('plus')}Dock a system</button>` : '';
    const dockNote = k.can && !k.enabled ? note('', (k.why ? esc(k.why) : ui('Systems cannot be docked here.'))) : k.can && k.secrets === false ? note('warn', (k.why ? esc(k.why) : ui('The secret store has no key.'))) : '';
    const rows = (ai.models || []).map(m => {
      const u = usage[m.model] || {}, key = m.key || {}, mark = m.model === ai.orchestrator_model ? '<span class="badge violet">orchestrator</span>' : '';
      const act = (k.can && key.needed && key.enterable ? `<button class="btn small" data-act="ai-key" data-model="${esc(m.model)}">Key</button>` : '') + (k.can ? `<button class="btn small" data-act="ai-test" data-model="${esc(m.model)}">Test</button>` : '');
      return `<tr><td><b class="mono">${esc(m.model)}</b> ${mark}<small>${m.used_by && m.used_by.length ? esc(m.used_by.join(', ')) : 'not in use'}</small></td>
        <td>${esc(m.platform || '–')}<small class="mono">${esc(m.model_id || '')}${m.endpoint ? ' · ' + esc(m.endpoint) : ''}</small></td><td>${term(m.quality || '–')}</td>
        <td><span class="chip">${esc(m.source)}</span></td><td>${keyBadge(key)}</td><td class="num">${num(u.jobs)}<small>${num(u.tokens)} tokens</small></td><td class="nw"><div class="row end">${act}</div></td></tr>`;
    }).join('');
    $('#conn').innerHTML = (d.backend_error ? note('bad', 'The gateway service is not reachable: ' + esc(d.backend_error)) : '') + this.setup(d) +
      `<div class="tiles">${tiles.map(([l, v, c]) => `<div class="tile ${c || ''}"><small>${l}</small><b>${num(v)}</b></div>`).join('')}</div>` +
      (waiting.length ? `<section class="card section"><header><h2>Waiting for a second person</h2><div class="sp"></div><small>${k.four_eyes ? 'Nobody releases their own change' : 'Four-eyes is switched off'}</small></header><div class="body flush list">${waiting.map(c => `<div data-act="chg" data-id="${num(c.id)}" class="click"><span class="r">${c.may_release ? '<span class="badge warn dot">yours to decide</span>' : c.mine ? '<span class="badge">your proposal</span>' : ''}</span><b>${esc(changeTitle(c))}</b><small>proposed by ${esc(c.proposed_by)} ${ago(c.proposed)}</small></div>`).join('')}</div></section>` : '') +
      `<div class="head section"><div><h2 class="h2">Systems</h2><p>Each system is reached through a gateway. ${d.backend === 'remote' ? 'The gateways run in their own service; this process holds no system credential.' : 'The gateways run in this process (local mode).'}</p></div><div class="sp"></div>${dockBtn}</div>${dockNote}
      <div class="grid gauto">${gws.map(g => `<div class="card gw" data-act="gw" data-name="${esc(g.name)}"><h3><span class="health ${g.broken || g.health === 'error' ? 'error' : g.health === 'config' ? 'config' : g.calls ? 'ok' : ''}"></span>${esc(g.name)}<span class="sp"></span>${g.source === 'dashboard' ? '<span class="badge info">docked here</span>' : ''}</h3><p>${esc(g.broken ? 'Not in force: ' + g.broken : g.description || g.kind)}</p>${spark(g)}<div class="nums"><span><b>${num(g.calls)}</b> calls</span><span><b>${num(g.errors)}</b> errors</span><span><b>${num(g.pending)}</b> waiting</span><span class="chip">${esc(g.kind)}</span></div></div>`).join('') || empty('No system yet', k.can ? 'Dock the first one with the button above.' : 'Systems come from the gateways folder, or from someone with the right connections: manage.')}</div>
      <section class="card section"><header><h2>AI engine</h2>${ai.offline ? '<span class="badge warn">offline: no model is called</span>' : ''}<div class="sp"></div><small>${ai.version ? 'changed here ' + ago(ai.updated) + ' by ' + esc(ai.updated_by || '–') : 'as in the configuration file'}</small>${k.can ? '<button class="btn small" data-act="ai-edit">Change models</button>' : ''}</header>
        <div class="body flush">${ai.broken ? note('bad', 'The models set here are not in force, the configuration file applies: ' + esc(ai.broken)) : ''}${(ai.warnings || []).map(w => note('warn', esc(w))).join('')}
        <div class="scroll"><table><thead><tr><th>Model</th><th>Runs on</th><th>Quality</th><th>From</th><th>Key</th><th class="num">Jobs, 24 h</th><th></th></tr></thead><tbody>${rows}</tbody></table></div><div id="ai-test"></div></div></section>
      <div class="grid g2 section"><section class="card"><header><h2>Who comes in</h2><div class="sp"></div><small>last 24 hours</small></header><div class="body flush list">${(d.inbound || []).map(i => `<div><span class="r">${i.requests === 1 ? `1 request` : `${num(i.requests)} requests`}</span><b>${esc(i.name)}</b><small>${i.people ? `${num(i.people)} people · last ${ago(i.last)}` : `last ${ago(i.last)}`}</small></div>`).join('') || empty('No requests in the last 24 hours', '')}</div></section>
      <section class="card"><header><h2>Instances</h2></header><div class="body"><dl class="kv"><dt>Engine</dt><dd>${esc(d.engine)}</dd><dt>Database</dt><dd>${esc(d.instances.store)}</dd><dt>Instances</dt><dd>${(d.instances.live || []).map(x => `<span class="chip">${esc(x)}</span>${x === d.instances.this ? ' <small class="muted">(this)</small>' : ''}`).join('')}</dd><dt>Scheduler runs on</dt><dd>${esc(d.instances.scheduler || '–')}</dd></dl></div></section></div>
      <section class="card section"><header><h2>What each skill may do where</h2><div class="sp"></div><small><span class="lv read">R</span> <span>read only</span> <span class="lv draft">D</span> <span>draft, needs approval</span> <span class="lv act">A</span> <span>acts directly</span> <span class="lv no">R</span> <span>listed, but above the skill's permission</span></small></header>
        <div class="body flush scroll"><table class="matrix"><thead><tr><th>Skill</th>${cols.map(c => `<th>${esc(c)}</th>`).join('')}</tr></thead><tbody>${(d.skills || []).map(s => `<tr><td><b>${esc(s.name)}</b></td>${cols.map(c => `<td>${(s.rights || []).filter(r => r.command.split('.')[0] === c).map(r => `<span class="lv ${r.allowed ? esc(r.level) : 'no'}" title="${esc(r.command)}: ${esc(r.level)}${r.allowed ? '' : ' (not allowed by the permission of the skill)'}">${esc((r.level || '?')[0].toUpperCase())}</span>`).join('') || '<span class="faint">·</span>'}</td>`).join('')}</tr>`).join('')}</tbody></table></div></section>`;
  },
  /* What a fresh installation still needs, for the people who can do something about it. */
  setup(d) {
    const k = d.docking || {}, st = k.setup;
    if (can.admin() && S.setupOpen) return `<section class="card setup"><header><h2>Getting started</h2><div class="sp"></div><small>what this installation still needs</small></header><div class="body"><div class="row"><p class="muted">The set-up assistant leads through it step by step: company, model, systems, knowledge, skills, people and a first question.</p><div class="sp"></div><a class="btn primary" href="#/setup">Open the assistant</a></div></div></section>`;
    if (!k.can || !st || (st.engine.done && st.systems.done)) return '';
    const e = st.engine, s = st.systems;
    const eText = e.offline ? 'KORA runs offline and calls no model. Start it without the offline switch to use a model.' : e.fallback ? 'There is no Claude key yet, so the demo runs without a model. Enter the key here to use one; it is stored encrypted and never shown again.' : e.done ? 'The model that plans has what it needs.' : 'The model that plans has no key yet. Enter it here; it is stored encrypted and never shown again.';
    const eBtn = !e.done && !e.offline ? `<button class="btn primary small" data-act="ai-key" data-model="${esc(e.model)}">Enter the key</button>` : '';
    const sBtn = !s.done && k.enabled ? '<button class="btn primary small" data-act="sys-new">Dock a system</button>' : '';
    return `<section class="card setup"><header><h2>Getting started</h2><div class="sp"></div><small>what this installation still needs</small></header><div class="body"><ol class="steps">
      <li class="done"><i>${icon('check')}</i><div><b>Administrator</b><small>You are signed in and may manage connections.</small></div></li>
      <li class="${e.done ? 'done' : ''}"><i>${e.done ? icon('check') : '2'}</i><div><b>AI engine</b><small>${eText}</small>${eBtn}</div></li>
      <li class="${s.done ? 'done' : ''}"><i>${s.done ? icon('check') : '3'}</i><div><b>First system</b><small>${s.done ? (s.count === 1 ? `1 system is connected.` : `${num(s.count)} systems are connected.`) : 'Dock a REST or OData service, an MCP server or an agent. Skills can only use what is docked.'}</small>${sBtn}</div></li></ol></div></section>`;
  },
  creds(rows) {
    return rows.map(r => `<div class="row cred"><div><b class="mono">${esc(r.label)}</b> ${r.badge}<small class="muted">${r.set ? 'entered ' + ago(r.updated) + ' by ' + esc(r.by || '–') + ' · ' : ''}used only for ${sentTo(r.origins)}</small></div><div class="sp"></div>${r.can ? `<button class="btn small" data-act="secret" data-owner="${esc(r.owner)}" data-name="${esc(r.name)}" data-of="${esc(r.of)}">${r.set ? 'Replace' : 'Enter'}</button>` : ''}${r.can && r.set ? `<button class="btn small danger" data-act="secret-drop" data-owner="${esc(r.owner)}" data-name="${esc(r.name)}" data-of="${esc(r.of)}">Remove</button>` : ''}</div>`).join('');
  },
  open(name) {
    const d = S.conn || {}, k = d.docking || {}, g = (d.gateways || []).find(x => x.name === name);
    if (!g) return;
    S.gw = name;
    const info = g.secret_info || {}, names = Object.keys(info).length ? Object.keys(info) : Object.keys(g.secrets || {});
    const creds = this.creds(names.map(n => { const i = info[n] || {from: g.secrets[n] ? 'environment' : null}; return {label: n, name: n, owner: g.name, of: 'system', badge: secretBadge(i), set: !!i.updated, updated: i.updated, by: i.updated_by, origins: i.origins, can: k.can && i.enterable && i.from !== 'environment'}; }));
    const here = g.source === 'dashboard', testable = k.can && ['rest', 'mcp', 'a2a', 'mailbox'].includes(g.kind);
    dialog(dlgHead(`<span class="skill-ic big">${icon('link')}</span>`, esc(g.name), esc(g.description || ''), `<span class="badge ${g.broken || g.health === 'error' ? 'bad' : g.health === 'config' ? 'warn' : 'ok'} dot">${g.broken ? 'not in force' : esc(g.health)}</span>`) +
      `<div class="content"><div class="tiles"><div class="tile"><small>Calls, 24 h</small><b>${num(g.calls)}</b></div><div class="tile ${g.errors ? 'bad' : ''}"><small>Errors</small><b>${num(g.errors)}</b></div><div class="tile"><small>Drafts</small><b>${num(g.drafts)}</b><em>${num(g.applied)} carried out</em></div><div class="tile ${g.denied ? 'warn' : ''}"><small>Denied</small><b>${num(g.denied)}</b></div></div>
        ${g.broken ? note('bad', 'This system is stored but not in force: ' + esc(g.broken)) : ''}${g.last_error ? note('bad', `Last error ${ago(g.last_error.ts)} in ${esc(g.last_error.command || '')}: ${esc(g.last_error.text || '')}`) : ''}
        <dl class="kv"><dt>Kind</dt><dd>${esc(g.kind)}</dd>${g.target ? `<dt>Target</dt><dd class="mono">${esc(g.target)}</dd>` : ''}
          <dt>Comes from</dt><dd>${here ? 'docked in the dashboard' : 'the gateways folder of the installation'}${here && g.updated ? `<small>version ${num(g.version)}, ${ago(g.updated)} by ${esc(g.updated_by || '–')}</small>` : ''}</dd>
          <dt>Used by</dt><dd>${g.people === 1 ? `1 person, skills: ${esc((g.skills || []).join(', ') || '–')}` : `${num(g.people)} people, skills: ${esc((g.skills || []).join(', ') || '–')}`}</dd>
          ${g.identity ? `<dt>Signs in as</dt><dd>${g.identity === 'person' ? '<span class="badge ok">the person who asked</span><small>The system checks that person\'s rights itself.</small>' : '<span class="badge warn">a technical user</span><small>The system sees KORA. The data scope is whatever KORA puts into each call.</small>'}</dd>` : ''}</dl>
        ${(g.scope_missing || []).map(m => note('warn', esc(m))).join('')}
        ${names.length ? `<h4>Credentials</h4><div class="creds">${creds}</div>` : ''}<div id="gw-test"></div>
        <h4>Commands</h4><table><thead><tr><th>Command</th><th>Level</th><th class="num">Calls</th><th>Skills</th></tr></thead><tbody>${(g.commands || []).map(c => `<tr><td><span class="mono">${esc(c.name)}</span><small>${esc(c.description || '')}</small>${g.identity === 'technical' && c.scope !== undefined ? `<small>${c.scope === null ? 'Filters by: not declared' : c.scope.length ? `Filters by: ${esc(c.scope.map(k => 'scope.' + k).join(', '))}` : 'Filters by: nothing'}${c.scope_tests ? ` · scope tests: ${num(c.scope_tests)}` : ''}</small>` : ''}</td><td>${level(c.level)}</td><td class="num">${num(c.calls)}</td><td>${(c.skills || []).map(s => `<span class="chip">${esc(s.skill)}${s.allowed ? '' : ' (not allowed)'}</span>`).join('') || '<span class="faint">–</span>'}</td></tr>`).join('')}</tbody></table>
      </div><footer>${here && k.can ? `<button class="btn danger" data-act="sys-remove" data-name="${esc(g.name)}">Remove</button><button class="btn" data-act="sys-edit" data-name="${esc(g.name)}">Change</button>` : ''}${testable ? `<button class="btn" data-act="sys-test" data-name="${esc(g.name)}">Test connection</button>` : ''}<div class="sp"></div><button class="btn" data-act="close">Close</button></footer>`, 'wide');
  },
  async reopen() { await this.load(); if ($('#dialog').open && S.gw) this.open(S.gw); else if ($('#dialog').open && S.aiKey) this.key(S.aiKey); },
  steps(r) {
    return (r.steps || []).map(s => note(s.ok ? 'ok' : 'bad', `<b>${ui(s.step)}</b>: <span>${ui(s.detail || '')}</span>`)).join('');
  },
  async test(name) {
    const box = $('#gw-test');
    if (box) box.innerHTML = '<p class="muted">Testing …</p>';
    const r = await api('POST', `/v1/admin/connections/systems/${encodeURIComponent(name)}/test`);
    if (!$('#gw-test')) return;
    $('#gw-test').innerHTML = `<h4>Connection test</h4>` + (r.ok ? this.steps(r.data) + `<p class="muted small">${num(r.data.ms)} ms. The test says how the system answered, never what.</p>` : note('bad', esc(why(r))));
  },
  // ---- docking a system. 1.37.3: a form; the text stays as the advanced view, with the same description behind both
  sysKeys(spec) { const kind = spec.type || 'rest'; return {kind, cmds: kind === 'mcp' ? 'tools' : 'commands', addr: kind === 'mailbox' ? 'host' : kind === 'mcp' ? 'url' : kind === 'a2a' ? 'agent_card_url' : 'base_url'}; },
  sysBlank(kind, old = {}) {
    const head = {gateway: old.gateway || '', ...(kind === 'rest' ? {} : {type: kind}), description: old.description || ''};
    if (kind === 'mailbox') { const m = {...head, gateway: old.gateway || 'mail', host: '', address: ''}; this.sysAuth(m, 'basic'); return m; }
    return kind === 'mcp' ? {...head, url: '', auth: {type: 'none'}, tools: {}} : kind === 'a2a' ? {...head, agent_card_url: '', auth: {type: 'none'}, commands: {}} : {...head, base_url: '', auth: {type: 'none'}, commands: {}};
  },
  sysEnv(spec, what) { return ((spec.gateway || '').toUpperCase().replace(/[^A-Z0-9]+/g, '_').replace(/^_+|_+$/g, '') || 'SYSTEM') + '_' + what; },
  sysAuth(spec, type) {                            // the names in the secret store are given by KORA, nobody types them
    const e = w => this.sysEnv(spec, w), old = spec.auth || {};
    spec.auth = type === 'api_key' ? {type, header: old.header || 'X-API-Key', key_env: e('API_KEY')} : type === 'bearer' ? {type, token_env: e('TOKEN')}
      : type === 'basic' ? {type, user_env: e('USER'), password_env: e('PASSWORD')}
      : type === 'oauth2' ? {type, token_url: old.token_url || '', client_id_env: e('CLIENT_ID'), client_secret_env: e('CLIENT_SECRET'), ...(old.scope ? {scope: old.scope} : {})} : {type: 'none'};
  },
  sysFit(c) {                                      // a value that is not part of the path travels in the query (reading) or in the body (writing)
    const where = ['GET', 'DELETE', 'HEAD'].includes(String(c.method || 'GET').toUpperCase()) ? 'query' : 'body', ps = Object.keys(c.params || {}), path = String(c.path || '');
    for (const side of ['query', 'body']) for (const [k, v] of Object.entries(c[side] || {})) { const m = typeof v === 'string' && v.match(/^\{([^{}]+)\}$/); if (m && (!ps.includes(m[1]) || path.includes(v) || side !== where)) delete c[side][k]; }
    for (const p of ps) { const t = '{' + p + '}'; if (!path.includes(t) && !JSON.stringify([c.query || {}, c.body || {}]).includes(t)) (c[where] = c[where] || {})[p] = t; }
    for (const side of ['query', 'body']) if (c[side] && typeof c[side] === 'object' && !Object.keys(c[side]).length) delete c[side];
  },
  async edit(name) {
    const k = (S.conn || {}).docking || {};
    S.sysEdit = {name, version: null, mode: 'form', secrets: {}, spec: this.sysBlank('rest'), text: ''};
    if (name) {
      const r = await api('GET', '/v1/admin/connections/systems/' + encodeURIComponent(name));
      if (!r.ok) return toast(why(r), 'bad');
      const c = await api('POST', '/v1/admin/connections/systems/check', {text: r.data.text});
      S.sysEdit = {...S.sysEdit, version: r.data.version, text: r.data.text, ...(c.ok && c.data.spec ? {spec: c.data.spec} : {mode: 'text'})};
    }
    dialog(dlgHead(`<span class="skill-ic big">${icon(name ? 'link' : 'plus')}</span>`, name ? `Change ${esc(name)}` : 'Dock a system', k.four_eyes ? 'A proposal. The system is docked once a second person has released it.' : 'The system is docked at once.') +
      `<div class="content"><div class="split sy-split"><div id="sy-left"></div><div><h4>Check</h4><div id="sy-check" class="muted">Checking …</div></div></div></div>
      <footer><button class="btn small" data-act="sy-mode" id="sy-mode"></button><span class="muted" id="sy-state"></span><div class="sp"></div><button class="btn" data-act="close">Cancel</button><button class="btn primary" data-act="sys-submit" id="sy-submit">${k.four_eyes ? 'Submit proposal' : name ? 'Save' : 'Dock'}</button></footer>`, 'wide');
    this.sysDraw();
  },
  sysSoon() { clearTimeout(S.sysTimer); S.sysTimer = setTimeout(() => this.check(), 450); },
  sysDraw() {
    const e = S.sysEdit;
    if (!$('#sy-left')) return;
    $('#sy-mode').innerHTML = e.mode === 'text' ? '<span>Back to the form</span>' : '<span>Advanced view (text)</span>';
    if (e.mode === 'text') {
      $('#sy-left').innerHTML = `<div class="field"><label for="sy-text">Description of the system</label><textarea class="code" id="sy-text" spellcheck="false">${esc(e.text)}</textarea><small class="muted">For people who know the format. The names under <code>auth</code> are names in KORA's secret store, not values. Addresses are written out; nothing is read from the environment of the server.</small></div>`;
      $('#sy-text').oninput = () => { e.text = $('#sy-text').value; this.sysSoon(); };
    } else this.sysForm();
    this.check();
  },
  sysForm() {
    const e = S.sysEdit, spec = e.spec, k = this.sysKeys(spec), auth = spec.auth || {type: 'none'}, at = auth.type || 'none', cmds = Object.entries(spec[k.cmds] || {});
    const known = ['none', 'api_key', 'bearer', 'basic', 'oauth2'].includes(at), rest = k.kind === 'rest';
    const inp = (path, safe, more) => `<input type="text" data-sy="${path}" value="${safe}" spellcheck="false" autocapitalize="none" ${more || ''}>`;   // safe: already through esc()
    const kind = (id, title, text) => `<label class="pick"><input type="radio" name="sy-kind" value="${id}" ${k.kind === id ? 'checked' : ''}><span><b>${title}</b><small>${text}</small></span></label>`;
    const secret = (field, label) => auth[field] ? `<div class="field"><label>${label}</label><input type="password" data-sy="secret.${field}" autocomplete="new-password" spellcheck="false" value="${esc(e.secrets[field] || '')}" placeholder="${e.name ? 'Leave empty to keep the stored one' : ''}"></div>` : '';
    const one = ([name, c], i) => { c = c && typeof c === 'object' ? c : {}; const lv = c.level || 'read', ps = Object.entries(c.params || {});
      return `<section class="sy-cmd"><div class="sy-row"><div class="field"><label>Name of the command</label>${inp(['cmd', i, 'name'].join('.'), esc(name ?? ''), 'maxlength="60"')}</div>
        <div class="field"><label>What it may do</label><select data-sy="cmd.${i}.level">${asOpts(SY_LEVEL, lv)}</select></div></div>
        ${lv === 'act' ? note('warn', 'KORA carries this command out without asking anybody. Choose it only for changes that may happen unseen.') : ''}
        <div class="field"><label>What it does, in one sentence</label>${inp(['cmd', i, 'description'].join('.'), esc(c.description ?? ''), 'maxlength="300"')}</div>
        ${rest ? `<div class="sy-row"><div class="field"><label>Kind of call</label><select data-sy="cmd.${i}.method">${asOpts(SY_METHOD, String(c.method || 'GET').toUpperCase())}</select></div>
        <div class="field"><label>Path after the address</label>${inp(['cmd', i, 'path'].join('.'), esc(c.path ?? ''), 'placeholder="/customers/{id}"')}</div></div>` : ''}
        ${k.kind === 'mcp' ? `<div class="field"><label>Name of the tool at the server, if it differs</label>${inp(['cmd', i, 'tool'].join('.'), esc(c.tool ?? ''))}</div>` : ''}
        ${lv !== 'read' ? `<div class="field"><label>What the person who approves reads</label>${inp(['cmd', i, 'summary'].join('.'), esc(c.summary ?? ''), 'maxlength="300"')}</div>` : ''}
        ${k.kind === 'a2a' ? '' : `<div class="sy-pars"><b class="small">Values the command takes</b>${ps.map(([pn, p], j) => this.sysPar(i, j, pn, p && typeof p === 'object' ? p : {})).join('')}
          <button type="button" class="btn small" data-act="sy-par-add" data-i="${num(i)}">${icon('plus')}Add a value</button>${rest && ps.length ? '<small class="muted">A value is written into the path as {name}. Every other value is sent with the call.</small>' : ''}</div>`}
        <div class="row"><div class="sp"></div><button type="button" class="btn small danger" data-act="sy-cmd-del" data-i="${num(i)}">Remove this command</button></div></section>`; };
    const kinds = e.name ? '' : `<h4>How is the system reached?</h4><p class="muted small">This is only the technique of the connection. Whether KORA reads or writes is set for each command further down.</p>
        <div class="picks sy-kinds">${kind('rest', 'REST or OData', 'A program with a web interface: CRM, shop, accounting, ticket system. Nearly always this one, for reading and for writing.')}${kind('mailbox', 'Mailbox over IMAP', 'A mail account. KORA reads mails and writes drafts; it never sends.')}${kind('mcp', 'MCP server', 'A program that offers its tools over MCP, the Model Context Protocol.')}${kind('a2a', 'A2A agent', 'An AI agent of another vendor, reached over A2A, the Agent2Agent protocol.')}</div>`;
    const wire = () => {
      $$('#sy-left [data-sy]').forEach(el => { el[el.tagName === 'SELECT' || el.type === 'checkbox' || el.type === 'radio' ? 'onchange' : 'oninput'] = () => this.sysInput(el); if (el.type === 'text' && /name$|^gateway$/.test(el.dataset.sy)) el.onchange = () => this.sysInput(el, true); });
      $$('input[name=sy-kind]').forEach(el => { el.onchange = () => { e.spec = this.sysBlank(el.value, e.spec); e.secrets = {}; e.provider = ''; e.userTyped = false; this.sysForm(); this.sysSoon(); }; });
    };
    if (k.kind === 'mailbox') {
      const pv = SY_MAIL.find(x => x[0] === (e.provider || '')) || SY_MAIL[SY_MAIL.length - 1], lv = spec.draft_level === 'act' ? 'act' : 'draft';
      $('#sy-left').innerHTML = kinds + `<h4>Mailbox</h4>
        <div class="sy-row"><div class="field"><label>Provider</label><select data-sy="mb.provider"><option value="">Choose …</option>${asOpts(SY_MAIL.map(x => [x[0], x[1]]), e.provider || (spec.host ? 'other' : ''))}</select></div>
        <div class="field"><label>Mail server (IMAP)</label>${inp('addr', esc(spec.host ?? ''), 'placeholder="imap.example.com" maxlength="253"')}<small class="muted">Always encrypted, port 993.</small></div></div>
        ${e.provider && pv[3] ? note(e.provider === 'ms' ? 'warn' : '', pv[3]) : ''}
        <div class="sy-row"><div class="field"><label>Mail address</label>${inp('mb.address', esc(spec.address ?? ''), 'placeholder="office@example.com" maxlength="254"')}</div>
        <div class="field"><label>Password</label><input type="password" data-sy="secret.password_env" autocomplete="new-password" spellcheck="false" value="${esc(e.secrets.password_env || '')}" placeholder="${e.name ? 'Leave empty to keep the stored one' : ''}"></div></div>
        <div class="field"><label>User name, if it is not the mail address</label><input type="text" data-sy="mb.user" autocomplete="off" spellcheck="false" autocapitalize="none" value="${esc(e.userTyped ? e.secrets.user_env || '' : '')}"></div>
        <p class="muted small">What you enter here is stored encrypted when the system is docked, sent only to this address, and never shown again.</p>
        <h4>What KORA may do in this mailbox</h4><ul class="as-can"><li>Find and read mails. A mail is never marked as read, and trash, spam and drafts are left out.</li><li>Write a draft into the drafts folder. You send it yourself from your mail program.</li><li>KORA cannot send, delete or move a mail. There is no command for it.</li></ul>
        <div class="picks as-two"><label class="pick"><input type="radio" name="sy-mb-level" data-sy="mb.level" value="draft" ${lv === 'draft' ? 'checked' : ''}><span><b>A person approves each draft in KORA first</b><small>The draft waits on the page Approvals and reaches the drafts folder after the approval.</small></span></label>
        <label class="pick"><input type="radio" name="sy-mb-level" data-sy="mb.level" value="act" ${lv === 'act' ? 'checked' : ''}><span><b>Drafts go into the drafts folder at once</b><small>Sending it from the mail program is the approval.</small></span></label></div>
        <div class="sy-row section"><div class="field"><label>Short name</label>${inp('gateway', esc(spec.gateway ?? ''), `maxlength="40" placeholder="mail" ${e.name ? 'disabled' : ''}`)}<small class="muted">Lower case, no spaces. Skills name the system by it.</small></div>
        <div class="field"><label>Drafts folder, if KORA does not find it</label>${inp('mb.drafts', esc(spec.drafts_folder ?? ''), 'maxlength="200"')}</div></div>
        ${note('warn', 'The text of the mails a skill reads is sent to the AI model you chose in step 2. Dock a mailbox only if that is allowed for its mails.')}`;
      return wire();
    }
    $('#sy-left').innerHTML = (e.name ? '' : kinds + `
        <p class="muted small sy-ex"><span>Not sure what belongs where?</span> <button type="button" class="btn small" data-act="sy-example">Fill in an example</button></p>`) +
      `<h4>Connection</h4><div class="sy-row"><div class="field"><label>Short name</label>${inp('gateway', esc(spec.gateway ?? ''), `maxlength="40" placeholder="crm" ${e.name ? 'disabled' : ''}`)}<small class="muted">Lower case, no spaces. Skills name the system by it.</small></div>
      <div class="field"><label>What the system holds</label>${inp('description', esc(spec.description ?? ''), 'maxlength="300"')}</div></div>
      <div class="field"><label>${k.kind === 'a2a' ? 'Address of the agent card' : 'Address'}</label>${inp('addr', esc(spec[k.addr] ?? ''), 'placeholder="https://" maxlength="2000"')}</div>
      <div class="field"><label>How KORA signs in</label>${known ? `<select data-sy="authtype">${asOpts(SY_AUTH, at)}</select>` : `<p class="muted">This sign-in is set in the advanced view.</p>`}</div>
      ${known && at !== 'none' ? `<div class="sy-row">${at === 'api_key' ? `<div class="field"><label>Name of the header</label>${inp('auth.header', esc(auth.header ?? ''))}</div>` : ''}${at === 'oauth2' ? `<div class="field"><label>Address that issues the token</label>${inp('auth.token_url', esc(auth.token_url ?? ''), 'placeholder="https://"')}</div><div class="field"><label>Scope, if the service asks for one</label>${inp('auth.scope', esc(auth.scope ?? ''))}</div>` : ''}
        ${secret('key_env', 'API key')}${secret('token_env', 'Token')}${secret('user_env', 'User name')}${secret('password_env', 'Password')}${secret('client_id_env', 'Client id')}${secret('client_secret_env', 'Client secret')}</div>
        <p class="muted small">What you enter here is stored encrypted when the system is docked, sent only to this address, and never shown again.</p>` : ''}
      <h4>${k.kind === 'mcp' ? 'Tools' : 'Commands'}</h4><p class="muted small">A command is one thing KORA may do in this system. A skill can use only the commands it lists.</p>
      ${cmds.map(one).join('') || '<p class="muted">No command yet.</p>'}<button type="button" class="btn small" data-act="sy-cmd-add">${icon('plus')}Add a command</button>`;
    wire();
  },
  sysPar(i, j, pn, p) {
    return `<div class="sy-par"><input type="text" data-sy="par.${num(i)}.${num(j)}.name" value="${esc(pn)}" spellcheck="false" autocapitalize="none" aria-label="Name of the value" placeholder="Name" maxlength="60"><input type="text" data-sy="par.${num(i)}.${num(j)}.description" value="${esc(p.description ?? '')}" aria-label="What the value means" placeholder="What it means" maxlength="300"><select data-sy="par.${num(i)}.${num(j)}.type" aria-label="Kind of value">${asOpts(SY_TYPE, SY_TYPE.some(x => x[0] === p.type) ? p.type : 'string')}</select><label class="check"><input type="checkbox" data-sy="par.${num(i)}.${num(j)}.required" ${p.required ? 'checked' : ''}> <span>required</span></label><button type="button" class="btn small" data-act="sy-par-del" data-i="${num(i)}" data-j="${num(j)}" aria-label="Remove the value">${icon('x')}</button></div>`;
  },
  sysInput(el, done) {
    const e = S.sysEdit, spec = e.spec, k = this.sysKeys(spec), [a, b, c, d] = el.dataset.sy.split('.'), v = el.type === 'checkbox' ? el.checked : el.value.trim();
    const put = (o, key, val) => { if (val === '' || val === false) delete o[key]; else o[key] = val; };
    e.touched = true;
    const rename = (o, from, to) => Object.fromEntries(Object.entries(o).map(([n, x]) => [n === from ? to : n, x]));
    let redraw = false;
    if (a === 'gateway') { spec.gateway = v; if (!e.name && spec.auth) this.sysAuth(spec, spec.auth.type || 'none'); }
    else if (a === 'description') spec.description = v;
    else if (a === 'addr') put(spec, k.addr, v);
    else if (a === 'authtype') { this.sysAuth(spec, v); e.secrets = {}; redraw = true; }
    else if (a === 'auth') put(spec.auth, b, v);
    else if (a === 'secret') e.secrets[b] = el.value;
    else if (a === 'mb') {
      if (b === 'provider') { e.provider = v; const pv = SY_MAIL.find(x => x[0] === v); if (pv && pv[2]) spec.host = pv[2]; redraw = true; }
      else if (b === 'address') { put(spec, 'address', v); if (!e.userTyped) e.secrets.user_env = v; }
      else if (b === 'user') { e.userTyped = !!v; e.secrets.user_env = v || spec.address || ''; }
      else if (b === 'level') { if (v === 'act') spec.draft_level = 'act'; else delete spec.draft_level; }
      else if (b === 'drafts') put(spec, 'drafts_folder', v);
    }
    else {
      const names = Object.keys(spec[k.cmds] || {}), name = names[+b], cmd = spec[k.cmds][name];
      if (a === 'cmd' && c === 'name') { if (!done) return; if (v && v !== name && !names.includes(v)) spec[k.cmds] = rename(spec[k.cmds], name, v); else el.value = name; }
      else if (a === 'cmd') { put(cmd, c, v); if (c === 'level') redraw = true; if (k.kind === 'rest' && (c === 'method' || c === 'path')) this.sysFit(cmd); }
      else if (d === 'name') { const ps = Object.keys(cmd.params || {}), pn = ps[+c]; if (!done) return; if (v && v !== pn && !ps.includes(v)) { cmd.params = rename(cmd.params, pn, v); if (k.kind === 'rest') this.sysFit(cmd); } else el.value = pn; }
      else { const ps = Object.keys(cmd.params || {}), pn = ps[+c]; if (!cmd.params[pn] || typeof cmd.params[pn] !== 'object') cmd.params[pn] = {type: 'string'}; put(cmd.params[pn], d, v); }
    }
    if (redraw) this.sysForm();
    this.sysSoon();
  },
  sysAct(what, el) {
    const e = S.sysEdit, spec = e.spec, k = this.sysKeys(spec), free = (have, base) => { let n = base, i = 2; while (have.includes(n)) n = base + i++; return n; };
    e.touched = true;
    const names = Object.keys(spec[k.cmds] || {}), cmd = el && el.dataset.i !== undefined ? spec[k.cmds][names[+el.dataset.i]] : null;
    if (what === 'cmd-add') { spec[k.cmds] = {...(spec[k.cmds] || {}), [free(names, k.kind === 'mcp' ? 'tool' : 'thing.list')]: k.kind === 'rest' ? {description: '', path: '/'} : {description: ''}}; }
    else if (what === 'cmd-del') { if (el.dataset.sure !== '1') { el.dataset.sure = '1'; el.innerHTML = '<span>Click again to remove it</span>'; return; } delete spec[k.cmds][names[+el.dataset.i]]; }
    else if (what === 'par-add') { cmd.params = {...(cmd.params || {}), [free(Object.keys(cmd.params || {}), 'value')]: {type: 'string'}}; if (k.kind === 'rest') this.sysFit(cmd); }
    else if (what === 'par-del') { delete cmd.params[Object.keys(cmd.params)[+el.dataset.j]]; if (!Object.keys(cmd.params).length) delete cmd.params; if (k.kind === 'rest') this.sysFit(cmd); }
    this.sysForm(); this.sysSoon();
    if (what === 'cmd-add') { const all = $$('#sy-left [data-sy$=".name"]').filter(x => x.dataset.sy.startsWith('cmd.')); const last = all.pop(); if (last) { last.focus(); last.select(); } }
  },
  async sysExample() {
    const k = (S.conn || {}).docking || {}, kind = this.sysKeys(S.sysEdit.spec).kind, t = (k.templates || []).find(x => x.id === (kind === 'rest' ? 'rest-key' : kind));
    if (!t) return;
    const r = await api('POST', '/v1/admin/connections/systems/check', {text: t.text});
    if (!r.ok || !r.data.spec) return toast(why(r), 'bad');
    S.sysEdit.spec = r.data.spec; S.sysEdit.secrets = {}; S.sysEdit.touched = true; this.sysForm(); this.check();
  },
  async sysMode() {
    const e = S.sysEdit, r = await api('POST', '/v1/admin/connections/systems/check', e.mode === 'text' ? {text: e.text} : {spec: e.spec});
    if (!r.ok) return toast(why(r), 'bad');
    if (e.mode === 'text') { if (!r.data.spec) return toast('The form can show a description only once the text can be read. Correct what the check names first.', 'bad'); e.spec = r.data.spec; e.mode = 'form'; }
    else { e.text = r.data.text || ''; e.mode = 'text'; }
    this.sysDraw();
  },
  async check() {
    const e = S.sysEdit;
    if (!$('#sy-left') || !e) return;
    const r = await api('POST', '/v1/admin/connections/systems/check', e.mode === 'text' ? {text: e.text} : {spec: e.spec});
    if (!$('#sy-check')) return;
    if (!r.ok || !r.data.ok) {
      const p = r.ok ? r.data.problems || [] : problems(r), head = r.ok ? r.data.message : why(r);
      $('#sy-check').innerHTML = e.mode !== 'text' && !e.name && !e.touched ? note('', 'Fill in the connection on the left. What KORA understood appears here as you type.')
        : note('bad', ui(head) + (p.length ? `<ul>${p.map(x => `<li>${ui(x)}</li>`).join('')}</ul>` : ''));
      $('#sy-submit').disabled = true; return;
    }
    const x = r.data, ch = x.changes || {}, blocked = x.blocked || [];
    const sec = Object.entries(x.secrets || {}).map(([n, o]) => `<div><b class="mono">${esc(n)}</b><small class="muted">used only for ${sentTo(o)}</small></div>`).join('');
    const delta = x.exists ? [ch.targets ? note('warn', `Calls go to ${esc(ch.targets.to.join(', '))} instead of ${esc(ch.targets.from.join(', '))}. Secrets entered for the old address are not sent there and have to be entered again.`) : '',
      ch.sign_in ? note('warn', `Sign-in changes from ${esc(ch.sign_in.from)} to ${esc(ch.sign_in.to)}.`) : '',
      ch.sign_in_address ? note('warn', `Sign-in goes to ${(ch.sign_in_address.to ? esc(ch.sign_in_address.to) : ui('no address'))} instead of ${(ch.sign_in_address.from ? esc(ch.sign_in_address.from) : ui('no address'))}. That address gets the client id and the client secret, and where KORA signs in as the person, their sign-in.`) : '',
      (ch.auth || []).length ? note('warn', 'Sign-in settings change: ' + esc(ch.auth.join(', '))) : '',
      (ch.removed || []).length ? note('warn', 'Removed: ' + esc(ch.removed.join(', '))) : '',
      (ch.levels || []).map(l => note('warn', `${esc(l.command)}: ${esc(l.from)} becomes ${esc(l.to)}`)).join(''),
      (ch.changed || []).map(c => note('warn', c.from === c.to ? `${esc(c.command)} changes (${esc((c.keys || []).join(', '))})` : `${esc(c.command)} was ${esc(c.from)} and becomes ${esc(c.to)}`)).join(''),
      (ch.settings || []).length ? note('', 'Other settings change: ' + esc(ch.settings.join(', '))) : '',
      (ch.added || []).length ? note('', 'New: ' + esc(ch.added.map(a => a.command).join(', '))) : ''].join('') : '';
    const hints = (x.notes || []).map(n => note('warn', esc(n))).join('');
    $('#sy-check').innerHTML = (blocked.length ? note('bad', `Skills use what this change takes away:<ul>${blocked.map(b => `<li>${esc(b)}</li>`).join('')}</ul>`) : note('ok', x.exists ? `Fits. This changes ${esc(x.name)}.` : `Fits. This docks ${esc(x.name)}.`)) + ((x.commands || []).length || x.kind === 'mcp' || x.kind === 'a2a' ? '' : SY_EMPTY) + delta + hints +
      `<dl class="kv"><dt>Kind</dt><dd>${esc(x.kind)}</dd><dt>Calls go to</dt><dd>${sentTo(x.targets)}</dd>${(x.sign_in || {}).address ? `<dt>Signs in at</dt><dd class="mono">${esc(x.sign_in.address)}</dd>` : ''}</dl>
      <h4>Secrets of this system</h4><div class="creds plain">${sec || '<p class="muted">None.</p>'}</div>
      <h4>Commands</h4><table><tbody>${(x.commands || []).map(c => `<tr><td><span class="mono">${esc(x.name)}.${esc(c.name)}</span><small>${esc(c.description || '')}</small></td><td class="mono small">${esc(c.does || '')}</td><td>${level(c.level)}</td></tr>`).join('')}</tbody></table>
      <p class="muted small">A skill can use a command only when it lists it, and people only through the roles that name the skill.</p>`;
    $('#sy-submit').disabled = blocked.length > 0;
    S.sysEdit.checked = x.name;
  },
  async submit() {
    const e = S.sysEdit, r = await api('POST', '/v1/admin/connections/systems', {...(e.mode === 'text' ? {text: e.text} : {spec: e.spec}), expect: e.version});
    if (!r.ok) { const p = problems(r); return toast(why(r) + (p.length ? ' ' + p.join(' · ') : ''), 'bad'); }
    const typed = e.mode === 'text' ? [] : Object.entries(e.secrets || {}).filter(([f, v]) => v && (e.spec.auth || {})[f]);
    let failed = 0;
    if (r.data.status !== 'pending') for (const [f, v] of typed) { const x = await api('POST', `/v1/admin/connections/systems/${encodeURIComponent(r.data.name)}/secrets/${encodeURIComponent(e.spec.auth[f])}`, {value: v}); if (!x.ok) failed++; }
    closeDialog();
    await this.load();
    if (r.data.status === 'pending') return toast(typed.length ? `The change to ${data(r.data.name)} is waiting for a second person. Enter its secrets once it is released; they were not stored.` : `The change to ${data(r.data.name)} is waiting for a second person.`, 'ok');
    toast(failed ? `${data(r.data.name)} is docked, but a secret could not be stored. Enter it again.` : typed.length ? `${data(r.data.name)} is docked and its secrets are stored. Test the connection now.` : `${data(r.data.name)} is docked. Enter its secrets now.`, failed ? 'warn' : 'ok');
    this.open(r.data.name);
  },
  async remove(name) {
    const four = ((S.conn || {}).docking || {}).four_eyes;
    if (await ask2(`Remove ${data(name)}?`, four ? 'A proposal: the system and its secrets are removed once a second person has released it.' : 'The system and its secrets are removed. Skills cannot use its commands any more.', 'Remove', {danger: true}) === null) return;
    const r = await api('POST', `/v1/admin/connections/systems/${encodeURIComponent(name)}/remove`);
    if (!r.ok) { const p = problems(r); return toast(why(r) + (p.length ? ' ' + p.join(' · ') : ''), 'bad'); }
    closeDialog(); S.gw = null; this.load();
    toast(r.data.status === 'pending' ? `Removing ${data(name)} is waiting for a second person.` : `${data(name)} is removed.`, 'ok');
  },
  // ---- secrets: they go in once and never come back
  secretPath(el) {
    const o = encodeURIComponent(el.dataset.owner), n = encodeURIComponent(el.dataset.name);
    return el.dataset.of === 'model' ? `/v1/admin/connections/models/${o}/secrets/${n}` : `/v1/admin/connections/systems/${o}/secrets/${n}`;
  },
  secret(el) {
    const path = this.secretPath(el), label = el.dataset.of === 'model' ? (KEY_NAMES[el.dataset.name] || el.dataset.name) : el.dataset.name;
    const d = dialog(`${dlgHead('', 'Enter ' + esc(label), 'for ' + esc(el.dataset.owner))}<div class="content"><p class="muted">Stored encrypted in KORA's secret store and used only for the address it is entered for. It can be replaced or removed, never read again.</p>
      <div class="field"><label for="sec-v">Value</label><input type="password" id="sec-v" maxlength="8000" autocomplete="new-password" spellcheck="false"></div></div>
      <footer><button class="btn" data-act="close2">Cancel</button><button class="btn primary" id="sec-ok">Save</button></footer>`, 'narrow', true);
    $('#sec-v', d).focus();
    const save = async () => {
      const v = $('#sec-v', d).value;
      if (!v) return;
      const r = await api('POST', path, {value: v});
      $('#sec-v', d).value = '';
      if (!r.ok) return toast(why(r), 'bad');
      d.close(); toast(`${data(label)} is stored.`, 'ok'); this.reopen();
    };
    $('#sec-ok', d).onclick = e => once(e.currentTarget, save);
    $('#sec-v', d).onkeydown = e => { if (e.key === 'Enter') once($('#sec-ok', d), save); };
  },
  async secretDrop(el) {
    if (await ask2(`Remove ${data(el.dataset.name)}?`, 'Calls that need it fail until it is entered again.', 'Remove', {danger: true}) === null) return;
    const r = await api('POST', this.secretPath(el) + '/remove');
    if (!r.ok) return toast(why(r), 'bad');
    toast('Removed.', 'ok'); this.reopen();
  },
  // ---- the models of the AI engine
  key(alias) {
    const d = S.conn || {}, k = d.docking || {}, m = ((d.ai || {}).models || []).find(x => x.model === alias);
    if (!m) return;
    S.gw = null; S.aiKey = alias;
    const key = m.key || {}, missing = key.missing || [];
    const rows = this.creds((key.kinds || []).map(n => ({label: KEY_NAMES[n] || n, name: n, owner: m.model, of: 'model', badge: missing.includes(n) ? '<span class="badge warn dot">missing</span>' : keyBadge(key), set: key.from === 'store' || (!missing.includes(n) && !!key.updated), updated: key.updated, by: key.updated_by, origins: key.origins || [key.origin], can: k.can && key.enterable})));
    dialog(dlgHead(`<span class="skill-ic big">${icon('pulse')}</span>`, `Key for ${esc(m.model)}`, esc(m.platform || '') + ' · ' + esc(m.model_id || '')) +
      `<div class="content"><p class="muted">Every model on the same address shares this key. A key from the environment of the server comes first and is not changed here.</p><div class="creds">${rows || '<p class="muted">This model needs no key.</p>'}</div><div id="gw-test"></div></div>
      <footer>${k.can ? `<button class="btn" data-act="ai-test" data-model="${esc(m.model)}">Test</button>` : ''}<div class="sp"></div><button class="btn" data-act="close">Close</button></footer>`);
  },
  async testModel(alias) {
    const box = $('#dialog').open && $('#gw-test') ? $('#gw-test') : $('#ai-test');
    if (box) box.innerHTML = '<p class="muted pad">Asking the model …</p>';
    const r = await api('POST', `/v1/admin/connections/models/${encodeURIComponent(alias)}/test`);
    if (!box.isConnected) return;
    box.innerHTML = `<div class="pad">${!r.ok ? note('bad', esc(why(r))) : r.data.ok ? note('ok', `<b>${esc(alias)}</b> answered in ${num(r.data.ms)} ms (${num(r.data.tokens)} tokens).`) : note('bad', `<b>${esc(alias)}</b>: ${(r.data.detail ? esc(r.data.detail) : ui('no answer'))}`)}</div>`;
  },
  models() {
    const ai = (S.conn || {}).ai || {}, set = ai.settings || {models: {}}, four = ((S.conn || {}).docking || {}).four_eyes;
    S.aiRows = Object.entries(set.models || {}).map(([alias, spec]) => ({alias, orig: alias, spec: {...spec}}));
    S.aiOrch = set.orchestrator_model || '';
    dialog(dlgHead(`<span class="skill-ic big">${icon('pulse')}</span>`, 'Models of the AI engine', four ? 'A proposal. It applies once a second person has released it.' : 'Applies at once. Keys are entered afterwards.') +
      `<div class="content"><p class="muted">Models named here are added to the ones from the configuration file; the same name replaces it. Any vendor works: Claude on its platforms, and every endpoint that speaks the OpenAI chat format.</p>
      <div id="ai-rows"></div><div class="row"><button class="btn small" data-act="ai-add" data-p="anthropic">${icon('plus')}Claude API</button><button class="btn small" data-act="ai-add" data-p="openai">${icon('plus')}OpenAI</button><button class="btn small" data-act="ai-add" data-p="azure">${icon('plus')}Azure OpenAI</button><button class="btn small" data-act="ai-add" data-p="other">${icon('plus')}Other endpoint</button></div>
      <h4>Orchestrator</h4><div class="field"><label for="ai-orch">The model that plans every request (it must be a strong one)</label><select id="ai-orch"></select></div></div>
      <footer><div class="sp"></div><button class="btn" data-act="close">Cancel</button><button class="btn primary" data-act="ai-save">${four ? 'Submit proposal' : 'Save'}</button></footer>`, 'wide');
    this.modelRows();
  },
  modelRows() {
    const ai = (S.conn || {}).ai || {}, opt = (list, cur) => list.map(v => `<option value="${esc(v)}" ${v === cur ? 'selected' : ''}>${esc(v)}</option>`).join('');
    $('#ai-rows').innerHTML = S.aiRows.map((r, i) => { const s = r.spec, open = s.engine === 'openai', engines = opt(ai.platforms || [], s.engine), grades = opt(['', ...(ai.qualities || [])], s.quality || ''); return `<div class="model-row" data-i="${num(i)}">
      <div class="field"><label>Name used in skills</label><input type="text" data-f="alias" maxlength="40" value="${esc(r.alias)}" autocapitalize="none" spellcheck="false"></div>
      <div class="field"><label>Platform</label><select data-f="engine">${engines}</select></div>
      <div class="field"><label>Model id at the platform</label><input type="text" data-f="id" maxlength="200" value="${esc(s.id || '')}" spellcheck="false"></div>
      <div class="field"><label>Quality</label><select data-f="quality">${grades}</select></div>
      <div class="field all"><label>Earlier names that keep working</label><input type="text" data-f="formerly" maxlength="220" value="${esc((s.formerly || []).join(', '))}" data-was="${esc((s.formerly || []).join(', '))}" autocapitalize="none" spellcheck="false"><small class="muted">A model that gets a new name answers to its earlier one too, so skills that still write it keep running. To rename a model of the configuration file, enter it here under the new name and put its old name in this field.</small></div>
      ${open ? `<div class="field wide"><label>Address of the endpoint (empty: OpenAI itself)</label><input type="text" data-f="base_url" maxlength="2000" value="${esc(s.base_url || '')}" spellcheck="false"></div>
      <div class="field"><label>API version (Azure only)</label><input type="text" data-f="api_version" maxlength="40" value="${esc(s.api_version || '')}" spellcheck="false"></div>
      <div class="field"><label>Key</label><select data-f="no_key"><option value="">needs a key</option><option value="1" ${s.no_key ? 'selected' : ''}>no key (local server)</option></select></div>` : ''}
      <button class="btn small danger" data-act="ai-del" data-i="${num(i)}">Remove</button></div>`; }).join('') || '<p class="muted">No model is set here. The ones from the configuration file apply.</p>';
    $$('#ai-rows [data-f]').forEach(el => { el.onchange = () => { this.readRows(); if (el.dataset.f === 'engine' || el.dataset.f === 'alias' || el.dataset.f === 'quality' || el.dataset.f === 'formerly') this.modelRows(); }; });
    const names = [...new Set([...((ai.models || []).filter(m => !S.aiRows.some(r => r.alias === m.model) && m.quality === 'strong' && m.source !== 'dashboard').map(m => m.model)), ...S.aiRows.filter(r => r.alias && r.spec.quality === 'strong').map(r => r.alias)])];
    $('#ai-orch').innerHTML = `<option value="">as in the configuration file (${esc(ai.orchestrator_file || '–')})</option>` + opt(names, S.aiOrch);
    $('#ai-orch').onchange = () => { S.aiOrch = $('#ai-orch').value; };
  },
  readRows() {
    $$('#ai-rows .model-row').forEach(row => {
      const r = S.aiRows[+row.dataset.i], s = r.spec;
      $$('[data-f]', row).forEach(el => {
        const f = el.dataset.f, v = el.value.trim();
        if (f === 'alias') {
          if (r.orig && v && v !== r.alias && r.alias === r.orig) {        // 1.39.1: renamed: the earlier name keeps working
            s.formerly = [...new Set([...(s.formerly || []), r.orig])].slice(0, 5);
            if (S.aiOrch === r.orig) S.aiOrch = v;
          }
          r.alias = v;
          if (s.formerly) { s.formerly = s.formerly.filter(x => x !== v); if (!s.formerly.length) delete s.formerly; }
        }
        else if (f === 'formerly') {
          if (el.value !== el.dataset.was) { const l = [...new Set(v.toLowerCase().split(/[\s,;]+/).filter(x => x && x !== r.alias))].slice(0, 5); if (l.length) s.formerly = l; else delete s.formerly; }
        }
        else if (f === 'no_key') { if (v) s.no_key = true; else delete s.no_key; }
        else if (v) s[f] = v; else delete s[f];
      });
      if (s.engine !== 'openai') ['base_url', 'url', 'api_version', 'no_key', 'oauth', 'headers', 'token_param', 'send_model'].forEach(f => delete s[f]);
    });
  },
  addModel(p) {
    this.readRows();
    const spec = p === 'anthropic' ? {engine: 'anthropic', quality: 'strong'} : p === 'azure' ? {engine: 'openai', quality: 'strong', api_version: '2024-10-21'} : {engine: 'openai', quality: 'strong'};
    S.aiRows.push({alias: '', spec});
    this.modelRows();
    const last = $$('#ai-rows [data-f="alias"]').pop();
    if (last) last.focus();
  },
  delModel(i) { this.readRows(); S.aiRows.splice(i, 1); this.modelRows(); },
  async saveModels() {
    this.readRows();
    if (S.aiRows.some(r => !r.alias)) return toast('Every model needs a name.', 'bad');
    if (new Set(S.aiRows.map(r => r.alias)).size !== S.aiRows.length) return toast('Two models have the same name.', 'bad');
    const r = await api('POST', '/v1/admin/connections/models', {models: Object.fromEntries(S.aiRows.map(x => [x.alias, x.spec])), orchestrator_model: S.aiOrch || null});
    if (!r.ok) { const p = problems(r); return toast(why(r) + (p.length ? ' ' + p.join(' · ') : ''), 'bad'); }
    closeDialog(); this.load();
    toast(r.data.status === 'pending' ? 'The change to the models is waiting for a second person.' : 'The models are changed. Enter the keys that are missing.', 'ok');
    repriced(r.data.prices);
  },
  // ---- changes that wait for a second person
  change(id) {
    const k = (S.conn || {}).docking || {}, c = (k.changes || []).find(x => x.id === id);
    if (!c) return;
    S.gw = null; S.aiKey = null;
    const s = c.summary || {}, ch = s.changes || {};
    const facts = c.kind === 'models' ? [['New models', (ch.added || []).join(', ')], ['Changed', (ch.changed || []).join(', ')], ['Removed', (ch.removed || []).join(', ')], ['Requests go to', (ch.endpoints || []).join(', ')], ['Sign-in goes to', (ch.sign_in || []).join(', ')], ['Orchestrator', ch.orchestrator ? `${ch.orchestrator.from || 'as in the file'} → ${ch.orchestrator.to || 'as in the file'}` : '']]
      : c.kind === 'mirror' ? [['Skill texts are pushed to', (s.to || {}).address || 'nowhere any more'], ['Until now', (s.from || {}).address || 'nowhere'], ['Branch', (s.to || {}).branch], ['User name', (s.to || {}).user], ['Names in commits', s.to ? (s.to.people ? 'who proposed and who released' : 'left out') : '']]
      : [['Kind', s.kind], ['Calls go to', (s.targets || []).join(', ')], ['Signs in at', (s.sign_in || {}).address], ['Commands', s.commands],
        ['New', (ch.added || []).map(a => a.command + ' (' + a.level + (a.does ? ', ' + a.does : '') + ')').join(', ')], ['Removed', (ch.removed || []).join(', ')],
        ['Levels', (ch.levels || []).map(l => l.command + ': ' + l.from + ' → ' + l.to).join(', ')],
        ['Changed commands', (ch.changed || []).map(x => x.from === x.to ? x.command + ' (' + (x.keys || []).join(', ') + ')' : x.command + ': ' + x.from + ' → ' + x.to).join('; ')],
        ['Address', ch.targets ? `${ch.targets.from.join(', ')} → ${ch.targets.to.join(', ')}` : ''],
        ['Sign-in', ch.sign_in ? `${ch.sign_in.from} → ${ch.sign_in.to}` : ''],
        ['Sign-in address', ch.sign_in_address ? `${ch.sign_in_address.from || 'none'} → ${ch.sign_in_address.to || 'none'}` : ''],
        ['Sign-in settings', (ch.auth || []).join(', ')], ['Other settings', (ch.settings || []).join(', ')]];
    const pretty = t => { if (c.kind === 'system' || !t) return t || ''; try { return JSON.stringify(JSON.parse(t), null, 2); } catch (e) { return t; } };
    const text = pretty(c.text), before = pretty(c.before);
    const hints = (s.notes || []).map(n => note('warn', esc(n))).join('');
    const body = !text ? '' : before ? `<h4>What changes in the text</h4>${diff(before, text)}` : `<h4>${ui({models: 'Models', mirror: 'Repository'}[c.kind] || 'Description of the system')}</h4><pre class="code">${esc(text)}</pre>`;
    dialog(dlgHead(`<span class="skill-ic big">${icon('check')}</span>`, esc(changeTitle(c)), `proposed by ${esc(c.proposed_by)} ${ago(c.proposed)}`, `<span class="badge warn dot">waiting</span>`) +
      `<div class="content">${c.mine && k.four_eyes ? note('', 'Your proposal. Another person with the right releases it.') : ''}
      <dl class="kv">${facts.filter(f => f[1] !== '' && f[1] !== undefined && f[1] !== null).map(f => `<dt>${f[0]}</dt><dd>${esc(f[1])}</dd>`).join('')}</dl>
      ${hints}${body}</div>
      <footer>${c.mine ? `<button class="btn" data-act="chg-do" data-id="${num(c.id)}" data-d="withdraw">Withdraw</button>` : ''}<div class="sp"></div><button class="btn" data-act="close">Close</button>${c.may_release ? `<button class="btn danger" data-act="chg-do" data-id="${num(c.id)}" data-d="reject">Reject</button><button class="btn primary" data-act="chg-do" data-id="${num(c.id)}" data-d="approve">Release</button>` : ''}</footer>`, 'wide');
  },
  async decide(id, decision) {
    const r = await api('POST', `/v1/admin/connections/changes/${id}/${decision}`);
    if (!r.ok) { const p = problems(r); return toast(why(r) + (p.length ? ' ' + p.join(' · ') : ''), 'bad'); }
    closeDialog(); await this.load();
    toast(decision === 'approve' ? 'Released. It applies now.' : decision === 'reject' ? 'Rejected.' : 'Withdrawn.', 'ok');
    if (decision === 'approve' && r.data.name && r.data.secrets) this.open(r.data.name);
  },
  tick() { if (S.n % 10 === 0 && !$('#dialog').open) this.load(); },
};

// ---- audit (admin)
V.audit = {
  async enter() {
    $('#view').innerHTML = head('Audit log', 'Who did what and when. What other people asked, the arguments of their calls and their notes are not shown here.') +
      `<div class="toolbar"><select id="au-k" aria-label="Kind"><option value="">Everything</option><option value="ask">Requests</option><option value="gateway.">Gateway calls</option><option value="approval.">Approvals</option><option value="admission.">Refusals</option><option value="guard.">Guard</option><option value="skill.">Skill library</option><option value="schedule.">Schedule</option></select>
        <input type="search" id="au-u" placeholder="Person" aria-label="Person"><button class="btn" data-act="audit-load">Show</button></div><section class="card"><div class="body flush scroll" id="au"></div></section>`;
    $('#au-k').onchange = () => this.load();
    await this.load();
  },
  async load() {
    const k = $('#au-k').value, u = $('#au-u').value.trim();
    const rows = await get('/v1/admin/audit?limit=200' + (k ? '&kind=' + encodeURIComponent(k) : '') + (u ? '&user=' + encodeURIComponent(u) : '')) || [];
    S.auditRows = rows;
    if (!$('#au')) return;
    const brief = d => Object.entries(d || {}).filter(([, v]) => v !== null && typeof v !== 'object').slice(0, 4).map(([a, b]) => `${a}: ${b}`).join(' · ');
    $('#au').innerHTML = rows.length ? `<table><thead><tr><th>When</th><th>Who</th><th>What</th><th>Skill</th><th>Details</th></tr></thead><tbody>` +
      rows.map(r => `<tr class="click" data-act="audit" data-id="${r.id}"><td class="mono">${day(r.ts)}</td><td>${esc(r.user || '–')}</td><td><span class="badge ${/denied|error|failed|rejected|suspect|blocked/.test(r.kind) ? 'warn' : ''}">${esc(r.kind)}</span></td><td>${esc(r.skill || '')}${r.job ? `<small>job #${r.job}</small>` : ''}</td><td><small>${esc(brief(r.detail))}</small></td></tr>`).join('') + '</tbody></table>'
      : empty('No entries', 'Nothing matches the filter.');
  },
  open(id) {
    const r = (S.auditRows || []).find(x => x.id === id);
    if (!r) return;
    dialog(dlgHead(`<span class="skill-ic big">${icon('list')}</span>`, esc(r.kind), `${esc(r.user || '–')} · ${day(r.ts)}`) + `<div class="content"><dl class="kv"><dt>Entry</dt><dd>#${r.id}</dd>${r.skill ? `<dt>Skill</dt><dd>${esc(r.skill)}</dd>` : ''}${r.job ? `<dt>Job</dt><dd>#${r.job}</dd>` : ''}</dl><h4>Details</h4><pre class="code">${esc(JSON.stringify(r.detail || {}, null, 2))}</pre></div><footer><div class="sp"></div><button class="btn" data-act="close">Close</button></footer>`);
  },
};

// ------------------------------------------------------------------ system (1.38): version, update, database, what it uses
const bytes = n => n === null || n === undefined ? '–' : n >= 1073741824 ? `${(n / 1073741824).toLocaleString(shown() || 'en', {maximumFractionDigits: 1})} GB` : n >= 1048576 ? `${Math.round(n / 1048576).toLocaleString(shown() || 'en')} MB` : `${Math.max(1, Math.round(n / 1024)).toLocaleString(shown() || 'en')} KB`;
const SY_DB = {sqlite: 'SQLite, one file in the data folder', postgresql: 'PostgreSQL', hana: 'SAP HANA'};
const SY_ROWS = {conversations: 'Conversations', turns: 'Questions', jobs: 'Jobs of skills', approvals: 'Approvals', audit: 'Entries in the audit log', usage: 'Usage records', skill_versions: 'Versions of skills', systems: 'Docked systems'};
const SY_UPDATE = './update.sh';
function lasted(sec) {
  const d = Math.floor(sec / 86400), h = Math.floor(sec % 86400 / 3600), m = Math.floor(sec % 3600 / 60);
  return d ? `${num(d)} d ${num(h)} h` : h ? `${num(h)} h ${num(m)} min` : `${num(m)} min`;
}
V.system = {
  async enter() {
    $('#view').innerHTML = head('System', 'Which version runs, whether a newer one exists, where the data lies and what this installation uses. Numbers and names only.') + '<div id="sys"><p class="muted">Loading …</p></div>';
    await this.load();
  },
  async load(fresh) {
    const d = await get('/v1/admin/system');
    if (!d || !$('#sys')) return;
    const u = fresh || d.update, db = d.database, mem = d.memory, disk = d.disk;
    const state = u.newer ? `<span class="badge ${u.security ? 'bad' : 'warn'} dot">${u.security ? `version ${esc(u.latest)} closes a security gap` : `version ${esc(u.latest)} is available`}</span>`
      : u.latest ? '<span class="badge ok dot">up to date</span>' : '<span class="badge">not checked yet</span>';
    const used = disk.total ? disk.total - disk.free : 0;
    const sz = d.sizes || {}, total = ['project', 'program', 'libraries'].reduce((n, k) => n + ((sz[k] || {}).size || 0), 0);
    $('#sys').innerHTML = `<div class="tiles"><div class="tile"><small>Version</small><b>${esc(d.version)}</b><em>${u.newer ? `<span>newest:</span> ${esc(u.latest)}` : u.latest ? 'up to date' : 'not checked yet'}</em></div>
      <div class="tile"><small>Running for</small><b>${lasted(d.uptime)}</b><em>${day(d.started)}</em></div>
      <div class="tile"><small>Database</small><b>${db.size === null ? esc(db.kind) : bytes(db.size)}</b><em>${esc(db.kind)}</em></div>
      <div class="tile"><small>Memory</small><b>${bytes(mem.now ?? mem.peak)}</b><em>${mem.limit ? `<span>limit</span> ${bytes(mem.limit)}` : mem.peak ? `<span>peak</span> ${bytes(mem.peak)}` : ''}</em></div></div>
      <section class="card section"><header><h2>Version and update</h2><div class="sp"></div>${state}</header><div class="body"><dl class="kv">
      <dt>This installation</dt><dd><b>${esc(u.current)}</b></dd>
      <dt>Newest version</dt><dd>${u.latest ? `<b>${esc(u.latest)}</b>${u.newer && u.released ? ` <small class="muted">released ${esc(u.released)}</small>` : ''}${u.newer && u.notes ? ` · <a href="${esc(u.notes)}" target="_blank" rel="noopener noreferrer">What is new</a>` : ''}` : '–'}</dd>
      <dt>Last check</dt><dd>${u.checked ? ago(u.checked) : 'never'}${u.error ? ` <span class="badge warn">${esc(u.error)}</span>` : ''}</dd>
      <dt>How it checks</dt><dd><span>${u.automatic ? 'Once a day.' : 'Only when you press the button.'}</span> <span>KORA reads one small file at</span> <span class="mono">${esc(u.source)}</span> <span>and sends nothing about this installation.</span></dd>
      </dl><div class="row end"><button class="btn ${u.newer ? '' : 'primary'}" data-act="update-check">Check for a newer version</button></div>
      <h4>How to update</h4><p class="muted small">KORA never installs anything by itself: a program that replaces itself would be a way in for others. Run this one line in the folder of the installation on the server. It fetches the new version, builds it and starts it on the same port. Your data stays: it lies in the data folder, not in the program.</p>
      <div class="once"><code id="sys-cmd" class="pre">${SY_UPDATE}</code><button class="btn" data-act="sys-copy">Copy</button></div>
      <p class="muted small"><span>Installed before version 1.41.1? Then the file is not there yet: run</span> <span class="mono">git pull</span> <span>once, and the line above works from then on.</span> <span>Started without Docker? Then update with git pull and start KORA again.</span></p></div></section>
      <div class="grid2 section"><section class="card"><header><h2>Database</h2></header><div class="body"><dl class="kv">
      <dt>Kind</dt><dd>${SY_DB[db.kind] || esc(db.kind)}</dd>
      ${db.where ? `<dt>File</dt><dd class="mono">${esc(db.where)}</dd>` : ''}${db.size === null ? '' : `<dt>Size</dt><dd>${bytes(db.size)}</dd>`}
      <dt>Content kept</dt><dd>${d.private ? 'No. Questions and answers are not stored.' : 'Yes. Questions and answers are stored.'}</dd>
      ${Object.keys(SY_ROWS).filter(k => db.rows[k] !== null && db.rows[k] !== undefined).map(k => `<dt>${SY_ROWS[k]}</dt><dd>${num(db.rows[k])}</dd>`).join('')}</dl></div></section>
      <section class="card"><header><h2>What it uses</h2><div class="sp"></div><button class="btn small" data-act="sys-load">Refresh</button></header><div class="body"><dl class="kv">
      <dt>Memory now</dt><dd>${bytes(mem.now)}${mem.limit && mem.now ? ` <small class="muted">${num(Math.round(mem.now / mem.limit * 100))} % <span>of the limit</span></small>${bar(mem.now, mem.limit)}` : ''}</dd>
      <dt>Memory at its peak</dt><dd>${bytes(mem.peak)}</dd>
      <dt>Processor time</dt><dd>${lasted(d.cpu.seconds)} <small class="muted"><span>since the start</span> · ${num(d.cpu.cores)} <span>cores</span>${d.cpu.load === null ? '' : ` · <span>load</span> ${d.cpu.load.toLocaleString(shown() || 'en', {maximumFractionDigits: 2})}`}</small></dd>
      <dt>Disk</dt><dd>${disk.total ? `${bytes(disk.free)} <span>free of</span> ${bytes(disk.total)}${bar(used, disk.total)}` : '–'}</dd>
      ${sz.project && sz.project.size !== null ? `<dt>This installation takes</dt><dd><b>${bytes(total)}</b>${sz.project.more || (sz.libraries || {}).more ? ' <small class="muted">or more</small>' : ''}<small class="muted"><span>project folder with skills, knowledge and data:</span> ${bytes(sz.project.size)} · <span>KORA itself:</span> ${bytes(sz.program.size)}${(sz.libraries || {}).size ? ` · <span>its libraries:</span> ${bytes(sz.libraries.size)}` : ''}</small>${d.container ? '<small class="muted">The container image is larger: it also holds Python and a small Linux.</small>' : ''}</dd>` : ''}
      <dt>Runs in</dt><dd><span>${d.container ? 'a container' : 'a process of its own'}</span> · <span>Python</span> ${esc(d.python)} · ${esc(d.platform)} ${esc(d.machine)}</dd>
      <dt>Skills and models</dt><dd>${num(d.counts.skills)} · ${num(d.counts.models)}</dd></dl></div></section></div>`;
  },
  async check() {
    const r = await api('POST', '/v1/admin/updates/check');
    if (!r.ok) return toast(why(r), 'bad');
    toast(r.data.error ? 'The check did not get an answer.' : r.data.newer ? 'A newer version is available.' : 'This installation is up to date.', r.data.error ? 'bad' : 'ok');
    S.status && delete S.status.update; await this.load(r.data); poll();
  },
};

// ------------------------------------------------------------------ users (who may sign in, with which roles)
const person = u => `<span class="avatar">${esc(u.user.slice(0, 2))}</span>`;
const gives = r => [r.admin && '<span class="badge violet">admin</span>', r.approver && '<span class="badge info">approver</span>', r.monitor && '<span class="badge">monitor</span>',
  r.skill_library && `<span class="badge">skill library: ${esc(r.skill_library)}</span>`, r.connections && '<span class="badge info">connections</span>'].filter(Boolean).join(' ');
function state(u) {
  if (!u.active) return '<span class="badge">disabled</span>';
  if (u.paused_until) return '<span class="badge warn" title="Too many failed sign-ins">paused</span>';
  if (u.must_change) return '<span class="badge warn">temporary password</span>';
  return '<span class="badge ok dot">active</span>';
}
function showOnce(title, text, value) {
  dialog(`<header><div><h2>${esc(title)}</h2></div></header><div class="content"><p class="muted">${esc(text)}</p><div class="once"><code id="once-v">${esc(value)}</code><button class="btn" data-act="copy-once">Copy</button></div></div>
    <footer><button class="btn primary" data-act="close2">Done</button></footer>`, 'narrow', true);
}
const copy = text => navigator.clipboard && navigator.clipboard.writeText ? navigator.clipboard.writeText(text).then(() => toast('Copied'), () => toast('The browser did not allow copying. Mark the text and copy it by hand.', 'bad')) : toast('Mark the text and copy it by hand.', 'bad');
V.users = {
  async enter() {
    $('#view').innerHTML = head('Users', 'Who may sign in, and with which roles. A role names the skills its people may use.', '<span id="us-add"></span>') + '<div id="us"></div>';
    await this.load();
  },
  async load() {
    const d = await get('/v1/admin/users');
    if (!$('#us')) { if (d) S.users = d; return V.setup.after(); }   // the user dialogs, opened from the set-up assistant
    if (!d) { $('#us').innerHTML = empty('Not available', 'The list of users could not be read.'); return; }
    S.users = d;
    const ro = await get('/v1/admin/roles') || {locked: true, waiting: []};      // 1.37: roles can be set here, unless roles.yaml names them
    if (!$('#us')) return;
    S.roles = ro;
    const us = d.users, local = d.source === 'local', count = {};
    us.forEach(u => u.roles.forEach(r => { count[r] = (count[r] || 0) + 1; }));
    $('#us-add').innerHTML = d.manage ? `<button class="btn primary" data-act="user-new">${icon('plus')}Add user</button>` : '';
    const where = local ? '' : d.source === 'file'
      ? note('', 'Dev mode: these people come from <code>dev_users</code> in kora.yaml and nobody needs a password. For real use set <code>auth.mode: local</code> to keep users here, with passwords and an authenticator app, or <code>auth.mode: oidc</code> to use the identity provider of your company.')
      : note('', 'People sign in through the identity provider of your company. Their roles follow from the groups in the sign-in (mapping below). Listed here are only the people a trusted system may name (<code>users</code> in kora.yaml).');
    const rows = us.map(u => `<tr ${d.manage ? `class="click" data-act="user" data-name="${esc(u.user)}"` : ''}><td><div class="row">${person(u)}<div><b>${esc(u.user)}</b>${u.display ? `<small>${esc(u.display)}</small>` : ''}</div></div></td>
      <td>${u.roles.map(r => `<span class="chip">${esc(r)}</span>`).join('') || '<span class="muted">no role</span>'}${u.admin ? ' <span class="badge violet">admin</span>' : ''}</td>` +
      (local ? `<td>${state(u)}</td><td>${u.mfa ? '<span class="badge ok">on</span>' : '<span class="muted">off</span>'}</td><td class="nw">${ago(u.last_login)}</td>` : '') + '</tr>').join('');
    $('#us').innerHTML = where + V.setup.waiting(ro.waiting) + `<div class="tiles"><div class="tile"><small>People</small><b>${num(us.length)}</b><em>${ui(local ? 'kept by KORA' : d.source === 'file' ? 'from the file' : 'from the identity provider')}</em></div>
      <div class="tile"><small>Administrators</small><b>${num(us.filter(u => u.admin && u.active).length)}</b><em>may add people and give roles</em></div>` +
      (local ? `<div class="tile"><small>Two-step sign-in</small><b>${num(us.filter(u => u.mfa).length)} of ${num(us.length)}</b><em>${ui({off: 'switched off', optional: 'everybody may', admins: 'administrators must', all: 'everybody must'}[d.mfa] || '')}</em></div>
      <div class="tile ${us.some(u => u.must_change) ? 'warn' : ''}"><small>First sign-in open</small><b>${num(us.filter(u => u.must_change).length)}</b><em>still on a temporary password</em></div>` : '') + `</div>
      <section class="card"><div class="body flush scroll">${us.length ? `<table><thead><tr><th>Person</th><th>Roles</th>${local ? '<th>Status</th><th>Two-step</th><th>Last sign-in</th>' : ''}</tr></thead><tbody>${rows}</tbody></table>` : empty('Nobody yet', 'Add the people who work with KORA.')}</div></section>
      <div class="grid g2 section"><section class="card"><header><h2>Roles</h2><div class="sp"></div>${ro.locked ? '<small>roles.yaml</small>' : `<button class="btn small" data-act="role-edit" data-role="">${icon('plus')}Add role</button>`}</header><div class="body flush scroll"><table><thead><tr><th>Role</th><th>Gives</th><th class="num">Skills</th><th class="num">People</th></tr></thead><tbody>` +
      d.roles.map(r => `<tr ${ro.locked ? '' : `class="click" data-act="role-edit" data-role="${esc(r.role)}"`}><td><b>${esc(r.role)}</b>${r.description ? `<small>${esc(r.description)}</small>` : ''}</td><td>${gives(r) || '<span class="muted">skills only</span>'}${r.needs.length ? `<small>needs the attribute ${esc(r.needs.join(', '))}</small>` : ''}</td><td class="num">${num(r.skills)}</td><td class="num">${num(count[r.role])}</td></tr>`).join('') +
      `</tbody></table></div></section>` + (d.mapping && Object.keys(d.mapping).length && !local ? `<section class="card"><header><h2>Groups of the directory</h2><div class="sp"></div><small>mapping in roles.yaml</small></header><div class="body flush scroll"><table><thead><tr><th>Group</th><th>Roles</th></tr></thead><tbody>` +
      Object.entries(d.mapping).map(([g, rs]) => `<tr><td class="mono">${esc(g)}</td><td>${rs.map(r => `<span class="chip">${esc(r)}</span>`).join('')}</td></tr>`).join('') + '</tbody></table></div></section>'
      : `<section class="card"><header><h2>How sign-in works here</h2></header><div class="body"><ul class="plain"><li>A new user gets a temporary password, shown once. It must be changed at the first sign-in.</li><li>Passwords are kept as salted hashes only. Nobody can read one, also no administrator.</li><li>After several failed attempts sign-in pauses, each time longer.</li><li>An authenticator app adds a second step. The setting <code>auth.mfa</code> in kora.yaml says who must use one.</li><li>The audit log names every sign-in and every change to an account.</li></ul></div></section>`) + '</div>';
  },
  picks(have, own) {
    return S.users.roles.map(r => `<label class="pick"><input type="checkbox" name="role" value="${esc(r.role)}" ${have.includes(r.role) ? 'checked' : ''} ${own ? 'disabled' : ''}><span><b>${esc(r.role)}</b> ${gives(r)}<small>${(r.description ? esc(r.description) : ui(r.skills ? (r.skills === 1 ? `1 skill` : `${num(r.skills)} skills`) : 'no skills of its own'))}</small></span></label>`).join('');
  },
  attrFields(attrs, own) {
    const keys = [...new Set(S.users.roles.flatMap(r => r.needs))];
    return keys.map(k => `<div class="field"><label for="ua-${esc(k)}">Attribute ${esc(k)}</label><input type="text" id="ua-${esc(k)}" data-attr="${esc(k)}" maxlength="200" value="${esc((attrs || {})[k] ?? '')}" ${own ? 'disabled' : ''}><small class="muted">Roles that limit what a person sees take this value, e.g. a region.</small></div>`).join('');
  },
  read(d, attrs) {
    const out = {...(attrs || {})};
    d.querySelectorAll('[data-attr]').forEach(i => { if (i.value.trim()) out[i.dataset.attr] = i.value.trim(); else delete out[i.dataset.attr]; });
    return {roles: [...d.querySelectorAll('input[name=role]:checked')].map(i => i.value), attrs: out};
  },
  add() {
    const d = dialog(dlgHead(`<span class="skill-ic big">${icon('plus')}</span>`, 'Add user', 'The person gets a temporary password and chooses their own at the first sign-in.') +
      `<div class="content"><div class="split"><div><div class="field"><label for="un-user">User name</label><input type="text" id="un-user" maxlength="64" autocomplete="off" autocapitalize="none" spellcheck="false"><small class="muted">Lower case letters, digits, and . _ - @. A mail address works too.</small></div>
      <div class="field"><label for="un-display">Name shown</label><input type="text" id="un-display" maxlength="80" autocomplete="off"></div>${this.attrFields({})}</div>
      <div><h4>Roles</h4><div class="picks">${this.picks([], false)}</div></div></div></div>
      <footer><div class="sp"></div><button class="btn" data-act="close">Cancel</button><button class="btn primary" data-act="user-create">Add user</button></footer>`, 'wide');
    $('#un-user', d).focus();
  },
  async create() {
    const d = $('#dialog'), body = {user: $('#un-user').value.trim(), display: $('#un-display').value.trim(), ...this.read(d, {})};
    const r = await api('POST', '/v1/admin/users', body);
    if (!r.ok) return toast(why(r), 'bad');
    closeDialog(); this.load();
    showOnce('Temporary password for ' + r.data.user, `Shown once, valid for ${r.data.temporary_hours} hours. Hand it over on a way only this person can read. They choose their own password at the first sign-in.`, r.data.temporary_password);
  },
  async open(name) {
    const u = await get('/v1/admin/users/' + encodeURIComponent(name));
    if (!u) return toast('This user does not exist any more.', 'bad');
    const log = await get('/v1/admin/audit?limit=6&kind=login.&user=' + encodeURIComponent(name)) || [];
    S.userOpen = u;
    const own = S.me && S.me.user === u.user, picks = this.picks(u.roles, own);
    dialog(dlgHead(`<span class="avatar big">${esc(u.user.slice(0, 2))}</span>`, esc(u.display || u.user), `${esc(u.user)} · added ${day(u.created)}${u.created_by ? ' by ' + esc(u.created_by) : ''}`, state(u)) +
      `<div class="content"><div class="tiles"><div class="tile"><small>Last sign-in</small><b>${ago(u.last_login)}</b><em>${day(u.last_login)}</em></div>
      <div class="tile ${u.must_change ? 'warn' : ''}"><small>Password</small><b>${u.must_change ? 'Temporary' : 'Own'}</b><em>set ${ago(u.password_changed)}</em></div>
      <div class="tile ${u.mfa ? 'ok' : ''}"><small>Two-step sign-in</small><b>${u.mfa ? 'On' : 'Off'}</b><em>${u.mfa ? 'authenticator app' : 'password only'}</em></div>
      <div class="tile"><small>Tokens</small><b>${num(u.tokens.length)}</b><em>for command line and tools</em></div></div>
      <div class="split"><div><div class="field"><label for="ue-display">Name shown</label><input type="text" id="ue-display" maxlength="80" value="${esc(u.display)}"></div>${this.attrFields(u.attrs, own)}
      <h4>Roles</h4>${own ? '<p class="muted small">Nobody changes their own roles or attributes. Another administrator does that.</p>' : ''}<div class="picks">${picks}</div></div>
      <div><h4>Recent sign-ins</h4>${log.length ? `<ul class="timeline">${log.map(e => `<li class="${e.kind === 'login.ok' ? 'active' : 'rejected'}"><b>${e.kind === 'login.ok' ? 'Signed in' : 'Failed attempt'}</b><small>${day(e.ts)}</small></li>`).join('')}</ul>` : '<p class="muted">None yet.</p>'}
      <h4>Tokens</h4>${u.tokens.length ? u.tokens.map(t => `<div class="row tok"><span class="chip">${esc(t.name)}</span><small class="muted">used ${ago(t.last_used)} · ends ${day(t.expires)}</small><div class="sp"></div><button class="btn small" data-act="user-token" data-id="${t.id}">Revoke</button></div>`).join('') : '<p class="muted">None.</p>'}</div></div></div>
      <footer>${own ? '' : `<button class="btn danger" data-act="user-do" data-a="delete">Delete</button><button class="btn" data-act="user-do" data-a="${u.active ? 'disable' : 'enable'}">${u.active ? 'Disable' : 'Enable'}</button>`}
      ${u.mfa && !own ? '<button class="btn" data-act="user-do" data-a="reset-mfa">Remove authenticator</button>' : ''}<button class="btn" data-act="user-do" data-a="reset-password">Reset password</button>
      <div class="sp"></div><button class="btn" data-act="close">Cancel</button><button class="btn primary" data-act="user-save">Save</button></footer>`, 'wide');
  },
  async save() {
    const u = S.userOpen, d = $('#dialog'), own = S.me && S.me.user === u.user, v = this.read(d, u.attrs);
    const r = await api('POST', '/v1/admin/users/' + encodeURIComponent(u.user), {display: $('#ue-display').value.trim(), ...(own ? {} : {roles: v.roles, attrs: v.attrs})});
    if (!r.ok) return toast(why(r), 'bad');
    toast('Saved'); closeDialog(); this.load();
  },
  async act(a) {
    const u = S.userOpen, path = '/v1/admin/users/' + encodeURIComponent(u.user);
    const Q = {
      'delete': ['Delete this user?', 'The account, its sessions and its tokens are removed. The audit log keeps what the person did.', 'Delete'],
      disable: ['Disable this user?', 'The person is signed out at once and cannot sign in until you enable the account again.', 'Disable'],
      enable: ['Enable this user?', 'The person can sign in again with the password they had.', 'Enable'],
      'reset-mfa': ['Remove the authenticator?', 'For a lost phone. The person is signed out and sets up a new app at the next sign-in where the rules ask for one.', 'Remove'],
      'reset-password': ['Reset the password?', 'The person is signed out, their tokens end, and you get a temporary password to hand over.', 'Reset'],
    }[a];
    if (await ask2(Q[0], Q[1], Q[2], {danger: a === 'delete'}) === null) return;
    const r = a === 'disable' || a === 'enable' ? await api('POST', path, {active: a === 'enable'}) : await api('POST', path + '/' + a);
    if (!r.ok) return toast(why(r), 'bad');
    closeDialog(); this.load();
    if (a === 'reset-password') return showOnce('Temporary password for ' + r.data.user, `Shown once, valid for ${r.data.temporary_hours} hours. The person chooses their own password at the next sign-in.`, r.data.temporary_password);
    toast('Done');
  },
  async token(id) {
    const u = S.userOpen, r = await api('POST', '/v1/admin/users/' + encodeURIComponent(u.user) + '/tokens/' + id + '/revoke');
    if (!r.ok) return toast(why(r), 'bad');
    toast('Token revoked'); this.open(u.user);
  },
};

// ------------------------------------------------------------------ the set-up assistant (1.37)
// One step, one screen. Everything it sets goes through the same endpoints as the pages Connections, Skills and
// Users: the same checks, the same second person, the same audit log. A step can be skipped and opened again.
const AS_STEPS = [
  {id: 'company', head: 'Your company', lead: 'KORA puts the name of your company into every request. The language applies when a question leaves it open, and the time zone decides when scheduled tasks run.'},
  {id: 'model', head: 'The AI model', lead: 'KORA works with the model of your choice. Its key is stored encrypted and is never shown again. A budget keeps the cost of a month in view.'},
  {id: 'systems', head: 'Your systems', lead: 'A skill can only use what is docked here: a CRM, a shop, a mailbox. The gateway of KORA holds the credentials. No model ever sees them.'},
  {id: 'knowledge', head: 'What KORA should know', lead: 'Three short texts that every skill can load: what your company does, the rules that always apply, and the terms you use.'},
  {id: 'skills', head: 'The first skill', lead: 'A skill is one task KORA can do, bound to commands of your systems. Start from a template. You refine it later in the skill library.'},
  {id: 'people', head: 'People and roles', lead: 'A role names the skills its people may use. Give every person the roles of their job, and nothing more.'},
  {id: 'question', head: 'Try it', lead: 'Ask a real question. You see the answer, what it cost, and where drafts wait for a decision.'},
];
const AS_SHORT = {company: 'Company', model: 'AI model', systems: 'Systems', knowledge: 'Knowledge', skills: 'Skills', people: 'People', question: 'Question'};
const AS_TPL = {
  lookup: ['Look something up', 'Answers questions from what a system returns. It only reads.', 'e.g. the customers in the CRM'],
  report: ['Write a report', 'Reads figures and writes a short report: what stands out, what changed. It only reads.', 'e.g. the sales of a month'],
  'mail-draft': ['Prepare for approval', 'Reads what is open and prepares replies or entries as drafts. A person approves each draft before anything is sent or written.', 'e.g. the open customer mails'],
  maintain: ['Maintain records', 'Changes entries in a system itself, without an approval. You tick every command that may write.', 'e.g. the customer records in the CRM'],
  'company-qa': ['Answer from your knowledge', 'Answers questions from your knowledge texts. It needs no system.', 'e.g. our company, our rules and our terms'],
};
const asLevel = l => l === 'act' ? '<span class="badge bad">writes on its own</span>' : l === 'draft' ? '<span class="badge warn">writes after approval</span>' : '<span class="badge ok">only reads</span>';
const AS_KNOW = {'company.md': ['The company', 'What you do, for whom, and what matters to you. A few sentences are enough.'],
  'rules.md': ['Rules', 'What always applies: tone, what is never promised, when a person decides.'],
  'terms.md': ['Terms', 'Words and abbreviations of your company, one per line with a short explanation.']};
// 1.37.3: an example for each knowledge text, of a made-up bicycle shop, shown on request
const AS_EX = {'company.md': ['Harbour Bikes sells and repairs bicycles in two shops and in an online shop.', 'Our customers are commuters and families, and a few companies that lease bikes for their staff.', 'What matters to us: honest advice, repairs within three working days, and no sale that a customer will regret.', 'The workshop is open Monday to Saturday; the online shop delivers within the country only.'],
  'rules.md': ['Write in a friendly, plain tone and address customers by their first name.', 'Never promise a delivery date or a repair date; say what the system shows and that the shop confirms it.', 'Never name purchase prices, margins or the terms of our suppliers.', 'Discounts above 10 percent, refunds and complaints about safety are decided by the shop manager, not by KORA.', 'If something is unclear or missing, say so instead of guessing.'],
  'terms.md': ['Pedelec: a bicycle with a motor that helps up to 25 km/h.', 'Service A: the small inspection, brakes and gears. Service B: the large one, with bearings and wheels.', 'Lease bike: a bicycle a company leases for an employee; the contract partner is the employer.', 'RMA: a return to the manufacturer under warranty.', 'Click and collect: ordered online, picked up in the shop.']};
const SY_AUTH = [['none', 'No sign-in'], ['api_key', 'A key in a header'], ['bearer', 'A token'], ['basic', 'User name and password'], ['oauth2', 'OAuth with client id and client secret']];
const SY_MAIL = [['mailboxorg', 'mailbox.org', 'imap.mailbox.org', 'With two-factor sign-in switched on, create an application password in the settings of mailbox.org and enter it here.'],
  ['ionos', 'IONOS', 'imap.ionos.de', ''], ['strato', 'Strato', 'imap.strato.de', ''],
  ['gmx', 'GMX', 'imap.gmx.net', 'Switch on access over IMAP in the settings of GMX first. With two-factor sign-in, create an application password there.'],
  ['webde', 'WEB.DE', 'imap.web.de', 'Switch on access over IMAP in the settings of WEB.DE first.'],
  ['posteo', 'Posteo', 'posteo.de', ''],
  ['gmail', 'Gmail', 'imap.gmail.com', 'Gmail takes no ordinary password here. Create an app password in your Google account and enter it.'],
  ['icloud', 'iCloud Mail', 'imap.mail.me.com', 'iCloud takes no ordinary password here. Create an app-specific password in your Apple account and enter it.'],
  ['fastmail', 'Fastmail', 'imap.fastmail.com', 'Create an app password in the settings of Fastmail and enter it.'],
  ['ms', 'Microsoft 365 or Outlook.com', '', 'These mailboxes cannot be docked this way: Microsoft allows no sign-in with a password over IMAP.'],
  ['other', 'Another provider', '', 'Your provider names its IMAP server in its help pages.']];
const SY_TYPE = [['string', 'Text'], ['integer', 'Whole number'], ['number', 'Number'], ['boolean', 'Yes or no']];
const SY_LEVEL = [['read', 'Only reads'], ['draft', 'Writes after a person approved'], ['act', 'Writes on its own']];
const SY_METHOD = [['GET', 'Read (GET)'], ['POST', 'Create or send (POST)'], ['PUT', 'Replace (PUT)'], ['PATCH', 'Change (PATCH)'], ['DELETE', 'Delete (DELETE)']];
const AS_LIMIT = {warn: 'Only show it. Nothing stops.', hold_scheduled: 'Hold scheduled tasks. People can still ask.', stop: 'Hard limit: hold scheduled tasks and new requests.'};
const asDot = st => st === 'done' ? icon('check') : st === 'skipped' ? '–' : '';
const asOpts = (list, cur) => list.map(([v, l]) => `<option value="${esc(v)}" ${v === cur ? 'selected' : ''}>${l}</option>`).join('');
V.setup = {
  async enter() {
    const step = (location.hash.split('/')[2] || '').split('?')[0];
    S.as = {step: AS_STEPS.some(s => s.id === step) ? step : ''};
    $('#view').innerHTML = '<div class="as"><p class="muted">Loading …</p></div>';
    const st = await get('/v1/setup');
    if (!$('.as')) return;
    if (!st) { $('.as').innerHTML = empty('Not available', 'The set-up assistant needs a role with admin: true.'); return; }
    S.as.state = st; S.setupOpen = !!st.open; nav();
    return S.as.step ? this.show() : this.start();
  },
  go(step) { location.hash = '#/setup' + (step ? '/' + step : ''); },
  of(id) { return (S.as.state.steps.find(x => x.id === id) || {}).state; },
  // ---- the start page: the seven steps and how far they are
  start() {
    const st = S.as.state, done = st.steps.filter(x => x.state !== 'open').length, next = st.steps.find(x => x.state === 'open');
    $('.as').innerHTML = `<div class="as-top"><h1>Set up KORA</h1><p class="lead">Seven steps lead from an empty installation to the first answer. Each one can be skipped and opened again later. What you set here is kept in the database and can be downloaded as files at any time.</p>
      <div class="as-bar" role="progressbar" aria-valuemin="0" aria-valuemax="7" aria-valuenow="${num(done)}"><i></i></div><p class="muted small">${num(done)} of 7 steps done or skipped</p></div>
      <section class="card"><div class="body flush"><ol class="as-list">${AS_STEPS.map((s, i) => { const x = this.of(s.id); return `<li class="${x}"><a href="#/setup/${s.id}"><i>${asDot(x) || i + 1}</i><div><b>${s.head}</b><small>${s.lead}</small></div>${x === 'done' ? '<span class="badge ok">done</span>' : x === 'skipped' ? '<span class="badge">skipped</span>' : '<span class="badge">open</span>'}</a></li>`; }).join('')}</ol></div></section>
      <div class="as-foot"><button class="btn" data-act="as-export">Project as files</button><div class="sp"></div>${st.assistant && !st.finished ? '<button class="btn" data-act="as-finish">Close the assistant</button>' : ''}<a class="btn primary" href="#/setup/${next ? next.id : 'question'}">${done ? (next ? 'Continue' : 'Open the last step') : 'Start'}</a></div>
      ${st.assistant ? '' : note('', 'This installation runs from files. What kora.yaml and roles.yaml decide is shown here and changed there.')}
      ${st.assistant && !st.finished ? `<section class="card as-look"><header><h2>Only want to look around first?</h2></header><div class="body"><p class="muted">This installation starts empty and stays that way: no example data is loaded into it. The example company, a made-up retailer with five systems and eight skills, runs as a second installation next to this one, with its own data:</p>
        <div class="as-code plain"><div class="row"><code data-keep>KORA_PORT=8090 docker compose -p kora-demo up --build</code><button type="button" class="btn small" data-act="copy-cmd">Copy</button></div></div>
        <p class="muted small">Run it in the folder of the code. It opens on port 8090 and needs no model key. Stop it when you have seen enough; nothing of it reaches this installation.</p></div></section>` : ''}`;
    $('.as-bar i').style.width = Math.round(done / 7 * 100) + '%';      // set here: the page allows no style in markup
  },
  // ---- the frame of a step
  async show() {
    const i = AS_STEPS.findIndex(s => s.id === S.as.step), s = AS_STEPS[i];
    $('.as').innerHTML = `<ol class="as-rail">${AS_STEPS.map((x, n) => `<li class="${n === i ? 'on' : this.of(x.id)}"><a href="#/setup/${x.id}" title="${AS_SHORT[x.id]}"><i>${n === i ? n + 1 : asDot(this.of(x.id)) || n + 1}</i><span>${AS_SHORT[x.id]}</span></a></li>`).join('')}</ol>
      <div class="as-top"><p class="as-n">Step ${num(i + 1)} of 7</p><h1>${s.head}</h1><p class="lead">${s.lead}</p></div>${i > 1 && S.as.state.engine && !S.as.state.engine.done && !S.as.state.engine.offline ? note('warn', '<span>No model can answer yet: its key is missing.</span> <a href="#/setup/model">Open step 2</a>') : ''}<div id="as-body"><p class="muted">Loading …</p></div>
      <div class="as-foot">${i ? `<a class="btn" href="#/setup/${AS_STEPS[i - 1].id}">Back</a>` : '<a class="btn" href="#/setup">Overview</a>'}<div class="sp"></div><span class="muted" id="as-state"></span>
      ${i < 6 ? '<button class="btn" data-act="as-skip">Skip for now</button><button class="btn primary" data-act="as-next">Continue</button>' : '<button class="btn primary" data-act="as-finish">Finish</button>'}</div>`;
    await this[S.as.step]();
  },
  say(text) { const el = $('#as-state'); if (el) el.textContent = text || ''; },
  fail(r) { const p = problems(r); toast(why(r) + (p.length ? ' ' + p.join(' · ') : ''), 'bad'); return false; },
  async mark(state) {
    const r = await api('POST', '/v1/setup/steps/' + S.as.step, {state});
    if (r.ok) { S.as.state = {...S.as.state, ...r.data}; S.setupOpen = !!S.as.state.open; nav(); }
  },
  async next(skip) {
    const i = AS_STEPS.findIndex(s => s.id === S.as.step), save = this['save_' + S.as.step];
    const res = !skip && save ? await save.call(this) : true;
    if (res === false) return;
    await this.mark(skip ? 'skipped' : res === 'open' ? 'open' : 'done');
    this.go(AS_STEPS[i + 1] ? AS_STEPS[i + 1].id : '');
  },
  async finish() {
    if (S.as.step) await this.mark('done');
    const r = await api('POST', '/v1/setup/steps/finish', {});
    if (!r.ok) return this.fail(r);
    S.setupOpen = false;
    toast('KORA is set up. The assistant stays in the menu under Set-up.', 'ok');
    location.hash = '#/chat';
  },
  async export() {
    if (window.KORA_API) return toast('The demo has nothing to download. In your installation this gives you kora.yaml, roles.yaml, the knowledge texts and the skills as one ZIP file.');
    const h = {}; if (S.user) h['X-KORA-User'] = S.user;
    let r = null;
    try { r = await fetch('/v1/setup/export', {headers: h}); } catch (e) { r = null; }
    if (!r || !r.ok) return toast('The files could not be put together.', 'bad');
    const a = document.createElement('a'); a.href = URL.createObjectURL(await r.blob()); a.download = 'kora-project.zip';
    document.body.append(a); a.click(); a.remove(); setTimeout(() => URL.revokeObjectURL(a.href), 5000);
  },
  // called when a dialog of another page (dock a system, add a user, a key) changed something
  after() { if (S.route === 'setup' && S.as && ['systems', 'people'].includes(S.as.step) && $('#as-body')) this[S.as.step](); },
  locked(what) { return note('', `${what} is set in kora.yaml and is changed there.`); },
  waiting(list) {
    return (list || []).map(w => note('warn', `<span>A change to ${w.kind === 'roles' ? 'the roles' : esc(w.name)}, proposed by ${esc(w.proposed_by)} ${ago(w.proposed)}, waits for a second administrator.</span> ` +
      (w.may_release ? `<button class="btn small primary" data-act="as-chg" data-id="${num(w.id)}" data-d="approve">Release</button> <button class="btn small" data-act="as-chg" data-id="${num(w.id)}" data-d="reject">Reject</button>` : w.mine ? `<button class="btn small" data-act="as-chg" data-id="${num(w.id)}" data-d="withdraw">Withdraw</button>` : ''))).join('');
  },
  async change(id, d) {
    const r = await api('POST', `/v1/setup/changes/${id}/${d}`);
    if (!r.ok) return this.fail(r);
    toast(d === 'approve' ? 'Released. It applies now.' : d === 'reject' ? 'Rejected.' : 'Withdrawn.', 'ok');
    if (S.route === 'setup') this[S.as.step](); else if (V[S.route].load) V[S.route].load();
  },
  pending(r, what) {                               // true when the change now waits for a second person
    if (!r.data || r.data.status !== 'pending') return false;
    toast(what === 'models' ? 'The change to the models waits for a second administrator. Until then nothing changes.' : 'The change to the roles waits for a second administrator. Until then nothing changes.', 'ok');
    return true;
  },

  // ---- 1 company
  async company() {
    const c = S.as.state.company, lock = S.as.state.locked, alone = c.users !== null && c.users <= 1 && !lock.single;
    let zones = [];
    try { zones = Intl.supportedValuesOf('timeZone'); } catch (e) { zones = []; }
    const here = (() => { try { return Intl.DateTimeFormat().resolvedOptions().timeZone; } catch (e) { return ''; } })();
    const fresh = c.company === 'My company';
    $('#as-body').innerHTML = `<section class="card"><div class="body as-form">
      <div class="field"><label for="as-company">Name of the company</label><input type="text" id="as-company" maxlength="120" value="${fresh ? '' : esc(c.company)}" ${lock.company ? 'disabled' : ''} autocomplete="organization"></div>
      <div class="field"><label for="as-inst">Name of this installation</label><input type="text" id="as-inst" maxlength="40" value="${esc(c.installation || '')}" ${lock.installation ? 'disabled' : ''} autocapitalize="none" spellcheck="false" placeholder="main"><small class="muted">Short, in small letters. It is shown at the top, so nobody mixes up two installations.</small></div>
      <div class="field"><label for="as-lang">Language of answers</label><select id="as-lang" ${lock.language ? 'disabled' : ''}><option value="">The language the person writes in</option>${c.languages.map(l => `<option value="${esc(l.code)}" ${l.code === c.language ? 'selected' : ''}>${esc(l.name)}</option>`).join('')}</select><small class="muted">Used where the question does not show a language, for example in scheduled tasks.</small></div>
      <div class="field"><label for="as-tz">Time zone</label><input type="text" id="as-tz" list="as-zones" maxlength="60" value="${esc(c.timezone || (lock.timezone ? '' : here))}" ${lock.timezone ? 'disabled' : ''} spellcheck="false"><datalist id="as-zones">${zones.map(z => `<option value="${esc(z)}">`).join('')}</datalist><small class="muted">A task planned for 8 o'clock runs at 8 o'clock in this zone.</small></div>
      </div></section>
      <section class="card section"><header><h2>Who decides</h2></header><div class="body">
      <p class="muted">KORA asks a second person before a system is docked, a skill is released or a draft from your own request is approved. If you run KORA alone, you decide these yourself. Every step still lands in the audit log.</p>
      <div class="picks"><label class="pick"><input type="radio" name="as-single" value="0" ${c.single ? '' : 'checked'} ${lock.single ? 'disabled' : ''}><span><b>We are a team</b><small>A second person releases changes. This is the safer way and the default.</small></span></label>
      <label class="pick"><input type="radio" name="as-single" value="1" ${c.single ? 'checked' : ''} ${alone || c.single ? '' : 'disabled'}><span><b>I run KORA alone</b><small>Nothing waits for a second person. Switch back as soon as somebody joins.</small></span></label></div>
      ${lock.single ? this.locked('Who decides') : !alone && !c.single ? note('', 'There is more than one user. Whether a second person releases changes is then decided in kora.yaml, not by one of them here.') : ''}</div></section>`;
  },
  async save_company() {
    const c = S.as.state.company, lock = S.as.state.locked, body = {};
    const name = $('#as-company').value.trim(), inst = $('#as-inst').value.trim(), lang = $('#as-lang').value, tz = $('#as-tz').value.trim(), single = ($('input[name=as-single]:checked') || {}).value === '1';
    if (!lock.company && !name) { toast('Give your company a name.', 'bad'); $('#as-company').focus(); return false; }
    if (!lock.company && name !== c.company) body.company = name;
    if (!lock.installation && inst !== (c.installation || '')) body.installation = inst;
    if (!lock.language && lang !== (c.language || '')) body.language = lang;
    if (!lock.timezone && tz !== (c.timezone || '')) body.timezone = tz;
    if (!lock.single && single !== c.single) body.single = single;
    if (!Object.keys(body).length) return true;
    const r = await api('PUT', '/v1/setup/company', body);
    if (!r.ok) return this.fail(r);
    S.as.state.company = r.data; poll();
    return true;
  },

  // ---- 2 the model and the budget
  // 1.37.3: the models are chosen from a list (KORA's own, plus what the endpoint offers once its key is stored),
  // the prices come from KORA's price list, and Continue saves what Save and test saves.
  asAliases(ai, prov) {
    const sset = ai.settings || {}, left = ['simple', 'strong'].includes(sset.orchestrator_model);
    const row = a => (ai.models || []).find(m => m.model === a) || {};
    const strong = prov === 'anthropic' ? (left ? (ai.orchestrator_file || 'sonnet') : ai.orchestrator_model) : 'strong';
    return {row, left, strong, light: prov === 'anthropic' ? (row('haiku').model ? 'haiku' : '') : 'simple'};
  },
  asPick(id, tier, cur, prov, list) {
    const known = list.filter(m => m.provider === prov && m.tier === tier), val = cur || (known.find(m => m.first) || known[0] || {}).id || '';
    const other = !!val && !known.some(m => m.id === val);
    return `<select id="${id}" class="as-pick">${known.map(m => `<option value="${esc(m.id)}" ${m.id === val ? 'selected' : ''}>${esc(m.label)} · ${esc(m.id)}</option>`).join('')}<option value="__other" ${other || !known.length ? 'selected' : ''}>Another model …</option></select>
      <input type="text" id="${id}-other" class="as-other" maxlength="200" spellcheck="false" aria-label="Model id at the provider" placeholder="Model id at the provider" value="${other ? esc(val) : ''}" ${other || !known.length ? '' : 'hidden'}>`;
  },
  asVal(id) { const s = $('#' + id); if (!s) return ''; return s.tagName === 'SELECT' ? (s.value === '__other' ? $('#' + id + '-other').value.trim() : s.value) : s.value.trim(); },
  asDraft() {
    if (!$('#as-month')) return null;
    const prices = {};
    $$('.as-price[data-model]').forEach(row => { prices[row.dataset.model] = [$('[data-p=in]', row).value, $('[data-p=out]', row).value]; });
    return {month: $('#as-month').value, cur: $('#as-cur').value, limit: $('#as-limit').value, prices};
  },
  async model() {
    const draft = S.as.draft || null; S.as.draft = null;
    const d = await get('/v1/admin/connections'), st = await get('/v1/setup');
    if (!$('#as-body') || S.as.step !== 'model') return;
    if (st) S.as.state = st;
    if (!d) { $('#as-body').innerHTML = note('warn', 'The models are set by a person with the right to manage connections.'); return; }
    S.conn = d;
    const ai = d.ai || {models: []}, k = d.docking || {}, set = (ai.settings || {}).models || {}, own = set.strong && set.strong.engine === 'openai';
    const saved = own ? (set.strong.base_url ? 'own' : 'openai') : 'anthropic', prov = S.as.prov || saved;
    S.as.prov = prov;
    const al = this.asAliases(ai, prov), row = al.row, key = row(prov === saved ? al.strong : '').key || {};
    const b = S.as.state.budget, lock = S.as.state.locked, e = S.as.state.engine, list = (b.list || {}).models || [], again = S.as.reprice || new Set();
    const same = prov === saved, cur1 = prov === 'anthropic' ? row(al.light).model_id : same ? (set.simple || {}).id : '', cur2 = prov === 'anthropic' ? row(al.strong).model_id : same ? (set.strong || {}).id : '';
    const card = (id, title, text) => `<label class="pick"><input type="radio" name="as-prov" value="${id}" ${prov === id ? 'checked' : ''} ${k.can ? '' : 'disabled'}><span><b>${title}</b><small>${text}</small></span></label>`;
    const ids = prov === 'own' ? `<div class="field"><label for="as-url">Address of the endpoint</label><input type="text" id="as-url" maxlength="2000" spellcheck="false" value="${esc(same ? (set.strong || {}).base_url || '' : '')}"><small class="muted">Any server that speaks the OpenAI chat format: a model in your own data centre, Ollama, vLLM, a gateway of your cloud. The address usually ends in /v1.</small></div>
        <div class="as-two"><div class="field"><label for="as-m1">Model for simple tasks</label><input type="text" id="as-m1" list="as-cat" maxlength="200" spellcheck="false" value="${esc(cur1 || '')}"><small class="muted">The name the endpoint gives it. A small, fast model.</small></div>
        <div class="field"><label for="as-m2">Model for demanding tasks and planning</label><input type="text" id="as-m2" list="as-cat" maxlength="200" spellcheck="false" value="${esc(cur2 || '')}"><small class="muted">The strongest model you have. It plans every request.</small></div></div><datalist id="as-cat"></datalist>
        <label class="check"><input type="checkbox" id="as-nokey" ${same && (set.strong || {}).no_key ? 'checked' : ''}> <span>This endpoint needs no key</span></label>`
      : `<div class="as-two">${al.light || prov !== 'anthropic' ? `<div class="field"><label for="as-m1">Model for simple tasks</label>${this.asPick('as-m1', 'light', cur1, prov, list)}<small class="muted">A small, fast model for skills that look something up.</small></div>` : ''}
        <div class="field"><label for="as-m2">Model for demanding tasks and planning</label>${this.asPick('as-m2', 'strong', cur2, prov, list)}<small class="muted">A strong model. It plans every request.</small></div></div>
        <p class="muted small">The first entry of each list is KORA's proposal. Once the key is stored, the lists also show what your account offers.</p>`;
    const keyState = !key.needed && prov !== 'anthropic' && !own ? '' : keyBadge(key);
    const idOf = m => row(m).model_id, lp = m => list.find(x => x.id === idOf(m)), priceOf = (m, side) => { const sv = (b.prices[m] || {})[side]; return sv !== undefined && !again.has(m) ? sv : (lp(m) || {})[side] ?? ''; };
    const unpriced = b.models.some(m => priceOf(m, 'in') === '' || priceOf(m, 'out') === '');
    $('#as-body').innerHTML = (e.offline ? note('warn', 'KORA runs offline and calls no model. Start it without the offline switch to use a model.') : '') +
      (k.can ? '' : note('warn', 'Your role may not change connections. A person with that right sets the model.')) +
      `<section class="card"><div class="body"><div class="picks as-three">${card('anthropic', 'Claude', 'The models of Anthropic, through the Claude API.')}${card('openai', 'OpenAI', 'The models of OpenAI, through its API.')}${card('own', 'Own endpoint', 'A model you run yourself, or any other provider.')}</div>
      <div class="as-form section">${ids}
      <div class="field"><label for="as-key">API key ${keyState}</label><input type="password" id="as-key" maxlength="8000" autocomplete="new-password" spellcheck="false" placeholder="${key.from === 'store' ? 'A key is stored. Enter a new one to replace it.' : key.from === 'environment' ? 'Comes from the environment of the server' : ''}" ${k.can && key.from !== 'environment' ? '' : 'disabled'}><small class="muted">Stored encrypted and used only for this provider. It can be replaced or removed, never read again.</small></div>
      <div class="row"><button class="btn primary" data-act="as-model" ${k.can ? '' : 'disabled'}>Save and test</button><span class="muted" id="as-model-state"></span></div><div id="as-model-test"></div></div></div></section>
      <section class="card section"><header><h2>Monthly budget</h2><div class="sp"></div><small>optional</small></header><div class="body">${lock.budget ? this.locked('The budget') : ''}
      <div class="as-two"><div class="field"><label for="as-month">Budget per month</label><input type="number" id="as-month" min="0" step="1" value="${b.month ?? ''}" ${lock.budget ? 'disabled' : ''}></div>
      <div class="field"><label for="as-cur">Currency</label><select id="as-cur" ${lock.budget ? 'disabled' : ''}>${asOpts([...new Set([b.currency, 'USD', 'EUR', 'GBP', 'CHF'])].map(x => [x, esc(x)]), b.currency)}</select></div></div>
      <div class="field"><label for="as-limit">When the budget is used up</label><select id="as-limit" ${lock.budget ? 'disabled' : ''}>${asOpts(Object.entries(AS_LIMIT), b.at_limit)}</select></div>
      <details class="as-more" ${unpriced ? 'open' : ''}><summary>Prices per million tokens</summary><p class="muted small"><span>KORA fills these from its list of public prices in USD, as of</span> ${esc((b.list || {}).as_of || '–')}. <span>Change them if your contract differs or if you chose another currency. A model that is not in the list needs its price here before a limit can stop anything.</span></p>
      <div class="as-prices"><div class="as-price as-price-head"><span>Model</span><span>Input</span><span>Output</span></div>${b.models.map(m => `<div class="as-price" data-model="${esc(m)}"><b class="mono">${esc(idOf(m) || m)}</b><input type="number" min="0" step="0.01" data-p="in" aria-label="Input" placeholder="Input" value="${priceOf(m, 'in')}" ${lock.budget ? 'disabled' : ''}><input type="number" min="0" step="0.01" data-p="out" aria-label="Output" placeholder="Output" value="${priceOf(m, 'out')}" ${lock.budget ? 'disabled' : ''}></div>`).join('')}</div></details></div></section>`;
    if (draft && !lock.budget) {
      $('#as-month').value = draft.month; $('#as-cur').value = draft.cur; $('#as-limit').value = draft.limit;
      $$('.as-price[data-model]').forEach(r => { const p = draft.prices[r.dataset.model]; if (p && !again.has(r.dataset.model)) { $('[data-p=in]', r).value = p[0]; $('[data-p=out]', r).value = p[1]; } });
    }
    $$('input[name=as-prov]').forEach(el => { el.onchange = () => { S.as.draft = this.asDraft(); S.as.prov = el.value; this.model(); }; });
    $$('.as-pick').forEach(el => { el.onchange = () => { const o = $('#' + el.id + '-other'); o.hidden = el.value !== '__other'; if (!o.hidden) o.focus(); }; });
    this.asCatalog(prov, same && key.needed !== false && key.from ? al.strong : same && own && set.strong.no_key ? 'strong' : '', list);
  },
  // what the endpoint itself offers, once a key is stored: added to the lists, nothing is drawn again
  async asCatalog(prov, alias, list) {
    const c = S.as.catalog || {};
    let ids = c.prov === prov ? c.ids : null;
    if (!ids && alias && !window.KORA_API) {
      const r = await api('POST', `/v1/admin/connections/models/${encodeURIComponent(alias)}/list`);
      ids = r.ok && r.data.ok ? r.data.ids : [];
      S.as.catalog = {prov, ids};
    }
    if (!ids || !ids.length || S.as.prov !== prov || S.as.step !== 'model') return;
    const dl = $('#as-cat');
    if (dl) dl.innerHTML = ids.map(x => `<option value="${esc(x)}"></option>`).join('');
    $$('.as-pick').forEach(el => {
      if ($('option[disabled]', el)) return;
      const have = new Set([...el.options].map(o => o.value)), more = ids.filter(x => !have.has(x)), o = $('#' + el.id + '-other'), cur = o.value.trim();
      if (!more.length) return;
      el.lastElementChild.insertAdjacentHTML('beforebegin', `<option disabled>More models of your account</option>${more.map(x => `<option value="${esc(x)}">${esc(x)}</option>`).join('')}`);
      if (el.value === '__other' && more.includes(cur)) { el.value = cur; o.value = ''; o.hidden = true; }
    });
  },
  // quiet: called by Continue; it stores the models and the key, and does not ask the model
  async saveModel(quiet) {
    const prov = S.as.prov, ai = (S.conn || {}).ai || {}, sset = ai.settings || {}, set = {...(sset.models || {})}, say = t => { const el = $('#as-model-state'); if (el) el.textContent = t; };
    const keyValue = $('#as-key').value, was = JSON.stringify([set, sset.orchestrator_model || null]), al = this.asAliases(ai, prov);
    const m1 = this.asVal('as-m1'), m2 = this.asVal('as-m2'), focus = id => { const el = $('#' + id + '-other') && $('#' + id).value === '__other' ? $('#' + id + '-other') : $('#' + id); if (el) el.focus(); return false; };
    const before = Object.fromEntries((ai.models || []).map(m => [m.model, m.model_id]));
    let orch = null;
    if (!m2) { toast('Name the model for demanding tasks.', 'bad'); return focus('as-m2'); }
    if (prov === 'anthropic') {
      delete set.simple; delete set.strong;
      orch = al.left ? null : (sset.orchestrator_model || null);      // a choice made under Connections stays
      if (al.light && m1 && m1 !== al.row(al.light).model_id) set[al.light] = {engine: 'anthropic', id: m1, quality: 'light'};
      if (m2 !== al.row(al.strong).model_id) set[al.strong] = {engine: 'anthropic', id: m2, quality: 'strong'};
    } else {
      const url = prov === 'own' ? $('#as-url').value.trim() : '', nokey = prov === 'own' && $('#as-nokey').checked;
      if (prov === 'own' && !url) { toast('Enter the address of the endpoint.', 'bad'); $('#as-url').focus(); return false; }
      const more = {...(url ? {base_url: url} : {token_param: 'max_completion_tokens'}), ...(nokey ? {no_key: true} : {})};
      set.strong = {engine: 'openai', id: m2, quality: 'strong', ...more};
      set.simple = {engine: 'openai', id: m1 || m2, quality: m1 ? 'light' : 'strong', ...more};
      orch = 'strong';
    }
    const draft = this.asDraft();
    let waits = false;                                   // the change waits for a second person: the key is still stored
    if (JSON.stringify([set, orch]) !== was) {
      say('Saving …');
      const r = await api('POST', '/v1/admin/connections/models', {models: set, orchestrator_model: orch});
      if (!r.ok && !(quiet && r.status === 409)) { say(''); return this.fail(r); }
      S.as.catalog = null;
      waits = !r.ok || this.pending(r, 'models');
      if (r.ok) repriced(r.data.prices);
      const now = prov === 'anthropic' ? {[al.light]: m1, [al.strong]: m2} : {simple: m1 || m2, strong: m2};
      if (!waits) S.as.reprice = new Set(Object.keys(now).filter(a => a && now[a] && before[a] !== now[a]));   // a model that changed takes its list price again
    }
    const alias = al.strong;
    if (keyValue && (!waits || al.row(alias).model)) {
      const r = await api('POST', `/v1/admin/connections/models/${encodeURIComponent(alias)}/secrets/key`, {value: keyValue});
      $('#as-key').value = '';
      if (!r.ok) { say(''); return this.fail(r); }
      S.as.catalog = null;
    }
    if (quiet) return true;
    S.as.draft = draft;
    await this.model();
    const box = $('#as-model-test');
    if (!box || waits) return say('');
    box.innerHTML = '<p class="muted">Asking the model …</p>';
    const t = await api('POST', `/v1/admin/connections/models/${encodeURIComponent(alias)}/test`);
    if (!box.isConnected) return;
    box.innerHTML = !t.ok ? note('bad', esc(why(t))) : t.data.ok ? note('ok', `The model answered in ${num(t.data.ms)} ms (${num(t.data.tokens)} tokens).`) : note('bad', `<span>The model did not answer:</span> ${(t.data.detail ? esc(t.data.detail) : ui('no answer'))}`);
    poll();
  },
  async save_model() {
    const can = (((S.conn || {}).docking) || {}).can && $('#as-key');
    if (can && (await this.saveModel(true)) === false) return false;
    if (S.as.reprice && S.as.reprice.size) { S.as.draft = this.asDraft(); await this.model(); }   // a changed model shows its own list price before the budget is saved
    if (!S.as.state.locked.budget && $('#as-month')) {
      const b = S.as.state.budget, month = $('#as-month').value.trim(), limit = $('#as-limit').value, prices = {};
      let gap = null;
      $$('.as-price[data-model]').forEach(row => { const i = $('[data-p=in]', row).value, o = $('[data-p=out]', row).value; if (i !== '' && o !== '') prices[row.dataset.model] = {in: +i, out: +o}; else gap = gap || $(i === '' ? '[data-p=in]' : '[data-p=out]', row); });
      if (month !== '' && limit !== 'warn' && gap) { $('.as-more').open = true; gap.focus(); toast('A limit that holds or stops something needs a price for every model. Fill in the marked field, or choose the limit that only shows.', 'bad'); return false; }
      if (month === '' && limit !== 'warn') { $('#as-month').focus(); toast('A limit that holds or stops something needs the amount per month. Enter it, or choose the limit that only shows.', 'bad'); return false; }
      // without an amount the prices are still kept, so that every answer can say what it cost
      const shape = (m, cur, lim, pr) => { const has = Object.keys(pr || {}).length > 0; return m === null && !has ? {} : {...(m === null ? {} : {month: m}), currency: cur, at_limit: m === null ? 'warn' : lim, ...(has ? {prices: pr} : {})}; };
      const body = shape(month === '' ? null : +month, $('#as-cur').value, limit, prices);
      if (JSON.stringify(body) !== JSON.stringify(shape(b.month ?? null, b.currency, b.at_limit, b.prices))) {
        const r = await api('PUT', '/v1/setup/budget', body);
        if (!r.ok) return this.fail(r);
        S.as.state.budget = r.data;
      }
    }
    S.as.reprice = null;
    const st = await get('/v1/setup');
    if (st) S.as.state = st;
    const e = S.as.state.engine || {};
    if (!e.done && !e.offline) { toast('No key is stored yet, so KORA cannot answer. The step stays open; you can go on and come back to it.', 'warn'); return 'open'; }
    return true;
  },

  // ---- 3 systems
  async systems() {
    const d = await get('/v1/admin/connections');
    if (!$('#as-body') || S.as.step !== 'systems') return;
    if (!d) { $('#as-body').innerHTML = note('warn', 'Systems are docked by a person with the right to manage connections.'); return; }
    S.conn = d;
    const k = d.docking || {}, gws = d.gateways || [], waiting = (k.changes || []).filter(c => c.kind === 'system' && c.status === 'pending');
    $('#as-body').innerHTML = (d.backend_error ? note('bad', 'The gateway service is not reachable: ' + esc(d.backend_error)) : '') +
      (k.can && !k.enabled ? note('', (k.why ? esc(k.why) : ui('Systems cannot be docked here.'))) : k.can && k.secrets === false ? note('warn', (k.why ? esc(k.why) : ui('The secret store has no key.'))) : '') +
      waiting.map(c => note('warn', `<span>${esc(changeTitle(c))}, proposed by ${esc(c.proposed_by)}, waits for a second person.</span> <a href="#/connections">Open Connections</a>`)).join('') +
      `<section class="card"><header><h2>Docked systems</h2><div class="sp"></div>${k.can && k.enabled ? `<button class="btn primary" data-act="sys-new">${icon('plus')}Dock a system</button>` : ''}</header>
      <div class="body flush list">${gws.map(g => { const miss = Object.values(g.secret_info || {}).filter(i => !i.from).length; return `<div class="click" data-act="gw" data-name="${esc(g.name)}"><span class="r">${miss ? '<span class="badge warn dot">credentials missing</span>' : `<span class="badge ok dot">${(g.commands || []).length === 1 ? '1 command' : `${num((g.commands || []).length)} commands`}</span>`}</span><b>${esc(g.name)}</b><small>${esc(g.description || g.kind || '')}</small></div>`; }).join('')
        || empty('No system yet', 'Dock a REST or OData service, an MCP server or an agent. You describe its address and its commands; the credentials are entered afterwards and tested.')}</div></section>
      <p class="muted small as-hint">Open a system to test the connection or to change it. A command only reads, writes after a person approved, or writes on its own; only what is listed here can ever be called.</p>
      <section class="card section"><header><h2>What can be docked here</h2></header><div class="body"><ul class="as-can"><li>A program with a web interface: REST or OData, as most cloud services and many business programs offer.</li><li>An MCP server or an agent of another vendor.</li><li>A program without a web interface cannot be docked in the browser. Give it a small web interface, or put a gateway file into the project folder; the page Getting started on the website shows both.</li></ul>
      <p class="muted small">You can skip this step. Without a system, a skill can still answer from your knowledge texts.</p></div></section>`;
  },

  // ---- 4 knowledge
  async knowledge() {
    const k = await get('/v1/admin/knowledge');
    if (!$('#as-body') || S.as.step !== 'knowledge' || !k) return;
    const have = Object.fromEntries(k.files.map(f => [f.name, f])), texts = {};
    for (const n of Object.keys(AS_KNOW)) if (have[n]) texts[n] = ((await get('/v1/admin/knowledge/' + n)) || {}).text || '';
    if (!$('#as-body') || S.as.step !== 'knowledge') return;
    S.as.know = texts;
    const more = k.files.filter(f => !AS_KNOW[f.name]);
    $('#as-body').innerHTML = this.waiting(k.waiting) + Object.entries(AS_KNOW).map(([n, [title, hint]]) => { const f = have[n], file = f && f.source === 'file';
      return `<section class="card section"><header><h2>${title}</h2><div class="sp"></div><small class="mono">${esc(n)}</small><button type="button" class="btn small" data-act="as-example" data-name="${esc(n)}">Show an example</button></header><div class="body"><div class="field"><label for="as-k-${n.slice(0, -3)}">${hint}</label><textarea class="as-text" id="as-k-${n.slice(0, -3)}" data-name="${esc(n)}" maxlength="${+k.max}" ${file ? 'disabled' : ''}>${esc(texts[n] || '')}</textarea>${file ? '<small class="muted">This text is a file in the knowledge folder and is changed there.</small>' : ''}</div>
        <div class="as-ex" data-ex="${esc(n)}" hidden><div class="as-ex-text">${AS_EX[n].map(l => `<p>${l}</p>`).join('')}</div><div class="row">${file ? '' : `<button type="button" class="btn small" data-act="as-example-use" data-name="${esc(n)}">Use this text as a start</button>`}<small class="muted">An example of a made-up bicycle shop. Replace it with your own words.</small></div></div></div></section>`; }).join('') +
      (more.length ? `<p class="muted small as-hint"><span>More knowledge texts:</span> ${more.map(f => `<span class="chip">${esc(f.name)}</span>`).join(' ')}</p>` : '') +
      `<p class="muted small as-hint">A skill loads a text only when it names it. The texts go to the model with the task, so write nothing here that must stay inside a system.</p>`;
  },
  example(el, use) {
    const n = el.dataset.name, box = $$('.as-ex').find(x => x.dataset.ex === n), ta = $$('.as-text').find(x => x.dataset.name === n);
    if (!box) return;
    if (!use) { box.hidden = !box.hidden; return; }
    if (ta.value.trim()) return toast('The field already holds a text. Empty it first to take the example.');
    ta.value = $$('p', box).map(p => p.textContent).join('\n'); ta.focus();
  },
  async save_knowledge() {
    let waits = false;
    for (const el of $$('.as-text')) {
      if (el.disabled) continue;
      const n = el.dataset.name, text = el.value.trim();
      if (text === (S.as.know[n] || '').trim()) continue;
      const r = await api('PUT', '/v1/admin/knowledge/' + n, {text});
      if (!r.ok) return this.fail(r);
      waits = waits || r.data.status === 'pending';
    }
    if (waits) toast('The texts wait for a second administrator. Until then nothing changes.', 'ok');
    return true;
  },

  // ---- 5 the first skill
  async skills() {
    const t = await get('/v1/setup/skill-templates'), ro = await get('/v1/admin/roles');
    if (!$('#as-body') || S.as.step !== 'skills') return;
    S.roles = ro;
    if (!t) { $('#as-body').innerHTML = note('warn', 'A skill is made by a person whose role may edit the skill library.'); return; }
    const none = !t.systems.length;
    S.as.tpl = t; S.as.pick = S.as.pick || (none ? 'company-qa' : 'lookup');
    $('#as-body').innerHTML = (none ? note('', '<span>No system is docked yet. A skill can still answer from your knowledge texts; the other kinds need a command of a system.</span> <a href="#/setup/systems">Dock a system</a>') : '') +
      `<section class="card"><div class="body"><div class="picks as-three">${t.templates.map(x => `<label class="pick"><input type="radio" name="as-tpl" value="${esc(x.id)}" ${S.as.pick === x.id ? 'checked' : ''}><span><b>${AS_TPL[x.id][0]}</b> ${asLevel(x.permission)}<small>${AS_TPL[x.id][1]}</small></span></label>`).join('')}</div></div></section>
      <section class="card section"><div class="body"><div class="split"><div><div id="as-skill-form"></div></div><div><h4>The skill as it will be saved</h4><pre class="code as-preview" id="as-skill-text"></pre><div id="as-skill-check"></div></div></div></div></section>
      ${t.skills.length ? `<p class="muted small as-hint"><span>Skills of this installation:</span> ${t.skills.map(s => `<span class="chip">${esc(s)}</span>`).join(' ')} · <a href="#/skills">Open the skill library</a></p>` : ''}`;
    $$('input[name=as-tpl]').forEach(el => { el.onchange = () => { S.as.pick = el.value; this.skillForm(); }; });
    this.skillForm();
  },
  skillForm() {
    const t = S.as.tpl, x = t.templates.find(y => y.id === S.as.pick), box = $('#as-skill-form');
    const cmds = t.systems.map(s => { const fit = s.commands.filter(c => x.levels.includes(c.level)); return fit.length ? `<div class="as-sys"><b>${esc(s.name)}</b>${fit.map(c => `<label class="check"><input type="checkbox" name="as-cmd" value="${esc(c.command)}"> <span class="mono">${esc(c.command.split('.').slice(1).join('.'))}</span> ${asLevel(c.level)}<small>${esc(c.description)}</small></label>`).join('')}</div>` : ''; }).join('');
    box.innerHTML = `<div class="field"><label for="as-sk-name">Name of the skill</label><input type="text" id="as-sk-name" maxlength="40" value="${esc(x.name)}" autocapitalize="none" spellcheck="false"><small class="muted">Lower case letters, digits and hyphens.</small></div>
      <div class="field"><label for="as-sk-what">What is it about?</label><input type="text" id="as-sk-what" maxlength="200" placeholder="${AS_TPL[x.id][2]}"><small class="muted">The orchestrator chooses a skill by this sentence, so say it the way people ask.</small></div>
      ${x.levels.length ? `<h4>Commands it may call</h4>${cmds || '<p class="muted">No docked system has a command this kind of skill can use.</p>'}` : '<p class="muted small">This skill calls no system. It answers from the knowledge texts you tick below.</p>'}
      ${x.permission === 'act' ? note('warn', 'This skill writes without asking anybody. Tick only the commands that may change something unseen; every call is in the audit log.') : ''}
      ${t.knowledge.length ? `<h4>Knowledge it loads</h4>${t.knowledge.map(n => `<label class="check"><input type="checkbox" name="as-kn" value="${esc(n)}" ${x.levels.length ? '' : 'checked'}> <span class="mono">${esc(n)}</span></label>`).join('')}` : x.levels.length ? '' : note('warn', '<span>There is no knowledge text yet.</span> <a href="#/setup/knowledge">Write one in step 4</a>')}
      ${S.roles && !S.roles.locked && !t.four_eyes ? `<h4>Roles that may use it</h4>${Object.keys(S.roles.roles).map(r => `<label class="check"><input type="checkbox" name="as-role" value="${esc(r)}" ${(S.me.roles || []).includes(r) ? 'checked' : ''}> <span class="mono">${esc(r)}</span></label>`).join('')}` : ''}
      <div class="row section"><button class="btn primary" data-act="as-skill">${t.four_eyes ? 'Propose the skill' : 'Create the skill'}</button><span class="muted small">${t.four_eyes ? 'A second person releases it in the skill library.' : 'It is in force at once.'}</span></div>`;
    let timer = null;
    const again = () => { clearTimeout(timer); timer = setTimeout(() => this.skillPreview(), 350); };
    $$('input', box).forEach(el => { el.oninput = again; el.onchange = again; });
    this.skillPreview();
  },
  skillBody(preview) {
    return {template: S.as.pick, name: $('#as-sk-name').value.trim(), what: $('#as-sk-what').value.trim() || (preview ? $('#as-sk-what').placeholder.replace(/^\S+\s/, '') : ''),
            commands: $$('input[name=as-cmd]:checked').map(i => i.value), knowledge: $$('input[name=as-kn]:checked').map(i => i.value), ...(shown() ? {lang: shown()} : {}), ...(preview ? {preview: true} : {})};
  },
  skillNeeds() { return ((S.as.tpl.templates.find(y => y.id === S.as.pick) || {}).levels || []).length > 0; },
  async skillPreview() {
    if (!$('#as-skill-text')) return;
    const body = this.skillBody(true);
    if (!body.commands.length && this.skillNeeds()) { $('#as-skill-text').textContent = ''; $('#as-skill-check').innerHTML = '<p class="muted small">Choose at least one command to see the skill.</p>'; return; }
    const r = await api('POST', '/v1/setup/skills', body);
    if (!$('#as-skill-text')) return;
    $('#as-skill-text').textContent = r.ok ? data(r.data.text) : '';
    const p = r.ok ? r.data.problems : problems(r);
    $('#as-skill-check').innerHTML = !r.ok ? note('bad', esc(why(r)) + (p.length ? `<ul>${p.map(x => `<li>${esc(x)}</li>`).join('')}</ul>` : '')) : p.length ? note('bad', `<ul>${p.map(x => `<li>${esc(x)}</li>`).join('')}</ul>`) : note('ok', 'Fits this installation.');
  },
  async createSkill() {
    const body = this.skillBody(false);
    if (!body.what) { toast('Say what the skill is about.', 'bad'); return $('#as-sk-what').focus(); }
    if (!body.commands.length && this.skillNeeds()) return toast('Choose at least one command.', 'bad');
    if (!this.skillNeeds() && !body.knowledge.length) return toast('Tick at least one knowledge text. The skill answers from it.', 'bad');
    const give = $$('input[name=as-role]:checked').map(i => i.value);
    const r = await api('POST', '/v1/setup/skills', body);
    if (!r.ok) return this.fail(r);
    if (r.data.status === 'active' && give.length) {         // the roles that may use it, in the same step
      const ro = await get('/v1/admin/roles'), roles = ro && JSON.parse(JSON.stringify(ro.roles));
      give.forEach(n => { if (roles && roles[n]) roles[n].skills = [...new Set([...(roles[n].skills || []), r.data.name])]; });
      const set = roles ? await api('PUT', '/v1/admin/roles', {roles, version: ro.version}) : null;
      if (set && !set.ok) this.fail(set);
      else if (set && !this.pending(set, 'roles')) { toast(`The skill ${data(r.data.name)} is in force and the roles ${data(give.join(', '))} may use it.`, 'ok'); return this.skills(); }
    }
    toast(r.data.status === 'active' ? `The skill ${data(r.data.name)} is in force. Give it to a role in the next step.` : `The skill ${data(r.data.name)} waits in the skill library for a second person.`, 'ok');
    this.skills();
  },

  // ---- 6 people and roles
  async people() {
    const [ro, us] = await Promise.all([get('/v1/admin/roles'), get('/v1/admin/users')]);
    if (!$('#as-body') || S.as.step !== 'people' || !ro) return;
    S.roles = ro; if (us) S.users = us;
    const count = {};
    ((us || {}).users || []).forEach(u => u.roles.forEach(r => { count[r] = (count[r] || 0) + 1; }));
    $('#as-body').innerHTML = this.waiting(ro.waiting) + (ro.locked ? note('', 'The roles come from roles.yaml and are changed there.') : '') + this.rolesCard(ro, count) +
      `<section class="card section"><header><h2>People</h2><div class="sp"></div>${us && us.manage ? `<button class="btn primary" data-act="user-new">${icon('plus')}Add user</button>` : ''}</header>
      <div class="body flush list">${((us || {}).users || []).map(u => `<div ${us.manage ? `class="click" data-act="user" data-name="${esc(u.user)}"` : ''}><span class="r">${u.roles.map(r => `<span class="chip">${esc(r)}</span>`).join('') || '<span class="muted">no role</span>'}</span><b>${esc(u.user)}</b><small>${u.display ? esc(u.display) : ''}${u.display && u.must_change ? ' · ' : ''}${u.must_change ? '<span>first sign-in open</span>' : ''}</small></div>`).join('') || empty('Nobody yet', '')}</div></section>
      <p class="muted small as-hint">${us && us.manage ? 'A new user gets a temporary password, shown once, and chooses their own at the first sign-in.' : 'People sign in through the directory of your company; their roles follow from their groups.'}</p>`;
  },
  rolesCard(ro, count) {
    return `<section class="card"><header><h2>Roles</h2><div class="sp"></div>${ro.locked ? '<small>roles.yaml</small>' : `<button class="btn" data-act="role-edit" data-role="">${icon('plus')}Add role</button>`}</header>
      <div class="body flush list">${Object.entries(ro.roles).map(([name, spec]) => { const r = {role: name, ...(spec || {}), connections: (spec || {}).connections === 'manage'}, n = ((spec || {}).skills || []).length;
        return `<div ${ro.locked ? '' : `class="click" data-act="role-edit" data-role="${esc(name)}"`}><span class="r">${gives(r)} <span class="badge">${n === 1 ? '1 skill' : `${num(n)} skills`}</span>${count ? ` <span class="badge">${(count[name] || 0) === 1 ? '1 person' : `${num(count[name] || 0)} people`}</span>` : ''}</span><b>${esc(name)}</b><small>${esc((spec || {}).description || '')}</small></div>`; }).join('')}</div></section>`;
  },
  roleEdit(name) {
    const ro = S.roles, spec = name ? ro.roles[name] || {} : {skills: []}, has = (spec.skills || []);
    const chk = (id, on, title, text) => `<label class="pick"><input type="checkbox" id="${id}" ${on ? 'checked' : ''}><span><b>${title}</b><small>${text}</small></span></label>`;
    dialog(dlgHead(`<span class="skill-ic big">${icon('users')}</span>`, name ? `Role ${esc(name)}` : 'Add role', ro.four_eyes ? 'A proposal. It applies once a second administrator has released it.' : 'Applies at once.') +
      `<div class="content"><div class="split"><div>
        <div class="field"><label for="ro-name">Name</label><input type="text" id="ro-name" maxlength="40" value="${esc(name || '')}" ${name ? 'disabled' : ''} autocapitalize="none" spellcheck="false"><small class="muted">Lower case letters, digits and hyphens, for example office or sales.</small></div>
        <div class="field"><label for="ro-desc">What it is for</label><input type="text" id="ro-desc" maxlength="200" value="${esc(spec.description || '')}"></div>
        <h4>Skills this role may use</h4><div class="picks">${ro.skills.map(s => `<label class="pick"><input type="checkbox" name="ro-skill" value="${esc(s.name)}" ${has.includes(s.name) ? 'checked' : ''}><span><b>${esc(s.name)}</b> ${level(s.permission)}<small>${esc(s.description)}</small></span></label>`).join('') || '<p class="muted">There is no skill yet. Add the skills to the role once they exist.</p>'}</div>
      </div><div><h4>What else it may do</h4><div class="picks">
        ${chk('ro-approver', spec.approver, 'Approve drafts', 'Decides drafts of the skills of this role, never the own ones unless you run KORA alone.')}
        ${chk('ro-monitor', spec.monitor, 'See the operation', 'Monitor, Live and Usage: what runs, how long, what it costs. No content of other people.')}
        ${chk('ro-conn', spec.connections === 'manage', 'Manage connections', 'Dock systems, enter credentials, set the models.')}
        ${chk('ro-admin', spec.admin, 'Administrator', 'People and roles, the audit log, the schedule and this assistant.')}</div>
        <div class="field"><label for="ro-lib">Skill library</label><select id="ro-lib">${asOpts([['', 'No access'], ['view', 'See all skills'], ['manage', 'Pause skills'], ['edit', 'Propose and change skills'], ['owner', 'Release skills']], spec.skill_library || '')}</select></div>
      </div></div></div>
      <footer>${name ? `<button class="btn danger" data-act="role-save" data-role="${esc(name)}" data-drop="1">Remove</button>` : ''}<div class="sp"></div><button class="btn" data-act="close">Cancel</button><button class="btn primary" data-act="role-save" data-role="${esc(name || '')}">${ro.four_eyes ? 'Submit proposal' : 'Save'}</button></footer>`, 'wide');
    if (!name) $('#ro-name').focus();
  },
  async roleSave(name, drop) {
    const ro = S.roles, roles = JSON.parse(JSON.stringify(ro.roles));
    if (drop) {
      if (await ask2(`Remove the role ${data(name)}?`, 'People who hold it lose what it gives. A role that a user still holds cannot be removed.', 'Remove', {danger: true}) === null) return;
      delete roles[name];
    } else {
      const n = name || $('#ro-name').value.trim();
      if (!n) { toast('Give the role a name.', 'bad'); return $('#ro-name').focus(); }
      if (!name && roles[n]) return toast('A role with this name exists already.', 'bad');
      const old = roles[n] || {}, spec = {...old, description: $('#ro-desc').value.trim(), skills: $$('input[name=ro-skill]:checked').map(i => i.value)};
      const set = (k, v) => { if (v) spec[k] = v; else delete spec[k]; };
      set('approver', $('#ro-approver').checked); set('monitor', $('#ro-monitor').checked); set('admin', $('#ro-admin').checked);
      set('connections', $('#ro-conn').checked ? 'manage' : ''); set('skill_library', $('#ro-lib').value);
      if (!spec.description) delete spec.description;
      roles[n] = spec;
    }
    const r = await api('PUT', '/v1/admin/roles', {roles, version: ro.version});
    if (!r.ok) return this.fail(r);
    closeDialog();
    if (!this.pending(r, 'roles')) toast('The roles are changed.', 'ok');
    if (S.route === 'setup') this.people(); else V.users.load();
  },

  // ---- 7 the first question
  async question() {
    const e = S.as.state.engine;
    $('#as-body').innerHTML = (e.done ? '' : note('warn', `<span>${e.offline ? 'KORA runs offline and calls no model.' : 'The model that plans has no key yet.'}</span> <a href="#/setup/model">Open the step AI model</a>`)) +
      `<section class="card"><div class="body"><div class="field"><label for="as-q">Your question</label><textarea id="as-q" maxlength="20000" placeholder="Ask something one of your skills can answer."></textarea></div>
      <div class="row"><button class="btn primary" data-act="as-ask">Ask</button><span class="muted" id="as-ask-state"></span></div><div id="as-answer"></div><div id="answer-views"></div></div></section>
      <div class="grid g2 section"><section class="card"><header><h2>Where drafts wait</h2></header><div class="body"><p class="muted">A skill that drafts never sends anything by itself. Its drafts wait on the page Approvals until a person decides.</p><a class="btn" href="#/approvals">Open Approvals</a></div></section>
      <section class="card"><header><h2>Your project as files</h2></header><div class="body"><p class="muted">Everything you set here, as kora.yaml, roles.yaml, the knowledge texts and the skills. No key and no password is in it.</p><button class="btn" data-act="as-export">Project as files</button></div></section></div>`;
  },
  async ask() {
    if (S.asking) return;
    const text = $('#as-q').value.trim(), say = t => { const el = $('#as-ask-state'); if (el) el.textContent = t; };
    if (!text) return $('#as-q').focus();
    S.asking = true; say('The orchestrator is planning …'); $('#as-answer').innerHTML = ''; showViews([], $('#answer-views'));
    let r = await api('POST', '/api/ask', {text, context: []});
    if (!r.ok) { say(''); S.asking = false; return toast(why(r), 'bad'); }
    let d = r.data;
    for (let i = 0; i < 600 && !['answered', 'failed'].includes(d.status); i++) {
      await new Promise(s => setTimeout(s, 700));
      const t = await get('/api/turns/' + d.turn);
      if (!t) break;
      d = t;
      if ($('#as-ask-state')) $('#as-ask-state').textContent = (d.jobs || []).map(j => `#${j.id} ${data(j.skill)}: ${data(j.status)}`).join(' · ') || data(d.status);
    }
    S.asking = false; say('');
    if (!$('#as-answer')) return;
    const c = await get('/v1/setup/cost/' + d.turn);
    const cost = !c ? '' : `<div class="tiles as-cost"><div class="tile"><small>Skills at work</small><b>${num(c.jobs)}</b></div><div class="tile"><small>Tokens read</small><b>${num(c.tokens_in)}</b></div><div class="tile"><small>Tokens written</small><b>${num(c.tokens_out)}</b></div>
      <div class="tile"><small>Cost of the skills</small><b>${c.cost === null ? '–' : esc(c.cost.toLocaleString(shown() || 'en', {minimumFractionDigits: 2, maximumFractionDigits: 4})) + ' ' + esc(c.currency)}</b><em>${c.cost === null ? 'enter prices in the step AI model' : 'planning is counted on the page Usage'}</em></div></div>`;
    $('#as-answer').innerHTML = `<div class="answer">${(d.answer ? plain(d.answer) : ui('No answer.'))}</div>${cost}<p class="section"><a class="btn" href="#/chat">${icon('chat')}Go on in the chat</a></p>`;
    $('#as-q').value = '';
    if ((d.views || []).length) showViews(d.views, $('#answer-views'));
    this.mark('done');
  },
};

// ------------------------------------------------------------------ sign-in to KORA itself (auth.mode: local)
const field = (id, label, type, extra, hint) => `<div class="field"><label for="${id}">${label}</label><input type="${type}" id="${id}" ${extra || ''}>${hint ? `<small class="muted">${hint}</small>` : ''}</div>`;
const STEPS = ['Administrator', 'Authenticator app', 'Recovery codes'];
const wizard = at => S.wizard && ['admins', 'all'].includes(S.auth.mfa) ? `<ol class="wizard">${STEPS.map((s, i) => `<li class="${i < at ? 'done' : i === at ? 'on' : ''}"><i>${i < at ? icon('check') : i + 1}</i>${s}</li>`).join('')}</ol>` : '';
const authMsg = (text, kind) => { const m = $('#auth-msg'); if (m) m.innerHTML = text ? note(kind === undefined ? 'bad' : kind, esc(text)) : ''; };
const OUT = '<p class="muted small center"><a href="#" data-act="signout">Sign out</a></p>';
function gate(title, text, body, at) {
  S.me = null; closeDialog(true); closeDialog();
  $('#app').classList.add('gate');
  $('#nav').innerHTML = ''; $('#foot').textContent = ''; $('#who').textContent = '';
  $('#view').innerHTML = `<div class="auth"><div class="logo brand">${$('.logo').innerHTML}</div>${wizard(at || 0)}<section class="card"><div class="body"><h1>${title}</h1><p class="muted lead">${text}</p><div id="auth-msg"></div>${body}</div></section></div>`;
  const first = $('#view input'); if (first) first.focus();
}
function onSubmit(id, fn) {
  const f = $(id);
  f.onsubmit = async e => {
    e.preventDefault();
    const b = $('button[type=submit]', f);
    b.disabled = true; authMsg('');
    try { await fn(); } finally { b.disabled = false; }
  };
}
const pwFields = p => field(p + '-pw', 'New password', 'password', 'autocomplete="new-password" maxlength="256" required', `At least ${num(S.auth.password_min || 12)} characters. A sentence of a few words is a good one.`) +
  field(p + '-pw2', 'Repeat it', 'password', 'autocomplete="new-password" maxlength="256" required');
function newPw(p) {
  const a = $('#' + p + '-pw').value;
  if (a !== $('#' + p + '-pw2').value) { authMsg('The two passwords differ.'); return null; }
  return a;
}
async function account(msg) {        // who is signed in, and what has to happen before the dashboard opens
  const m = await get('/auth/mode'); if (m) S.auth = m;
  if (S.auth.setup) { S.wizard = true; return gateSetup(); }
  const r = await api('GET', '/auth/session');
  if (!r.ok) { S.csrf = null; return gateLogin(msg); }
  S.acct = r.data; S.csrf = r.data.csrf;
  if (r.data.limited === 'password') return gatePassword();
  if (r.data.limited === 'mfa') return gateMfa();
  $('#app').classList.remove('gate');
  if (S.wizard) { S.wizard = false; location.hash = S.auth.assistant ? '#/setup' : '#/users'; }
  await signIn();
}
function gateLogin(msg) {
  gate('Sign in', 'KORA shows what the signed-in person may see.',
    `<form id="f-login">${field('li-user', 'User name', 'text', 'autocomplete="username" autocapitalize="none" spellcheck="false" maxlength="100" required')}` +
    field('li-pw', 'Password', 'password', 'autocomplete="current-password" maxlength="256" required') +
    `<div id="li-code-box" hidden>${field('li-code', 'Code from your authenticator app', 'text', 'autocomplete="one-time-code" inputmode="numeric" maxlength="12"', 'Or one of your recovery codes.')}</div>
    <button type="submit" class="btn primary block">Sign in</button></form><p class="muted small center">Forgot the password? An administrator gives you a new temporary one.</p>`);
  if (msg) authMsg(msg, 'warn');
  onSubmit('#f-login', async () => {
    const body = {user: $('#li-user').value, password: $('#li-pw').value};
    if (!$('#li-code-box').hidden) body.code = $('#li-code').value;
    const r = await api('POST', '/auth/login', body);
    if (r.ok) { S.csrf = r.data.csrf; return account(); }
    const d = r.data && r.data.detail;
    if (d && d.need === 'code') { $('#li-code-box').hidden = false; $('#li-code').required = true; $('#li-code').focus(); const m = $('#auth-msg'); if (m) m.innerHTML = note('', 'Enter the code from your authenticator app.'); return; }
    authMsg(why(r)); $('#li-pw').select();
  });
}
function gateSetup() {
  gate('Set up KORA', ['admins', 'all'].includes(S.auth.mfa) ? 'Create the first administrator. KORA wrote a setup code to its log when it started. It works once. After that you set up an authenticator app.' : 'Create the first administrator. KORA wrote a setup code to its log when it started. It works once.',
    `<form id="f-setup">${field('su-code', 'Setup code', 'text', 'autocomplete="off" autocapitalize="characters" spellcheck="false" maxlength="20" placeholder="XXXX-XXXX-XXXX" required', 'From the log of the server. <code>kora user setup-code</code> prints a new one.')}` +
    field('su-user', 'User name', 'text', 'autocomplete="username" autocapitalize="none" spellcheck="false" maxlength="64" required', 'Lower case letters, digits, and . _ - @') + pwFields('su') +
    '<button type="submit" class="btn primary block">Create administrator</button></form>' +
    (S.auth.assistant ? `<div class="as-code"><p class="muted small">Started with Docker? This prints the line with the setup code:</p><div class="row"><code id="su-cmd" data-keep>docker compose -f compose.company.yml logs kora | grep "setup code"</code><button type="button" class="btn small" data-act="copy-cmd">Copy</button></div><p class="muted small">After this step the assistant leads you through the rest: company, model, systems, knowledge, skills, people.</p></div>` : ''), 0);
  onSubmit('#f-setup', async () => {
    const pw = newPw('su'); if (pw === null) return;
    const r = await api('POST', '/auth/setup', {code: $('#su-code').value, user: $('#su-user').value, password: pw});
    if (!r.ok) return authMsg(why(r));
    S.csrf = r.data.csrf; await account();
  });
}
function gatePassword() {
  gate('Choose your password', 'You signed in with a temporary password. Choose your own before you go on.',
    `<form id="f-pw">${field('cp-old', 'Temporary password', 'password', 'autocomplete="current-password" maxlength="256" required')}${pwFields('cp')}<button type="submit" class="btn primary block">Save password</button></form>` + OUT);
  onSubmit('#f-pw', async () => {
    const pw = newPw('cp'); if (pw === null) return;
    const r = await api('POST', '/auth/password', {old: $('#cp-old').value, new: pw});
    if (!r.ok) return authMsg(why(r));
    S.csrf = r.data.csrf; await account();
  });
}
function gateMfa() {
  gate('Set up your authenticator app', 'Your account needs a second step at sign-in: a code from an app on your phone.', '<div id="mfa-box"></div>' + OUT, 1);
  mfaForm($('#mfa-box'), () => account());
}
function qr(rows) {
  const n = rows.length;
  let d = '';
  rows.forEach((row, y) => { for (let x = 0; x < n; x++) if (row[x] === '1') d += `M${x + 4} ${y + 4}h1v1h-1z`; });
  return `<svg class="qr" viewBox="0 0 ${n + 8} ${n + 8}" role="img" aria-label="QR code for the authenticator app"><rect width="${n + 8}" height="${n + 8}" fill="#fff"/><path d="${d}" fill="#000"/></svg>`;
}
/* Three steps in one box: the password once more, the code to scan and the first code from the app, the recovery codes. */
function mfaForm(box, done) {
  box.innerHTML = `<form id="f-mfa1">${field('mf-pw', 'Your password', 'password', 'autocomplete="current-password" maxlength="256" required', 'To make sure it is you.')}<button type="submit" class="btn primary block">Continue</button></form>`;
  $('#mf-pw').focus();
  onSubmit('#f-mfa1', async () => {
    const r = await api('POST', '/auth/mfa/begin', {password: $('#mf-pw').value});
    if (!r.ok) return authMsg(why(r));
    box.innerHTML = `<div class="mfa">${qr(r.data.qr)}<div><ol class="plain"><li>Open an authenticator app on your phone. Any app for time-based codes (TOTP) works.</li><li>Scan the picture, or type this key into the app:<code class="key">${esc(r.data.secret)}</code></li><li>Enter the six digits the app shows.</li></ol>
      <form id="f-mfa2">${field('mf-code', 'Code from the app', 'text', 'autocomplete="one-time-code" inputmode="numeric" maxlength="7" required')}<button type="submit" class="btn primary block">Confirm</button></form></div></div>`;
    $('#mf-code').focus();
    onSubmit('#f-mfa2', async () => {
      const c = await api('POST', '/auth/mfa/confirm', {code: $('#mf-code').value});
      if (!c.ok) { authMsg(why(c)); return $('#mf-code').select(); }
      const w = $('.wizard'); if (w) w.outerHTML = wizard(2);
      S.codes = c.data.recovery_codes.join('\n');
      box.innerHTML = note('ok', 'The authenticator app is set up. From now on sign-in asks for a code.') + `<p class="muted">These recovery codes replace the app when the phone is lost. Each works once. Keep them where only you find them, not on the phone.</p>
        <div class="codes">${c.data.recovery_codes.map(x => `<code>${esc(x)}</code>`).join('')}</div><div class="row"><button class="btn" data-act="copy-codes">Copy</button><div class="sp"></div><button class="btn primary" id="mf-done">I have saved them</button></div>`;
      $('#mf-done').onclick = () => { S.codes = null; done(); };
    });
  });
}
V.account = {
  async open() {
    const r = await api('GET', '/auth/session');
    if (!r.ok) return account('Your session ended. Sign in again.');
    const a = S.acct = r.data; S.csrf = a.csrf;
    dialog(dlgHead(`<span class="avatar big">${esc(a.user.slice(0, 2))}</span>`, esc(a.display || a.user), `${esc(a.user)} · ${(a.roles.length ? esc(a.roles.join(', ')) : ui('no roles'))}`) +
      `<div class="content"><div class="tiles"><div class="tile ${a.mfa ? 'ok' : ''}"><small>Two-step sign-in</small><b>${a.mfa ? 'On' : 'Off'}</b><em>${a.mfa ? `${num(a.recovery_left)} recovery codes left` : 'password only'}</em></div>
      <div class="tile"><small>Password</small><b>${ago(a.password_changed)}</b><em>last changed</em></div>
      <div class="tile"><small>Session ends</small><b>${hm(a.session_expires)}</b><em>or after ${num(a.idle_minutes)} minutes without a request</em></div>
      <div class="tile"><small>Tokens</small><b>${num(a.tokens.length)}</b><em>for command line and tools</em></div></div><div id="auth-msg"></div><div id="acct"></div></div>
      <footer><button class="btn" data-act="signout-all">Sign out everywhere</button><div class="sp"></div><button class="btn" data-act="close">Close</button><button class="btn primary" data-act="signout">Sign out</button></footer>`);
    this.body();
  },
  body() {
    const a = S.acct;
    $('#acct').innerHTML = `<h4>Password</h4><div class="row"><span class="muted">Kept as a salted hash only. Changing it signs you out everywhere else.</span><div class="sp"></div><button class="btn" data-act="acct" data-a="pw">Change password</button></div>
      <h4>Authenticator app</h4><div class="row"><span class="muted">${a.mfa ? 'On. Sign-in asks for a code from your app.' : a.mfa_policy === 'off' ? 'Switched off for this installation (auth.mfa in kora.yaml).' : 'Off. A code from an app on your phone makes a stolen password useless.'}</span><div class="sp"></div>` +
      (a.mfa_policy === 'off' ? '' : `${a.mfa && !a.mfa_required ? '<button class="btn" data-act="acct" data-a="mfa-off">Switch off</button>' : ''}<button class="btn" data-act="acct" data-a="mfa">${a.mfa ? 'Set up a new app' : 'Set up'}</button>`) + `</div>
      <h4>Personal tokens</h4><p class="muted">A token lets a tool act as you: the command line, the MCP server, a script. It has the roles you have at that moment and cannot change accounts.</p>` +
      a.tokens.map(t => `<div class="row tok"><span class="chip">${esc(t.name)}</span><small class="muted">made ${day(t.created)} · used ${ago(t.last_used)} · ends ${day(t.expires)}</small><div class="sp"></div><button class="btn small" data-act="acct-token" data-id="${t.id}">Revoke</button></div>`).join('') +
      `<form id="f-token" class="row tok"><input type="text" id="tk-name" maxlength="60" placeholder="Name, e.g. laptop command line" aria-label="Name of the token" required><select id="tk-days" aria-label="Valid for"><option value="30">30 days</option><option value="90" selected>90 days</option><option value="365">a year</option></select><button type="submit" class="btn">Create token</button></form>`;
    onSubmit('#f-token', async () => {
      const r = await api('POST', '/auth/tokens', {name: $('#tk-name').value.trim(), days: +$('#tk-days').value});
      if (!r.ok) return authMsg(why(r));
      await this.open();
      showOnce('Token ' + r.data.name, 'Shown once. Give it to the tool as KORA_TOKEN. Whoever has it acts as you until it ends or you revoke it.', r.data.token);
    });
  },
  act(a) {
    const box = $('#acct'), back = '<button type="button" class="btn" data-act="acct" data-a="back">Cancel</button>';
    authMsg('');
    if (a === 'back') return this.body();
    if (a === 'mfa') return mfaForm(box, () => this.open());
    if (a === 'pw') {
      box.innerHTML = `<h4>Change password</h4><form id="f-acpw">${field('ac-old', 'Current password', 'password', 'autocomplete="current-password" maxlength="256" required')}${pwFields('ac')}<div class="row">${back}<div class="sp"></div><button type="submit" class="btn primary">Save password</button></div></form>`;
      $('#ac-old').focus();
      return onSubmit('#f-acpw', async () => {
        const pw = newPw('ac'); if (pw === null) return;
        const r = await api('POST', '/auth/password', {old: $('#ac-old').value, new: pw});
        if (!r.ok) return authMsg(why(r));
        S.csrf = r.data.csrf; toast('Password changed'); await this.open();
      });
    }
    box.innerHTML = `<h4>Switch the authenticator app off</h4><form id="f-acoff">${field('ao-pw', 'Your password', 'password', 'autocomplete="current-password" maxlength="256" required')}<div class="row">${back}<div class="sp"></div><button type="submit" class="btn danger">Switch off</button></div></form>`;
    $('#ao-pw').focus();
    onSubmit('#f-acoff', async () => {
      const r = await api('POST', '/auth/mfa/disable', {password: $('#ao-pw').value});
      if (!r.ok) return authMsg(why(r));
      toast('Authenticator app switched off'); await this.open();
    });
  },
  async revoke(id) {
    const r = await api('POST', `/auth/tokens/${id}/revoke`);
    if (!r.ok) return authMsg(why(r));
    toast('Token revoked'); this.open();
  },
  async out(everywhere) {
    try { sessionStorage.removeItem(chKey()); } catch (e) { /* private mode */ }
    CH.who = null;
    await api('POST', '/auth/logout', {everywhere});
    S.csrf = null; S.acct = null; S.status = null;
    account(everywhere ? 'You are signed out on every device.' : '');
  },
};

// ------------------------------------------------------------------ routing, polling, actions
async function route() {
  const old = new URLSearchParams(location.search).get('open');      // links of the connections page before 1.10
  if (old && !location.hash) {
    const rest = new URLSearchParams(location.search); rest.delete('open');
    history.replaceState(null, '', location.pathname + (rest.size ? '?' + rest : '') + (old.startsWith('skill:') ? '#/skills/' + encodeURIComponent(old.slice(6)) : '#/connections/' + encodeURIComponent(old)));
  }
  const parts = (location.hash.replace(/^#\/?/, '') || (location.pathname.replace(/\/+$/, '').endsWith('/connections') ? 'connections' : 'chat')).split('/');
  let r = parts[0];
  const item = NAV.find(n => n.id === r), sub = parts[1] ? decodeURIComponent(parts[1]) : '';
  if (!item || (item.show && !item.show())) { r = 'chat'; if (location.hash) history.replaceState(null, '', location.pathname + location.search + '#/chat'); }
  S.route = r; $('#app').classList.remove('open');
  closeDialog(true); closeDialog();                // a dialog belongs to the page it was opened on
  if (r === 'skills' && sub === 'proposals') S.tab.skills = 'proposals';
  nav();
  const entered = V[r].enter();
  if (S.status && V[r].tick) V[r].tick(S.status);
  $('#view').focus({preventScroll: true});
  if (!sub || sub === 'proposals') return;
  await entered;                                   // a link can name one thing to open: #/skills/stock-keeper
  if (r === 'skills') sub === 'new' ? (can.library('edit') && V.skills.edit(null)) : V.skills.open(sub);
  if (r === 'approvals') V.approvals.open(+sub);
  if (r === 'connections') V.connections.open(sub);
}
async function poll() {
  if (document.hidden || !S.me) return;
  const st = await api('GET', '/api/status'), s = st.ok ? st.data : null;
  if (st.status === 401 && S.auth.mode === 'local') return account('Your session ended. Sign in again.');
  if (!s) return;
  S.status = s; S.n = (S.n || 0) + 1;
  $('#company').textContent = data(s.company || '');
  const inst = $('#installation');          // 1.34: which installation this is, in a colour of its own
  inst.hidden = !s.installation;
  if (s.installation) {
    inst.textContent = data(s.installation);
    inst.style.setProperty('--h', [...s.installation].reduce((h, c) => (h * 31 + c.charCodeAt(0)) % 360, 7));
    document.title = ['KORA', s.installation].join(' · ');
  }
  $('#engine').hidden = false; $('#engine').textContent = `engine: ${data(s.engine)}`;
  $('#private').hidden = !s.private;
  if (can.library('view') && S.n % 5 === 1) { const p = await get('/v1/library/proposals'); if (p) S.proposals = p.length; }
  if (S.me && S.me.connections && S.n % 5 === 2) { const c = await get('/v1/admin/connections/changes'); if (c) S.changes = c.filter(x => x.may_release).length; }
  nav();
  notice(s.update);
  holds(s.holds);
  const v = V[S.route];
  if (v && v.tick) v.tick(s);
}
// what KORA holds back right now, above every page: a model that is not reachable, a budget that is used up
const WHY = {'not reachable': 'not reachable', 'no answer in time': 'no answer in time', 'credentials missing or refused': 'credentials missing or refused'};
function holds(h) {
  const el = $('#holds'), rows = [];
  for (const m of (h && h.models) || []) {
    const why = WHY[m.why] || esc(m.why || '');   // a known reason is a text of the dashboard, anything else is data
    rows.push(`<div>${icon('warn')}<span><b><span>The model</span> <span class="mono">${esc(m.model)}</span> <span>has not been reachable since ${hm(m.since)}.</span></b> <span>Reason:</span> <span>${why}</span><span>.</span> <span>${m.waiting === 1 ? `${num(1)} job waits for it.` : `${num(m.waiting)} jobs wait for it.`}</span> <span>Questions get that answer at once; KORA tries again by itself.</span></span></div>`);
  }
  const b = h && h.budget;
  if (b) rows.push(`<div>${icon('warn')}<span><b>The AI budget of this month is used up: ${num(b.spent)} of ${num(b.month)} ${esc(b.currency)}.</b> <span>${b.mode === 'stop' ? 'New requests and scheduled runs are held until the month ends or the budget is raised.' : 'Scheduled runs are held until the month ends or the budget is raised. People can still ask.'}</span></span>${can.monitor() ? '<a href="#/usage">Usage</a>' : ''}</div>`);
  const html = rows.join('');
  if (el.dataset.h === html) return;
  el.dataset.h = html; el.innerHTML = html; el.hidden = !rows.length;
}
// a newer version: one line for administrators, above every page, until they close it for that version
function notice(u) {
  const el = $('#notice');
  let seen = null;
  try { seen = localStorage.getItem('kora-update-seen'); } catch (e) { /* private mode */ }
  if (!u || !u.latest || seen === u.latest) { el.hidden = true; return; }
  if (el.dataset.v === u.latest && !el.hidden) return;
  el.dataset.v = u.latest; el.hidden = false; el.className = u.security ? 'bad' : '';
  el.innerHTML = `${icon('info')}<span><b>${u.security ? `KORA ${esc(u.latest)} closes a security gap.` : `KORA ${esc(u.latest)} is available.`}</b> <span>This installation runs ${esc(u.current)}.</span></span>` +
    (u.notes ? `<a href="${esc(u.notes)}" target="_blank" rel="noopener noreferrer">What is new</a>` : '') + `<a href="#/system">How to update</a>` +
    `<button class="x" data-act="notice-close" data-v="${esc(u.latest)}" aria-label="Close">${icon('x')}</button>`;
}
async function signIn() {
  const r = await api('GET', '/api/whoami');
  if (!r.ok) {
    S.me = null;
    $('#nav').innerHTML = ''; $('#foot').textContent = ''; $('#who').textContent = '';
    $('#view').innerHTML = head('Sign in', '') + note('warn', esc(why(r)) + '<br>This dashboard shows what the signed-in person may see. Open it through your sign-in, or choose a demo user in dev mode.');
    return;
  }
  S.me = r.data; S.status = null; S.hist = []; S.setupOpen = false;
  if (S.me.admin && S.auth.assistant) {            // an empty project: the assistant is the first page until it is closed
    const st = await get('/v1/setup');
    S.setupOpen = !!(st && st.open);
    if (S.setupOpen && !location.hash) history.replaceState(null, '', location.pathname + location.search + '#/setup');
  }
  await poll(); route();
}
function theme(next) {
  const cur = document.documentElement.dataset.theme || (matchMedia('(prefers-color-scheme: light)').matches ? 'light' : 'dark');
  const asked = new URLSearchParams(location.search).get('theme');
  const t = next ? (cur === 'dark' ? 'light' : 'dark') : (['dark', 'light'].includes(asked) ? asked : localStorage.getItem('kora-theme') || '');
  if (t) document.documentElement.dataset.theme = t;
  if (next) localStorage.setItem('kora-theme', t);
}
const ACT = {
  close: () => closeDialog(), close2: () => closeDialog(true),
  menu: () => $('#app').classList.toggle('open'),
  theme: () => theme(true),
  ask: () => chSend(),
  'chat-new': () => chNew(), 'chat-open': el => chOpen(+el.dataset.id), 'chat-drop': el => chDrop(+el.dataset.id), 'chat-copy': el => V.chat.copy(+el.dataset.i),
  'vw-open': el => { const host = $('#answer-views'); mountView({kind: el.dataset.kind, skill: el.dataset.skill, command: el.dataset.command}, host); host.lastElementChild.scrollIntoView({block: 'nearest', behavior: 'smooth'}); },
  'rp-large': el => rpLarge(el.dataset.vw), 'rp-save': el => rpSave(el.dataset.vw),
  'vw-close': el => { delete VW.open[el.dataset.vw]; delete RP.open[el.dataset.vw]; const x = $('#vw-' + el.dataset.vw); if (x) x.remove(); },
  'vw-sort': el => { const v = VW.open[el.dataset.vw]; if (!v) return; v.sort = v.sort === el.dataset.col ? '-' + el.dataset.col : el.dataset.col; v.offset = 0; v.detail = undefined; loadView(v.id); },
  'vw-page': el => { const v = VW.open[el.dataset.vw]; if (!v) return; v.offset = Math.max(0, v.offset + (+el.dataset.d) * (v.desc.limit || 25)); v.detail = undefined; loadView(v.id); },
  'vw-drop': el => { const v = VW.open[el.dataset.vw]; if (!v) return; v.filters.splice(+el.dataset.i, 1); v.offset = 0; v.detail = undefined; loadView(v.id); },
  'vw-reset': el => { const v = VW.open[el.dataset.vw]; if (!v) return; v.filters = []; v.sort = null; v.offset = 0; v.detail = undefined; loadView(v.id); },
  'vw-row': el => { const v = VW.open[el.dataset.vw]; if (v && String(v.detail) === el.dataset.key && el.closest('tr.on')) { v.detail = undefined; return vwRowShut(v.id); } openRow(+el.dataset.vw, el.dataset.key); },
  'vw-row-close': el => { const v = VW.open[el.dataset.vw]; if (v) v.detail = undefined; vwRowShut(el.dataset.vw); },
  'vw-say': el => sayView(+el.dataset.vw),
  'vw-add': el => addFilter(+el.dataset.vw),
  'vw-send': el => sendForm(+el.dataset.vw),
  'vw-again': el => { const v = VW.open[el.dataset.vw]; if (!v) return; v.values = {}; v.wrong = []; v.given = false; loadView(v.id); },
  tab: el => { S.tab[el.dataset.view] = el.dataset.tab; closeDialog(); if (S.route !== el.dataset.view) location.hash = '#/' + el.dataset.view; else V[el.dataset.view].enter(); },
  approval: el => V.approvals.open(+el.dataset.id),
  decide: el => V.approvals.decide(+el.dataset.id, el.dataset.d),
  batch: el => V.approvals.batch(el.dataset.action, el.dataset.d),
  skill: el => V.skills.open(el.dataset.name),
  'skill-new': () => V.skills.edit(null),
  'skill-edit': () => V.skills.edit(S.skill),
  'skill-submit': () => V.skills.submit(),
  'ed-mode': () => V.skills.edMode(), 'ed-draft': () => V.skills.edDraft(), 'ed-file': () => V.skills.edFile(),
  'bc-mode': () => V.skills.bcMode(), 'bc-add': () => V.skills.bcAdd(), 'bc-del': el => V.skills.bcDel(+el.dataset.i), 'bc-draft': () => V.skills.bcDraft(),
  'skill-pause': el => V.skills.pause(el.dataset.name, el.dataset.on === '1'),
  'bench-cases': () => V.skills.benchCases(), 'bench-cases-save': () => V.skills.benchCasesSave(false), 'bench-cases-drop': () => V.skills.benchCasesSave(true),
  'bench-run': () => V.skills.benchRun(), 'bench-start': () => V.skills.benchStart(),
  'bench-rate': () => V.skills.benchRate(), 'bench-rate-send': () => V.skills.benchRateSend(),
  'bench-adopt': el => V.skills.benchAdopt(el.dataset.model),
  'skill-remove': el => V.skills.remove(el.dataset.name),
  prop: el => V.skills.decide(+el.dataset.id, el.dataset.d),
  'prop-test': el => V.skills.test(+el.dataset.id),
  sched: el => V.schedule.act(+el.dataset.n, el.dataset.a),
  gw: el => V.connections.open(el.dataset.name),
  'sy-mode': () => V.connections.sysMode(), 'sy-example': () => V.connections.sysExample(), 'sy-cmd-add': () => V.connections.sysAct('cmd-add'), 'sy-cmd-del': el => V.connections.sysAct('cmd-del', el),
  'sy-par-add': el => V.connections.sysAct('par-add', el), 'sy-par-del': el => V.connections.sysAct('par-del', el),
  'sys-new': () => V.connections.edit(null),
  'sys-edit': el => V.connections.edit(el.dataset.name),
  'sys-submit': () => V.connections.submit(),
  'sys-remove': el => V.connections.remove(el.dataset.name),
  'sys-test': el => V.connections.test(el.dataset.name),
  secret: el => V.connections.secret(el),
  'secret-drop': el => V.connections.secretDrop(el),
  'ai-key': el => V.connections.key(el.dataset.model),
  'ai-test': el => V.connections.testModel(el.dataset.model),
  'ai-edit': () => V.connections.models(),
  'ai-add': el => V.connections.addModel(el.dataset.p),
  'ai-del': el => V.connections.delModel(+el.dataset.i),
  'ai-save': () => V.connections.saveModels(),
  chg: el => V.connections.change(+el.dataset.id),
  'git-edit': () => V.skills.gitEdit(),
  'git-save': () => V.skills.gitSave(false),
  'git-off': () => V.skills.gitSave(true),
  'git-token': () => V.skills.gitToken(false),
  'git-token-drop': () => V.skills.gitToken(true),
  'git-push': () => V.skills.gitPush(),
  'chg-do': el => V.connections.decide(+el.dataset.id, el.dataset.d),
  audit: el => V.audit.open(+el.dataset.id),
  'audit-load': () => V.audit.load(),
  'update-check': () => V.system.check(),
  'sys-copy': el => copy($('#sys-cmd').textContent),
  'sys-load': () => V.system.load(),
  'notice-close': el => { try { localStorage.setItem('kora-update-seen', el.dataset.v); } catch (e) { /* private mode */ } $('#notice').hidden = true; },
  user: el => V.users.open(el.dataset.name),
  'user-new': () => V.users.add(),
  'user-create': () => V.users.create(),
  'user-save': () => V.users.save(),
  'user-do': el => V.users.act(el.dataset.a),
  'user-token': el => V.users.token(+el.dataset.id),
  account: () => V.account.open(),
  acct: el => V.account.act(el.dataset.a),
  'acct-token': el => V.account.revoke(+el.dataset.id),
  signout: () => V.account.out(false),
  'signout-all': () => V.account.out(true),
  'copy-once': () => copy($('#once-v').textContent),
  'copy-codes': () => copy(S.codes || ''),
  'copy-cmd': el => copy($('code', el.parentNode).textContent),
  'as-next': () => V.setup.next(false), 'as-skip': () => V.setup.next(true), 'as-finish': () => V.setup.finish(), 'as-export': () => V.setup.export(),
  'as-model': () => V.setup.saveModel(), 'as-example': el => V.setup.example(el), 'as-example-use': el => V.setup.example(el, true), 'as-skill': () => V.setup.createSkill(), 'as-ask': () => V.setup.ask(),
  'as-chg': el => V.setup.change(+el.dataset.id, el.dataset.d),
  'role-edit': el => V.setup.roleEdit(el.dataset.role), 'role-save': el => V.setup.roleSave(el.dataset.role, el.dataset.drop === '1'),
};
document.addEventListener('click', e => {
  const el = e.target.closest('[data-act]');
  if (!el) return;
  if (el.tagName === 'A') e.preventDefault();
  const fn = ACT[el.dataset.act];
  if (fn) once(el, fn);
});
document.addEventListener('keydown', e => {
  // as in a chat: Enter sends, Shift and Enter starts a new line; Enter that finishes an input method is no sending
  if (e.key === 'Enter' && !e.shiftKey && !e.isComposing && e.keyCode !== 229 && e.target.id === 'q') { e.preventDefault(); chSend(); }
  if (e.key === 'Enter' && !e.shiftKey && !e.isComposing && e.keyCode !== 229 && e.target.id === 'as-q') { e.preventDefault(); V.setup.ask(); }
  if (e.key === 'Enter' && e.target.id === 'au-u') V.audit.load();
  if (e.key === 'Enter' && e.target.classList && e.target.classList.contains('vw-say')) sayView(+e.target.dataset.vw);
  if (e.key === 'Enter' && e.target.classList && e.target.classList.contains('vw-val')) addFilter(+e.target.closest('.vw').id.slice(3));
});
document.addEventListener('input', e => { if (e.target.dataset && e.target.dataset.vwf) vwEntry(e.target); });
document.addEventListener('change', e => {
  if (e.target.classList && e.target.classList.contains('vw-col')) vwColumn(e.target);
  if (e.target.dataset && e.target.dataset.vwf) vwEntry(e.target);
});
window.addEventListener('hashchange', () => { if (S.me) route(); });
document.addEventListener('visibilitychange', () => { if (!document.hidden) poll(); });

(async function start() {
  if (window.KORA_I18N) await window.KORA_I18N.ready;     // the language first: data is fenced from the first page on
  theme(false);
  $('#theme').innerHTML = icon('sun'); $('.menu-btn').innerHTML = icon('menu');
  S.auth = await get('/auth/mode') || S.auth;
  if (S.auth.mode === 'local') { await account(); S.timer = setInterval(poll, 2000); return; }
  S.devUsers = (await get('/api/dev-users') || []).map(p => typeof p === 'string' ? {user: p, roles: []} : p);
  if (S.devUsers.length) {
    const sel = $('#user'), want = new URLSearchParams(location.search).get('user') || sessionStorage.getItem('kora-user');
    sel.innerHTML = S.devUsers.map(p => `<option value="${esc(p.user)}">${esc(p.user)}${p.roles && p.roles.length ? ' · ' + esc(p.roles.join(', ')) : ''}</option>`).join('');
    if (want && S.devUsers.some(p => p.user === want)) sel.value = want;
    S.user = sel.value; $('#devuser').hidden = false;
    sel.onchange = () => { S.user = sel.value; sessionStorage.setItem('kora-user', S.user); closeDialog(); signIn(); };
  }
  await signIn();
  S.timer = setInterval(poll, 2000);
})();
})();
