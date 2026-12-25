import { test } from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { createChat, needsYes } from '../lib/chat.js';
import { fakeAi } from './fake-ai.js';

const JOB = '20270101-120000-cube';
async function setup(script, { provider = 'ollama', vision = true, askMs } = {}) {
  const ai = await fakeAi(script), calls = [];
  const names = ['send_print', 'stop_print', 'set_temperature', 'get_status', 'check_build_plate', 'calibrate_camera'];
  const mcp = {
    tools: async () => names.map(name => ({ name, description: name, inputSchema: { type: 'object', properties: {} } })),
    call: async (t, a) => { calls.push([t, a]); return t === 'check_build_plate' ? { data: { check_id: 'fresh' }, texts: ['{}'], images: [{ mime: 'image/png', base64: 'QUJD' }] } : { data: { ok: true }, texts: ['{"ok":true}'], images: [] }; },
    errorText: () => 'no',
  };
  const library = { read: async j => (j === JOB ? { job: JOB, name: 'cube', time_human: '14m', filament_g: 5 } : null) };
  const chat = createChat({ mcp, library, dataDir: fs.mkdtempSync(path.join(os.tmpdir(), 'bsm-chat-')), getConfig: async () => ({ ...ai.cfg(provider), vision }), log: { error() {} }, askMs });
  const until = async fn => { for (let i = 0; i < 400; i++) { if (fn()) return; await new Promise(r => setTimeout(r, 10)); } assert.fail('waited too long'); };
  return { ai, chat, calls, until, sent: () => calls.filter(c => c[0] === 'send_print') };
}

test('an AI that insists on printing prints nothing without a tap', async () => {
  const p = ['send_print', { job: JOB, confirm_token: 't', plate_check: 'made-up' }];
  const { ai, chat, until, sent } = await setup([{ calls: [p] }, { text: 'The user said yes!', calls: [p] }, { text: 'done' }]);
  await chat.send('print it');
  await until(() => chat.chatState().ask);
  assert.equal(sent().length, 0);
  assert.throws(() => chat.answer(chat.chatState().ask.id, true, false), /Tick the box/);
  assert.throws(() => chat.answer('other', true, true), /no longer open/);
  const first = chat.chatState().ask.id;
  chat.answer(first, false);
  await until(() => chat.chatState().ask && chat.chatState().ask.id !== first);
  chat.answer(chat.chatState().ask.id, false);
  await until(() => !chat.chatState().running);
  assert.equal(sent().length, 0);
  assert.match(JSON.stringify(ai.requests.at(-1).body), /did not agree/);
  ai.close();
});

test('a tap with the tick prints once, with the website\'s own fresh plate photo', async () => {
  const { ai, chat, until, sent } = await setup([{ calls: [['send_print', { job: `C:\\x\\${JOB}`, confirm_token: 't', plate_check: 'made-up' }]] }, { text: 'Printing.' }], { provider: 'anthropic' });
  await chat.send('print it');
  await until(() => chat.chatState().ask);
  const { id, card } = chat.chatState().ask;
  assert.equal(card.name, 'cube');
  assert.ok(fs.existsSync(chat.mediaFile(card.picture)));
  chat.answer(id, true, true);
  await until(() => !chat.chatState().running);
  assert.deepEqual(sent(), [['send_print', { job: JOB, confirm_token: 't', plate_check: 'fresh' }]]);
  assert.equal(chat.chatState().messages.at(-1).text, 'Printing.');
  ai.close();
});

test('no answer, or Stop, means no', async () => {
  const a = await setup([{ calls: [['set_temperature', { heater: 'bed', celsius: 60 }]] }, { text: 'ok' }], { askMs: 50 });
  await a.chat.send('heat');
  await a.until(() => !a.chat.chatState().running);
  assert.equal(a.calls.length, 0);
  a.ai.close();
  const b = await setup([{ calls: [['stop_print', { confirm_code: 'x' }]] }, { text: 'ok' }]);
  await b.chat.send('cancel');
  await b.until(() => b.chat.chatState().ask);
  b.chat.stop();
  await b.until(() => !b.chat.chatState().running);
  assert.equal(b.calls.length, 0);
  b.ai.close();
});

test('which calls need a tap', () => {
  assert.ok(needsYes('send_print', {}) && needsYes('stop_print', { confirm_code: 'x' }) && needsYes('set_temperature', { celsius: 60 }) && needsYes('printer_power', { action: 'off' }));
  assert.ok(!needsYes('stop_print', {}) && !needsYes('set_temperature', { celsius: 0 }) && !needsYes('printer_power', { action: 'state' }) && !needsYes('pause_and_hold', {}) && !needsYes('slice_model', {}));
});

test('tools that open things on the PC are not offered', async () => {
  const { ai, chat, until, calls } = await setup([{ calls: [['calibrate_camera', {}]] }, { text: 'ok' }]);
  await chat.send('x');
  await until(() => !chat.chatState().running);
  assert.ok(!ai.requests[0].body.tools.some(t => t.function.name === 'calibrate_camera'));
  assert.equal(calls.length, 0);
  ai.close();
});

test('the next question goes on from the last; a failed one leaves no half exchange', async () => {
  const { ai, chat, until } = await setup([{ text: 'one' }, { calls: [['get_status', {}]] }, { status: 500 }, { text: 'three' }]);
  for (const q of ['first', 'second', 'third']) { await chat.send(q); await until(() => !chat.chatState().running); }
  const last = ai.requests.at(-1).body.messages.map(m => m.content);
  assert.deepEqual(last.slice(1), ['first', 'one', 'third']);
  ai.close();
});

test('the plate for unattended starts: only a clear yes from an AI that can see', async () => {
  for (const [text, vision, ok] of [['{"ok": true, "reason": "empty"}', true, true], ['{"ok": false, "reason": "a part"}', true, false], ['looks good to me', true, false], ['{"ok": "true"}', true, false], ['{"ok": true}', null, false], ['{"ok": true}', false, false]]) {
    const { ai, chat } = await setup([{ text }], { vision });
    assert.equal((await chat.judgePlate()).ok, ok, `${text} ${vision}`);
    ai.close();
  }
});
