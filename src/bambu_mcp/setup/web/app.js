// Setup and calibration. Every action goes to this PC's own setup server; nothing is loaded from the internet.
'use strict';

const $ = id => document.getElementById(id);
const STEPS = [
  ['studio', 'Bambu Studio'], ['printer', 'Your printer'], ['check', 'Printer check'], ['calibration', 'Calibration'],
  ['apps', 'Your AI app'], ['extras', 'Extras'], ['finish', 'Finish'],
];
let S = null;       // state from the server
let step = null;    // the page showing
const memo = {};    // results that only matter while the page is open

// ---------------------------------------------------------------- helpers

function el(tag, attrs = {}, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v == null || v === false) continue;
    if (k === 'class') e.className = v;
    else if (k.startsWith('on')) e.addEventListener(k.slice(2), v);
    else if (k in e && typeof v === 'boolean') e[k] = v;
    else e.setAttribute(k, v);
  }
  for (const k of kids.flat(3)) if (k != null && k !== false) e.append(k.nodeType ? k : String(k));
  return e;
}
const p = (...k) => el('p', {}, ...k);
const btn = (text, run, kind = '') => el('button', { type: 'button', class: `btn ${kind}`, onclick: run }, text);
const row = (...k) => el('div', { class: 'row' }, ...k);
const msg = (kind, ...k) => el('div', { class: `msg ${kind}`, role: kind === 'bad' ? 'alert' : 'status' }, ...k);
const pic = (src, alt) => el('img', { class: 'pic', src, alt });
const link = (text, name) => el('a', { href: '#', onclick: e => { e.preventDefault(); act('open_link', { name }); } }, text);

async function ask(path, opts) {
  let r;
  try { r = await fetch(path, opts); } catch { throw new Error('Setup has closed. Open "Setup and calibration" from the Start menu again.'); }
  const d = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(d.error || `Something went wrong (${r.status}).`);
  return d;
}

// Run an action. Slow ones answer with a task that is asked about until it's done.
async function act(name, args = {}) {
  const d = await ask(`/api/do/${name}`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(args) });
  if (!d.task) return d;
  for (;;) {
    await new Promise(r => setTimeout(r, 600));
    const t = await ask(`/api/task/${d.task}`);
    if (t.state === 'done') return t.result;
    if (t.state === 'failed') throw new Error(t.error);
  }
}

// A place on the page for one action's progress, result or error.
function spot() {
  const box = el('div', { 'aria-live': 'polite' });
  box.run = async (text, fn, button) => {
    const all = [...document.querySelectorAll('main .btn')].filter(b => !b.disabled);
    all.forEach(b => { b.disabled = true; });
    box.replaceChildren(msg('', el('div', { class: 'busy' }, text)));
    try {
      const out = await fn();
      box.replaceChildren(...[out].flat().filter(Boolean));
      return true;
    } catch (e) {
      box.replaceChildren(msg('bad', p(e.message)));
      return false;
    } finally { all.forEach(b => { b.disabled = false; }); button?.focus(); }
  };
  return box;
}

async function refresh() {
  S = await ask('/api/state');
  $('top-printer').textContent = S.model ? `${S.model.name}, ${S.printer.nozzle} mm nozzle` : '';
  rail();
}

const NOTE = { done: 'Done', skipped: 'Skipped', attention: 'Needs attention', '': '' };
function rail() {
  $('rail').replaceChildren(...STEPS.map(([id, name], i) => {
    const st = id === 'finish' ? (allDone() ? 'done' : '') : S.progress[id];
    return el('li', { 'data-state': st }, el('button', { type: 'button', onclick: () => go(id), 'aria-current': id === step ? 'step' : null },
      el('span', { class: 'rail-row' }, el('span', {}, `${i + 1} `, el('b', {}, name)), el('span', { class: `rail-note ${st}` }, NOTE[st])),
      el('div', { class: 'bead' }, el('i'))));
  }));
}
const allDone = () => STEPS.slice(0, 6).every(([id]) => ['done', 'skipped'].includes(S.progress[id]));
const nextOpen = () => (STEPS.slice(0, 6).find(([id]) => !['done', 'skipped'].includes(S.progress[id])) || ['finish'])[0];

async function go(id) {
  if (location.hash.slice(1) !== id) history.pushState(null, '', `#${id}`);
  step = id;
  await refresh();
  const main = $('main');
  main.replaceChildren(...[PAGES[id]()].flat(2).filter(Boolean));
  if (S.notice) main.prepend(msg('bad', p(S.notice)));
  main.focus({ preventScroll: true });
  window.scrollTo(0, 0);
}
const after = id => STEPS[STEPS.findIndex(s => s[0] === id) + 1][0];

