import { test } from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { createQueue } from '../lib/queue.js';
import { sliceArgs } from '../lib/slicer.js';

function setup({ status = { state: 'idle' }, plug = 'on', verdict = { ok: true, reason: 'Plate on and empty.', checkId: 'c1' }, sendResult = { sent: true } } = {}) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'bambu-q-'));
  const calls = [];
  const notes = [];
  let clock = Date.parse('2026-12-14T10:00:00Z');
  const snap = { plug, status };
  const mcp = {
    call: async (tool, args) => { calls.push([tool, args]); if (tool === 'send_print') return { data: sendResult, texts: [], images: [], isError: false }; if (tool === 'printer_power') { snap.plug = 'on'; return { data: { ok: true }, texts: [], images: [] }; } return { data: {}, texts: [], images: [] }; },
    errorText: r => r?.data?.error || 'error',
  };
  const library = { read: async job => (job === 'missing' ? null : { job, name: job, time_human: '1h', filament_g: 10, confirmToken: 'tok123' }) };
  const monitor = { snapshot: () => snap, refresh: async () => snap };
  const q = createQueue({
    file: path.join(dir, 'queue.json'), mcp, library, monitor,
    judgePlate: async () => verdict, notify: async t => { notes.push(t); }, now: () => clock, log: { error() {} },
  });
  return { q, calls, notes, snap, advance: ms => { clock += ms; }, now: () => clock };
}

test('a manual item never starts by itself', async () => {
  const { q, calls } = setup();
  await q.add('20261213-202606-a', { when: 'manual' });
  await q.tick();
  assert.equal(calls.filter(c => c[0] === 'send_print').length, 0);
});

test('a due scheduled item starts with the judged plate check and the job token', async () => {
  const { q, calls, now, advance } = setup();
  const it = await q.add('20261213-202606-a', { when: now() + 60_000 });
  await q.tick();
  assert.equal(calls.length, 0, 'not due yet');
  advance(61_000);
  await q.tick();
  const send = calls.find(c => c[0] === 'send_print');
  assert.deepEqual(send[1], { job: '20261213-202606-a', confirm_token: 'tok123', plate_check: 'c1', start: true });
  assert.equal(q.list().find(i => i.id === it.id).status, 'sent');
});

test('a failed plate check blocks the item and says so, nothing is sent', async () => {
  const { q, calls, notes } = setup({ verdict: { ok: false, reason: 'A part is still on the plate.', checkId: 'c1' } });
  const it = await q.add('20261213-202606-a', { when: 'next' });
  await q.tick();
  assert.equal(calls.filter(c => c[0] === 'send_print').length, 0);
  const cur = q.list().find(i => i.id === it.id);
  assert.equal(cur.status, 'blocked');
  assert.match(cur.reason, /part is still/);
  assert.equal(notes.length, 1);
  await q.tick();
  assert.equal(notes.length, 1, 'a blocked item is not retried on its own');
});

test('waits while the printer is busy', async () => {
  const { q, calls } = setup({ status: { state: 'printing' } });
  await q.add('20261213-202606-a', { when: 'next' });
  await q.tick();
  assert.equal(calls.length, 0);
});

test('turns the printer on for a scheduled start when the plug is off', async () => {
  const { q, calls, now, advance } = setup({ plug: 'off', status: null });
  await q.add('20261213-202606-a', { when: now() + 1000 });
  advance(2000);
  // skip the 20 s settle wait
  const realSetTimeout = global.setTimeout;
  global.setTimeout = (fn) => realSetTimeout(fn, 0);
  try { await q.tick(); } finally { global.setTimeout = realSetTimeout; }
  assert.equal(calls[0][0], 'printer_power');
  assert.equal(calls[0][1].action, 'on');
  assert.ok(calls.some(c => c[0] === 'send_print'));
});

test('a refused send leaves the item blocked with the reason', async () => {
  const { q } = setup({ sendResult: { sent: false, error: 'Printer is busy' } });
  const it = await q.add('20261213-202606-a');
  await assert.rejects(q.send(it.id, 'c9', 'you'), /busy/);
  assert.equal(q.list()[0].status, 'blocked');
});

test('rejects past and far-future times and unknown jobs', async () => {
  const { q, now } = setup();
  await assert.rejects(q.add('20261213-202606-a', { when: now() - 3600_000 }), /past/);
  await assert.rejects(q.add('20261213-202606-a', { when: now() + 30 * 86400_000 }), /14 days/);
  await assert.rejects(q.add('missing'), /wasn't found/);
});

test('sliceArgs maps the simple form to slice_model arguments', () => {
  const a = sliceArgs('C:/x/part.stl', { process: '0.20mm Standard @BBL A1', filament: 'Bambu PETG HF @BBL A1', plate: 'Cool Plate', supports: true, brim: true, infill: 25 });
  assert.deepEqual(a.filaments, ['Bambu PETG HF @BBL A1']);
  assert.equal(a.plate, 'Cool Plate');
  assert.equal(a.overrides.enable_support, 1);
  assert.equal(a.overrides.brim_type, 'outer_only');
  assert.equal(a.overrides.sparse_infill_density, '25%');
  const p = sliceArgs('C:/x/proj.3mf', { projectSettings: true, process: 'ignored', plate: 'Nope' });
  assert.equal(p.use_project_settings, true);
  assert.equal(p.process, undefined);
  assert.equal(p.plate, undefined);
});
