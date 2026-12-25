// The print queue: sliced jobs the user has said yes to, in order, each started by hand or at a set time.
//
// Every start follows the MCP server's rules: a fresh build-plate camera check (within 15 min), judged by
// the user ticking the box or, for a start while nobody is there, by an AI that has shown it can see
// pictures. Only then send_print with the job's own confirm token.
import crypto from 'node:crypto';
import { jsonStore } from './store.js';

const ACTIVE = new Set(['waiting', 'starting', 'blocked']);
const GIVE_UP_MS = 12 * 3600_000; // a scheduled start still blocked by a running print after this is dropped

export function createQueue({ file, mcp, library, monitor, judgePlate, canJudge = () => true, notify = async () => {}, now = Date.now, log = console, onChange = () => {} }) {
  const store = jsonStore(file, { items: [] });
  let ticking = false;

  const items = () => store.get().items;
  const changed = () => onChange(items());
  const find = id => items().find(i => i.id === id);

  function patch(id, p, logLine) {
    store.update(s => {
      const it = s.items.find(i => i.id === id);
      if (it) {
        Object.assign(it, p);
        if (logLine) (it.log ||= []).push({ at: now(), text: logLine });
        if (it.log?.length > 30) it.log = it.log.slice(-30);
      }
      return s;
    });
    changed();
    return find(id);
  }

  function parseWhen(when) {
    if (when === null || when === undefined || when === '' || when === 'manual') return { mode: 'manual', at: null };
    if (when === 'next') return { mode: 'next', at: null };
    const t = typeof when === 'number' ? when : Date.parse(when);
    if (!Number.isFinite(t)) throw Object.assign(new Error('That start time isn\'t a valid date.'), { status: 400 });
    if (t < now() - 60_000) throw Object.assign(new Error('That start time is in the past.'), { status: 400 });
    if (t > now() + 14 * 86400_000) throw Object.assign(new Error('Schedule at most 14 days ahead.'), { status: 400 });
    return { mode: 'at', at: t };
  }

  function allowed(w) {
    if (w.mode !== 'manual' && !canJudge()) throw Object.assign(new Error('Starting by itself needs an AI that can see pictures, to check the plate. Set one up in Settings and press Test.'), { status: 409 });
    return w;
  }

  async function add(job, { when, note } = {}) {
    const j = await library.read(job);
    if (!j) throw Object.assign(new Error('That sliced job wasn\'t found.'), { status: 404 });
    if (!j.confirmToken) throw Object.assign(new Error('That job has no confirm token; slice it again.'), { status: 400 });
    const w = allowed(parseWhen(when));
    const it = {
      id: crypto.randomBytes(5).toString('hex'), job, name: j.name, time_human: j.time_human, filament_g: j.filament_g,
      added: now(), mode: w.mode, at: w.at, status: 'waiting', note: note ? String(note).slice(0, 200) : '',
      log: [{ at: now(), text: 'Added to the queue.' }],
    };
    store.update(s => { s.items.push(it); return s; });
    changed();
    return it;
  }

  function schedule(id, when) {
    const it = find(id);
    if (!it) return null;
    const w = allowed(parseWhen(when));
    return patch(id, { mode: w.mode, at: w.at, status: 'waiting', reason: null, alerted: false },
      w.mode === 'manual' ? 'Set to start by hand.' : w.mode === 'next' ? 'Set to start when the printer is free.' : `Scheduled for ${new Date(w.at).toLocaleString('en-US')}.`);
  }

  function remove(id) {
    const it = find(id);
    if (!it || it.status === 'starting') return false;
    store.update(s => { s.items = s.items.filter(i => i.id !== id); return s; });
    changed();
    return true;
  }

  function move(id, dir) {
    store.update(s => {
      const i = s.items.findIndex(x => x.id === id);
      const j = i + (dir === 'up' ? -1 : 1);
      if (i >= 0 && j >= 0 && j < s.items.length) [s.items[i], s.items[j]] = [s.items[j], s.items[i]];
      return s;
    });
    changed();
  }

  function clearFinished() {
    store.update(s => { s.items = s.items.filter(i => ACTIVE.has(i.status)); return s; });
    changed();
  }

  function printerBusy(snap) {
    const st = snap.status?.state;
    return st === 'printing' || st === 'paused';
  }

  // Send one queued job. checkId: a build plate check already judged (by the user or by the AI).
  async function send(id, checkId, who) {
    const it = find(id);
    if (!it) throw Object.assign(new Error('Not in the queue any more.'), { status: 404 });
    if (it.status === 'starting') throw Object.assign(new Error('Already starting.'), { status: 409 });
    const j = await library.read(it.job);
    if (!j?.confirmToken) throw Object.assign(new Error('The sliced job is gone or has no confirm token.'), { status: 400 });
    patch(id, { status: 'starting' }, `Sending to the printer (plate checked by ${who}).`);
    try {
      const r = await mcp.call('send_print', { job: it.job, confirm_token: j.confirmToken, plate_check: checkId, start: true }, { timeoutMs: 10 * 60_000 });
      const d = r.data || {};
      if (r.isError || d.sent === false || d.error) {
        const why = d.error || mcp.errorText(r);
        patch(id, { status: 'blocked', reason: why }, `Not sent: ${why}`);
        throw Object.assign(new Error(why), { status: 409 });
      }
      patch(id, { status: 'sent', sentAt: now(), reason: null }, 'Sent. The print is starting.');
      monitor.refresh().catch(() => {});
      return find(id);
    } catch (err) {
      if (find(id)?.status === 'starting') patch(id, { status: 'blocked', reason: err.message }, `Not sent: ${err.message}`);
      throw err;
    }
  }

  async function ensurePower(it) {
    const snap = monitor.snapshot();
    if (snap.plug !== 'off') return true;
    patch(it.id, {}, 'Printer was off: switching it on.');
    const r = await mcp.call('printer_power', { action: 'on', reason: `Scheduled print: ${it.name}` }, { timeoutMs: 6 * 60_000 });
    if (r.isError || r.data?.ok === false) {
      const why = r.data?.refused || r.data?.error || mcp.errorText(r);
      throw new Error(`Couldn't switch the printer on: ${why}`);
    }
    await new Promise(res => setTimeout(res, 20_000)); // let Studio reconnect
    await monitor.refresh();
    return true;
  }

  async function autoStart(it) {
    patch(it.id, { status: 'starting' }, 'Start time reached: checking the build plate.');
    try {
      await ensurePower(it);
      const snap = monitor.snapshot();
      if (printerBusy(snap)) {
        patch(it.id, { status: 'waiting' }, 'Printer is busy; waiting for it to finish.');
        return;
      }
      const verdict = await judgePlate();
      if (!verdict.ok) {
        patch(it.id, { status: 'blocked', reason: verdict.reason }, `Plate check failed: ${verdict.reason}`);
        await notify(`Scheduled print "${it.name}" didn't start: ${verdict.reason}`, verdict.frame);
        return;
      }
      patch(it.id, { status: 'waiting' }, `The AI checked the plate: ${verdict.reason}`);
      await send(it.id, verdict.checkId, 'the AI');
    } catch (err) {
      const cur = find(it.id);
      if (cur && cur.status !== 'blocked') patch(it.id, { status: 'blocked', reason: err.message }, `Couldn't start: ${err.message}`);
      log.error?.('auto start:', err);
      await notify(`Scheduled print "${it.name}" didn't start: ${err.message}`);
    }
  }

  // Runs every 30 s: finished prints, then due scheduled starts (one at a time).
  async function tick() {
    if (ticking) return;
    ticking = true;
    try {
      const snap = monitor.snapshot();
      // Sent items become done once the printer leaves its print.
      for (const it of items().filter(i => i.status === 'sent')) {
        const st = snap.status;
        if (now() - it.sentAt < 10 * 60_000) continue;
        if (st && st.state !== 'printing' && st.state !== 'paused') {
          const failed = /fail|cancel/i.test(st.stage || st.state || '');
          patch(it.id, { status: failed ? 'failed' : 'done', endedAt: now() }, failed ? `Print ended: ${st.stage || st.state}.` : 'Print finished.');
        }
      }
      if (items().some(i => i.status === 'starting' || i.status === 'sent')) return;
      if (printerBusy(snap)) return;
      const due = items().find(i => i.status === 'waiting' && ((i.mode === 'at' && i.at <= now()) || i.mode === 'next'));
      if (!due) return;
      if (due.mode === 'at' && now() - due.at > GIVE_UP_MS) {
        patch(due.id, { status: 'blocked', reason: 'Its start time passed over 12 hours ago.' }, 'Gave up: start time long past.');
        return;
      }
      await autoStart(due);
    } catch (err) {
      log.error?.('queue tick:', err);
    } finally {
      ticking = false;
    }
  }

  let timer = null;
  return {
    list: items,
    add, schedule, remove, move, clearFinished, send, tick,
    start() { timer = setInterval(() => tick(), 30_000); },
    stop() { clearInterval(timer); },
    retry: id => schedule(id, find(id)?.mode === 'at' ? 'next' : (find(id)?.mode || 'manual')),
  };
}