// The buttons at the bottom of a step. Skipping says what it costs.
function ending(id, { ready = true, skip, text = 'Continue' } = {}) {
  return el('div', { class: 'row end' },
    btn(text, async () => { if (id !== 'printer') await act('mark', { step: id, value: 'done' }); go(after(id)); }, 'main').tap(b => { b.disabled = !ready; }),
    skip && btn('Skip for now', async () => { await act('mark', { step: id, value: 'skipped' }); go(after(id)); }),
    skip && el('span', { class: 'tag' }, skip));
}
Object.defineProperty(Element.prototype, 'tap', { value(fn) { fn(this); return this; } });

function tick(text, checked = false, onchange) {
  const i = el('input', { type: 'checkbox', checked, onchange });
  const l = el('label', { class: 'tick' }, i, el('span', {}, text));
  l.input = i;
  return l;
}
const tag = v => el('span', { class: `tag ${v === 'approximate' ? 'done' : v}` }, { done: 'Done', skipped: 'Skipped', approximate: 'Done, approximate', '': 'Not done yet' }[v]);

// ---------------------------------------------------------------- 1 Studio

const PAGES = {};
PAGES.studio = () => {
  const s = S.studio;
  const sure = tick('I can see my printer on the Device tab in Bambu Studio.', S.progress.studio === 'done', () => { go1.disabled = !sure.input.checked; });
  const end = ending('studio', { ready: s.installed && s.english && sure.input.checked });
  const go1 = end.querySelector('.btn');
  return [
    el('h1', {}, 'Bambu Studio'),
    p('Your AI works through Bambu Studio, Bambu Lab\'s own program, so it has to be installed and signed in on this PC.'),
    s.installed ? msg('good', p(`Found Bambu Studio ${s.version}.`))
      : msg('bad', p('Bambu Studio isn\'t installed yet. Download it from Bambu Lab, install it, then check again.'), row(btn('Open the download page', () => act('open_link', { name: 'studio' }), 'main'), btn('Check again', () => go('studio')))),
    s.installed && !s.english && msg('bad', p('Bambu Studio has to be in English, because its buttons are found by their English names. In Bambu Studio, open the menu, Preferences, Language, choose English, and restart it.'), row(btn('Check again', () => go('studio')))),
    s.installed && el('div', { class: 'part' }, el('h2', {}, 'In Bambu Studio'),
      el('ul', { class: 'plain' }, el('li', {}, 'Sign in with your Bambu account.'), el('li', {}, 'Open the Device tab and choose your printer.'), el('li', {}, 'Close any message about a new version or firmware.')), sure),
    end,
  ];
};

// ---------------------------------------------------------------- 2 printer

