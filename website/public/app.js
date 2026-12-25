// The website: Printer, Queue, Jobs, Chat and Settings.
'use strict';

const $ = id => document.getElementById(id);
const S = { status: null, queue: [], slicing: [], settings: null, presets: null, jobs: [], jobsLimit: 20, chat: [], chatRunning: false, printer: null, alerts: [], ask: null };
const model = () => S.printer?.model;

// ---------------------------------------------------------------- helpers

function el(tag, attrs = {}, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v == null || v === false) continue;
    if (k === 'class') e.className = v;
    else if (k === 'text') e.textContent = v;
    else if (k.startsWith('on')) e.addEventListener(k.slice(2), v);
    else e.setAttribute(k, v === true ? '' : v);
  }
  for (const k of kids.flat()) if (k != null && k !== false) e.append(k.nodeType ? k : document.createTextNode(String(k)));
  return e;
}

async function api(path, opts = {}) {
  const init = { method: opts.method || 'GET', headers: {} };
  if (opts.body !== undefined) { init.headers['Content-Type'] = 'application/json'; init.body = JSON.stringify(opts.body); }
  let res;
  try { res = await fetch(path, init); } catch { throw new Error('No connection to the server.'); }
  if (res.status === 401) { location.replace('/login'); throw new Error('Signed out.'); }
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw Object.assign(new Error(data.error || `Request failed (${res.status}).`), { data });
  return data;
}

let toastTimer;
function toast(text, error = false) {
  const t = $('toast');
  t.textContent = text;
  t.className = error ? 'toast toast--error' : 'toast';
  t.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { t.hidden = true; }, error ? 6000 : 3500);
}

async function busy(btn, fn) {
  if (btn) btn.classList.add('is-busy');
  try { return await fn(); } catch (err) { toast(err.message, true); return null; } finally { if (btn) btn.classList.remove('is-busy'); }
}

const fmtTemp = v => (v == null || v === '' ? '–' : `${Math.round(Number(v))}°`);
function ago(t) {
  if (!t) return '';
  const s = Math.max(0, Math.round((Date.now() - t) / 1000));
  if (s < 10) return 'just now';
  if (s < 60) return `${s} s ago`;
  const m = Math.round(s / 60);
  return m < 60 ? `${m} min ago` : `${Math.round(m / 60)} h ago`;
}
function when(t) {
  const d = new Date(t);
  const today = new Date();
  const tomorrow = new Date(Date.now() + 86400000);
  const time = d.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });
  if (d.toDateString() === today.toDateString()) return `today ${time}`;
  if (d.toDateString() === tomorrow.toDateString()) return `tomorrow ${time}`;
  return `${d.toLocaleDateString([], { weekday: 'short', month: 'short', day: 'numeric' })} ${time}`;
}
const grams = g => (g == null ? '' : `${Math.round(g)} g`);
const plural = (n, w) => `${n} ${w}${n === 1 ? '' : 's'}`;

// ---------------------------------------------------------------- dialog

function dialog({ title, body = [], actions = [], wide = false }) {
  const d = $('dlg');
  $('dlg-title').textContent = title;
  const b = $('dlg-body');
  b.replaceChildren(...body);
  $('dlg-error').hidden = true;
  const row = $('dlg-actions');
  row.replaceChildren();
  return new Promise(resolve => {
    for (const a of actions) {
      const btn = el('button', { type: 'button', class: `btn ${a.primary ? 'btn--primary' : ''} ${a.danger ? 'btn--danger' : ''}`, text: a.label });
      btn.addEventListener('click', async () => {
        if (!a.run) { d.close(); return resolve(a.value); }
        btn.classList.add('is-busy');
        try {
          const r = await a.run();
          if (r !== false) { d.close(); resolve(r ?? a.value); }
        } catch (err) {
          $('dlg-error').textContent = err.message;
          $('dlg-error').hidden = false;
        } finally { btn.classList.remove('is-busy'); }
      });
      row.append(btn);
    }
    d.classList.toggle('sheet--wide', wide);
    d.onclose = () => resolve(undefined);
    d.showModal();
  });
}

function showImage(src, title = 'Picture') {
  dialog({ title, body: [el('img', { src, alt: title, class: 'full-img' })], actions: [{ label: 'Close' }] });
}

// ---------------------------------------------------------------- views

const VIEWS = ['printer', 'queue', 'jobs', 'chat', 'settings'];
function route() {
  const v = VIEWS.includes(location.hash.slice(1)) ? location.hash.slice(1) : 'printer';
  for (const name of VIEWS) $(`view-${name}`).hidden = name !== v;
  document.querySelectorAll('.tab').forEach(t => { if (t.dataset.view === v) t.setAttribute('aria-current', 'page'); else t.removeAttribute('aria-current'); });
  document.querySelector('.foot').hidden = v === 'chat';
  document.body.classList.toggle('chat-mode', v === 'chat');
  if (v === 'jobs') { loadJobs(); loadPresets(); }
  if (v === 'settings') loadPresets();
  if (v === 'chat') { renderChat(); scrollChat(); }
  window.scrollTo(0, 0);
}
window.addEventListener('hashchange', route);

// ---------------------------------------------------------------- printer

