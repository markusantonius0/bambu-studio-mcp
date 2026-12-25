// The optional website: live status and camera, controls, sliced jobs, a print queue and a chat with the
// AI the user chose. For this PC and, if switched on in setup, phones on the home network. One password.
// Started by the Python side (bambu_mcp.website), which passes the folders and commands to use.
import crypto from 'node:crypto';
import fs from 'node:fs';
import fsp from 'node:fs/promises';
import http from 'node:http';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { checkPassword, clearCookie, createLimiter, hostOk, makeCookie, originOk, signedIn } from './lib/auth.js';
import { createChat } from './lib/chat.js';
import { createLibrary, JOB_RE } from './lib/library.js';
import { createMcp } from './lib/mcp.js';
import { createMonitor } from './lib/monitor.js';
import { runPython } from './lib/python.js';
import { createQueue } from './lib/queue.js';
import { createSettings } from './lib/settings.js';
import { createSlicer, PLATES } from './lib/slicer.js';

const ROOT = path.dirname(fileURLToPath(import.meta.url));
const env = process.env;
for (const n of ['SITE_DATA', 'SITE_JOBS', 'SITE_MCP', 'SITE_SECRET', 'SITE_INFO']) if (!env[n]) throw new Error('Start the website from Setup and calibration.');
const DATA = path.resolve(env.SITE_DATA);
const site = JSON.parse(fs.readFileSync(path.join(DATA, 'config.json'), 'utf8')); // written by setup
if (!site.password || !site.session_key) throw new Error('No password is set. Open Setup and calibration > Extras.');
const PORT = Number(env.SITE_PORT) || site.port || 8128;
const HOST = site.lan ? '0.0.0.0' : '127.0.0.1';
const MAX_UPLOAD = 100 * 1024 * 1024;

// ---------------------------------------------------------------- pieces

const [mcpCmd, ...mcpArgs] = JSON.parse(env.SITE_MCP);
const secret = JSON.parse(env.SITE_SECRET);
let info = null; // printer model, limits and presets (bambu_mcp.info)
async function loadInfo() {
  try { info = JSON.parse(await runPython(JSON.parse(env.SITE_INFO))); } catch (e) { info ||= { error: e.message }; }
  return info;
}

const mcp = createMcp({ command: mcpCmd, args: mcpArgs });
const monitor = createMonitor({ mcp });
const library = createLibrary({ jobsDir: path.resolve(env.SITE_JOBS) });
const settings = createSettings({
  dataDir: DATA, assetsDir: path.join(ROOT, 'assets'), getInfo: () => info,
  protect: t => runPython([...secret, 'protect'], t), unprotect: t => runPython([...secret, 'unprotect'], t),
});

const clients = new Set(); // open pages (Server-Sent Events)
function broadcast(type, data) {
  const msg = `event: ${type}\ndata: ${JSON.stringify(data)}\n\n`;
  for (const res of clients) res.write(msg);
}

const alerts = []; // shown in the app until dismissed
function alert(text) {
  alerts.unshift({ id: crypto.randomBytes(5).toString('hex'), at: Date.now(), text: String(text).slice(0, 500) });
  alerts.length = Math.min(alerts.length, 20);
  broadcast('alerts', alerts);
}

const chat = createChat({ mcp, library, dataDir: DATA, getConfig: () => settings.config(), getInfo: () => info, onAsk: () => broadcast('ask', true) });
const slicer = createSlicer({ mcp, dataDir: DATA, library, getDefaults: () => settings.view().defaults, onChange: () => broadcast('slicing', slicer.list()) });
const queue = createQueue({
  file: path.join(DATA, 'queue.json'), mcp, library, monitor, notify: async t => alert(t),
  judgePlate: () => chat.judgePlate(), canJudge: () => settings.canJudge(), onChange: items => broadcast('queue', items),
});

monitor.events.on('status', (snap, prev) => {
  broadcast('status', snap);
  const before = new Set((prev.status?.messages || []).map(m => m.title));
  if (prev.status) for (const m of (snap.status?.messages || []).filter(x => !before.has(x.title))) alert(`The printer says: ${m.title}${m.texts?.length ? ` ${m.texts.join(' ').slice(0, 300)}` : ''}`);
});

