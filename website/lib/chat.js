// The chat, the on-screen Yes for anything that moves or heats the printer, and the plate check before
// an unattended start. The AI only ever asks: starting a print, cancelling, heating and power wait for a tap.
import crypto from 'node:crypto';
import fs from 'node:fs';
import path from 'node:path';
import { run } from './ai.js';
import { jsonStore } from './store.js';

// Not offered in the chat: these open things on the PC's screen.
const HIDDEN = new Set(['calibrate_camera', 'open_in_studio', 'ask_user_plate_check']);
const MAX_HISTORY = 18 * 1024 * 1024; // pictures add up, and services limit how much one question can carry
const ASK_MS = 10 * 60_000;

// Does this call need a tap first? Returns what the card says, or null.
export function needsYes(tool, input) {
  if (tool === 'send_print') return { kind: input.start === false ? 'upload' : 'print' };
  if (tool === 'stop_print') return input.confirm_code ? { kind: 'cancel' } : null; // the first step only asks for a code
  if (tool === 'set_temperature') return Number(input.celsius) > 0 ? { kind: 'heat' } : null;
  if (tool === 'printer_power') return input.action === 'state' ? null : { kind: 'power' };
  return null;
}

const system = info => `You help the user with their ${info?.model?.name || 'Bambu Lab printer'} through its phone website. They read on a phone: keep answers short and plain, a few sentences or a short list. No tables, no headings.
You only have the printer tools. Follow their rules. In this website:
- Before printing, show the job's summary (time, grams, settings) and ask. When the user agrees, call send_print. The website then shows them a fresh photo of the build plate and a button; only that button starts the print. You don't need check_build_plate or a plate_check for it.
- Cancelling, heating and switching power also show the user a button. If they say no, accept it.
- Never say something was printed, cancelled or heated unless the tool's result says so.
- MakerWorld: search, show options by number, and download only what the user picks.
- The Queue tab can start sliced jobs later. If they want to print later, slice it and say it's ready to add from Jobs.
When you look at a camera picture, say briefly what you see.`;

const JUDGE = `You check one camera photo of a 3D printer before a print starts while nobody is there.
The print may start only if the removable build plate is on the bed and completely empty: no parts, no purge lines, no tools or debris.
If reference photos follow, they show the same bed with the empty plate on, and with the plate missing.
If anything is unclear (dark, blurry, partly hidden), the answer is no.
Answer with one line of JSON and nothing else: {"ok": true or false, "reason": "what you see, under 25 words"}`;

