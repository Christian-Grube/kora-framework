/* KORA dashboard. Plain JavaScript, no framework, no build step, nothing loaded from elsewhere.
   Every view asks the API as the signed-in person; what the person may not see, the server does not send.
   The navigation only mirrors those rights. Text from the server is always escaped before it is shown. */
(() => {
'use strict';
const $ = (s, el = document) => el.querySelector(s);
const esc = t => String(t ?? '').replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
const S = {user: null, devUsers: [], me: null, status: null, route: '', timer: null, hist: [], asking: false, tab: {}, filter: {}};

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
  try { return await transport(method, path, body, h); }
  catch (e) { return {ok: false, status: 0, data: {detail: 'KORA is not reachable'}}; }
}
const get = async path => { const r = await api('GET', path); return r.ok ? r.data : null; };
function why(r) {
  const d = r.data && r.data.detail;
  if (!d) return r.status ? `The request failed (${r.status}).` : 'KORA is not reachable.';
  if (typeof d === 'string') return d;
  if (Array.isArray(d)) return d.map(x => `${(x.loc || []).slice(1).join('.')}: ${x.msg}`).join('; ');
  return d.message || 'The request was refused.';
}
const problems = r => (r.data && r.data.detail && r.data.detail.problems) || [];

// ------------------------------------------------------------------ small helpers
const I = {
  home: '<path d="M3 11.5 12 4l9 7.5M5.5 10v9h13v-9"/>',
  pulse: '<path d="M3 12h4l2.5-6 4 12 2.5-6H21"/>',
  check: '<path d="M4 12.5 9.5 18 20 6.5"/>',
  book: '<path d="M5 4h10a3 3 0 0 1 3 3v13H8a3 3 0 0 1-3-3zM5 17a3 3 0 0 1 3-3h10"/>',
  clock: '<circle cx="12" cy="12" r="8.5"/><path d="M12 7.5V12l3 2"/>',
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
};
const icon = n => `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${I[n]}</svg>`;
const num = n => Number(n || 0).toLocaleString('en');
const hm = t => t ? new Date(t * 1000).toLocaleTimeString([], {hour: '2-digit', minute: '2-digit'}) : '–';
const day = t => t ? new Date(t * 1000).toLocaleString([], {year: 'numeric', month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit'}) : '–';
function ago(t) {
  if (!t) return 'never';
  const s = Math.max(0, Date.now() / 1000 - t);
  if (s < 60) return 'just now';
  if (s < 3600) return Math.floor(s / 60) + ' min ago';
  if (s < 86400) return Math.floor(s / 3600) + ' h ago';
  return Math.floor(s / 86400) + ' d ago';
}
const LEVEL = {read: 'ok', draft: 'warn', act: 'bad'};
const MAY = {read: 'reads', draft: 'reads and drafts', act: 'reads, drafts and acts'};
const level = l => `<span class="badge ${LEVEL[l] || ''}">${esc(l || '?')}</span>`;
const status = s => `<span class="st-${esc(s)}">${esc(s)}</span>`;
const empty = (title, text) => `<div class="empty"><b>${esc(title)}</b>${esc(text || '')}</div>`;
const note = (kind, html, ic) => `<div class="note ${kind}">${icon(ic || (kind === 'ok' ? 'check' : kind ? 'warn' : 'info'))}<div>${html}</div></div>`;
function bar(value, max, failed) {
  const w = max ? Math.max(value ? 4 : 0, Math.round(value / max * 100)) : 0, f = value ? Math.round((failed || 0) / value * w) : 0;
  return `<svg class="bar" viewBox="0 0 100 6" preserveAspectRatio="none" aria-hidden="true"><rect class="t" width="100" height="6" rx="3"/><rect class="v" width="${w}" height="6" rx="3"/>${f ? `<rect class="f" x="${w - f}" width="${f}" height="6" rx="3"/>` : ''}</svg>`;
}
function spark(g) {  // hours[0] is the last hour; oldest on the left; an hour with errors is red
  const v = [...(g.hours || [])].reverse(), e = [...(g.error_hours || [])].reverse(), m = Math.max(1, ...v), w = 100 / 24;
  return `<svg class="spark" viewBox="0 0 100 30" preserveAspectRatio="none" role="img" aria-label="calls per hour, last 24 hours">` +
    v.map((n, i) => n ? `<rect class="${e[i] ? 'e' : ''}" x="${(i * w + .4).toFixed(2)}" y="${(30 - Math.max(2, n / m * 30)).toFixed(2)}" width="${(w - .8).toFixed(2)}" height="${Math.max(2, n / m * 30).toFixed(2)}" rx=".8"><title>${n} calls${e[i] ? ', ' + e[i] + ' failed' : ''}, ${23 - i}–${24 - i} h ago</title></rect>` : '').join('') + '</svg>';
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
   (a string, possibly empty) or null when the person backs out. */
function ask2(title, text, okLabel, opts = {}) {
  return new Promise(done => {
    const d = dialog(`${dlgHead('', esc(title), '')}<div class="content"><p class="muted">${esc(text)}</p>` +
      (opts.note ? `<div class="field"><label for="ask-note">${esc(opts.note)}</label><textarea id="ask-note" maxlength="2000"></textarea></div>` : '') +
      `</div><footer><button class="btn" data-act="close2">Cancel</button><button class="btn ${opts.danger ? 'danger' : 'primary'}" id="ask-ok">${esc(okLabel)}</button></footer>`, 'narrow', true);
    let answered = false;
    $('#ask-ok', d).onclick = () => { answered = true; const n = $('#ask-note', d); d.close(); done(n ? n.value.trim() : ''); };
    d.addEventListener('close', () => { if (!answered) done(null); }, {once: true});
  });
}

// ------------------------------------------------------------------ rights and navigation
const can = {
  monitor: () => S.me && S.me.monitor,
  admin: () => S.me && S.me.admin,
  library: need => S.me && S.me.skill_library && ['view', 'manage', 'edit'].indexOf(S.me.skill_library) >= ['view', 'manage', 'edit'].indexOf(need),
  decide: skill => S.me && S.me.approver && (!S.me.approves || S.me.approves.includes(skill)),
};
const NAV = [
  {group: 'Work'},
  {id: 'overview', label: 'Overview', icon: 'home', show: () => true},
  {id: 'approvals', label: 'Approvals', icon: 'check', show: () => true, count: () => S.status ? S.status.approvals.filter(a => !a.hidden).length : 0, hot: true},
  {id: 'skills', label: 'Skills', icon: 'book', show: () => true, count: () => S.proposals || 0, hot: true},
  {group: 'Operations', show: () => can.monitor() || can.admin()},
  {id: 'monitor', label: 'Monitor', icon: 'pulse', show: can.monitor},
  {id: 'live', label: 'Live', icon: 'live', show: can.monitor},
  {id: 'schedule', label: 'Schedule', icon: 'clock', show: can.admin},
  {id: 'connections', label: 'Connections', icon: 'link', show: can.admin},
  {id: 'audit', label: 'Audit log', icon: 'list', show: can.admin},
];
function nav() {
  $('#nav').innerHTML = NAV.filter(n => !n.show || n.show()).map(n => n.group ? `<h3>${n.group}</h3>` :
    `<a href="#/${n.id}" class="${S.route === n.id ? 'on' : ''}" ${S.route === n.id ? 'aria-current="page"' : ''}>${icon(n.icon)}${n.label}` +
    (n.count && n.count() ? `<span class="n ${n.hot ? 'hot' : ''}">${n.count()}</span>` : '') + '</a>').join('');
  const me = S.me;
  if (!me) return;
  const rights = [me.admin && 'admin', me.approver && (me.approves ? 'approver for ' + me.approves.join(', ') : 'approver'),
    me.monitor && !me.admin && 'monitor', me.skill_library && 'skill library: ' + me.skill_library].filter(Boolean);
  $('#foot').innerHTML = `<b>${esc(me.user)}</b><br>${esc(me.roles.join(', ') || 'no roles')}` + (rights.length ? `<br>${esc(rights.join(' · '))}` : '') +
    (me.scope && Object.keys(me.scope).length ? `<br>scope: ${esc(Object.entries(me.scope).map(([k, v]) => k + ' ' + v).join(', '))}` : '');
  $('#who').innerHTML = `<span class="avatar">${esc(me.user.slice(0, 2))}</span><span class="name">${esc(me.user)}</span>`;
}
function head(title, text, right) {
  return `<div class="head"><div><h1>${title}</h1>${text ? `<p>${text}</p>` : ''}</div><div class="sp"></div>${right || ''}</div>`;
}

// ------------------------------------------------------------------ views
const V = {};

// ---- overview: ask, own requests, own drafts, own skills
V.overview = {
  enter() {
    $('#view').innerHTML = head('Overview', 'Ask in plain language. KORA plans the work, runs it with the skills your roles include and shows what waits for a decision.') +
      `<div class="grid g2"><div class="grid">
        <section class="card"><header><h2>Ask KORA</h2></header><div class="body">
          <textarea id="q" aria-label="Your request" placeholder="Show me the stock and the sales figures for August 1996, and prepare a quote for Bayside High: 120 neon windbreakers."></textarea>
          <div class="row"><button class="btn primary" data-act="ask">Ask</button><span class="muted" id="ask-state"></span></div>
          <div id="answer"></div></div></section>
        <section class="card"><header><h2>My requests</h2><div class="sp"></div><small id="turns-n"></small></header><div class="body flush list" id="turns"></div></section>
      </div><div class="grid">
        <section class="card"><header><h2>Working for me</h2><div class="sp"></div><small id="mine-n"></small></header><div class="body flush list" id="mine"></div></section>
        <section class="card"><header><h2>Waiting for a decision</h2><div class="sp"></div><a href="#/approvals">Open approvals</a></header><div class="body flush list" id="drafts"></div></section>
        <section class="card"><header><h2>My skills</h2><div class="sp"></div><a href="#/skills">Open skills</a></header><div class="body" id="myskills"></div></section>
      </div></div>`;
    this.skills();
  },
  async skills() {
    const s = await get('/v1/library/skills') || [];
    const own = s.filter(x => x.mine);
    if (!$('#myskills')) return;
    $('#myskills').innerHTML = own.length ? own.map(x => `<span class="chip" title="${esc(x.description)}">${esc(x.name)} · ${esc(x.permission)}${x.paused ? ' · paused' : ''}</span>`).join('')
      : '<span class="muted">Your roles include no skill yet. Skills are granted through roles in roles.yaml.</span>';
  },
  tick(s) {
    if (!$('#turns')) return;
    const me = S.me.user, run = s.running.filter(j => j.user === me), wait = s.queue.filter(j => j.user === me);
    $('#mine-n').textContent = `${run.length} running, ${wait.length} waiting`;
    $('#mine').innerHTML = [...run.map(j => [j, 'running']), ...wait.map(j => [j, 'waiting'])].map(([j, st]) =>
      `<div><span class="r">${status(st)}</span><b>#${j.id} ${esc(j.skill)}</b><small>${esc(j.model)} · ${esc(j.profile)}</small></div>`).join('') || empty('Nothing is running', 'Jobs from your requests appear here.');
    const turns = s.turns.filter(t => !String(t.question).includes("another person's request"));
    $('#turns-n').textContent = s.private ? 'text is not kept' : '';
    $('#turns').innerHTML = turns.map(t => `<div><span class="r">${status(t.status)}</span><b>${s.private ? 'Request #' + t.id : esc(t.question)}</b>${t.answer ? `<small>${esc(t.answer)}</small>` : ''}</div>`).join('')
      || empty('No requests yet', 'Ask something above.');
    $('#drafts').innerHTML = s.approvals.filter(a => !a.hidden).slice(0, 5).map(a => `<div><span class="r">${a.user === me ? '<span class="badge">mine</span>' : ''}</span><b>#${a.id} ${esc(a.gateway)}.${esc(a.command)}</b><small>${esc(a.summary)}</small></div>`).join('')
      || empty('Nothing waits', 'Drafts that need a human decision appear here.');
  },
};
async function askKora() {
  if (S.asking) return;
  const q = $('#q'), text = q.value.trim() || q.placeholder, state = $('#ask-state');
  S.asking = true; state.textContent = 'The orchestrator is planning …'; $('#answer').innerHTML = '';
  // KORA keeps no conversation (privacy mode): this page keeps it, in memory only, and sends it along
  let r = await api('POST', '/api/ask', {text, context: S.hist.slice(-20)});
  if (!r.ok) { state.textContent = ''; S.asking = false; return toast(why(r), 'bad'); }
  let d = r.data;
  for (let i = 0; i < 600 && !['answered', 'failed'].includes(d.status); i++) {
    await new Promise(s => setTimeout(s, 700));
    const t = await get('/api/turns/' + d.turn);
    if (!t) break;
    d = t;
    if ($('#ask-state')) $('#ask-state').textContent = (d.jobs || []).map(j => `#${j.id} ${j.skill}: ${j.status}`).join(' · ') || d.status;
  }
  S.asking = false;
  if ($('#answer')) $('#answer').innerHTML = `<div class="answer">${esc(d.answer || 'No answer.')}</div>`;
  S.hist.push({role: 'user', text: text.slice(0, 20000)}, {role: 'kora', text: String(d.answer || '').slice(0, 20000)});
  S.hist = S.hist.slice(-20);
}

// ---- monitor: the load of everyone (monitor right: numbers and skills; admins also see who)
V.monitor = {
  enter() {
    $('#view').innerHTML = head('Monitor', S.me.admin ? 'The load of everyone. You see who asked, never what was asked.' : 'The load of everyone: numbers and skills, without names and without text.') +
      `<div class="tiles" id="kpis"></div>
      <div class="grid g2">
        <section class="card"><header><h2>Worker pool</h2><div class="sp"></div><small id="pool-n"></small></header><div class="body"><div class="slots" id="slots"></div></div></section>
        <section class="card"><header><h2>Queue</h2><div class="sp"></div><small id="q-n"></small></header><div class="body flush list" id="queue"></div></section>
      </div>
      <section class="card section"><header><h2>Finished jobs</h2><div class="sp"></div><small>newest first</small></header><div class="body flush scroll" id="log"></div></section>
      <p class="muted foot-note" id="inst"></p>`;
  },
  tick(s) {
    if (!$('#kpis')) return;
    const t = s.today, g = s.guard || {};
    $('#kpis').innerHTML = [['Jobs today', num(t.jobs), ''], ['Skipped by pre-check', num(t.empty), 'no tokens used'], ['Refused', num(t.rejected), 'no right to the skill', t.rejected ? 'warn' : ''],
      ['Tokens today', num(t.tokens), ''], ['Drafts waiting', num(s.approvals.length), 'for a human decision', s.approvals.length ? 'warn' : ''],
      ['Flagged by the guard', num(g.flagged_today), 'guard mode ' + (g.mode || '–'), g.flagged_today ? 'warn' : '']]
      .map(([l, v, e, c]) => `<div class="tile ${c || ''}"><small>${l}</small><b>${v}</b><em>${e}</em></div>`).join('');
    const n = s.pool.max_workers, run = s.running, busy = Math.max(s.load ? s.load.running : 0, run.length);
    $('#pool-n').textContent = `${busy} of ${n} busy`;
    let h = '';
    for (let i = 0; i < n; i++) {
      const j = run[i];
      h += j ? `<div class="slot on"><b>#${j.id} ${esc(j.skill)}</b><small>${esc(j.model)} · ${esc(j.profile)}</small><small>${esc(j.user || '')}</small></div>` : '<div class="slot">idle</div>';
    }
    $('#slots').innerHTML = h;
    $('#q-n').textContent = `${s.queue.length} waiting`;
    $('#queue').innerHTML = s.queue.map(j => `<div><span class="r"><span class="chip">${esc(j.source)}</span></span><b>#${j.id} ${esc(j.skill)}</b><small>${esc(j.model)}${j.user ? ' · ' + esc(j.user) : ''}</small></div>`).join('') || empty('The queue is empty', '');
    const who = s.recent.some(j => j.user);
    $('#log').innerHTML = s.recent.length ? `<table><thead><tr><th>Job</th><th>Model</th>${who ? '<th>For</th>' : ''}<th>Status</th><th class="num">Tokens</th><th class="num">Finished</th></tr></thead><tbody>` +
      s.recent.map(j => `<tr><td class="nw"><b>#${j.id} ${esc(j.skill)}</b>${j.text ? `<small>${esc(j.text)}</small>` : ''}</td><td>${esc(j.model)}</td>${who ? `<td>${esc(j.user || '–')}</td>` : ''}<td>${status(j.status)}</td><td class="num">${num(j.tokens)}</td><td class="num">${hm(j.finished)}</td></tr>`).join('') + '</tbody></table>'
      : empty('No finished jobs yet', '');
    const st = s.store || {};
    $('#inst').textContent = `Database: ${st.kind || '–'} · ${(st.instances || []).length} instance(s) · ${st.planning || 0} request(s) in planning`;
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
      this.say(`<b>#${j.id} ${esc(j.skill)}</b> skipped: the pre-check found nothing to do, no tokens used`, 'muted');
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
      this.say(a ? `Draft <b>#${id} ${esc(a.action)}</b>: ${esc(a.status)}` : `Draft <b>#${id}</b> was decided by a person`, a ? 'muted' : 'ok');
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
    $('#f-people-s').textContent = open ? `${open} open request${open > 1 ? 's' : ''}` : 'chat · MCP · REST';
    $('#f-orch-s').textContent = planning ? `planning ${planning} request${planning > 1 ? 's' : ''}` : open ? 'waits for the workers' : 'ready';
    $('#f-orch').classList.toggle('busy', planning > 0);
    $('#f-queue-s').textContent = waiting ? `${waiting} waiting` : 'empty';
    $('#f-queue').classList.toggle('busy', waiting > 0);
    $('#f-gate-n').textContent = num(s.approvals.length);
    $('#f-gate').classList.toggle('has', s.approvals.length > 0);
    $('#f-skills-s').textContent = `${(s.skills || []).length} skills · own model, own rights`;
    this.slots();
    if (!L.log.length && !$('#live-log').innerHTML) $('#live-log').innerHTML = empty('Nothing happened yet', 'Ask something on the overview page and watch it move.');
  },
};

// ---- approvals
V.approvals = {
  async enter() {
    S.tab.approvals = S.tab.approvals || 'waiting';
    $('#view').innerHTML = head('Approvals', S.me.approver ? (S.me.approves ? `You decide drafts of ${esc(S.me.approves.join(', '))}, and you see your own.` : 'You decide the drafts of every skill. A draft from your own request needs another approver.')
      : 'Drafts from your own requests. Deciding them needs a role with approver.') +
      `<div class="tabs" role="tablist"><button data-act="tab" data-view="approvals" data-tab="waiting">Waiting<span class="n" id="ap-n">0</span></button><button data-act="tab" data-view="approvals" data-tab="history">Decided</button></div><section class="card"><div class="body flush scroll" id="ap"></div></section>`;
    this.tabs(); await this.load();
  },
  tabs() { document.querySelectorAll('[data-view=approvals]').forEach(b => b.classList.toggle('on', b.dataset.tab === S.tab.approvals)); },
  async load() {
    const waiting = S.tab.approvals === 'waiting';
    const rows = (await get('/v1/approvals?status=' + (waiting ? 'pending' : 'all') + '&limit=200') || []).filter(a => waiting || a.status !== 'pending');
    S.approvalRows = rows;
    if (!$('#ap')) return;
    if (waiting) $('#ap-n').textContent = rows.length;
    $('#ap').innerHTML = rows.length ? `<table><thead><tr><th>Draft</th><th>Requested by</th><th>${waiting ? 'Waiting since' : 'Decided'}</th><th>Status</th><th></th></tr></thead><tbody>` +
      rows.map(a => `<tr class="click" data-act="approval" data-id="${a.id}"><td><b>#${a.id} ${esc(a.action)}</b><small>${esc(a.summary)}</small></td><td>${esc(a.requested_by)}</td>` +
        `<td>${waiting ? ago(a.created) : day(a.decided)}${!waiting && a.decided_by ? `<small>by ${esc(a.decided_by)}</small>` : ''}</td>` +
        `<td>${a.warning ? '<span class="badge warn dot">warning</span> ' : ''}<span class="badge ${a.status === 'applied' ? 'ok' : a.status === 'pending' ? 'info' : a.status === 'rejected' ? 'bad' : ''}">${esc(a.status)}</span></td><td class="num"><span class="btn small ghost">Open</span></td></tr>`).join('') + '</tbody></table>'
      : empty(waiting ? 'Nothing waits for a decision' : 'No decided drafts', waiting ? 'When a skill drafts something that changes a system, it stops here until a person decides.' : '');
  },
  tick(s) { if (S.tab.approvals === 'waiting' && !$('#dialog').open && (S.n % 5 === 0 || s.approvals.filter(a => !a.hidden).length !== (S.approvalRows || []).length)) this.load(); },
  open(id) {
    const a = (S.approvalRows || []).find(x => x.id === id);
    if (!a) return;
    const d = a.details || {}, pending = a.status === 'pending';
    const rows = Object.entries(d).map(([k, v]) => `<dt>${esc(k)}</dt><dd>${typeof v === 'object' && v !== null ? `<pre class="code">${esc(JSON.stringify(v, null, 2))}</pre>` : esc(v)}</dd>`).join('');
    dialog(dlgHead(`<span class="skill-ic big">${icon('check')}</span>`, `Draft #${a.id}`, esc(a.action), `<span class="badge ${pending ? 'info' : a.status === 'applied' ? 'ok' : 'bad'}">${esc(a.status)}</span>`) +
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
      (lib ? `<div class="tabs"><button data-act="tab" data-view="skills" data-tab="library">Library<span class="n" id="sk-n">0</span></button><button data-act="tab" data-view="skills" data-tab="proposals">Proposals<span class="n" id="pr-n">0</span></button></div>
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
    if (S.tab.skills === 'proposals') return this.drawProposals();
    const q = ($('#sk-q').value || '').toLowerCase(), f = $('#sk-f').value;
    const rows = S.skills.filter(s => s.source !== 'proposal').filter(s => !q || JSON.stringify([s.name, s.description, s.roles, (s.commands || []).map(c => c.command), s.model, s.platform]).toLowerCase().includes(q))
      .filter(s => !f || (f === 'paused' && s.paused) || (f === 'library' && s.source === 'library') || (f === 'unused' && !(s.roles || []).length) || (f === 'act' && s.permission === 'act'));
    const max = Math.max(1, ...S.skills.map(s => (s.usage || {}).jobs_30d || 0));
    $('#sk').innerHTML = `<section class="card"><div class="body flush scroll">` + (rows.length ? `<table><thead><tr><th>Skill</th><th>May</th><th>Model</th><th>Usable by</th><th>Source</th><th>Jobs, 30 days</th><th>Status</th></tr></thead><tbody>` +
      rows.map(s => { const u = s.usage || {}; return `<tr class="click" data-act="skill" data-name="${esc(s.name)}"><td><div class="skill-name"><span class="skill-ic ${s.paused ? 'paused' : ''}">${esc(s.name[0])}</span><div><b>${esc(s.name)}</b><small>${esc(s.description)}</small></div></div></td>` +
        `<td>${level(s.permission)}<small class="nw">${(s.commands || []).length} command${(s.commands || []).length === 1 ? '' : 's'}</small></td><td>${esc(s.model)}<small class="nw">${esc(s.platform || '')}</small></td>` +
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
  drawProposals() {
    $('#sk').innerHTML = S.props.length ? `<div class="grid">${S.props.map(p => `<section class="card proposal"><div class="row"><div class="skill-name"><span class="skill-ic">${esc(p.name[0])}</span><div><h3>${esc(p.name)} <span class="muted">v${p.version}</span></h3><span class="muted">proposed by ${esc(p.proposed_by)}, ${ago(p.proposed)}</span></div></div><div class="sp"></div>` +
      (can.library('edit') ? (p.proposed_by === S.me.user ? `<button class="btn" data-act="prop" data-id="${p.id}" data-d="withdraw">Withdraw</button>` : `<button class="btn danger" data-act="prop" data-id="${p.id}" data-d="reject">Reject</button>`) +
        (p.can_release ? `<button class="btn primary" data-act="prop" data-id="${p.id}" data-d="approve">Release</button>` : '<span class="badge info">waits for a second person</span>') : '') + `</div>
      ${p.note ? `<p class="muted">“${esc(p.note)}”</p>` : ''}${this.changes(p.changes)}
      ${p.action === 'save' ? `<details><summary class="muted">Show the text${p.current ? ' changes' : ''}</summary>${diff(p.current || '', p.content || '')}</details>` : ''}</section>`).join('')}</div>`
      : `<section class="card">${empty('No open proposals', 'A new or changed skill appears here until a second person releases it.')}</section>`;
  },
  async open(name) {
    const r = await api('GET', '/v1/library/skills/' + encodeURIComponent(name));
    if (!r.ok) return toast(why(r), 'bad');
    const s = r.data, u = s.usage || {};
    S.skill = s;
    dialog(dlgHead(`<span class="skill-ic big ${s.paused ? 'paused' : ''}">${esc(s.name[0])}</span>`, esc(s.name), esc(s.description),
        (s.paused ? '<span class="badge warn dot">paused</span>' : '<span class="badge ok dot">active</span>')) +
      `<div class="content">
        ${s.paused ? note('warn', `Paused by ${esc(s.paused_by || '–')}, ${ago(s.paused_at)}${s.pause_note ? ': ' + esc(s.pause_note) : ''}. It starts no jobs until it is resumed.`) : ''}
        ${s.broken ? note('bad', `The library version is not used, the file version applies: ${esc(s.broken)}`) : ''}
        ${s.proposal ? note('', `A proposal by ${esc(s.proposal.proposed_by)} is open. <a href="#/skills" data-act="tab" data-view="skills" data-tab="proposals">Show proposals</a>`) : ''}
        <div class="tiles"><div class="tile"><small>Jobs, 30 days</small><b>${num(u.jobs_30d)}</b><em>${num(u.jobs_24h)} in the last 24 h</em></div>
          <div class="tile ${u.failed_30d ? 'bad' : ''}"><small>Failed</small><b>${num(u.failed_30d)}</b></div>
          <div class="tile ${u.refused_30d ? 'warn' : ''}"><small>Refused</small><b>${num(u.refused_30d)}</b><em>asked without the right</em></div>
          <div class="tile"><small>Last run</small><b>${ago(u.last)}</b></div></div>
        <div class="split"><div>
          <h4>What it may do</h4><dl class="kv"><dt>Permission</dt><dd>${level(s.permission)} ${esc(MAY[s.permission] || '')}</dd><dt>Model</dt><dd><span class="chip">${esc(s.model)}</span> ${esc(s.platform || '')}<small>${esc(s.model_id || '')}${s.quality ? ' · quality ' + esc(s.quality) : ''}</small>${S.status && S.status.engine === 'offline' ? '<small>This installation runs offline: no model is called.</small>' : ''}</dd>
            <dt>Commands</dt><dd>${(s.commands || []).map(c => `<div><span class="mono">${esc(c.command)}</span> ${level(c.level)}</div>`).join('') || '<span class="muted">none</span>'}</dd>
            ${s.precheck ? `<dt>Pre-check</dt><dd><span class="mono">${esc(s.precheck)}</span> <span class="muted">runs first; no model call when it finds nothing</span></dd>` : ''}
            ${(s.knowledge || []).length ? `<dt>Knowledge</dt><dd>${s.knowledge.map(k => `<span class="chip">${esc(k)}</span>`).join('')}</dd>` : ''}
            ${s.not_for ? `<dt>Not for</dt><dd>${esc(s.not_for)}</dd>` : ''}</dl>
          <h4>Who may use it</h4><dl class="kv"><dt>Roles</dt><dd>${(s.roles || []).length ? s.roles.map(x => `<span class="chip">${esc(x)}</span>`).join('') : '<span class="badge warn">no role yet</span> <span class="muted">Add it to a role in roles.yaml.</span>'}</dd>
            ${(s.scheduled || []).length ? `<dt>Scheduled</dt><dd>${s.scheduled.map(x => `<span class="chip">${esc(x)}</span>`).join('')}</dd>` : ''}
            <dt>Source</dt><dd>${s.source === 'library' ? `Library version ${s.version}, released by ${esc(s.released_by || '–')} on ${day(s.released)}` : 'File in the skills folder of the installation'}</dd></dl>
        </div><div><h4>Versions</h4>${(s.versions || []).length ? `<ul class="timeline">${s.versions.map(v => `<li class="${esc(v.status)}"><b>v${v.version} · ${esc(v.action === 'remove' ? 'removal' : v.status)}</b><small>proposed by ${esc(v.proposed_by)}, ${day(v.proposed)}</small>${v.decided_by ? `<small>${esc(v.status === 'withdrawn' ? 'withdrawn' : 'decided')} by ${esc(v.decided_by)}, ${day(v.decided)}</small>` : ''}${v.note ? `<small>“${esc(v.note)}”</small>` : ''}</li>`).join('')}</ul>`
            : '<p class="muted">No library versions. This skill is as the installation delivered it.</p>'}</div></div>
        <h4>Definition</h4><pre class="code">${esc(s.content || '')}</pre>
      </div><footer>${can.library('manage') ? `<button class="btn" data-act="skill-pause" data-name="${esc(s.name)}" data-on="${s.paused ? '0' : '1'}">${icon(s.paused ? 'play' : 'pause')}${s.paused ? 'Resume' : 'Pause'}</button>` : ''}
        ${can.library('edit') && s.source === 'library' ? `<button class="btn danger" data-act="skill-remove" data-name="${esc(s.name)}">Remove library version</button>` : ''}<div class="sp"></div>
        ${can.library('edit') && !s.proposal ? `<button class="btn primary" data-act="skill-edit" data-name="${esc(s.name)}">Propose a change</button>` : ''}<button class="btn" data-act="close">Close</button></footer>`, 'wide');
  },
  edit(s) {
    const fresh = !s;
    const text = fresh ? '---\nname: my-skill\ndescription: What this skill answers, in one sentence. The orchestrator chooses by it.\nnot_for: \nmodel: haiku\npermission: read\ngateways:\n  warehouse: [stock.list]\n---\nWhat the worker should do, step by step, and what the answer should look like.\n' : (s.content || '');
    dialog(dlgHead(`<span class="skill-ic big">${icon(fresh ? 'plus' : 'book')}</span>`, fresh ? 'New skill' : `Change ${esc(s.name)}`, 'A proposal. Workers use it once a second person has released it.') +
      `<div class="content"><div class="split"><div>
        <div class="field"><label for="ed-name">Name</label><input type="text" id="ed-name" maxlength="40" value="${esc(fresh ? 'my-skill' : s.name)}" ${fresh ? '' : 'disabled'}></div>
        <div class="field"><label for="ed-text">SKILL.md</label><textarea class="code" id="ed-text" spellcheck="false">${esc(text)}</textarea></div>
        <div class="field"><label for="ed-note">Why (for the person who releases it)</label><input type="text" id="ed-note" maxlength="2000"></div>
      </div><div><h4>Check</h4><div id="ed-check" class="muted">Checking …</div></div></div></div>
      <footer><span class="muted" id="ed-state"></span><div class="sp"></div><button class="btn" data-act="close">Cancel</button><button class="btn primary" data-act="skill-submit" id="ed-submit">Submit proposal</button></footer>`, 'wide');
    let t = null;
    const check = () => { clearTimeout(t); t = setTimeout(() => this.check(), 450); };
    $('#ed-text').oninput = check; $('#ed-name').oninput = check;
    this.check();
  },
  async check() {
    if (!$('#ed-text')) return;
    const r = await api('POST', '/v1/library/proposals/check', {name: $('#ed-name').value.trim(), content: $('#ed-text').value});
    if (!$('#ed-check')) return;
    if (!r.ok) { $('#ed-check').innerHTML = note('bad', esc(why(r))); return; }
    const p = r.data.problems || [];
    $('#ed-check').innerHTML = (p.length ? note('bad', `${p.length} problem(s):<ul>${p.map(x => `<li>${esc(x)}</li>`).join('')}</ul>`) : note('ok', 'The text fits this installation.')) + this.changes(r.data.changes);
    $('#ed-submit').disabled = p.length > 0;
  },
  async submit() {
    const r = await api('POST', '/v1/library/proposals', {name: $('#ed-name').value.trim(), content: $('#ed-text').value, note: $('#ed-note').value.trim() || null});
    if (!r.ok) { const p = problems(r); return toast(why(r) + (p.length ? ' ' + p.join(' · ') : ''), 'bad'); }
    closeDialog(); toast(`The proposal for ${r.data.name} is waiting for a second person.`, 'ok');
    S.tab.skills = 'proposals'; this.enter();
  },
  async pause(name, on) {
    const n = await ask2(on ? `Pause ${name}?` : `Resume ${name}?`, on ? 'The skill starts no jobs until it is resumed. Jobs that already wait for it fail. The scheduler skips it.' : 'The skill starts jobs again.', on ? 'Pause' : 'Resume', on ? {note: 'Reason (shown in the library)', danger: true} : {});
    if (n === null) return;
    const r = await api('POST', `/v1/library/skills/${encodeURIComponent(name)}/${on ? 'pause' : 'resume'}`, on ? {note: n || null} : undefined);
    if (!r.ok) return toast(why(r), 'bad');
    toast(on ? `${name} is paused.` : `${name} runs again.`, 'ok'); await this.load(); this.open(name);
  },
  async remove(name) {
    const n = await ask2(`Remove the library version of ${name}?`, 'This is a proposal too: a second person releases it. The skill from the file, if there is one, applies again afterwards.', 'Propose removal', {note: 'Why', danger: true});
    if (n === null) return;
    const r = await api('POST', '/v1/library/proposals', {name, content: null, note: n || null, action: 'remove'});
    if (!r.ok) { const p = problems(r); return toast(why(r) + (p.length ? ' ' + p.join(' · ') : ''), 'bad'); }
    closeDialog(); toast('The removal is waiting for a second person.', 'ok'); S.tab.skills = 'proposals'; this.enter();
  },
  async decide(id, d) {
    const p = S.props.find(x => x.id === id);
    const label = {approve: 'Release', reject: 'Reject', withdraw: 'Withdraw'}[d];
    const n = await ask2(`${label} the proposal for ${p ? p.name : '#' + id}?`, d === 'approve' ? 'Workers use the new version at once, on every instance within ten seconds.' : 'Nothing changes for workers.', label, {note: d === 'withdraw' ? '' : 'Note', danger: d !== 'approve'});
    if (n === null) return;
    const r = await api('POST', `/v1/library/proposals/${id}/${d}`, {note: n || null});
    if (!r.ok) { const pr = problems(r); return toast(why(r) + (pr.length ? ' ' + pr.join(' · ') : ''), 'bad'); }
    toast(d === 'approve' ? `${r.data.name} v${r.data.version} is released.` : `The proposal was ${d === 'reject' ? 'rejected' : 'withdrawn'}.`, 'ok');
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
    $('#sched').innerHTML = e.length ? `<table><thead><tr><th>Skill</th><th>When</th><th>Next run</th><th>Last run</th><th>State</th><th></th></tr></thead><tbody>` +
      e.map(x => `<tr><td><b>${esc(x.skill)}</b><small>${esc(x.task || '')}</small></td><td><span class="chip">${esc(x.cron)}</span></td><td>${x.paused ? '–' : day(x.next_run)}</td>` +
        `<td>${day(x.last_run)}${x.last_status ? `<small>${status(x.last_status)}</small>` : ''}</td><td>${x.paused ? `<span class="badge warn dot">paused</span><small>by ${esc(x.paused_by || '–')}</small>` : '<span class="badge ok dot">active</span>'}</td>` +
        `<td class="num"><div class="row"><button class="btn small" data-act="sched" data-n="${x.entry}" data-a="run">Run now</button><button class="btn small" data-act="sched" data-n="${x.entry}" data-a="${x.paused ? 'resume' : 'pause'}">${x.paused ? 'Resume' : 'Pause'}</button></div></td></tr>`).join('') + '</tbody></table>'
      : empty('No scheduled skills', 'Add entries under schedule: in kora.yaml.');
  },
  tick() { if (S.n % 5 === 0) this.load(); },
  async act(n, a) {
    const r = await api('POST', `/v1/admin/schedule/${n}/${a}`);
    if (!r.ok) return toast(why(r), 'bad');
    toast(a === 'run' ? (r.data.job ? `Job #${r.data.job} was started.` : 'The same skill is already queued or running.') : `The entry is ${a === 'pause' ? 'paused' : 'active again'}.`, 'ok');
    this.load();
  },
};

// ---- connections (admin)
V.connections = {
  async enter() {
    $('#view').innerHTML = head('Connections', 'Who comes in, which systems KORA reaches and what each skill may do there. Names of credentials and whether they are set, never their values.') + '<div id="conn"><p class="muted">Loading …</p></div>';
    await this.load();
  },
  async load() {
    const d = await get('/v1/admin/connections');
    if (!d || !$('#conn')) return;
    S.conn = d;
    const t = d.today, gws = d.gateways || [];
    const tiles = [['Gateway calls, 24 h', t.calls], ['Drafts created', t.drafts], ['Drafts waiting', t.pending, t.pending ? 'warn' : ''], ['Errors', t.errors, t.errors ? 'bad' : ''], ['Denied by a gateway', t.denied, t.denied ? 'warn' : ''], ['Guard findings', t.guard, t.guard ? 'warn' : ''], ['Tokens', t.tokens]];
    const cols = gws.map(g => g.name);
    $('#conn').innerHTML = (d.backend_error ? note('bad', 'The gateway service is not reachable: ' + esc(d.backend_error)) : '') +
      `<div class="tiles">${tiles.map(([l, v, c]) => `<div class="tile ${c || ''}"><small>${l}</small><b>${num(v)}</b></div>`).join('')}</div>
      <div class="head section"><div><h2 class="h2">Systems</h2><p>Each system is reached through a gateway. ${d.backend === 'remote' ? 'The gateways run in their own service; this process holds no system credential.' : 'The gateways run in this process (local mode).'}</p></div></div>
      <div class="grid gauto">${gws.map(g => `<div class="card gw" data-act="gw" data-name="${esc(g.name)}"><h3><span class="health ${g.health === 'error' ? 'error' : g.health === 'config' ? 'config' : g.calls ? 'ok' : ''}"></span>${esc(g.name)}<span class="sp"></span></h3><p>${esc(g.description || g.kind)}</p>${spark(g)}<div class="nums"><span><b>${num(g.calls)}</b> calls</span><span><b>${num(g.errors)}</b> errors</span><span><b>${num(g.pending)}</b> waiting</span><span class="chip">${esc(g.kind)}</span></div></div>`).join('')}</div>
      <div class="grid g2 section"><section class="card"><header><h2>Who comes in</h2><div class="sp"></div><small>last 24 hours</small></header><div class="body flush list">${(d.inbound || []).map(i => `<div><span class="r">${num(i.requests)} request(s)</span><b>${esc(i.name)}</b><small>${i.people ? i.people + ' people · ' : ''}last ${ago(i.last)}</small></div>`).join('') || empty('No requests in the last 24 hours', '')}</div></section>
      <section class="card"><header><h2>Models and instances</h2></header><div class="body"><dl class="kv"><dt>Engine</dt><dd>${esc(d.engine)}</dd><dt>Database</dt><dd>${esc(d.instances.store)}</dd><dt>Instances</dt><dd>${(d.instances.live || []).map(x => `<span class="chip">${esc(x)}${x === d.instances.this ? ' (this)' : ''}</span>`).join('')}</dd><dt>Scheduler runs on</dt><dd>${esc(d.instances.scheduler || '–')}</dd>
        ${(d.models || []).map(m => `<dt>${esc(m.model)}</dt><dd>${num(m.jobs)} job(s), ${num(m.tokens)} tokens<small>${esc(m.platform || '')}${m.model_id ? ' · ' + esc(m.model_id) : ''}</small></dd>`).join('')}</dl></div></section></div>
      <section class="card section"><header><h2>What each skill may do where</h2><div class="sp"></div><small><span class="lv read">R</span> read <span class="lv draft">D</span> draft, needs approval <span class="lv act">A</span> act <span class="lv no">R</span> listed, but above the skill's permission</small></header>
        <div class="body flush scroll"><table class="matrix"><thead><tr><th>Skill</th>${cols.map(c => `<th>${esc(c)}</th>`).join('')}</tr></thead><tbody>${(d.skills || []).map(s => `<tr><td><b>${esc(s.name)}</b></td>${cols.map(c => `<td>${(s.rights || []).filter(r => r.command.split('.')[0] === c).map(r => `<span class="lv ${r.allowed ? esc(r.level) : 'no'}" title="${esc(r.command)}: ${esc(r.level)}${r.allowed ? '' : ' (not allowed by the permission of the skill)'}">${esc((r.level || '?')[0].toUpperCase())}</span>`).join('') || '<span class="faint">·</span>'}</td>`).join('')}</tr>`).join('')}</tbody></table></div></section>`;
  },
  open(name) {
    const g = ((S.conn || {}).gateways || []).find(x => x.name === name);
    if (!g) return;
    const sec = Object.entries(g.secrets || {});
    dialog(dlgHead(`<span class="skill-ic big">${icon('link')}</span>`, esc(g.name), esc(g.description || ''), `<span class="badge ${g.health === 'error' ? 'bad' : g.health === 'config' ? 'warn' : 'ok'} dot">${esc(g.health)}</span>`) +
      `<div class="content"><div class="tiles"><div class="tile"><small>Calls, 24 h</small><b>${num(g.calls)}</b></div><div class="tile ${g.errors ? 'bad' : ''}"><small>Errors</small><b>${num(g.errors)}</b></div><div class="tile"><small>Drafts</small><b>${num(g.drafts)}</b><em>${num(g.applied)} carried out</em></div><div class="tile ${g.denied ? 'warn' : ''}"><small>Denied</small><b>${num(g.denied)}</b></div></div>
        ${g.last_error ? note('bad', `Last error ${ago(g.last_error.ts)} in ${esc(g.last_error.command || '')}: ${esc(g.last_error.text || '')}`) : ''}
        <dl class="kv"><dt>Kind</dt><dd>${esc(g.kind)}</dd>${g.target ? `<dt>Target</dt><dd class="mono">${esc(g.target)}</dd>` : ''}
          ${sec.length ? `<dt>Credentials</dt><dd>${sec.map(([k, v]) => `<span class="badge ${v ? 'ok' : 'warn'} dot">${esc(k)} ${v ? 'set' : 'missing'}</span> `).join('')}</dd>` : ''}<dt>Used by</dt><dd>${num(g.people)} people, skills: ${esc((g.skills || []).join(', ') || '–')}</dd></dl>
        <h4>Commands</h4><table><thead><tr><th>Command</th><th>Level</th><th class="num">Calls</th><th>Skills</th></tr></thead><tbody>${(g.commands || []).map(c => `<tr><td><span class="mono">${esc(c.name)}</span><small>${esc(c.description || '')}</small></td><td>${level(c.level)}</td><td class="num">${num(c.calls)}</td><td>${(c.skills || []).map(s => `<span class="chip">${esc(s.skill)}${s.allowed ? '' : ' (not allowed)'}</span>`).join('') || '<span class="muted">no skill</span>'}</td></tr>`).join('')}</tbody></table>
      </div><footer><div class="sp"></div><button class="btn" data-act="close">Close</button></footer>`, 'wide');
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

// ------------------------------------------------------------------ routing, polling, actions
async function route() {
  const old = new URLSearchParams(location.search).get('open');      // links of the connections page before 1.10
  if (old && !location.hash) {
    const rest = new URLSearchParams(location.search); rest.delete('open');
    history.replaceState(null, '', location.pathname + (rest.size ? '?' + rest : '') + (old.startsWith('skill:') ? '#/skills/' + encodeURIComponent(old.slice(6)) : '#/connections/' + encodeURIComponent(old)));
  }
  const parts = (location.hash.replace(/^#\/?/, '') || (location.pathname.replace(/\/+$/, '').endsWith('/connections') ? 'connections' : 'overview')).split('/');
  let r = parts[0];
  const item = NAV.find(n => n.id === r), sub = parts[1] ? decodeURIComponent(parts[1]) : '';
  if (!item || (item.show && !item.show())) r = 'overview';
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
  const s = await get('/api/status');
  if (!s) return;
  S.status = s; S.n = (S.n || 0) + 1;
  $('#company').textContent = s.company || '';
  $('#engine').hidden = false; $('#engine').textContent = 'engine: ' + s.engine;
  $('#private').hidden = !s.private;
  if (can.library('view') && S.n % 5 === 1) { const p = await get('/v1/library/proposals'); if (p) S.proposals = p.length; }
  nav();
  const v = V[S.route];
  if (v && v.tick) v.tick(s);
}
async function signIn() {
  const r = await api('GET', '/api/whoami');
  if (!r.ok) {
    S.me = null;
    $('#nav').innerHTML = ''; $('#foot').textContent = ''; $('#who').textContent = '';
    $('#view').innerHTML = head('Sign in', '') + note('warn', esc(why(r)) + '<br>This dashboard shows what the signed-in person may see. Open it through your sign-in, or choose a demo user in dev mode.');
    return;
  }
  S.me = r.data; S.status = null; S.hist = [];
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
  ask: () => askKora(),
  tab: el => { S.tab[el.dataset.view] = el.dataset.tab; closeDialog(); if (S.route !== el.dataset.view) location.hash = '#/' + el.dataset.view; else V[el.dataset.view].enter(); },
  approval: el => V.approvals.open(+el.dataset.id),
  decide: el => V.approvals.decide(+el.dataset.id, el.dataset.d),
  skill: el => V.skills.open(el.dataset.name),
  'skill-new': () => V.skills.edit(null),
  'skill-edit': () => V.skills.edit(S.skill),
  'skill-submit': () => V.skills.submit(),
  'skill-pause': el => V.skills.pause(el.dataset.name, el.dataset.on === '1'),
  'skill-remove': el => V.skills.remove(el.dataset.name),
  prop: el => V.skills.decide(+el.dataset.id, el.dataset.d),
  sched: el => V.schedule.act(+el.dataset.n, el.dataset.a),
  gw: el => V.connections.open(el.dataset.name),
  audit: el => V.audit.open(+el.dataset.id),
  'audit-load': () => V.audit.load(),
};
document.addEventListener('click', e => {
  const el = e.target.closest('[data-act]');
  if (!el) return;
  if (el.tagName === 'A') e.preventDefault();
  const fn = ACT[el.dataset.act];
  if (fn) fn(el);
});
document.addEventListener('keydown', e => {
  if (e.key === 'Enter' && (e.ctrlKey || e.metaKey) && e.target.id === 'q') askKora();
  if (e.key === 'Enter' && e.target.id === 'au-u') V.audit.load();
});
window.addEventListener('hashchange', () => { if (S.me) route(); });
document.addEventListener('visibilitychange', () => { if (!document.hidden) poll(); });

(async function start() {
  theme(false);
  $('#theme').innerHTML = icon('sun'); $('.menu-btn').innerHTML = icon('menu');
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