// The chat message for a slice with notes: the file, the form's choices, then the notes.
function slicePrompt(up, opts, notes) {
  const d = { ...settings.view().defaults, ...opts };
  const choices = d.projectSettings && /\.3mf$/i.test(up.name)
    ? ['use the 3MF project\'s own settings', d.plate && `plate: ${d.plate}`]
    : [d.process && `quality: ${d.process}`, d.filament && `filament: ${d.filament}`, d.plate && `plate: ${d.plate}`,
      Number.isFinite(d.infill) && `infill: ${d.infill}%`, `supports: ${d.supports ? 'on (tree)' : 'off'}`, `brim: ${d.brim ? 'on' : 'off'}`, `orientation: ${d.orient === 'as_is' ? 'keep as uploaded' : 'auto'}`];
  return [`Slice the model I just uploaded, "${up.name}" (file: ${up.file}).`, `My choices in the slice form: ${choices.filter(Boolean).join(', ')}.`, `My notes: ${notes}`,
    'Apply the notes on top of those choices (look up setting keys if you need to), slice it, then tell me briefly what you set and the result. Do not print it.'].join('\n\n');
}

// ---------------------------------------------------------------- http helpers

const PUB = path.join(ROOT, 'public');
const page = (f, type) => [path.join(PUB, f), type];
const OPEN = { // needed before signing in
  '/login': page('login.html', 'text/html; charset=utf-8'), '/login.js': page('login.js', 'text/javascript; charset=utf-8'),
  '/theme.css': page('theme.css', 'text/css; charset=utf-8'), '/styles.css': page('styles.css', 'text/css; charset=utf-8'),
  '/icon.svg': page('icon.svg', 'image/svg+xml'), '/icon-192.png': page('icon-192.png', 'image/png'), '/icon-512.png': page('icon-512.png', 'image/png'),
  '/manifest.webmanifest': page('manifest.webmanifest', 'application/manifest+json'),
};
const STATIC = { '/': page('index.html', 'text/html; charset=utf-8'), '/app.js': page('app.js', 'text/javascript; charset=utf-8') };
const HEADERS = {
  'X-Content-Type-Options': 'nosniff', 'Referrer-Policy': 'no-referrer', 'X-Frame-Options': 'DENY',
  'Content-Security-Policy': "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' blob: data:; connect-src 'self'; manifest-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
};

function send(res, status, body, headers = {}) { res.writeHead(status, { ...HEADERS, 'Cache-Control': 'no-store', ...headers }); res.end(body); }
const json = (res, status, obj, headers) => send(res, status, JSON.stringify(obj), { 'Content-Type': 'application/json; charset=utf-8', ...headers });
const fail = (res, err) => json(res, err.status || 500, { error: err.status ? err.message : `Something went wrong: ${err.message}` });
const oops = (message, status = 400) => Object.assign(new Error(message), { status });

async function sendFile(req, res, file, type, extra = {}) {
  let data;
  try { data = await fsp.readFile(file); } catch { return send(res, 404, 'Not found', { 'Content-Type': 'text/plain; charset=utf-8' }); }
  const etag = `"${crypto.createHash('sha1').update(data).digest('base64url').slice(0, 16)}"`;
  const headers = { ...HEADERS, 'Content-Type': type, 'Cache-Control': 'private, no-cache', ETag: etag, ...extra };
  if ((req.headers['if-none-match'] || '').includes(etag)) { res.writeHead(304, headers); return res.end(); }
  res.writeHead(200, headers);
  res.end(req.method === 'HEAD' ? undefined : data);
}

async function body(req, max = 64 * 1024) {
  let size = 0;
  const chunks = [];
  for await (const c of req) { size += c.length; if (size > max) throw oops('Request too large.', 413); chunks.push(c); }
  if (!size) return {};
  try { const v = JSON.parse(Buffer.concat(chunks).toString('utf8')); if (v && typeof v === 'object') return v; } catch { /* below */ }
  throw oops('Bad request.');
}

function sse(req, res) {
  res.writeHead(200, { ...HEADERS, 'Content-Type': 'text/event-stream; charset=utf-8', 'Cache-Control': 'no-store', Connection: 'keep-alive' });
  res.write('retry: 3000\n\n');
  const ping = setInterval(() => res.write(': ping\n\n'), 20_000);
  req.on('close', () => clearInterval(ping));
}

