/* The demo on the website: the dashboard asks this file instead of a server.
   It answers from a recorded run (demo-data.js), moved to the present, and repeats it. Nothing is sent anywhere. */
(() => {
'use strict';
const D = window.KORA_DEMO;
const READ_ONLY = 'This is the demo on the website: it replays a recorded run and changes nothing. Install KORA to try it yourself.';
const started = Date.now() / 1000;
// ?at=12 starts the replay at that step and ?shot=1 hides the bar above: for the screenshots of the guide
const asked = new URLSearchParams(location.search);
const from = Math.max(0, parseInt(asked.get('at'), 10) || 0);
if (asked.get('shot')) document.documentElement.classList.add('shot');
// every time of day in the recording is moved by the same span, so "2 minutes ago" stays true
const moved = (value, by) => {
  if (typeof value === 'number') return value > 1.5e9 && value < 4e9 ? value + by : value;
  if (Array.isArray(value)) return value.map(v => moved(v, by));
  if (value && typeof value === 'object') { const o = {}; for (const k in value) o[k] = moved(value[k], by); return o; }
  return value;
};
const answer = (data, status) => ({ok: !status, status: status || 200, data});

// 1.36: lists, records and forms. The demo answers them from recorded rows of the example company and filters them
// here in the browser; a real installation lets the system behind the gateway filter, sort and page. A sentence is
// read by a few fixed patterns, as an installation without a model does. Sending a form changes nothing here.
const VIEWS = D.views || {describe: {}, rows: {}, records: {}};
const numeric = c => c.type === 'integer' || c.type === 'number';
function fits(c, op, have, want) {
  if (have === null || have === undefined) return false;
  if (op === 'contains') return String(have).toLowerCase().includes(String(want).toLowerCase());
  if (numeric(c)) { have = Number(have); want = Number(want); }
  else { have = String(have).toLowerCase(); want = String(want).toLowerCase(); }
  return op === 'eq' ? have === want : op === 'min' ? have >= want : have <= want;
}
function checked(desc, filters, sort) {              // the query against the columns, as the server checks it
  const cols = Object.fromEntries(desc.columns.map(c => [c.name, c])), out = [];
  const ops = c => c.type === 'string' || !c.type ? ['eq', 'contains'] : c.type === 'boolean' ? ['eq'] : ['eq', 'min', 'max'];
  for (const f of filters || []) {
    const c = cols[f[0]];
    if (!c || !c.filter) return {wrong: `this list cannot be filtered by '${f[0]}'; it filters by: ${desc.columns.filter(x => x.filter).map(x => x.name).join(', ')}`};
    if (!ops(c).includes(f[1])) return {wrong: `${f[0]} cannot be filtered with '${f[1]}'; possible: ${ops(c).join(', ')}`};
    let v = f[2];
    if (numeric(c)) { v = Number(String(v).trim().replace(',', '.')); if (!isFinite(v) || String(f[2]).trim() === '') return {wrong: `${f[0]} must be a number`}; }
    else if (c.type === 'date' && !/^\d{4}-\d{2}-\d{2}$/.test(String(v).trim())) return {wrong: `${f[0]} must be a date written as YYYY-MM-DD`};
    else v = String(v).trim();
    if (c.enum && f[1] === 'eq' && !c.enum.includes(v)) return {wrong: `${f[0]} must be one of: ${c.enum.join(', ')}`};
    out.push([f[0], f[1], v]);
  }
  const by = sort ? String(sort).replace(/^-/, '') : null;
  if (by && !(cols[by] && cols[by].sort)) return {wrong: `this list cannot be sorted by '${by}'; it sorts by: ${desc.columns.filter(x => x.sort).map(x => x.name).join(', ')}`};
  return {filters: out, sort: sort || null};
}
function said(desc, text, now) {                     // "customer Pixel Arcade and total over 500, sort by day descending"
  let t = text.trim().toLowerCase();
  if (/(^|\s)(reset|all|no filter|alle|zurücksetzen|ohne filter)(\s|$)/.test(t)) return {filters: [], sort: null};
  const names = {};
  for (const c of desc.columns) { names[c.name] = c.name; names[c.label.toLowerCase()] = c.name; }
  const pat = Object.keys(names).sort((a, b) => b.length - a.length).map(n => n.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')).join('|');
  const filters = new Map((now.filters || []).map(f => [f[0] + ' ' + f[1], f]));
  let sort = now.sort || null, hit = false;
  const m = t.match(new RegExp(`(?:sort(?:ed)?|order|sortier[a-zäöü]*)\\s+(?:by|nach)?\\s*(${pat})\\b(.*)`));
  if (m) { sort = (/desc|newest|highest|largest|absteigend|neueste|höchste/.test(m[2]) ? '-' : '') + names[m[1]]; hit = true; t = t.slice(0, m.index); }
  const one = new RegExp(`(?:^|[\\s,;])(${pat})\\s+(over|above|from|at least|min|ab|über|under|below|up to|max|bis|unter|contains|enthält|is|=|:)?\\s*"?([^",;]+?)"?(?=\\s+(?:and|und)\\s+|[,;]|$)`, 'g');
  for (const x of t.matchAll(one)) {
    const c = desc.columns.find(k => k.name === names[x[1]]), word = (x[2] || '').trim();
    let value = x[3].trim();
    const op = ['over', 'above', 'from', 'at least', 'min', 'ab', 'über'].includes(word) ? 'min' : ['under', 'below', 'up to', 'max', 'bis', 'unter'].includes(word) ? 'max'
      : (c.type || 'string') === 'string' && !c.enum ? 'contains' : 'eq';
    if (c.enum) value = c.enum.find(e => String(e).toLowerCase() === value || String(e).toLowerCase().includes(value)) || value;
    filters.set(c.name + ' ' + op, [c.name, op, value]); hit = true;
  }
  if (!hit) return {unclear: 'I could not turn that into a filter. Name a column and a value, or say how to sort.'};
  return {filters: [...filters.values()], sort};
}
function view(what, body, who) {
  body = body || {};
  const mine = (D.still[who] || {})['/v1/views'] || [], key = body.skill + '/' + body.command, desc = VIEWS.describe[key];
  if (!mine.some(x => x.skill === body.skill)) return answer({detail: `${who} may not use ${body.skill}`}, 403);
  if (!desc) return answer({detail: 'no such skill or command'}, 404);
  if (what === 'describe') return answer(desc);
  if (what === 'submit') return answer({detail: READ_ONLY}, 403);
  if (what === 'query') {
    if (desc.kind !== 'list') return answer({detail: 'not a list'}, 404);
    const now = {filters: body.filters || [], sort: body.sort || null}, got = said(desc, String(body.text || ''), now);
    if (got.unclear) return answer({unclear: got.unclear, ...now});
    const q = checked(desc, got.filters, got.sort);
    return answer(q.wrong ? {unclear: q.wrong, ...now} : q);
  }
  if (what !== 'open') return answer({detail: 'Not part of the recording.'}, 404);
  if (desc.kind === 'record') {
    const record = (VIEWS.records[key] || {})[String(Object.values(body.args || {})[0])];
    return record ? answer({...desc, args: body.args, record}) : answer({detail: 'nothing found'}, 404);
  }
  if (desc.kind !== 'list') return answer({detail: 'no view that can be opened this way'}, 404);
  const q = checked(desc, body.filters, body.sort);
  if (q.wrong) return answer({detail: q.wrong}, 422);
  const cols = Object.fromEntries(desc.columns.map(c => [c.name, c]));
  let rows = (VIEWS.rows[key] || []).filter(r => q.filters.every(([c, op, want]) => fits(cols[c], op, r[c], want)));
  if (q.sort) {
    const by = q.sort.replace(/^-/, ''), dir = q.sort.startsWith('-') ? -1 : 1;
    rows = [...rows].sort((a, b) => (a[by] < b[by] ? -1 : a[by] > b[by] ? 1 : 0) * dir);
  }
  const offset = Math.max(0, body.offset | 0), limit = Math.min(Math.max(1, body.limit | 0 || desc.page || 25), 200);
  return answer({...desc, args: {}, ...q, offset, limit, rows: rows.slice(offset, offset + limit), total: rows.length});
}

// 1.39: the page Chat keeps its chats in the browser tab. The demo starts with one written-out chat of the example
// company, so the page shows what a chat looks like; asking is refused like every other change.
window.KORA_DEMO_CHAT = who => who !== 'sam' ? [] : [{id: 1, title: 'How many neon windbreakers are left?', at: Date.now() - 240000, msgs: [
  {role: 'user', text: 'How many neon windbreakers are left?', at: Date.now() - 300000},
  {role: 'kora', text: 'There are **31 neon windbreakers** (WIND-NE) in stock. The minimum is 20, so nothing has to be reordered.', at: Date.now() - 290000, jobs: [{id: 1, skill: 'stock-keeper', status: 'done'}]},
  {role: 'user', text: 'And which products are below their minimum?', at: Date.now() - 250000},
  {role: 'kora', text: 'Two products are below their minimum:\n\n| SKU | Product | In stock | Minimum |\n|---|---|---|---|\n| MODEM-56 | 56k modem | 5 | 8 |\n| FLOP-10 | Floppy disk 3.5" (10-pack) | 46 | 50 |\n\nNothing was ordered. I only read the stock.', at: Date.now() - 240000, jobs: [{id: 2, skill: 'stock-keeper', status: 'done'}]}]}];

window.KORA_API = async (method, path, body, headers) => {
  const now = Date.now() / 1000;
  const who = D.people.includes(headers['X-KORA-User']) ? headers['X-KORA-User'] : D.people[0];
  if (method === 'POST' && path.startsWith('/v1/views/')) return view(path.slice(10), body, who);   // reads; sending a form is refused there
  if (method !== 'GET') return answer({detail: READ_ONLY}, 403);
  if (path === '/api/dev-users') return answer(D.people.map(u => ({user: u, roles: ((D.still[u] || {})['/api/whoami'] || {}).roles || []})));
  const n = (Math.floor((now - started) / D.step) + from) % D.times.length;
  if (path === '/api/status') return answer(moved(D.states[D.frames[who][n]], now - D.times[n]));
  const moving = ((D.moving || {})[who] || {})[path];             // lists that change while the recording plays
  if (moving && D.extra[moving[n]] !== null) return answer(moved(D.extra[moving[n]], now - D.times[n]));
  const [base, query] = path.split('?');
  const still = D.still[who] || {};
  let data = still[path];
  if (data === undefined) data = still[decodeURIComponent(base)];
  if (data === undefined && base === '/v1/admin/audit') data = still['/v1/admin/audit?limit=200'];
  if (data === undefined) return answer({detail: 'Not part of the recording.'}, 404);
  data = moved(data, now - D.taken);
  if (base === '/v1/admin/audit' && query) {
    const q = new URLSearchParams(query);
    if (q.get('kind')) data = data.filter(r => r.kind.startsWith(q.get('kind').replace(/\*+$/, '')));
    if (q.get('user')) data = data.filter(r => r.user === q.get('user'));
  }
  return answer(data);
};
})();
