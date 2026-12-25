// The website's settings: slicing defaults and the chosen AI. The API key is kept encrypted for the
// Windows user, is only opened in memory, and is never sent to the browser.
import crypto from 'node:crypto';
import fs from 'node:fs';
import path from 'node:path';
import { listModels, PROVIDERS } from './ai.js';
import { look } from './chat.js';
import { PLATES } from './slicer.js';
import { jsonStore } from './store.js';

const LOCAL = /^https?:\/\/(localhost|127\.0\.0\.1|\[::1\]|192\.168\.\d+\.\d+|10\.\d+\.\d+\.\d+|172\.(1[6-9]|2\d|3[01])\.\d+\.\d+|[a-z0-9-]+(\.local|\.lan|\.home)?)(:\d+)?(\/|$)/i;
const bad = (m, status = 400) => Object.assign(new Error(m), { status });

export function createSettings({ dataDir, assetsDir, protect, unprotect, getInfo }) {
  const store = jsonStore(path.join(dataDir, 'settings.json'), { defaults: {}, ai: { provider: '', model: '', url: '', key: '', vision: null } });
  let opened = null; // { blob, key }

  const ai = () => ({ provider: '', model: '', url: '', key: '', vision: null, maxTokens: null, ...store.get().ai });

  function defaults() {
    const p = getInfo()?.presets || {};
    const d = store.get().defaults || {};
    const same = d.machine && d.machine === p.machine; // presets chosen for another printer don't fit
    return { process: (same && d.process) || p.process || '', filament: (same && d.filament) || p.filament || '', plate: (same && d.plate) || p.plate || '', supports: !!d.supports, brim: !!d.brim };
  }

  async function config() {
    const a = ai();
    if (!a.provider || !a.model) return null;
    if (a.key && opened?.blob !== a.key) opened = { blob: a.key, key: await unprotect(a.key) };
    return { provider: a.provider, model: a.model, url: a.url || PROVIDERS[a.provider].url, key: a.key ? opened.key : '', vision: a.vision, maxTokens: a.maxTokens };
  }

  return {
    config,
    canJudge: () => ai().vision === true,
    // What the browser may see: never the key.
    view() {
      const a = ai();
      return { defaults: defaults(), ai: { provider: a.provider, model: a.model, url: a.url, hasKey: !!a.key, vision: a.vision }, providers: Object.entries(PROVIDERS).map(([id, p]) => ({ id, name: p.name, needsKey: p.needsKey, needsUrl: !p.url })) };
    },
    setDefaults(d) {
      const cur = defaults();
      const str = (v, x) => (typeof v === 'string' && v && v.length < 120 ? v : x);
      store.update(s => ({ ...s, defaults: {
        machine: getInfo()?.presets?.machine || '', process: str(d.process, cur.process), filament: str(d.filament, cur.filament),
        plate: PLATES.includes(d.plate) ? d.plate : cur.plate,
        supports: typeof d.supports === 'boolean' ? d.supports : cur.supports, brim: typeof d.brim === 'boolean' ? d.brim : cur.brim,
      } }));
    },
    // Connect to a provider and list its models. Nothing is saved unless that works.
    async connect({ provider, key = '', url = '' }) {
      if (!provider) { store.update(s => ({ ...s, ai: { provider: '', model: '', url: '', key: '', vision: null } })); return { models: [] }; }
      const p = Object.hasOwn(PROVIDERS, provider) ? PROVIDERS[provider] : null;
      if (!p) throw bad('Unknown AI.');
      const cur = ai();
      const own = ['ollama', 'lmstudio', 'other'].includes(provider) ? String(url).trim().replace(/\/+$/, '') : '';
      if (own && !/^https?:\/\/[^\s/]+/.test(own)) throw bad('The address should start with http:// or https://');
      if (own.startsWith('http://') && !LOCAL.test(own)) throw bad('Use https:// for an address outside your home, or your chat could be read on the way.');
      const target = own || p.url;
      if (!target) throw bad('Enter the address.');
      const typed = String(key).trim();
      const sameTarget = cur.provider === provider && (cur.url || p.url) === target;
      const plain = typed || (sameTarget && cur.key ? await unprotect(cur.key) : ''); // a saved key never goes to a new address
      if (p.needsKey && !plain) throw bad('Enter an API key.');
      const r = await listModels({ provider, key: plain, url: target }).catch(e => { throw bad(e.message, 409); });
      if (!r.models.length) throw bad('Connected, but there are no models. Load or download one first.', 409);
      const keep = sameTarget && r.models.some(m => m.id === cur.model);
      const model = keep ? cur.model : r.suggested;
      store.update(s => ({ ...s, ai: { provider, url: own, key: '', model, vision: keep ? cur.vision : null, maxTokens: r.models.find(m => m.id === model)?.maxTokens || null } }));
      if (plain) { const blob = await protect(plain); store.update(s => ({ ...s, ai: { ...s.ai, key: blob } })); }
      return r;
    },
    async models() { const c = ai().provider ? { ...ai(), url: ai().url || PROVIDERS[ai().provider].url, key: ai().key ? await unprotect(ai().key) : '' } : null; return c ? listModels(c) : { models: [] }; },
    setModel(id, maxTokens) {
      if (typeof id !== 'string' || !id || id.length > 200) throw bad('Choose a model.');
      store.update(s => ({ ...s, ai: { ...s.ai, model: id, vision: null, maxTokens: Number(maxTokens) || null } }));
    },
    // Show it a picture of a number: only an AI that reads it may judge the build plate.
    async test() {
      const c = await config();
      if (!c) throw bad('Choose an AI and a model first.');
      const files = fs.readdirSync(assetsDir).filter(f => /^see-\d+\.png$/.test(f));
      const file = files[crypto.randomInt(files.length)];
      const picture = { mime: 'image/png', base64: fs.readFileSync(path.join(assetsDir, file)).toString('base64') };
      let vision = false, answers = false, why = '';
      try { const t = await look(c, 'Which number is written in this picture? Answer with the number only.', [picture], AbortSignal.timeout(120_000)); answers = true; vision = t.replace(/\D/g, '') === file.match(/\d+/)[0]; } catch (e) { why = e.message; }
      if (!answers) { // perhaps it only refuses pictures
        try { await look(c, 'Answer with the word OK.', [], AbortSignal.timeout(120_000)); answers = true; } catch (e) { throw bad(e.message || why, 409); }
      }
      store.update(s => ({ ...s, ai: { ...s.ai, vision } }));
      return { answers, vision };
    },
  };
}