const presetCache = {};
async function presets(kind) {
  const c = presetCache[kind], machine = info?.presets?.machine;
  if (c && c.machine === machine && Date.now() - c.at < 6 * 3600_000) return c.list;
  const r = await mcp.call('list_presets', { kind, compatible_with: machine || '' }, { timeoutMs: 60_000 });
  const list = Array.isArray(r.data) ? r.data.map(String) : r.texts;
  if (r.isError) throw oops(mcp.errorText(r), 409);
  presetCache[kind] = { list, machine, at: Date.now() };
  return list;
}

const cancelCodes = new Map(); // code -> expires (codes come from stop_print itself)

// ---------------------------------------------------------------- routes

async function control(b) {
  const st = monitor.snapshot().status?.state;
  switch (b.action) {
    case 'pause': return mcp.call('pause_and_hold', { reason: 'Paused from the website' });
    case 'resume': return mcp.call('resume_print', {});
    case 'temp': {
      const m = info?.model;
      const max = b.heater === 'bed' ? m?.bed_max : b.heater === 'nozzle' ? m?.nozzle_max : null;
      const c = Math.round(Number(b.celsius));
      if (!max || !Number.isFinite(c) || c < 0 || c > max) throw oops(`Temperature out of range (bed 0-${m?.bed_max} °C, nozzle 0-${m?.nozzle_max} °C).`);
      return mcp.call('set_temperature', { heater: b.heater, celsius: c, ...(b.heater === 'nozzle' && m.nozzles > 1 ? { nozzle: Number(b.nozzle) } : {}) });
    }
    case 'power': {
      if (!['on', 'off', 'restart'].includes(b.power)) throw oops('Unknown power action.');
      if (b.power !== 'on' && ['printing', 'paused'].includes(st)) throw oops('Not while a print is running or paused: cutting power ends the print.', 409);
      return mcp.call('printer_power', { action: b.power, reason: 'From the website' }, { timeoutMs: 15 * 60_000 });
    }
    default: throw oops('Unknown action.');
  }
}

function result(res, r) {
  monitor.refresh().catch(() => {});
  if (r.isError || r.data?.ok === false || r.data?.error || r.data?.refused) return json(res, 409, { error: r.data?.refused || r.data?.error || mcp.errorText(r) });
  return json(res, 200, { ok: true, data: r.data });
}

const limiter = createLimiter();

