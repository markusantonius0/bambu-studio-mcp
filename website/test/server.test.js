// The whole website, started the way the PC starts it, with a stand-in printer server.
import { after, before, test } from 'node:test';
import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import crypto from 'node:crypto';
import fs from 'node:fs';
import http from 'node:http';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { fakeAi } from './fake-ai.js';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const DIR = fs.mkdtempSync(path.join(os.tmpdir(), 'bsm-site-ñ '));
const LOG = path.join(DIR, 'calls.txt');
const PORT = 20000 + crypto.randomInt(20000);
const JOB = '20270101-120000-cube';
let child, cookie;

function ask(p, { method = 'GET', body, headers = {}, raw } = {}) {
  return new Promise((resolve, reject) => {
    const data = raw ?? (body === undefined ? undefined : JSON.stringify(body));
    const r = http.request({ host: '127.0.0.1', port: PORT, path: p, method, headers: { ...(cookie ? { cookie } : {}), ...(method !== 'GET' ? { origin: `http://localhost:${PORT}` } : {}), ...(data ? { 'content-length': Buffer.byteLength(data) } : {}), host: `localhost:${PORT}`, ...headers } }, res => {
      const out = []; res.on('data', d => out.push(d)); res.on('end', () => { const t = Buffer.concat(out).toString(); let j = null; try { j = JSON.parse(t); } catch { /* text */ } resolve({ status: res.statusCode, headers: res.headers, text: t, json: j }); });
    });
    r.on('error', reject); r.end(data);
  });
}
const calls = () => (fs.existsSync(LOG) ? fs.readFileSync(LOG, 'utf8').trim().split('\n').filter(Boolean).map(l => JSON.parse(l)) : []);

before(async () => {
  const salt = crypto.randomBytes(16), hash = crypto.scryptSync('correct horse', salt, 32, { N: 2 ** 15, r: 8, p: 1, maxmem: 2 ** 27 });
  fs.writeFileSync(path.join(DIR, 'config.json'), JSON.stringify({ password: { n: 2 ** 15, r: 8, p: 1, salt: salt.toString('base64'), hash: hash.toString('base64') }, session_key: 'k'.repeat(64), lan: false }));
  const job = path.join(DIR, 'jobs', JOB);
  fs.mkdirSync(job, { recursive: true });
  fs.writeFileSync(path.join(job, 'job.json'), JSON.stringify({ confirm_token: 'secret-token', time_human: '14m', filament_g: [5], layers: 100 }));
  const js = (f, ...a) => JSON.stringify([process.execPath, f, ...a]);
  const helper = path.join(DIR, 'helper.mjs');
  fs.writeFileSync(helper, `let s='';for await(const c of process.stdin)s+=c;const w=process.argv[2];
if(w==='info')process.stdout.write(JSON.stringify({model:{name:'Bambu Lab P1S',nozzles:1,nozzle_max:300,bed_max:100},presets:{machine:'Bambu Lab P1S 0.4 nozzle',process:'0.20mm Standard @BBL P1S',filament:'Bambu PLA Basic @BBL P1S',plate:'Textured PEI Plate'}}));
else process.stdout.write(w==='protect'?'enc:'+Buffer.from(s).toString('hex'):Buffer.from(s.slice(4),'hex').toString());`);
  child = spawn(process.execPath, [path.join(HERE, '..', 'server.js')], { env: { ...process.env, SITE_DATA: DIR, SITE_JOBS: path.join(DIR, 'jobs'), SITE_PORT: String(PORT), SITE_NO_MONITOR: '1', SITE_MCP: js(path.join(HERE, 'fake-mcp.js'), LOG), SITE_SECRET: js(helper), SITE_INFO: js(helper, 'info') }, stdio: ['ignore', 'pipe', 'inherit'] });
  await new Promise((res, rej) => { child.stdout.on('data', d => /website on/.test(d) && res()); child.on('exit', () => rej(new Error('ended'))); });
});
after(() => { child.removeAllListeners('exit'); child.kill(); setTimeout(() => fs.rmSync(DIR, { recursive: true, force: true }), 300); });

test('nothing without signing in', async () => {
  assert.equal((await ask('/health')).json.app, 'bambu-studio-website');
  assert.equal((await ask('/')).headers.location, '/login');
  for (const p of ['/api/state', '/api/camera', '/app.js', `/jobs/${JOB}/preview.png`, '/api/events', '/media/0123456789abcdef.png']) assert.equal((await ask(p)).status, 401, p);
  assert.equal((await ask('/api/control', { method: 'POST', body: { action: 'pause' } })).status, 401);
  assert.equal((await ask('/health', { headers: { host: `evil.example:${PORT}` } })).status, 403);
  assert.equal((await ask('/api/login', { method: 'POST', body: { password: 'correct horse' }, headers: { origin: 'http://evil.example' } })).status, 403);
  assert.equal((await ask('/api/login', { method: 'POST', body: { password: 'wrong' } })).status, 401);
  const ok = await ask('/api/login', { method: 'POST', body: { password: 'correct horse' } });
  assert.match(ok.headers['set-cookie'][0], /HttpOnly; SameSite=Strict/);
  cookie = ok.headers['set-cookie'][0].split(';')[0];
  assert.equal(calls().length, 0);
});