PAGES.printer = () => {
  const box = el('div'), out = spot();
  const guess = S.studio.machine.match(/^(Bambu Lab .+) (0\.\d) nozzle$/) || [];
  const cur = { model: S.printer.model || guess[1] || '', nozzle: S.printer.model ? S.printer.nozzle : guess[2] || '0.4' };
  let models = [];
  const model = el('select', { onchange: () => { cur.model = model.value; sizes(); } });
  const nozzle = el('select', { onchange: () => { cur.nozzle = nozzle.value; fill(); } });
  const plate = el('select'), process = el('select'), filament = el('select');
  const field = (text, input, hint) => el('label', { class: 'field' }, text, input, hint && el('small', {}, hint));
  const facts = el('p', { class: 'tag' });
  const opts = (sel, list, v) => { sel.replaceChildren(...list.map(x => el('option', { value: x, selected: x === v }, x))); };

  const sizes = () => {
    const m = models.find(x => x.name === cur.model);
    if (!m) return;
    if (!m.nozzle_sizes.includes(cur.nozzle)) cur.nozzle = '0.4';
    opts(nozzle, m.nozzle_sizes, cur.nozzle);
    facts.textContent = `${m.bed_mm.join(' × ')} × ${m.height_mm} mm, ${m.enclosed ? 'enclosed' : 'open'}, ${m.nozzles === 1 ? 'one nozzle' : `${m.nozzles} nozzles`}, up to ${m.nozzle_max} °C nozzle and ${m.bed_max} °C bed.`;
    fill();
  };
  const fill = () => out.run('Reading Bambu Studio\'s presets…', async () => {
    const same = S.printer.model === cur.model && S.printer.nozzle === cur.nozzle;
    const d = await act('presets', cur);
    opts(plate, d.plates, (same && S.printer.plate) || d.defaults.plate);
    opts(process, d.process, (same && S.printer.process) || d.defaults.process);
    opts(filament, d.filament, (same && S.printer.filament) || d.defaults.filament);
  });
  out.run('Reading the printer models from Bambu Studio…', async () => {
    models = await act('models');
    model.replaceChildren(el('option', { value: '', disabled: true, selected: !cur.model }, 'Choose your printer'), ...models.map(m => el('option', { value: m.name, selected: m.name === cur.model }, m.name.replace('Bambu Lab ', ''))));
    if (cur.model) setTimeout(sizes);
  });
  box.append(el('div', { class: 'fields' },
    field('Printer', model), field('Nozzle size', nozzle, 'The number on the nozzle that\'s in the printer.'),
    field('Build plate you usually use', plate, 'It sets the bed temperature, so it has to match.'),
    field('Usual quality', process), field('Usual filament', filament)), facts);
  return [
    el('h1', {}, 'Your printer'),
    p('Sizes, temperature limits and presets come from Bambu Studio\'s own files for the model you choose.'),
    box, out,
    S.progress.check && p('Choosing another model means the printer check and calibration have to be done again.'),
    el('div', { class: 'row end' }, btn('Save and continue', e => {
      if (!model.value) return out.replaceChildren(msg('bad', p('Choose your printer first.')));
      return out.run('Saving…', async () => {
        await act('save_printer', { ...cur, plate: plate.value, process: process.value, filament: filament.value });
        setTimeout(() => go('check'));
      }, e.target);
    }, 'main')),
  ];
};

// ---------------------------------------------------------------- 3 check

const needPrinter = title => [el('h1', {}, title), msg('bad', p('Choose your printer first.')), row(btn('Go to Your printer', () => go('printer'), 'main'))];
const deg = v => (v == null ? '–' : `${v} °C`);

PAGES.check = () => {
  if (!S.model) return needPrinter('Printer check');
  const c = S.checks, a = spot(), b = spot(), d = spot();
  const word = ok => el('span', { class: `tag ${ok ? 'done' : ''}` }, ok ? 'Works' : 'Not checked yet');
  const part = (title, ok, text, button, out) => el('section', { class: 'part' }, el('div', { class: 'part-head' }, el('h2', {}, title), word(ok)), p(text), row(button), out);
  return [
    el('h1', {}, 'Printer check'),
    p('Turn the printer on. This reads it through Bambu Studio and tries each part your AI will use. Nothing is printed and nothing heats up. Whatever isn\'t checked stays switched off.'),
    p('Bambu Studio may open a second window behind your others. That one belongs to this program: leave it open.'),
    part('Status and temperatures', c.status && c.temps, 'Compare what is read here with the printer\'s own screen.', btn(c.status ? 'Read again' : 'Read the printer', e => a.run('Reading the printer. The first time takes about a minute…', async () => {
      const r = await act('check_status');
      const t = r.status;
      const rows = [['Status', t.state], ...(r.nozzles.length > 1 ? r.nozzles.map((n, i) => [`Nozzle ${i + 1}`, `${deg(n[0])}, set to ${deg(n[1])}`]) : [['Nozzle', `${deg(t.nozzle)}, set to ${deg(t.nozzle_target)}`]]), ['Bed', `${deg(t.bed)}, set to ${deg(t.bed_target)}`]];
      if (!r.temps_ok) return [msg('bad', p(`The temperatures don't fit a printer with ${r.expected_nozzles === 1 ? 'one nozzle' : `${r.expected_nozzles} nozzles`}, so they stay off. Is the right model chosen in step 2?`), p('Everything that doesn\'t need them still works.'))];
      const say = ok => async () => { await act('confirm_temps', { ok }); go('check'); };
      return [el('table', {}, el('tbody', {}, rows.map(x => el('tr', {}, el('th', { scope: 'row' }, x[0]), el('td', {}, x[1]))))),
        !r.buttons && msg('bad', p('The pause and stop buttons weren\'t found, so pausing and stopping stay off.')),
        p('Do the temperatures match the printer\'s screen, within a few degrees, with nozzle and bed the right way round?'),
        row(btn('Yes, they match', say(true), 'main'), btn('No, keep them off', say(false)))];
    }, e.target), 'main'), a),
    part('Camera', c.camera, 'Takes one picture. If it\'s dark, the printer\'s light goes on for a moment.', btn(c.camera ? 'Take another' : 'Take a picture', e => b.run('Taking a picture…', async () => {
      const r = await act('check_camera');
      await refresh();
      return [pic(r.picture, 'Picture from the printer\'s camera'), msg('good', p('The camera works.'))];
    }, e.target), c.status ? 'main' : ''), b),
    part('Send window', c.send, 'Slices a small cube, opens Bambu Studio\'s send window, reads it, and closes it again without sending.', btn(c.send ? 'Check again' : 'Check the send window', e => d.run('Opening the send window. It will be closed without sending…', async () => {
      const r = await act('check_send');
      await refresh();
      const sw = Object.entries(r.switches);
      return [r.picture && pic(r.picture, 'Bambu Studio\'s send window'), r.send_button ? msg('good', p('The send window can be read. It was closed without sending.')) : msg('bad', p('The Send button wasn\'t found, so sending stays off.')),
        r.errors.length > 0 && msg('', p('Bambu Studio says: ', r.errors.join(' ')), p('It would have to be solved before a real print.')),
        p(sw.some(x => x[1]) ? `Switches that can be read: ${sw.filter(x => x[1]).map(x => x[0]).join(', ')}. ` : 'No switches can be read. ', 'All of them stay as you have them in Bambu Studio unless you ask your AI to change one.')];
    }, e.target), c.camera ? 'main' : ''), d),
    ending('check', { ready: Object.values(c).every(Boolean), skip: 'What isn\'t checked stays off. Slicing still works.' }),
  ];
};

