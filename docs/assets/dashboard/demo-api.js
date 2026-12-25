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

window.KORA_API = async (method, path, body, headers) => {
  const now = Date.now() / 1000;
  const who = D.people.includes(headers['X-KORA-User']) ? headers['X-KORA-User'] : D.people[0];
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