function renderStatus() {
  const snap = S.status;
  if (!snap) return;
  const st = snap.status;
  const pill = $('state-pill');
  let state, label, job, note = '';
  $('panel-power').hidden = snap.plug === 'none';
  if (snap.plug === 'off') { state = 'off'; label = 'Off'; job = 'Printer is switched off'; note = 'It\'s off at the smart plug. Turn it on to print or check the camera.'; }
  else if (!st) { state = snap.error ? 'error' : 'idle'; label = snap.error ? 'No signal' : 'Checking'; job = snap.error ? 'Can\'t read the printer' : 'Checking the printer…'; note = snap.error || ''; }
  else {
    state = st.state === 'printing' ? 'printing' : st.state === 'paused' ? 'paused' : 'idle';
    label = st.state === 'printing' ? (st.stage && st.stage !== 'Printing' ? st.stage : 'Printing') : st.state === 'paused' ? 'Paused' : (st.stage || 'Idle');
    job = st.job || (state === 'idle' ? 'Ready to print' : 'Printing');
    if (st.hold) note = `Held: ${st.hold.reason || 'paused with the bed kept warm'}.`;
  }
  pill.className = `pill pill--${state}`;
  pill.textContent = label.charAt(0).toUpperCase() + label.slice(1);
  $('hero-job').textContent = job;
  $('updated').textContent = snap.checking ? 'Updating…' : snap.updatedAt ? `Updated ${ago(snap.updatedAt)}` : '';

  const active = st && (st.state === 'printing' || st.state === 'paused');
  $('hero-bar').hidden = !active;
  $('hero-stats').hidden = !active;
  if (active) {
    const pct = Math.max(0, Math.min(100, Number(st.percent) || 0));
    $('hero-fill').style.transform = `scaleX(${pct / 100})`;
    $('s-pct').textContent = `${pct}%`;
    $('s-layer').textContent = st.layer != null ? `${st.layer}/${st.total_layers ?? '?'}` : '–';
    $('s-left').textContent = st.remaining || '–';
    $('s-finish').textContent = (st.finish_time || '').replace(/^Estimated finish( time)?:?\s*/i, '') || '–';
  }
  $('hero-note').hidden = !note;
  $('hero-note').textContent = note;
  $('print-controls').hidden = !active;
  $('btn-pause').hidden = st?.state !== 'printing';
  $('btn-resume').hidden = st?.state !== 'paused';
  $('power-row').hidden = snap.plug !== 'off';

  const noz = st?.nozzles?.length ? st.nozzles.map((x, k) => [`Nozzle ${k + 1}`, x.now, x.target, k + 1]) : [['Nozzle', st?.nozzle, st?.nozzle_target, null]];
  $('temps').replaceChildren(...[...noz.map(x => ['nozzle', ...x]), ['bed', 'Bed', st?.bed, st?.bed_target, null]].map(([heater, name, now, target, k]) =>
    el('button', { type: 'button', class: `temp ${target && Math.abs((now || 0) - target) > 3 ? 'temp--heating' : ''}`, onclick: () => setTemp(heater, k, target) },
      el('span', { class: 'temp-label', text: name }), el('span', { class: 'temp-now', text: fmtTemp(now) }), el('span', { class: 'temp-target', text: target ? `target ${fmtTemp(target)}` : 'off' }))));
  $('temps').hidden = $('temps-hint').hidden = !!st?.temps_note;

  const alerts = [];
  for (const m of st?.messages || []) alerts.push(el('li', { class: 'alert alert--danger' }, el('strong', { text: m.title }), (m.texts || []).join(' ')));
  if (st?.temps_note) alerts.push(el('li', { class: 'alert' }, st.temps_note));
  for (const a of S.alerts) alerts.push(el('li', { class: 'alert' }, el('strong', { text: when(a.at) }), a.text));
  $('alerts-clear').hidden = !S.alerts.length;
  for (const a of (st?.auto_actions || []).slice(-3)) alerts.push(el('li', { class: 'alert' }, el('strong', { text: 'Fixed by the bed guard' }), `${a.event || a.kind || 'Action'}${a.time ? ` at ${new Date(a.time).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' })}` : ''}${a.reason ? `: ${a.reason}` : ''}`));
  $('alerts').replaceChildren(...alerts);

  $('plug-state').textContent = `Smart plug: ${snap.plug === 'on' ? 'on' : snap.plug === 'off' ? 'off' : 'unknown'}`;
}

setInterval(() => { if (S.status && !$('view-printer').hidden) $('updated').textContent = S.status.checking ? 'Updating…' : S.status.updatedAt ? `Updated ${ago(S.status.updatedAt)}` : ''; }, 10_000);

$('refresh').addEventListener('click', e => busy(e.currentTarget, async () => { await api('/api/refresh', { method: 'POST' }); toast('Checking the printer…'); }));

async function loadCamera(fresh) {
  const btn = $('cam-refresh');
  btn.classList.add('is-busy');
  btn.textContent = 'Taking picture…';
  try {
    const res = await fetch(`/api/camera${fresh ? '?fresh=1' : ''}`);
    if (!res.ok) throw new Error((await res.json().catch(() => ({}))).error || 'No camera picture.');
    const at = Number(res.headers.get('X-Frame-Time')) || Date.now();
    const url = URL.createObjectURL(await res.blob());
    const img = $('cam-img');
    if (img.src.startsWith('blob:')) URL.revokeObjectURL(img.src);
    img.src = url;
    img.hidden = false;
    $('cam-empty').hidden = true;
    $('cam-time').textContent = `Taken ${new Date(at).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' })}`;
  } catch (err) {
    toast(err.message, true);
  } finally {
    btn.classList.remove('is-busy');
    btn.textContent = 'Take picture';
  }
}
$('cam-refresh').addEventListener('click', () => loadCamera(true));
$('cam-frame').addEventListener('click', () => { const img = $('cam-img'); if (!img.hidden) showImage(img.src, 'Camera'); else loadCamera(true); });

async function control(body, btn, okText) {
  return busy(btn, async () => { await api('/api/control', { method: 'POST', body }); if (okText) toast(okText); });
}

$('btn-pause').addEventListener('click', async e => {
  const ok = await dialog({
    title: 'Pause the print?',
    body: [el('p', { text: 'The printer pauses and keeps the bed hot so the part stays stuck. You can resume it here.' })],
    actions: [{ label: 'Keep printing' }, { label: 'Pause', primary: true, value: true }],
  });
  if (ok) control({ action: 'pause' }, e.target, 'Paused.');
});
$('btn-resume').addEventListener('click', e => control({ action: 'resume' }, e.target, 'Resuming.'));
$('btn-cancel').addEventListener('click', e => busy(e.target, async () => {
  const r = await api('/api/cancel', { method: 'POST', body: {} });
  const d = r.data || {};
  const what = d.job || d.would_cancel?.job || S.status?.status?.job || 'the current print';
  const layer = d.layer ?? d.would_cancel?.layer;
  const keep = el('input', { type: 'checkbox', checked: true });
  await dialog({
    title: 'Cancel this print?',
    body: [
      el('p', {}, 'This stops ', el('b', { text: what }), layer != null ? ` at layer ${layer}${d.total_layers ? ` of ${d.total_layers}` : ''}` : '', '.'),
      el('p', { class: 'warn-text', text: 'A cancelled print can\'t be resumed. This can\'t be undone.' }),
      el('label', { class: 'check' }, keep, 'Keep the bed hot so the part stays stuck'),
    ],
    actions: [
      { label: 'Keep printing' },
      { label: 'Cancel print', danger: true, run: async () => { await api('/api/cancel', { method: 'POST', body: { code: r.code, keepBedHot: keep.checked } }); toast('Print cancelled.'); } },
    ],
  });
}));
$('btn-power-on').addEventListener('click', e => power('on', e.currentTarget));

async function power(action, btn) {
  if (action !== 'on') {
    const ok = await dialog({
      title: action === 'off' ? 'Switch the printer off?' : 'Restart the printer?',
      body: [el('p', { text: action === 'off' ? 'The smart plug cuts power once the nozzle is below 50 °C. Refused while a print runs or is paused.' : 'Power off for 15 seconds, then on again. Clears some errors. Refused while a print runs or is paused.' })],
      actions: [{ label: 'Not now' }, { label: action === 'off' ? 'Switch off' : 'Restart', primary: true, value: true }],
    });
    if (!ok) return;
  }
  toast(action === 'on' ? 'Switching on… this takes up to 4 minutes.' : action === 'off' ? 'Switching off once the nozzle is cool…' : 'Restarting…');
  await control({ action: 'power', power: action }, btn, action === 'on' ? 'Printer is on.' : action === 'off' ? 'Printer is off.' : 'Printer restarted.');
}
document.querySelectorAll('[data-power]').forEach(b => b.addEventListener('click', () => power(b.dataset.power, b)));

function setTemp(heater, nozzle, target) {
  const max = (heater === 'bed' ? model()?.bed_max : model()?.nozzle_max) || 0;
  if (!max) return toast('Finish Setup and calibration on the PC first.', true);
  const input = el('input', { type: 'number', inputmode: 'numeric', min: 0, max, step: 5, value: Math.round(target || 0) });
  const picks = (heater === 'bed' ? [0, 55, 65, 70, 100] : [0, 200, 220, 250, 280]).filter(x => x <= max);
  const row = el('div', { class: 'btn-row' }, picks.map(p => el('button', { type: 'button', class: 'btn btn--small', text: p ? `${p}°` : 'Off', onclick: () => { input.value = p; } })));
  dialog({
    title: `${heater === 'bed' ? 'Bed' : nozzle ? `Nozzle ${nozzle}` : 'Nozzle'} temperature`,
    body: [el('div', { class: 'unit' }, input, el('span', { text: '°C' })), row, el('p', { class: 'hint', text: `0 turns it off. Up to ${max} °C.` })],
    actions: [{ label: 'Close' }, { label: 'Set', primary: true, run: async () => { await api('/api/control', { method: 'POST', body: { action: 'temp', heater, nozzle, celsius: Number(input.value) } }); toast('Temperature set.'); } }],
  });
}
document.querySelectorAll('[data-preheat]').forEach(b => b.addEventListener('click', () => busy(b, async () => {
  const bed = Number(b.dataset.preheat);
  await api('/api/control', { method: 'POST', body: { action: 'temp', heater: 'bed', celsius: bed } });
  if (!bed) for (let n = 1; n <= (model()?.nozzles || 1); n++) await api('/api/control', { method: 'POST', body: { action: 'temp', heater: 'nozzle', nozzle: n, celsius: 0 } });
  toast(bed ? `Heating the bed to ${bed} °C.` : 'Heaters off.');
})));

$('alerts-clear').addEventListener('click', e => busy(e.target, () => api('/api/alerts/clear', { method: 'POST' })));

// ---------------------------------------------------------------- queue

const Q_LABEL = { waiting: 'Waiting', starting: 'Starting', blocked: 'Needs you', sent: 'Printing', done: 'Done', failed: 'Failed' };

function scheduleText(it) {
  if (it.status === 'sent') return `Sent ${when(it.sentAt)}`;
  if (it.status === 'done') return `Finished${it.endedAt ? ` ${when(it.endedAt)}` : ''}`;
  if (it.mode === 'at') return `Starts ${when(it.at)}`;
  if (it.mode === 'next') return 'Starts when the printer is free';
  return 'Start it by hand';
}

function renderQueue() {
  const list = $('queue-list');
  const items = S.queue;
  $('queue-empty').hidden = items.length > 0;
  $('queue-clear').hidden = !items.some(i => ['done', 'failed', 'sent'].includes(i.status));
  const active = items.filter(i => ['waiting', 'starting', 'blocked'].includes(i.status)).length;
  $('queue-badge').hidden = !active;
  $('queue-badge').textContent = active;
  list.replaceChildren(...items.map((it, idx) => {
    const open = ['waiting', 'blocked'].includes(it.status);
    const actions = el('div', { class: 'btn-row' },
      open && el('button', { type: 'button', class: 'btn btn--small btn--primary', text: 'Start now', onclick: e => startNow(it, e.target) }),
      open && el('button', { type: 'button', class: 'btn btn--small', text: 'Schedule', onclick: () => scheduleDialog(it.job, it) }),
      open && idx > 0 && el('button', { type: 'button', class: 'btn btn--small', 'aria-label': 'Move up', text: '↑', onclick: () => api(`/api/queue/${it.id}/move`, { method: 'POST', body: { dir: 'up' } }).catch(e => toast(e.message, true)) }),
      it.status !== 'starting' && el('button', { type: 'button', class: 'btn btn--small btn--danger', text: 'Remove', onclick: async () => {
        if (open && !(await dialog({ title: 'Remove from the queue?', body: [el('p', { text: `“${it.name}” won't print. The sliced job stays in Jobs.` })], actions: [{ label: 'Keep it' }, { label: 'Remove', danger: true, value: true }] }))) return;
        api(`/api/queue/${it.id}`, { method: 'DELETE' }).catch(e => toast(e.message, true));
      } }),
    );
    return el('li', { class: 'card' },
      el('img', { class: 'thumb', src: `/jobs/${encodeURIComponent(it.job)}/preview.png`, alt: '', loading: 'lazy' }),
      el('div', { class: 'card-body' },
        el('div', { class: 'card-head' }, el('h3', { class: 'card-title', text: it.name }), el('span', { class: `pill pill--${it.status}` }, it.status === 'starting' ? el('span', { class: 'sr-only', text: '' }) : null, Q_LABEL[it.status] || it.status)),
        el('p', { class: 'card-meta' }, [it.time_human, grams(it.filament_g)].filter(Boolean).join(' · ')),
        el('p', { class: 'card-meta' }, el('b', { text: scheduleText(it) })),
        it.reason && it.status === 'blocked' && el('p', { class: 'reason', text: it.reason }),
      ),
      actions,
      it.log?.length > 0 && el('details', { class: 'card-log' }, el('summary', { text: 'History' }),
        el('ol', {}, it.log.slice().reverse().map(l => el('li', {}, el('time', { text: new Date(l.at).toLocaleString([], { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' }) }), ' ', l.text)))),
    );
  }));
}

$('queue-clear').addEventListener('click', e => busy(e.target, () => api('/api/queue/clear', { method: 'POST' })));

function localInput(t) {
  const d = new Date(t - new Date(t).getTimezoneOffset() * 60000);
  return d.toISOString().slice(0, 16);
}

// Add a job to the queue (item undefined) or change an item's schedule.
async function scheduleDialog(job, item) {
  const name = 'when-' + Math.random().toString(36).slice(2);
  const opt = (value, title, sub, checked) => el('label', { class: 'radio' }, el('input', { type: 'radio', name, value, checked }), el('span', {}, el('b', { text: title }), el('small', { text: sub })));
  const mode = item?.mode || 'manual';
  const at = el('input', { type: 'datetime-local', value: localInput(item?.at || Date.now() + 3600_000), min: localInput(Date.now()) });
  const body = [
    opt('manual', 'I\'ll start it', 'Tap Start now when you\'re at the printer.', mode === 'manual'),
    opt('next', 'When the printer is free', 'Starts as soon as nothing is printing and the plate is clear.', mode === 'next'),
    opt('at', 'At a set time', 'Turns the printer on if needed.', mode === 'at'),
    at,
    el('p', { class: 'hint', text: 'Automatic starts take a camera photo first and your AI checks that the plate is on and empty. If it isn\'t, nothing prints and Printer shows why.' }),
  ];
  const pick = () => body.slice(0, 3).map(l => l.querySelector('input')).find(i => i.checked)?.value || 'manual';
  const value = () => { const m = pick(); return m === 'at' ? new Date(at.value).toISOString() : m; };
  at.addEventListener('focus', () => { body[2].querySelector('input').checked = true; });
  return dialog({
    title: item ? 'Change start' : 'Add to queue',
    body,
    actions: [{ label: 'Cancel' }, {
      label: item ? 'Save' : 'Add to queue', primary: true, run: async () => {
        if (pick() === 'at' && !at.value) throw new Error('Pick a date and time.');
        if (item) await api(`/api/queue/${item.id}`, { method: 'PATCH', body: { when: value() } });
        else await api('/api/queue', { method: 'POST', body: { job, when: value() } });
        toast(item ? 'Saved.' : 'Added to the queue.');
        if (!item) location.hash = '#queue';
      },
    }],
  });
}

async function startNow(it, btn) {
  if (S.status?.plug === 'off') {
    const on = await dialog({ title: 'The printer is off', body: [el('p', { text: 'Switch it on first? It takes up to 4 minutes before it can print.' })], actions: [{ label: 'Not now' }, { label: 'Turn on', primary: true, value: true }] });
    if (on) power('on');
    return;
  }
  const r = await busy(btn, () => { toast('Taking a picture of the build plate…'); return api('/api/plate-check', { method: 'POST' }); });
  if (!r) return;
  const ok = el('input', { type: 'checkbox' });
  await dialog({
    title: 'Is the plate ready?',
    body: [
      el('img', { src: `/media/${r.image}`, alt: 'Camera picture of the build plate' }),
      el('p', {}, 'Check that the ', el('b', { text: 'build plate is on' }), ' (not the bare heatbed) and ', el('b', { text: 'completely empty' }), '.'),
      r.references?.length > 0 && el('details', { class: 'card-log' }, el('summary', { text: 'Your photos: empty plate, and plate missing' }), r.references.map(f => el('img', { src: `/media/${f}`, alt: 'Reference photo from setup' }))),
      el('label', { class: 'check' }, ok, 'The plate is on and empty'),
      el('p', { class: 'hint', text: `This prints “${it.name}” (${[it.time_human, grams(it.filament_g)].filter(Boolean).join(', ')}).` }),
    ].filter(Boolean),
    actions: [{ label: 'Not now' }, {
      label: 'Start print', primary: true, run: async () => {
        if (!ok.checked) throw new Error('Tick the box once you\'ve checked the photo.');
        await api(`/api/queue/${it.id}/start`, { method: 'POST', body: { checkId: r.checkId, confirmed: true } });
        toast('Sent. The print is starting.');
        location.hash = '#printer';
      },
    }],
  });
}

// ---------------------------------------------------------------- jobs

async function loadJobs() {
  try {
    const r = await api(`/api/jobs?limit=${S.jobsLimit}`);
    S.jobs = r.jobs;
    renderJobs();
  } catch (err) { toast(err.message, true); }
}

function renderJobs() {
  $('jobs-empty').hidden = S.jobs.length > 0;
  $('jobs-more').hidden = S.jobs.length < S.jobsLimit;
  const queued = new Set(S.queue.filter(i => ['waiting', 'starting', 'blocked'].includes(i.status)).map(i => i.job));
  $('jobs-list').replaceChildren(...S.jobs.map(j => {
    const set = j.settings || {};
    const how = set.project_settings ? 'Project settings' : [tidyPreset(set.process || ''), tidyPreset((set.filaments || [])[0] || '')].filter(Boolean).join(', ');
    return el('li', { class: 'card' },
      j.hasPreview ? el('button', { type: 'button', class: 'cam-frame thumb', 'aria-label': `Preview of ${j.name}`, onclick: () => showImage(`/jobs/${encodeURIComponent(j.job)}/preview.png`, j.name) }, el('img', { src: `/jobs/${encodeURIComponent(j.job)}/preview.png`, alt: '', loading: 'lazy' })) : el('div', { class: 'thumb' }),
      el('div', { class: 'card-body' },
        el('h3', { class: 'card-title', text: j.name }),
        el('p', { class: 'card-meta' }, [j.time_human, grams(j.filament_g), j.layers && plural(j.layers, 'layer'), j.max_z && `${Math.round(j.max_z)} mm tall`].filter(Boolean).join(' · ')),
        el('p', { class: 'card-meta' }, [how, set.plate].filter(Boolean).join(' · '), j.created ? ` · sliced ${when(j.created)}` : ''),
        j.makerworld && el('p', { class: 'card-meta', text: S.printer?.collection ? `MakerWorld: added to “${S.printer.collection}” when it finishes.` : 'From MakerWorld.' }),
        ...(j.warnings || []).slice(0, 2).map(w => el('p', { class: 'card-warn', text: typeof w === 'string' ? w : JSON.stringify(w) })),
      ),
      el('div', { class: 'btn-row' },
        queued.has(j.job)
          ? el('a', { class: 'btn btn--small', href: '#queue', text: 'In the queue' })
          : el('button', { type: 'button', class: 'btn btn--small btn--primary', text: 'Add to queue', disabled: !j.ready, onclick: () => scheduleDialog(j.job) }),
      ),
    );
  }));
}
$('jobs-more').addEventListener('click', () => { S.jobsLimit += 20; loadJobs(); });

async function loadPresets() {
  if (S.presets) return;
  try {
    S.presets = await api('/api/presets');
    fillSelects();
  } catch (err) { toast(`Couldn't load presets: ${err.message}`, true); }
}

function fill(sel, list, value, tidy = x => x) {
  sel.replaceChildren(...list.map(v => el('option', { value: v, text: tidy(v), selected: v === value })));
}
const tidyPreset = v => v.replace(/ @BBL .*$/, '');
function fillSelects() {
  const p = S.presets;
  const d = S.settings?.defaults || {};
  if (!p) return;
  for (const [a, b] of [['o-process', 'd-process'], ['o-filament', 'd-filament'], ['o-plate', 'd-plate']]) {
    const key = a.slice(2);
    const list = key === 'plate' ? p.plates : p[key];
    fill($(a), list, d[key], tidyPreset);
    fill($(b), list, d[key], tidyPreset);
  }
  $('o-supports').checked = !!d.supports;
  $('o-brim').checked = !!d.brim;
}

$('model-file').addEventListener('change', () => {
  const f = $('model-file').files[0];
  $('drop').classList.toggle('drop--chosen', !!f);
  $('model-name').textContent = f ? f.name : 'Choose a model';
  $('model-info').textContent = f ? `${(f.size / 1048576).toFixed(1)} MB` : 'STL, 3MF, OBJ or STEP, up to 100 MB. Slicing never starts a print.';
  const is3mf = !!f && /\.3mf$/i.test(f.name);
  $('f-project').hidden = !is3mf;
  syncProject();
});
function syncProject() {
  const on = !$('f-project').hidden && $('o-project').checked;
  document.querySelectorAll('[data-hide-project]').forEach(x => { x.hidden = on; });
}
$('o-project').addEventListener('change', syncProject);

$('slice-form').addEventListener('submit', e => {
  e.preventDefault();
  const f = $('model-file').files[0];
  const err = $('slice-error');
  err.hidden = true;
  if (!f) { err.textContent = 'Choose a model file first.'; err.hidden = false; return; }
  if (f.size > 100 * 1048576) { err.textContent = 'That file is over 100 MB.'; err.hidden = false; return; }
  const opts = {
    projectSettings: !$('f-project').hidden && $('o-project').checked,
    process: $('o-process').value, filament: $('o-filament').value, plate: $('o-plate').value,
    supports: $('o-supports').checked, brim: $('o-brim').checked, orient: $('o-asis').checked ? 'as_is' : 'auto',
    infill: $('o-infill').value === '' ? undefined : Number($('o-infill').value),
    notes: $('o-notes').value.trim() || undefined,
  };
  const xhr = new XMLHttpRequest();
  xhr.open('POST', `/api/upload?name=${encodeURIComponent(f.name)}&opts=${encodeURIComponent(JSON.stringify(opts))}`);
  $('upload-progress').hidden = false;
  $('slice-go').disabled = true;
  xhr.upload.onprogress = ev => {
    if (!ev.lengthComputable) return;
    $('upload-fill').style.transform = `scaleX(${ev.loaded / ev.total})`;
    $('upload-text').textContent = `Uploading ${Math.round((ev.loaded / ev.total) * 100)}%`;
  };
  xhr.onloadend = () => {
    $('upload-progress').hidden = true;
    $('slice-go').disabled = false;
    $('upload-fill').style.transform = 'scaleX(0)';
    let data = {};
    try { data = JSON.parse(xhr.responseText); } catch { /* empty */ }
    if (xhr.status >= 200 && xhr.status < 300) {
      toast(data.chat ? 'Uploaded. Your AI is slicing it in a new chat…' : 'Uploaded. Slicing in Bambu Studio…');
      $('slice-form').reset();
      $('model-file').dispatchEvent(new Event('change'));
      fillSelects();
      if (data.chat) { S.chat = []; S.chatRunning = true; location.hash = '#chat'; loadChat(); }
    } else {
      err.textContent = data.error || (xhr.status === 0 ? 'Upload failed: no connection.' : `Upload failed (${xhr.status}).`);
      err.hidden = false;
    }
  };
  xhr.send(f);
});

function renderSlicing() {
  $('slicing').replaceChildren(...S.slicing.map(t => el('li', { class: 'card card--wide' },
    el('div', { class: 'card-head' },
      el('h3', { class: 'card-title', text: t.name }),
      el('span', { class: `pill pill--${t.status === 'slicing' ? 'slicing' : t.status === 'done' ? 'done' : 'failed'}`, text: t.status === 'slicing' ? 'Slicing' : t.status === 'done' ? 'Sliced' : 'Failed' })),
    t.status === 'slicing' && el('p', { class: 'card-meta' }, el('span', { class: 'spinner spinner--inline' }), 'Bambu Studio is slicing. This takes a minute or two.'),
    t.error && el('p', { class: 'reason', text: t.error }),
    t.status !== 'slicing' && el('div', { class: 'btn-row' },
      t.status === 'done' && el('button', { type: 'button', class: 'btn btn--small btn--primary', text: 'Add to queue', onclick: () => scheduleDialog(t.job) }),
      el('button', { type: 'button', class: 'btn btn--small', text: 'Dismiss', onclick: () => api(`/api/slicing/${t.id}`, { method: 'DELETE' }).catch(() => {}) })),
  )));
}

// ---------------------------------------------------------------- chat

function md(text) {
  // Tiny, safe Markdown: paragraphs, bullet/numbered lists, **bold**, `code`, links. Text only, no HTML.
  const frag = document.createDocumentFragment();
  const inline = (s, parent) => {
    const re = /(\*\*[^*]+\*\*|`[^`]+`|https?:\/\/[^\s)]+)/g;
    let last = 0, m;
    while ((m = re.exec(s))) {
      if (m.index > last) parent.append(s.slice(last, m.index));
      const t = m[0];
      if (t.startsWith('**')) parent.append(el('b', { text: t.slice(2, -2) }));
      else if (t.startsWith('`')) parent.append(el('code', { text: t.slice(1, -1) }));
      else parent.append(el('a', { href: t, target: '_blank', rel: 'noopener noreferrer', text: t }));
      last = m.index + t.length;
    }
    if (last < s.length) parent.append(s.slice(last));
    return parent;
  };
  let list = null;
  for (const block of text.split(/\n{2,}/)) {
    const lines = block.split('\n');
    list = null;
    let p = null;
    for (const line of lines) {
      const b = line.match(/^\s*(?:[-*•]|(\d+)[.)])\s+(.*)$/);
      if (b) {
        const tag = b[1] ? 'ol' : 'ul';
        if (!list || list.tagName.toLowerCase() !== tag) { list = el(tag); frag.append(list); }
        list.append(inline(b[2], el('li')));
        p = null;
      } else if (line.trim()) {
        const clean = line.replace(/^#+\s*/, '');
        if (!p) { p = el('p'); frag.append(p); list = null; } else p.append(el('br'));
        inline(clean, p);
      }
    }
  }
  return frag;
}

const TOOL_LABEL = {
  get_status: 'Checked status', get_camera_frame: 'Took a picture', check_print: 'Checked the print', check_build_plate: 'Checked the plate',
  list_jobs: 'Looked at jobs', list_presets: 'Looked at presets', lookup_setting: 'Looked up a setting', read_guide: 'Read the guide',
  analyze_model: 'Measured the model', slice_model: 'Sliced', studio_preview: 'Rendered a preview', render_expected_view: 'Rendered the view',
  send_print: 'Asked to print', pause_and_hold: 'Paused', resume_print: 'Resumed', set_temperature: 'Temperature', stop_print: 'Cancel step',
  printer_power: 'Power', ask_user_plate_check: 'Plate check', makerworld_search: 'Searched MakerWorld', makerworld_model: 'Opened a model', makerworld_download: 'Downloaded', makerworld_collect_pending: 'Updated collection',
};

function msgNode(m) {
  if (m.role === 'user') return el('li', { class: 'msg msg--user', text: m.text });
  const li = el('li', { class: 'msg msg--assistant' });
  const tools = [...new Set(m.tools || [])];
  if (tools.length) li.append(el('div', { class: 'msg-tools' }, tools.map(t => el('span', { class: 'msg-tool', text: TOOL_LABEL[t] || t }))));
  if (m.text) li.append(md(m.text));
  else if (m.pending) li.append(el('span', { class: 'typing', 'aria-label': 'Answering' }, el('span'), el('span'), el('span')));
  if (m.images?.length) li.append(el('div', { class: 'msg-imgs' }, m.images.map(f => el('button', { type: 'button', 'aria-label': 'Open picture', onclick: () => showImage(`/media/${f}`) }, el('img', { src: `/media/${f}`, alt: '', loading: 'lazy' })))));
  if (m.error) li.append(el('p', { class: 'msg-error', text: m.error }));
  return li;
}

function renderChat() {
  $('chat-intro').hidden = S.chat.length > 0;
  $('msgs').replaceChildren(...S.chat.map(msgNode));
  $('chat-send').hidden = S.chatRunning;
  $('chat-stop').hidden = !S.chatRunning;
  $('chat-setup').hidden = !!S.settings?.ai.model;
  renderAsk();
}

// The card that waits for a tap before anything is printed, cancelled, heated or switched.
function renderAsk() {
  document.querySelector('.ask')?.remove();
  if (!S.ask) return;
  const { id, card } = S.ask, i = card.input || {};
  const heater = i.heater === 'bed' ? 'bed' : i.nozzle ? `nozzle ${i.nozzle}` : 'nozzle';
  const [title, yes, danger] = {
    print: [`Print “${card.name}”?`, 'Start print'], upload: [`Copy “${card.name}” to the printer?`, 'Copy, don\'t start'],
    cancel: ['Cancel the running print?', 'Cancel print', true], heat: [`Heat the ${heater} to ${i.celsius} °C?`, 'Heat'],
    power: [`Switch the printer ${i.action === 'restart' ? 'off and on again' : i.action}?`, { on: 'Switch on', off: 'Switch off', restart: 'Restart' }[i.action] || 'Yes'],
  }[card.kind];
  const tick = el('input', { type: 'checkbox' });
  const go = el('button', { type: 'button', class: `btn ${danger ? 'btn--danger' : 'btn--primary'}`, text: yes, disabled: card.kind === 'print' });
  tick.addEventListener('change', () => { go.disabled = !tick.checked; });
  const reply = ok => busy(go, () => api('/api/chat/answer', { method: 'POST', body: { id, yes: ok, plate: tick.checked } }));
  go.addEventListener('click', () => reply(true));
  const extra = ['bed_leveling', 'timelapse', 'flow_calibration', 'ams_slot'].filter(k => i[k] && i[k] !== 'studio').map(k => `${k.replace('_', ' ')}: ${i[k]}`);
  $('msgs').after(el('div', { class: 'ask panel', role: 'group', 'aria-label': title },
    el('h2', { class: 'panel-title', text: title }),
    card.name && el('p', { class: 'card-meta' }, [card.time, grams(card.grams), ...extra].filter(Boolean).join(', ')),
    card.kind === 'cancel' && el('p', { class: 'warn-text', text: 'A cancelled print can\'t be resumed.' }),
    card.picture && el('button', { type: 'button', class: 'cam-frame', 'aria-label': 'Open the picture full size', onclick: () => showImage(`/media/${card.picture}`, 'Build plate') }, el('img', { src: `/media/${card.picture}`, alt: 'Camera picture of the build plate, taken just now' })),
    card.kind === 'print' && el('label', { class: 'check' }, tick, 'The build plate is on and completely empty'),
    el('div', { class: 'btn-row' }, go, el('button', { type: 'button', class: 'btn', text: 'No', onclick: () => reply(false) }))));
  if (!$('view-chat').hidden) scrollChat(); else toast('Your AI is waiting for your answer in Chat.');
}
function scrollChat() { requestAnimationFrame(() => { const c = $('chat'); c.scrollTop = c.scrollHeight; }); }

async function loadChat() {
  try {
    const r = await api('/api/chat');
    S.chat = r.messages;
    S.chatRunning = r.running;
    S.ask = r.ask;
    renderChat();
    if (r.running) followChat();
  } catch { /* shown elsewhere */ }
}

let chatStream = null;
function followChat() {
  chatStream?.close();
  const es = new EventSource('/api/chat/stream');
  chatStream = es;
  let reply = S.chat.at(-1);
  if (!reply || reply.role !== 'assistant') { reply = { role: 'assistant', text: '', tools: [], images: [], pending: true }; S.chat.push(reply); }
  reply.text = ''; // the stream replays the whole answer from the start
  reply.tools = []; reply.images = [];
  let frame = 0;
  const paint = () => { cancelAnimationFrame(frame); frame = requestAnimationFrame(() => { const last = $('msgs').lastElementChild; const n = msgNode(reply); if (last && last.classList.contains('msg--assistant')) last.replaceWith(n); else $('msgs').append(n); if (!$('view-chat').hidden) scrollChat(); }); };
  es.addEventListener('chat', ev => {
    const e = JSON.parse(ev.data);
    if (e.type === 'text') reply.text += e.text;
    else if (e.type === 'tool') reply.tools.push(e.name);
    else if (e.type === 'image') reply.images.push(e.file);
    else if (e.type === 'ask') { S.ask = { id: e.id, card: e.card }; renderAsk(); return; }
    else if (e.type === 'asked') { S.ask = null; renderAsk(); return; }
    else if (e.type === 'error' || (e.type === 'result' && !e.ok && e.error)) reply.error = e.error;
    else if (e.type === 'done') {
      es.close();
      chatStream = null;
      reply.pending = false;
      reply.text = reply.text.trim();
      S.chatRunning = false;
      S.ask = null;
      renderChat();
      if (!$('view-chat').hidden) scrollChat();
      if (/send_print|pause_and_hold|resume_print|set_temperature|stop_print|printer_power/.test(reply.tools.join(' '))) api('/api/refresh', { method: 'POST' }).catch(() => {});
      return;
    }
    paint();
  });
  es.onerror = () => { es.close(); chatStream = null; setTimeout(loadChat, 3000); };
}

async function sendChat(text) {
  text = text.trim();
  if (!text || S.chatRunning) return;
  $('chat-input').value = '';
  autosize();
  S.chat.push({ role: 'user', text }, { role: 'assistant', text: '', tools: [], images: [], pending: true });
  S.chatRunning = true;
  renderChat();
  scrollChat();
  try {
    await api('/api/chat', { method: 'POST', body: { text } });
    followChat();
  } catch (err) {
    S.chat.at(-1).pending = false;
    S.chat.at(-1).error = err.message;
    S.chatRunning = false;
    renderChat();
  }
}
const autosize = () => { const t = $('chat-input'); t.style.height = 'auto'; t.style.height = `${Math.min(t.scrollHeight, 144)}px`; };
$('chat-input').addEventListener('input', autosize);
$('chat-input').addEventListener('keydown', e => {
  // Enter sends on a keyboard; on phones the return key adds a line (send with the button).
  if (e.key === 'Enter' && !e.shiftKey && !matchMedia('(hover: none)').matches) { e.preventDefault(); sendChat($('chat-input').value); }
});
$('composer').addEventListener('submit', e => { e.preventDefault(); sendChat($('chat-input').value); });
$('chat-stop').addEventListener('click', () => api('/api/chat/stop', { method: 'POST' }).catch(() => {}));
$('chips').addEventListener('click', e => { if (e.target.classList.contains('chip')) sendChat(e.target.textContent); });
$('chat-new').addEventListener('click', async () => {
  if (S.chat.length && !(await dialog({ title: 'Start a new chat?', body: [el('p', { text: 'This conversation is forgotten. The printer and queue aren\'t touched.' })], actions: [{ label: 'Keep this one' }, { label: 'New chat', primary: true, value: true }] }))) return;
  const r = await api('/api/chat/new', { method: 'POST' }).catch(e => toast(e.message, true));
  if (r) { S.chat = r.messages; S.chatRunning = false; renderChat(); }
});

// ---------------------------------------------------------------- settings

function renderSettings() {
  const s = S.settings;
  if (!s) return;
  $('d-supports').checked = !!s.defaults.supports;
  $('d-brim').checked = !!s.defaults.brim;
  renderAi();
  fillSelects();
}
async function saveSettings() {
  const body = {
    defaults: { process: $('d-process').value || undefined, filament: $('d-filament').value || undefined, plate: $('d-plate').value || undefined, supports: $('d-supports').checked, brim: $('d-brim').checked },
  };
  try {
    const r = await api('/api/settings', { method: 'PUT', body });
    S.settings = r.settings;
    $('settings-saved').textContent = 'Saved.';
    setTimeout(() => { $('settings-saved').textContent = ''; }, 2000);
  } catch (err) { toast(err.message, true); }
}
['d-process', 'd-filament', 'd-plate', 'd-supports', 'd-brim'].forEach(id => $(id).addEventListener('change', saveSettings));

// The AI: connect first, then pick a model, then test whether it can see pictures.
function renderAi() {
  const { ai, providers } = S.settings;
  const sel = $('ai-provider');
  if (!sel.options.length) sel.append(el('option', { value: '', text: 'None' }), ...providers.map(p => el('option', { value: p.id, text: p.name })));
  if (document.activeElement !== sel) sel.value = ai.provider;
  aiFields();
  $('ai-connected').hidden = !ai.provider;
  if (ai.provider && !$('ai-model').options.length) $('ai-model').append(el('option', { value: ai.model, text: ai.model || 'Choose a model' }));
  const name = providers.find(p => p.id === ai.provider)?.name;
  $('ai-state').textContent = !ai.provider ? 'No AI is chosen. Everything except the chat works without one.'
    : !ai.model ? `Connected to ${name}. Choose a model.`
      : ai.vision === null ? `Connected to ${name}. Press Test to see if it can look at pictures.`
        : ai.vision ? `Connected to ${name}. It can see pictures, so it can also check the plate for prints that start by themselves.`
          : `Connected to ${name}. It can't see pictures, so prints can't start by themselves.`;
}
function aiFields() {
  const { ai, providers } = S.settings, p = providers.find(x => x.id === $('ai-provider').value), same = p && p.id === ai.provider;
  const local = p && !p.needsKey;
  $('f-ai-url').hidden = !local;
  $('f-ai-key').hidden = !p || ['ollama', 'lmstudio'].includes(p.id);
  if (document.activeElement !== $('ai-url')) $('ai-url').value = same ? ai.url : '';
  $('ai-url').placeholder = { ollama: 'http://127.0.0.1:11434/v1', lmstudio: 'http://127.0.0.1:1234/v1' }[p?.id] || 'https://…/v1';
  $('ai-key').placeholder = same && ai.hasKey ? 'Saved' : '';
  $('ai-connect').textContent = p ? 'Connect' : 'Use no AI';
}
$('ai-provider').addEventListener('change', aiFields);
$('ai-form').addEventListener('submit', e => {
  e.preventDefault();
  busy($('ai-connect'), async () => {
    const r = await api('/api/ai', { method: 'POST', body: { provider: $('ai-provider').value, key: $('ai-key').value, url: $('ai-url').value } });
    $('ai-key').value = '';
    fillModels(r);
  });
});
const aiMax = new Map();
function fillModels(r) {
  if (r.settings) S.settings = r.settings;
  const cur = S.settings.ai.model;
  aiMax.clear();
  r.models.forEach(m => aiMax.set(m.id, m.maxTokens));
  $('ai-model').replaceChildren(...(cur ? [] : [el('option', { value: '', text: 'Choose a model' })]), ...r.models.map(m => el('option', { value: m.id, text: m.name, selected: m.id === cur })));
  renderAi();
  renderChat();
}
$('ai-model').addEventListener('focus', async () => { if (!aiMax.size) try { fillModels(await api('/api/ai/models')); } catch (err) { toast(err.message, true); } });
$('ai-model').addEventListener('change', () => busy($('ai-test'), async () => { const id = $('ai-model').value; const r = await api('/api/ai/model', { method: 'PUT', body: { model: id, maxTokens: aiMax.get(id) } }); S.settings = r.settings; renderAi(); renderChat(); }));
$('ai-test').addEventListener('click', e => busy(e.target, async () => { const r = await api('/api/ai/test', { method: 'POST' }); S.settings = r.settings; renderAi(); toast(r.vision ? 'It answers and can see pictures.' : 'It answers, but can\'t see pictures.'); }));
$('logout').addEventListener('click', async () => { await api('/api/logout', { method: 'POST' }).catch(() => {}); location.replace('/login'); });

const THEME_KEY = 'printer-theme';
function applyTheme(t) {
  document.documentElement.dataset.theme = t;
  $('d-theme').value = t;
}
applyTheme(localStorage.getItem(THEME_KEY) || 'system');
$('d-theme').addEventListener('change', () => { localStorage.setItem(THEME_KEY, $('d-theme').value); applyTheme($('d-theme').value); });

// ---------------------------------------------------------------- live updates

function setConn(state) {
  $('conn').className = `conn conn--${state}`;
  $('conn-text').textContent = state === 'live' ? 'Live' : state === 'down' ? 'Offline' : 'Connecting…';
}

let events = null;
function connect() {
  events?.close();
  setConn('wait');
  const es = new EventSource('/api/events');
  events = es;
  es.onopen = () => setConn('live');
  es.addEventListener('status', ev => { S.status = JSON.parse(ev.data); renderStatus(); });
  es.addEventListener('queue', ev => { S.queue = JSON.parse(ev.data); renderQueue(); if (!$('view-jobs').hidden) renderJobs(); });
  es.addEventListener('alerts', ev => { S.alerts = JSON.parse(ev.data); renderStatus(); });
  es.addEventListener('ask', () => { if (!chatStream) loadChat(); });
  es.addEventListener('slicing', ev => {
    const prev = new Map(S.slicing.map(t => [t.id, t.status]));
    S.slicing = JSON.parse(ev.data);
    renderSlicing();
    for (const t of S.slicing) {
      if (prev.get(t.id) === 'slicing' && t.status === 'done') { toast(`“${t.name}” is sliced.`); loadJobs(); }
      if (prev.get(t.id) === 'slicing' && t.status === 'failed') toast(`Slicing “${t.name}” failed.`, true);
    }
  });
  es.onerror = () => { setConn('down'); };
}

async function loadState() {
  try {
    const r = await api('/api/state');
    S.status = r.status; S.queue = r.queue; S.slicing = r.slicing; S.settings = r.settings; S.printer = r.printer; S.alerts = r.alerts;
    $('brand-name').textContent = model()?.name || 'Printer';
    if (r.printer?.error) toast(r.printer.error, true);
    renderStatus(); renderQueue(); renderSlicing(); renderSettings();
  } catch (err) { toast(err.message, true); }
}

document.addEventListener('visibilitychange', () => {
  if (document.visibilityState === 'visible') { loadState(); if (!events || events.readyState === 2) connect(); }
});

route();
loadState();
loadChat();
connect();