test('the page never gets the confirm token, and shows this printer\'s limits', async () => {
  const s = await ask('/api/state');
  assert.equal(s.json.printer.model.name, 'Bambu Lab P1S');
  assert.equal(s.json.settings.defaults.process, '0.20mm Standard @BBL P1S');
  const j = await ask('/api/jobs');
  assert.equal(j.json.jobs[0].name, 'cube');
  assert.doesNotMatch(j.text + s.text, /secret-token|session_key/);
  assert.equal((await ask('/api/control', { method: 'POST', body: { action: 'temp', heater: 'bed', celsius: 105 } })).status, 400);
  assert.equal((await ask('/api/control', { method: 'POST', body: { action: 'temp', heater: 'bed', celsius: 60 } })).status, 200);
  assert.deepEqual((await ask('/api/presets')).json.process, ['0.20mm Standard @BBL P1S']);
});

test('a queued print starts only after its plate photo is confirmed', async () => {
  const it = (await ask('/api/queue', { method: 'POST', body: { job: JOB, when: 'manual' } })).json.item;
  assert.match((await ask('/api/queue', { method: 'POST', body: { job: JOB, when: 'next' } })).json.error, /can see pictures/);
  assert.equal((await ask(`/api/queue/${it.id}/start`, { method: 'POST', body: { checkId: 'x', confirmed: 'yes' } })).status, 400);
  assert.ok(!calls().some(c => c[0] === 'send_print'));
  const c = (await ask('/api/plate-check', { method: 'POST' })).json;
  assert.equal((await ask(`/media/${c.image}`)).status, 200);
  assert.equal((await ask(`/api/queue/${it.id}/start`, { method: 'POST', body: { checkId: c.checkId, confirmed: true } })).status, 200);
  assert.deepEqual(calls().filter(x => x[0] === 'send_print'), [['send_print', { job: JOB, confirm_token: 'secret-token', plate_check: 'plate-now', start: true }]]);
});

test('files outside the folders stay outside', async () => {
  for (const p of ['/jobs/..%2f..%2fconfig.json/preview.png', '/jobs/%/preview.png', '/media/../config.json', '/config.json', '/../server.js', '/public/app.js']) assert.ok([400, 404].includes((await ask(p)).status), p);
  assert.equal((await ask('/api/upload?name=a.exe', { method: 'POST', raw: 'x' })).status, 415);
});

test('the AI key: encrypted on disk, never shown, never sent to another address', async () => {
  const ai = await fakeAi([{ text: '27' }, { text: '48' }]);
  const r = await ask('/api/ai', { method: 'POST', body: { provider: 'other', url: `${ai.base}/v1`, key: 'my-key-1' } });
  assert.equal(r.status, 200);
  assert.equal(r.json.settings.ai.model, 'local-model');
  const disk = fs.readFileSync(path.join(DIR, 'settings.json'), 'utf8');
  assert.doesNotMatch(disk + r.text + (await ask('/api/state')).text, /my-key-1/);
  assert.equal(ai.requests[0].headers.authorization, 'Bearer my-key-1');
  const b = await fakeAi([]);
  assert.equal((await ask('/api/ai', { method: 'POST', body: { provider: 'other', url: `${b.base}/v1` } })).status, 200);
  assert.ok(!b.requests[0].headers.authorization, 'a new address does not get the old key');
  assert.match((await ask('/api/ai', { method: 'POST', body: { provider: 'other', url: 'http://api.example.com/v1', key: 'k' } })).json.error, /https/);
  assert.match((await ask('/api/ai', { method: 'POST', body: { provider: 'constructor' } })).json.error, /Unknown/);
  ai.close(); b.close();
});

test('too many wrong passwords have to wait, signing out works', async () => {
  const kept = cookie; cookie = null;
  let last;
  for (let i = 0; i < 6; i++) last = await ask('/api/login', { method: 'POST', body: { password: `no${i}` } });
  assert.equal(last.status, 429);
  assert.equal((await ask('/api/login', { method: 'POST', body: { password: 'correct horse' } })).status, 429);
  cookie = kept;
  assert.match((await ask('/api/logout', { method: 'POST' })).headers['set-cookie'][0], /Max-Age=0/);
});
