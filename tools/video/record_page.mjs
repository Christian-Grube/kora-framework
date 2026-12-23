// Record a web page in real time with headless Chromium (CDP screencast) and write an MP4.
// usage: node record_page.mjs URL OUT.mp4 SECONDS [WIDTH HEIGHT]   (REC_EVAL="js" runs in the page before recording)
import { spawn, execFileSync } from 'node:child_process';
import { mkdtempSync, writeFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

const [url, out, secs = '40', W = '1440', H = '900'] = process.argv.slice(2);
const port = 9300 + Math.floor(Math.random() * 500);
const prof = mkdtempSync(join(tmpdir(), 'kora-rec-'));
const chrome = spawn('chromium', ['--headless=new', '--no-sandbox', '--hide-scrollbars', `--remote-debugging-port=${port}`,
  `--user-data-dir=${prof}`, `--window-size=${W},${H}`, '--allow-file-access-from-files', 'about:blank'], { stdio: 'ignore' });
const sleep = ms => new Promise(r => setTimeout(r, ms));
let target;
for (let i = 0; i < 50 && !target; i++) {
  try { target = (await (await fetch(`http://127.0.0.1:${port}/json`)).json()).find(t => t.type === 'page'); } catch {}
  if (!target) await sleep(200);
}
const ws = new WebSocket(target.webSocketDebuggerUrl);
await new Promise(r => ws.onopen = r);
let id = 0; const pending = new Map(); const frames = [];
ws.onmessage = ev => {
  const m = JSON.parse(ev.data);
  if (m.id && pending.has(m.id)) { pending.get(m.id)(m.result); pending.delete(m.id); }
  if (m.method === 'Page.screencastFrame') {
    frames.push({ t: m.params.metadata.timestamp, data: m.params.data });
    send('Page.screencastFrameAck', { sessionId: m.params.sessionId });
  }
};
const send = (method, params = {}) => new Promise(r => { const i = ++id; pending.set(i, r); ws.send(JSON.stringify({ id: i, method, params })); });
await send('Page.enable');
await send('Emulation.setDeviceMetricsOverride', { width: +W, height: +H, deviceScaleFactor: 1.5, mobile: false });
await send('Page.navigate', { url });
await sleep(1500);   // fonts and layout
if (process.env.REC_EVAL) {   // optional: JavaScript run in the page before recording, e.g. to open a tab
  await send('Runtime.evaluate', { expression: process.env.REC_EVAL, awaitPromise: true });
  await sleep(1200);
}
await send('Page.startScreencast', { format: 'jpeg', quality: 92, maxWidth: Math.round(W * 1.5), maxHeight: Math.round(H * 1.5), everyNthFrame: 1 });
await sleep(+secs * 1000);
await send('Page.stopScreencast');
ws.close(); chrome.kill();
const dir = mkdtempSync(join(tmpdir(), 'kora-frames-'));
let list = '';
frames.forEach((f, i) => {
  const p = join(dir, `f${String(i).padStart(5, '0')}.jpg`);
  writeFileSync(p, Buffer.from(f.data, 'base64'));
  const d = i + 1 < frames.length ? frames[i + 1].t - f.t : 0.04;
  list += `file '${p}'\nduration ${Math.max(d, 0.001).toFixed(4)}\n`;
});
list += `file '${join(dir, `f${String(frames.length - 1).padStart(5, '0')}.jpg`)}'\n`;
writeFileSync(join(dir, 'list.txt'), list);
execFileSync('ffmpeg', ['-v', 'error', '-y', '-f', 'concat', '-safe', '0', '-i', join(dir, 'list.txt'),
  '-vf', `fps=30,scale=${Math.round(W * 1.5)}:${Math.round(H * 1.5)}:flags=lanczos,format=yuv420p`, '-c:v', 'libx264', '-crf', '16', out]);
rmSync(dir, { recursive: true, force: true }); rmSync(prof, { recursive: true, force: true });
console.log(`${frames.length} frames -> ${out}`);