export function createChat({ mcp, library, dataDir, getConfig, getInfo = () => null, onAsk = () => {}, log = console, now = Date.now, askMs = ASK_MS }) {
  const mediaDir = path.join(dataDir, 'chat-media');
  fs.mkdirSync(mediaDir, { recursive: true });
  const store = jsonStore(path.join(dataDir, 'chat.json'), { messages: [] });
  const memory = jsonStore(path.join(dataDir, 'chat-history.json'), { provider: '', model: '', history: [] });
  let current = null; // { abort, events, listeners, done, ask }

  function saveImage(img) {
    const name = `${crypto.randomBytes(8).toString('hex')}.${/jpe?g/.test(img.mime) ? 'jpg' : 'png'}`;
    fs.writeFileSync(path.join(mediaDir, name), Buffer.from(img.base64, 'base64'));
    return name;
  }

  function newChat() {
    if (current && !current.done) current.abort.abort();
    current = null;
    store.set({ messages: [] });
    memory.set({ provider: '', model: '', history: [] });
    for (const f of fs.readdirSync(mediaDir)) if (now() - fs.statSync(path.join(mediaDir, f)).mtimeMs > 86400_000) fs.rmSync(path.join(mediaDir, f), { force: true });
  }

  // ---------------------------------------------------------------- the button

  function ask(run_, card) {
    return new Promise(resolve => {
      const id = crypto.randomBytes(8).toString('hex');
      const finish = yes => { if (run_.ask?.id !== id) return; run_.ask = null; clearTimeout(t); run_.abort.signal.removeEventListener('abort', no); run_.emit({ type: 'asked', id, yes }); resolve(yes); };
      const no = () => finish(false);
      const t = setTimeout(no, askMs);
      run_.abort.signal.addEventListener('abort', no);
      run_.ask = { id, card, finish };
      run_.emit({ type: 'ask', id, card });
      onAsk(card);
    });
  }

  // From the user's tap. plate: their tick that the plate is on and empty (prints only).
  function answer(id, yes, plate) {
    const a = current?.ask;
    if (!a || a.id !== id) throw Object.assign(new Error('That question is no longer open.'), { status: 409 });
    if (yes === true && a.card.kind === 'print' && plate !== true) throw Object.assign(new Error('Tick the box once you\'ve checked the photo.'), { status: 400 });
    a.finish(yes === true);
  }

  const said = text => ({ texts: [text], images: [], isError: true });

  async function callTool(r, name, input) {
    if (r.abort.signal.aborted) return said('Stopped by the user.');
    r.emit({ type: 'tool', name });
    if (HIDDEN.has(name) || !r.tools.some(t => t.name === name)) return said('That tool is not available on the website.');
    let args = input;
    const need = needsYes(name, input);
    if (need) {
      const card = { ...need, input };
      if (name === 'send_print') {
        const job = await library.read(path.basename(String(input.job || '')));
        if (!job) return said('That sliced job was not found. Use the job folder\'s name.');
        Object.assign(card, { job: job.job, name: job.name, time: job.time_human, grams: job.filament_g });
        if (need.kind === 'print') {
          // The website's own fresh photo: the user judges it, so the AI's word isn't needed.
          const p = await mcp.call('check_build_plate', {}, { timeoutMs: 180_000 });
          if (p.isError || !p.data?.check_id || !p.images.length) return said(`No photo of the build plate, so nothing was sent: ${mcp.errorText(p)}`);
          card.picture = saveImage(p.images[0]);
          args = { ...input, job: job.job, plate_check: p.data.check_id };
        } else args = { ...input, job: job.job };
      }
      if (!(await ask(r, card))) return said(r.abort.signal.aborted ? 'Stopped by the user.' : 'The user did not agree, so nothing was done.');
    }
    try {
      const res = await mcp.call(name, args, { timeoutMs: ['slice_model', 'send_print'].includes(name) ? 20 * 60_000 : 6 * 60_000 });
      for (const img of res.images) r.emit({ type: 'image', file: saveImage(img) });
      return res;
    } catch (err) { return said(err.message); }
  }

  // ---------------------------------------------------------------- one answer

  async function send(text, display) {
    if (current && !current.done) throw Object.assign(new Error('Still answering the last message.'), { status: 409 });
    const r = { abort: new AbortController(), events: [], listeners: new Set(), done: false, ask: null, tools: [] };
    r.emit = ev => { r.events.push(ev); for (const l of r.listeners) l(ev); };
    current = r;
    let cfg;
    try { cfg = await getConfig(); } catch (err) { r.done = true; throw Object.assign(err, { status: 409 }); }
    if (!cfg) { r.done = true; throw Object.assign(new Error('Choose an AI in Settings first.'), { status: 409 }); }
    const prompt = String(text).slice(0, 4000);
    store.update(s => { s.messages.push({ role: 'user', text: String(display || prompt).slice(0, 4000), at: now() }, { role: 'assistant', text: '', images: [], tools: [], at: now(), pending: true }); s.messages = s.messages.slice(-200); return s; });
    const save = fn => { if (current === r) store.update(s => { const m = s.messages.at(-1); if (m?.role === 'assistant') fn(m); return s; }); };

    (async () => {
      let shown = '', lastSave = 0;
      try {
        r.tools = (await mcp.tools()).filter(t => !HIDDEN.has(t.name));
        const mem = memory.get();
        // Another AI can't read the last one's messages, so it starts from what was said.
        let history = mem.provider === cfg.provider && mem.model === cfg.model ? structuredClone(mem.history) : transcript(store.get().messages.slice(0, -2));
        if (JSON.stringify(history).length > MAX_HISTORY) throw new Error('This chat has become too long. Start a new one.');
        const before = history.length;
        history.push({ role: 'user', content: prompt });
        await run(cfg, {
          system: system(getInfo()), tools: r.tools, history, signal: r.abort.signal,
          callTool: (n, i) => callTool(r, n, i),
          onEvent: ev => {
            if (ev.type === 'turn') { if (shown && !shown.endsWith('\n\n')) { shown += '\n\n'; r.emit({ type: 'text', text: '\n\n' }); } return; }
            if (ev.type === 'text') { shown += ev.text; if (now() - lastSave > 1500) { lastSave = now(); save(m => { m.text = shown; }); } }
            r.emit(ev);
          },
        }).finally(() => {
          // Keep only complete exchanges, or the next question would be refused.
          if (history.at(-1)?.role !== 'assistant' || pendingCalls(history.at(-1))) history = history.slice(0, before);
          if (current === r) memory.set({ provider: cfg.provider, model: cfg.model, history });
        });
      } catch (err) {
        const msg = r.abort.signal.aborted ? 'Stopped.' : err.message;
        if (!r.abort.signal.aborted) log.error?.('chat:', err.message);
        save(m => { m.error = msg; });
        r.emit({ type: 'error', error: msg });
      } finally {
        save(m => {
          m.text = shown.trim();
          m.tools = r.events.filter(e => e.type === 'tool').map(e => e.name);
          m.images = r.events.filter(e => e.type === 'image').map(e => e.file);
          delete m.pending;
        });
        r.done = true;
        r.emit({ type: 'done' });
        r.listeners.clear();
      }
    })();
  }

  function subscribe(listener) {
    const r = current;
    if (!r) return null;
    const answered = new Set(r.events.filter(e => e.type === 'asked').map(e => e.id));
    for (const ev of r.events) if (!(ev.type === 'ask' && answered.has(ev.id))) listener(ev);
    if (r.done) return () => {};
    r.listeners.add(listener);
    return () => r.listeners.delete(listener);
  }

  // ---------------------------------------------------------------- the plate, when nobody is there

  async function judgePlate({ timeoutMs = 4 * 60_000 } = {}) {
    let frame = null, checkId = null;
    try {
      const cfg = await getConfig();
      if (!cfg?.vision) return { ok: false, reason: 'No AI that can see pictures is set up, so nobody could check the plate.' };
      const p = await mcp.call('check_build_plate', {}, { timeoutMs: 180_000 });
      if (p.isError || !p.data?.check_id || !p.images.length) return { ok: false, reason: `No photo of the build plate: ${mcp.errorText(p)}` };
      checkId = p.data.check_id;
      frame = saveImage(p.images[0]);
      const text = await look(cfg, JUDGE, p.images, AbortSignal.timeout(timeoutMs));
      let v = null;
      try { v = JSON.parse(text.match(/\{[\s\S]*\}/)?.[0]); } catch { /* no clear answer */ }
      if (typeof v?.ok !== 'boolean') return { ok: false, reason: 'The AI gave no clear answer about the plate.', frame, checkId };
      return { ok: v.ok, reason: String(v.reason || (v.ok ? 'Plate on and empty.' : 'Plate not ready.')).slice(0, 300), frame, checkId };
    } catch (err) {
      return { ok: false, reason: `The plate check failed: ${err.name === 'TimeoutError' ? 'it took too long' : err.message}`, frame, checkId };
    }
  }

  return {
    chatState: () => ({ messages: store.get().messages, running: !!(current && !current.done), ask: current?.ask ? { id: current.ask.id, card: current.ask.card } : null }),
    newChat, send, subscribe, answer, judgePlate,
    stop() { if (current && !current.done) current.abort.abort(); },
    mediaFile: name => (/^[a-f0-9]{16}\.(png|jpg)$/.test(name) ? path.join(mediaDir, name) : null),
    saveImage,
  };
}

// One question about some pictures, without tools.
export async function look(cfg, question, images, signal) {
  const content = cfg.provider === 'anthropic'
    ? [...images.map(i => ({ type: 'image', source: { type: 'base64', media_type: i.mime, data: i.base64 } })), { type: 'text', text: question }]
    : [...images.map(i => ({ type: 'image_url', image_url: { url: `data:${i.mime};base64,${i.base64}` } })), { type: 'text', text: question }];
  return run(cfg, { system: 'Answer exactly as asked.', history: [{ role: 'user', content }], signal, maxTurns: 1 });
}

const pendingCalls = m => !!m.tool_calls?.length || (Array.isArray(m.content) && m.content.some(b => b.type === 'tool_use'));

function transcript(messages) {
  const out = [];
  for (const m of messages) if (m.text) out.push({ role: m.role, content: m.text });
  while (out.length && out[0].role !== 'user') out.shift();
  return out.slice(-20);
}