// ---------------------------------------------------------------- 4 calibration

PAGES.calibration = () => {
  if (!S.model) return needPrinter('Calibration');
  const c = S.calibration;
  const set = (part, value) => async () => { await act('set_calibration', { part, value }); go('calibration'); };
  const head = (title, v) => el('div', { class: 'part-head' }, el('h2', {}, title), tag(v));
  const skip = (part, cost) => !c[part] && [btn('Skip this part', set(part, 'skipped'), 'small'), el('span', { class: 'tag' }, cost)];
  return [
    el('h1', {}, 'Calibration'),
    p('Three parts. You can stop after any of them and come back.'),

    el('section', { class: 'part' }, head('Printer', c.printer),
      p(`The ${S.model.short} calibrates itself. Do this once after setting it up or moving it.`),
      el('ul', { class: 'plain' }, S.model.calibrations.map(x => el('li', {}, x[0].toUpperCase() + x.slice(1)))),
      p('Take everything off the build plate first, because the printer moves. Then start it yourself: in Bambu Studio on the Device tab under Calibration, or on the printer\'s screen in its settings.'),
      row(c.printer !== 'done' && btn('It has finished', set('printer', 'done'), 'main'), skip('printer', 'Fine if you did it recently.'))),

    platePart(c.plate_photos, head, skip),
    cameraPart(c.camera, head, skip),
    ending('calibration', { ready: Object.values(c).every(Boolean) }),
  ];
};

function platePart(v, head, skip) {
  const one = (which, title, how) => {
    const out = spot(), have = S.plate_photos[which];
    return el('figure', {}, el('figcaption', {}, el('b', {}, title), el('br'), how),
      have && pic(have, title),
      row(btn(have ? 'Take it again' : 'Take the photo', e => out.run('Taking the photo…', async () => {
        const r = await act('plate_photo', { which });
        return [pic(r.picture, title), row(btn('Use this photo', async () => { await act('keep_plate_photo', { which }); go('calibration'); }, 'main'))];
      }, e.target), 'small')), out);
  };
  return el('section', { class: 'part' }, head('Build plate photos', v),
    p('Before every print, your AI looks at the camera to see that the plate is on and empty. These two photos show it what that looks like on your printer.'),
    el('div', { class: 'pics' }, one('on', 'Plate on and empty', 'Put the empty build plate on the bed.'), one('off', 'Plate off', 'Take the build plate off. Careful if the bed is warm.')),
    row(skip('plate_photos', 'Your AI then judges from a written description only.')));
}