async function handle(req, res) {
  if (!hostOk(req.headers.host, PORT)) return send(res, 403, 'Wrong address');
  if (!originOk(req)) return json(res, 403, { error: 'Not allowed from another page.' });
  const url = new URL(req.url, 'http://localhost');
  const p = url.pathname, m = req.method, get = m === 'GET' || m === 'HEAD';

  if (p === '/health') return json(res, 200, { app: 'bambu-studio-website' });
  if (OPEN[p] && get) return sendFile(req, res, ...OPEN[p]);
  if (p === '/api/login' && m === 'POST') {
    const ip = req.socket.remoteAddress || '';
    const wait = limiter.waitMs(ip);
    if (wait) return json(res, 429, { error: `Too many wrong tries. Wait ${Math.ceil(wait / 1000)} seconds.` });
    const b = await body(req, 2048);
    limiter.fail(ip); // counted before checking, so many tries at once can't slip through
    if (!checkPassword(b.password ?? '', site.password)) return json(res, 401, { error: 'That password isn\'t right.' });
    limiter.ok(ip);
    return json(res, 200, { ok: true }, { 'Set-Cookie': makeCookie(site.session_key) });
  }
  if (!signedIn(req.headers.cookie, site.session_key)) {
    req.resume();
    return p === '/' && get ? send(res, 303, '', { Location: '/login' }) : json(res, 401, { error: 'Sign in first.' });
  }

  if (STATIC[p] && get) return sendFile(req, res, ...STATIC[p]);
  if (p === '/api/logout' && m === 'POST') return json(res, 200, { ok: true }, { 'Set-Cookie': clearCookie });

  if (p === '/api/state' && get) {
    monitor.viewer();
    const c = chat.chatState();
    return json(res, 200, { status: monitor.snapshot(), queue: queue.list(), slicing: slicer.list(), settings: settings.view(), printer: info, alerts, chatRunning: c.running, asking: !!c.ask });
  }
  if (p === '/api/events' && get) {
    sse(req, res);
    clients.add(res);
    monitor.viewer();
    const keep = setInterval(() => monitor.viewer(), 45_000);
    req.on('close', () => { clients.delete(res); clearInterval(keep); });
    return;
  }
  if (p === '/api/refresh' && m === 'POST') { monitor.refresh().catch(() => {}); loadInfo(); return json(res, 202, { ok: true }); }
  if (p === '/api/alerts/clear' && m === 'POST') { alerts.length = 0; broadcast('alerts', alerts); return json(res, 200, { ok: true }); }

  if (p === '/api/camera' && get) {
    try {
      const cam = await monitor.cameraFrame({ maxAgeMs: url.searchParams.get('fresh') === '1' ? 5_000 : 60_000 });
      return send(res, 200, Buffer.from(cam.base64, 'base64'), { 'Content-Type': cam.mime, 'X-Frame-Time': String(cam.at) });
    } catch (err) { return json(res, 503, { error: `No camera picture: ${err.message}` }); }
  }
  if (p === '/api/control' && m === 'POST') return result(res, await control(await body(req)));

  if (p === '/api/cancel' && m === 'POST') {
    const b = await body(req);
    if (!b.code) {
      const r = await mcp.call('stop_print', {});
      const code = r.data?.confirm_code;
      if (r.isError || !code) return json(res, 409, { error: mcp.errorText(r) });
      cancelCodes.set(String(code), Date.now() + 5 * 60_000);
      return json(res, 200, { code, data: r.data });
    }
    const code = String(b.code);
    if (!(cancelCodes.get(code) > Date.now())) return json(res, 409, { error: 'That cancel code expired. Tap Cancel print again.' });
    cancelCodes.delete(code);
    return result(res, await mcp.call('stop_print', { confirm_code: code, keep_bed_hot: b.keepBedHot !== false }));
  }

  if (p === '/api/jobs' && get) return json(res, 200, { jobs: await library.list(Math.min(Number(url.searchParams.get('limit')) || 40, 400)) });
  let mm = p.match(/^\/jobs\/([^/]+)\/preview\.png$/);
  if (mm && get) {
    let job = '';
    try { job = decodeURIComponent(mm[1]); } catch { /* not a job */ }
    const f = JOB_RE.test(job) ? library.preview(job) : null;
    return f ? sendFile(req, res, f, 'image/png') : send(res, 404, 'Not found');
  }
  mm = p.match(/^\/media\/([a-f0-9]{16}\.(?:png|jpg))$/);
  if (mm && get) return sendFile(req, res, chat.mediaFile(mm[1]), mm[1].endsWith('.jpg') ? 'image/jpeg' : 'image/png');

  if (p === '/api/presets' && get) {
    const [proc, filament] = [await presets('process'), await presets('filament')];
    return json(res, 200, { process: proc, filament, plates: PLATES });
  }

  if (p === '/api/upload' && m === 'POST') {
    if (Number(req.headers['content-length']) > MAX_UPLOAD) { req.resume(); return json(res, 413, { error: 'That file is over 100 MB.' }); }
    let opts = {};
    try { opts = JSON.parse(url.searchParams.get('opts') || '{}') || {}; } catch { /* defaults */ }
    const notes = typeof opts.notes === 'string' ? opts.notes.trim().slice(0, 2000) : '';
    if (notes && !(await settings.config())) { req.resume(); return json(res, 409, { error: 'Notes need an AI. Choose one in Settings, or slice without notes.' }); }
    let up;
    try { up = await slicer.saveUpload(url.searchParams.get('name') || 'model.stl', req, MAX_UPLOAD); } catch (err) { req.resume(); throw err; }
    if (!notes) return json(res, 202, { task: slicer.start(up, opts) });
    chat.newChat(); // notes need judgement, so the AI slices it in a fresh chat
    await chat.send(slicePrompt(up, opts, notes), `Slice ${up.name}\n\n${notes}`);
    return json(res, 202, { chat: true });
  }
  mm = p.match(/^\/api\/slicing\/([a-f0-9]{12})$/);
  if (mm && m === 'DELETE') { slicer.dismiss(mm[1]); broadcast('slicing', slicer.list()); return json(res, 200, { ok: true }); }

  if (p === '/api/queue' && m === 'POST') { const b = await body(req); return json(res, 201, { item: await queue.add(b.job, { when: b.when, note: b.note }) }); }
  if (p === '/api/queue/clear' && m === 'POST') { queue.clearFinished(); return json(res, 200, { ok: true }); }
  mm = p.match(/^\/api\/queue\/([a-f0-9]{10})(?:\/(move|start))?$/);
  if (mm) {
    const [, id, verb] = mm;
    if (!verb && m === 'PATCH') { const it = queue.schedule(id, (await body(req)).when); return it ? json(res, 200, { item: it }) : json(res, 404, { error: 'Not found.' }); }
    if (!verb && m === 'DELETE') return queue.remove(id) ? json(res, 200, { ok: true }) : json(res, 409, { error: 'Can\'t remove it while it\'s starting.' });
    if (verb === 'move' && m === 'POST') { queue.move(id, (await body(req)).dir); return json(res, 200, { ok: true }); }
    if (verb === 'start' && m === 'POST') {
      const b = await body(req);
      if (!b.checkId || b.confirmed !== true) return json(res, 400, { error: 'Check the build plate photo first.' });
      return json(res, 200, { item: await queue.send(id, String(b.checkId), 'you') });
    }
  }
  if (p === '/api/plate-check' && m === 'POST') {
    if (monitor.snapshot().plug === 'off') return json(res, 409, { error: 'The printer is switched off. Turn it on first.' });
    const r = await mcp.call('check_build_plate', {});
    if (r.isError || !r.data?.check_id || !r.images.length) return json(res, 409, { error: mcp.errorText(r) });
    return json(res, 200, { checkId: r.data.check_id, image: chat.saveImage(r.images[0]), references: r.images.slice(1).map(chat.saveImage) });
  }

  if (p === '/api/settings' && m === 'PUT') { settings.setDefaults((await body(req)).defaults || {}); return json(res, 200, { settings: settings.view() }); }
  if (p === '/api/ai' && m === 'POST') { const r = await settings.connect(await body(req)); return json(res, 200, { ...r, settings: settings.view() }); }
  if (p === '/api/ai/models' && get) return json(res, 200, await settings.models());
  if (p === '/api/ai/model' && m === 'PUT') { const b = await body(req); settings.setModel(b.model, b.maxTokens); return json(res, 200, { settings: settings.view() }); }
  if (p === '/api/ai/test' && m === 'POST') { const r = await settings.test(); return json(res, 200, { ...r, settings: settings.view() }); }

  if (p === '/api/chat' && get) return json(res, 200, chat.chatState());
  if (p === '/api/chat' && m === 'POST') {
    const text = String((await body(req)).text || '').trim();
    if (!text) return json(res, 400, { error: 'Type a message first.' });
    await chat.send(text);
    return json(res, 202, { ok: true });
  }
  if (p === '/api/chat/answer' && m === 'POST') { const b = await body(req); chat.answer(String(b.id), b.yes === true, b.plate === true); return json(res, 200, { ok: true }); }
  if (p === '/api/chat/stream' && get) {
    sse(req, res);
    const unsub = chat.subscribe(ev => res.write(`event: chat\ndata: ${JSON.stringify(ev)}\n\n`));
    if (!unsub) res.write(`event: chat\ndata: ${JSON.stringify({ type: 'done' })}\n\n`);
    req.on('close', () => unsub?.());
    return;
  }
  if (p === '/api/chat/new' && m === 'POST') { chat.newChat(); return json(res, 200, chat.chatState()); }
  if (p === '/api/chat/stop' && m === 'POST') { chat.stop(); return json(res, 200, { ok: true }); }

  send(res, 404, 'Not found', { 'Content-Type': 'text/plain; charset=utf-8' });
}

const server = http.createServer((req, res) => {
  handle(req, res).catch(err => {
    if (!err.status) console.error(new Date().toISOString(), err);
    if (!res.headersSent) fail(res, err); else res.end();
  });
});
server.requestTimeout = 30 * 60 * 1000;
server.on('error', err => { console.error(err.code === 'EADDRINUSE' ? `Port ${PORT} is used by another program.` : err); process.exit(1); });

await loadInfo();
setInterval(loadInfo, 10 * 60_000).unref();
server.listen(PORT, HOST, () => {
  console.log(`${new Date().toISOString()} website on ${HOST}:${PORT}`);
  if (env.SITE_NO_MONITOR !== '1') { monitor.start(); queue.start(); }
});
for (const sig of ['SIGINT', 'SIGTERM']) process.on(sig, () => { monitor.stop(); queue.stop(); mcp.close(); process.exit(0); });