function cameraPart(v, head, skip) {
  const out = spot();
  const s = S.sheet;
  const photo = corners => e => out.run('Taking a photo…', async () => {
    const r = await act(corners ? 'corners_photo' : 'sheet_photo');
    if (r.printing) return [msg('', p(`Still printing: ${r.percent ?? 0} %, ${r.remaining || ''} left. Come back when it's done.`)), pic(r.picture, 'The sheet being printed')];
    return marker(r, corners, out);
  }, e.target);
  return el('section', { class: 'part' }, head('Camera', v),
    p('This lets the program draw what a print should look like from your camera, next to the real picture. It prints a very thin sheet with nine numbered marks. Then you click the marks in a photo.'),
    S.camera_fit?.picture && ['done', 'approximate'].includes(v) && pic(S.camera_fit.picture, 'Camera photo with the fitted bed grid drawn on it'),
    !s && row(btn('Prepare the sheet', e => out.run('Slicing the sheet…', async () => { await act('sheet_slice'); setTimeout(() => go('calibration')); }, e.target), v ? '' : 'main')),
    s && !s.sent && [msg('', p(`The sheet takes about ${s.time} and ${s.grams} g of ${s.filament}, on the ${s.plate}. Nothing is printed until you press Print.`)),
      row(btn('Check the plate and print', e => out.run('Taking a picture of the build plate…', () => printSheet(out), e.target), v ? '' : 'main'))],
    s && s.sent && [p('Leave the finished sheet on the plate and don\'t move the bed or the camera before the photo.'), row(btn('Take the photo', photo(false), 'main'), btn('Print it again', e => out.run('Slicing the sheet…', async () => { await act('sheet_slice'); setTimeout(() => go('calibration')); }, e.target), 'small'))],
    row(btn('Without printing: click the plate\'s corners', photo(true), 'small'), el('span', { class: 'tag' }, 'Less exact.')),
    row(skip('camera', 'Photos are then shown without the drawn picture beside them.')), out);
}

async function printSheet(out) {
  const r = await act('plate_look');
  const plateOk = tick('The build plate is on, and completely empty.'), yes = tick('Print the calibration sheet now.');
  const go = btn('Print', e => out.run('Sending to the printer. This can take a few minutes…', async () => {
    const x = await act('sheet_print', { yes: yes.input.checked, plate_ok: plateOk.input.checked, file: r.file });
    await refresh();
    return [msg(x.started ? 'good' : 'bad', p(x.started ? 'The sheet is printing.' : 'It was sent, but the printer hasn\'t reported starting yet. Look at the printer.')), row(btn('Continue', () => PAGESgo('calibration'), 'main'))];
  }, e.target), 'main');
  go.disabled = true;
  const upd = () => { go.disabled = !(plateOk.input.checked && yes.input.checked); };
  plateOk.input.onchange = yes.input.onchange = upd;
  return [pic(r.picture, 'Camera picture of the build plate'), plateOk, yes, row(go, btn('New picture', () => out.run('Taking a picture…', () => printSheet(out))))];
}
const PAGESgo = id => go(id);

// Clicking the marks: a magnifier follows the pointer; arrow keys move the last click.
function marker(photo, corners, out) {
  const names = corners ? ['front left', 'front right', 'back right', 'back left'] : [1, 2, 3, 4, 5, 6, 7, 8, 9];
  const clicks = [];
  const img = el('img', { src: photo.picture, alt: 'Camera photo. Click the marks in order.', draggable: 'false' });
  const loupe = el('div', { class: 'loupe', hidden: true });
  const wrap = el('div', { class: 'marker', tabindex: '0', role: 'application', 'aria-label': 'Photo to click the marks in' }, img, loupe);
  const what = el('p', { 'aria-live': 'polite' });
  const fit = btn('Work it out', () => out.run('Working out the camera\'s position…', async () => {
    const r = await act('camera_fit', { clicks, corners });
    return [el('h2', {}, 'Does the green grid lie on your build plate?'), pic(r.picture, 'Photo with the fitted grid'),
      corners ? msg('', p('This is approximate. Shapes will be roughly in place.')) : msg(r.good ? 'good' : 'bad', p(r.good ? `Good fit: ${r.error} pixels off on average.` : `${r.error} pixels off on average, which is a lot. Cross ${r.worst} fits worst. Click them again, in the order of the numbers.`)),
      row(btn('Use this', async () => { await act('camera_accept'); go('calibration'); }, r.good || corners ? 'main' : ''), btn('Click again', () => out.replaceChildren(...marker(photo, corners, out)), r.good || corners ? '' : 'main'))];
  }), 'main');
  const scale = () => img.clientWidth / photo.width;
  const draw = () => {
    wrap.querySelectorAll('.pin').forEach(x => x.remove());
    clicks.forEach(([u, v], i) => { const pin = el('div', { class: 'pin' }, el('span', {}, corners ? i + 1 : names[i])); pin.style.left = `${(u / photo.width) * 100}%`; pin.style.top = `${(v / photo.height) * 100}%`; wrap.append(pin); });
    const left = names.length - clicks.length;
    what.replaceChildren(left ? el('b', {}, corners ? `Click the plate's ${names[clicks.length]} corner` : `Click the middle of cross ${names[clicks.length]}`) : el('b', {}, 'All clicked. Check that every pin sits on its mark.'), left && !corners ? ` (the number is to the right of each cross)` : '');
    fit.disabled = left > 0;
  };
  const at = e => { const r = img.getBoundingClientRect(); return [(e.clientX - r.left) / scale(), (e.clientY - r.top) / scale()]; };
  img.addEventListener('pointermove', e => {
    const [u, v] = at(e), z = 4;
    loupe.hidden = false;
    loupe.style.backgroundImage = `url("${photo.picture}")`;
    loupe.style.backgroundSize = `${photo.width * z}px ${photo.height * z}px`;
    loupe.style.backgroundPosition = `${82 - u * z}px ${82 - v * z}px`;
    const x = u * scale(), y = v * scale();
    loupe.style.left = `${x > img.clientWidth / 2 ? x - 200 : x + 30}px`;
    loupe.style.top = `${Math.min(Math.max(y - 85, 0), Math.max(img.clientHeight - 170, 0))}px`;
  });
  img.addEventListener('pointerleave', () => { loupe.hidden = true; });
  img.addEventListener('click', e => { if (clicks.length < names.length) { clicks.push(at(e)); draw(); } wrap.focus({ preventScroll: true }); });
  wrap.addEventListener('keydown', e => {
    const d = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] }[e.key];
    if (d && clicks.length) { e.preventDefault(); const c = clicks.at(-1); c[0] += d[0] * (e.shiftKey ? 5 : 1); c[1] += d[1] * (e.shiftKey ? 5 : 1); draw(); }
    if (e.key === 'Backspace') { e.preventDefault(); clicks.pop(); draw(); }
  });
  draw();
  return [what, wrap, row(fit, btn('Undo the last click', () => { clicks.pop(); draw(); }), el('span', { class: 'tag' }, 'Arrow keys move the last pin.'))];
}

// ---------------------------------------------------------------- 5 AI apps

PAGES.apps = () => {
  const box = el('div'), out = spot();
  const load = async () => {
    const d = await act('apps');
    const known = d.apps.filter(a => a.found || a.added), others = d.apps.filter(a => !a.found && !a.added);
    const one = a => {
      const o = spot();
      return el('section', { class: 'part' }, el('div', { class: 'part-head' }, el('h2', {}, a.name), el('span', { class: `tag ${a.added ? 'done' : ''}` }, a.added ? 'Connected' : 'Not connected')),
        el('details', {}, el('summary', {}, 'What gets added'), a.files.length ? p(`To ${a.files.join(' and ')}. A copy of the file is kept beside it first, and nothing else in it changes.`) : p('This command is run for you:'), el('pre', {}, a.paste)),
        row(btn(a.added ? 'Add it again' : `Add to ${a.name}`, e => o.run('Adding…', async () => {
          const r = await act('app_add', { app_id: a.id });
          setTimeout(load, 50);
          box.dataset.done = a.name;
          return msg('good', p(`Added. ${r.restart}`));
        }, e.target), a.added ? 'small' : 'main'), a.added && btn('Remove', e => o.run('Removing…', async () => { await act('app_remove', { app_id: a.id }); setTimeout(load, 50); }, e.target), 'small')),
        a.added && p(a.restart), o);
    };
    box.replaceChildren(...known.map(one), el('section', { class: 'part' }, el('h2', {}, 'Another app'),
      p('Any app that supports local MCP servers works. Look for "MCP" in its settings and paste this:'), el('pre', {}, d.paste), row(btn('Copy', async e => { await navigator.clipboard.writeText(d.paste); e.target.textContent = 'Copied'; }, 'small')),
      others.length > 0 && p(`Not found on this PC: ${others.map(a => a.name).join(', ')}. Install one and reload this page to add it here.`)));
  };
  out.run('Looking for AI apps on this PC…', load);
  return [
    el('h1', {}, 'Your AI app'),
    p('Choose where you want to talk to your printer. You can add more than one.'),
    msg('', p('Keep the app\'s own question before it uses a tool switched on for sending, stopping and heating. If it offers "always allow", use it only for looking things up.')),
    out, box, ending('apps', { skip: 'Without an AI app, only the website can use the printer.' }),
  ];
};

// ---------------------------------------------------------------- 6 extras

PAGES.extras = () => {
  const box = el('div'), out = spot();
  const load = async () => {
    const x = await act('extras');
    const field = (text, input, hint) => el('label', { class: 'field' }, text, input, hint && el('small', {}, hint));
    const part = (title, on, ...k) => el('section', { class: 'part' }, el('div', { class: 'part-head' }, el('h2', {}, title), el('span', { class: `tag ${on ? 'done' : ''}` }, on ? 'On' : 'Off')), ...k);
    const flip = (name, on, o, more = () => ({})) => btn(on ? 'Switch off' : 'Switch on', e => o.run('Saving…', async () => { await act('set_feature', { name, on: !on, ...more() }); setTimeout(load, 50); }, e.target), on ? 'small' : 'small');
    const parts = [];

    const w = x.website, wo = spot();
    if (w.installed) {
      const pw = el('input', { type: 'password', autocomplete: 'new-password', minlength: 10 });
      parts.push(part('Website', w.running,
        p('See the printer, queue prints and chat with an AI from your phone at home, in a browser.'),
        el('div', { class: 'fields' }, field(w.password_set ? 'New password' : 'Choose a password', pw, 'At least 10 characters. Changing it signs out every phone.')),
        row(btn('Save password', e => wo.run('Saving…', async () => { await act('set_website', { password: pw.value }); setTimeout(load, 50); }, e.target), w.password_set ? 'small' : 'main'),
          w.password_set && (w.running ? btn('Stop the website', e => wo.run('Stopping…', async () => { await act('stop_website'); setTimeout(load, 50); }, e.target), 'small') : btn('Start the website', e => wo.run('Starting…', async () => { await act('start_website'); setTimeout(load, 50); }, e.target), 'main'))),
        w.password_set && [
          tick('Start it when I sign in to Windows', w.startup, e => wo.run('Saving…', () => act('set_website', { startup: e.target.checked }).then(() => null))),
          tick('Let phones on my home Wi-Fi open it', w.lan, e => wo.run('Saving…', async () => { await act('set_website', { lan: e.target.checked }); setTimeout(load, 50); })),
          w.lan && msg('', p('Windows may ask about network access for Node.js: allow private networks only. Don\'t open this website to the internet. It has no protection for that.'), w.phone_urls.length > 0 && p('On your phone, open: ', el('b', {}, w.phone_urls.join(' or ')))),
          w.running && p(el('a', { href: w.url, target: '_blank', rel: 'noopener' }, 'Open the website'))], wo));
    }

    const po = spot(), url = el('input', { type: 'url', value: x.plug.url, placeholder: 'http://homeassistant.local:8123' }), ent = el('input', { type: 'text', value: x.plug.entity, placeholder: 'switch.printer_plug' }), tok = el('input', { type: 'password', autocomplete: 'off', placeholder: x.plug.has_token ? 'Saved' : '' });
    parts.push(part('Smart plug', x.plug.on, p('If the printer hangs on a smart plug in Home Assistant, your AI can switch it on and off. It never cuts the power while a print runs or is paused.'),
      el('div', { class: 'fields' }, field('Home Assistant address', url), field('The plug\'s entity', ent), field('Long-lived access token', tok, 'Kept encrypted for your Windows account.')),
      row(btn(x.plug.on ? 'Save and test' : 'Test and switch on', e => po.run('Reading the plug…', async () => { const r = await act('set_plug', { on: true, url: url.value, entity: ent.value, token: tok.value }); setTimeout(load, 1500); return msg('good', p(`The plug is ${r.plug}.`)); }, e.target), 'small'),
        x.plug.on && btn('Switch off', e => po.run('Saving…', async () => { await act('set_plug', { on: false }); setTimeout(load, 50); }, e.target), 'small')), po));

    const co = spot(), name = el('input', { type: 'text', maxlength: 32, value: x.collection.name, placeholder: 'Printed at home' });
    parts.push(part('MakerWorld collection', x.collection.on, p('Models from MakerWorld that you print this way get added to a collection of yours when the print finishes.'),
      el('div', { class: 'fields' }, field('Collection name', name, 'Created as private if it doesn\'t exist.')), row(flip('collection', x.collection.on, co, () => ({ name: name.value }))), co));

    if (x.a1) {
      const ao = spot(), bo = spot();
      parts.push(part('Auto-eject', x.auto_eject, p('After a print the bed cools, then the nozzle pushes the part off the front, so the next print can start by itself.'),
        msg('bad', p('This has never been run on a real printer. Try it with "dry run" first, stay with the printer, and keep the space in front of it clear.')), row(flip('auto_eject', x.auto_eject, ao)), ao));
      parts.push(part('Bed guard', x.bed_guard, p('Some A1 printers switch the bed off in the middle of a print and pause with "Heatbed temperature malfunction". The bed guard sets the temperature back and resumes.'),
        msg('', p('It acts by itself. It also cancels and restarts a print that is stuck cleaning the nozzle before the first layer, at most twice. It runs all the time and starts with Windows. Only switch it on if your printer has this problem.')), row(flip('bed_guard', x.bed_guard, bo)), bo));
    }

    const vo = spot();
    parts.push(part('Privacy screen', x.privacy.on, p('For a PC that stays signed in for the printer: a black screen that ignores the keyboard and mouse until you hold your unlock keys. It isn\'t a lock: Ctrl+Alt+Del still works.'),
      row(btn(x.privacy.combo_set ? 'Change the unlock keys' : 'Set the unlock keys', () => act('privacy_window', { what: 'keys' }), 'small'), x.privacy.combo_set && btn('Try it for 30 seconds', () => act('privacy_window', { what: 'try' }), 'small'),
        x.privacy.combo_set ? flip('privacy', x.privacy.on, vo) : btn('I\'ve set them', load, 'small')), vo));
    box.replaceChildren(...parts);
  };
  out.run('Loading…', load);
  return [el('h1', {}, 'Extras'), p('All of these are off, and everything works without them. After switching one on or off, restart your AI app.'), out, box, ending('extras')];
};

// ---------------------------------------------------------------- 7 finish

PAGES.finish = () => {
  const open = STEPS.slice(0, 6).filter(([id]) => !['done', 'skipped'].includes(S.progress[id]));
  return [
    el('h1', {}, open.length ? 'Nearly there' : 'Ready to print'),
    open.length ? [p('Still open:'), el('ul', { class: 'plain' }, open.map(([id, n]) => el('li', {}, el('a', { href: `#${id}` }, n))))]
      : p('Open your AI app and try one of these:'),
    !open.length && el('ul', { class: 'plain' }, ['What is my printer doing?', 'Show me the camera.', 'Find me a cable clip on MakerWorld that fits my printer.', 'Slice this file for me: (the file\'s place on your PC)'].map(x => el('li', {}, `"${x}"`))),
    el('section', { class: 'part' }, el('h2', {}, 'Good to know'), el('ul', { class: 'plain' },
      el('li', {}, 'Before each print your AI shows you the time and filament, asks for your yes, and checks the plate with the camera.'),
      el('li', {}, 'The PC has to be on, awake and signed in, with Bambu Studio able to run.'),
      el('li', {}, 'Come back here any time from the Start menu: Setup and calibration.'))),
    row(btn('Open the folder with my print jobs', () => act('open_folder')), btn('Close setup', async () => { await act('close'); $('main').replaceChildren(el('h1', {}, 'Setup is closed'), p('You can close this tab.')); }, 'main')),
  ];
};

// ---------------------------------------------------------------- the plate check an AI asks for

PAGES.plate = () => {
  const out = spot();
  const look = () => out.run('Taking a picture of the build plate…', async () => {
    const r = await act('plate_look');
    const ok = tick('The build plate is on, and completely empty.', false, () => { b.disabled = !ok.input.checked; });
    const b = btn('Confirm', () => out.run('Saving…', async () => { await act('plate_confirm', { file: r.file }); return msg('good', p('Confirmed for the next 15 minutes. Tell your AI it\'s done.')); }), 'main');
    b.disabled = true;
    return [pic(r.picture, 'Camera picture of the build plate'), el('div', { class: 'pics' }, r.references.on && el('figure', {}, pic(r.references.on, ''), el('figcaption', {}, 'Your photo: plate on and empty')), r.references.off && el('figure', {}, pic(r.references.off, ''), el('figcaption', {}, 'Your photo: plate missing'))), ok, row(b, btn('New picture', look))];
  });
  look();
  return [el('h1', {}, 'Is the build plate ready?'), p('Your AI can\'t see pictures, so please look yourself before it starts a print.'), out];
};

// ----------------------------------------------------------------

const route = () => { const h = location.hash.slice(1); go(PAGES[h] ? h : nextOpen()); };
window.addEventListener('popstate', route);
(async () => {
  try { await refresh(); route(); } catch (e) { $('main').replaceChildren(msg('bad', p(e.message))); }
})();
