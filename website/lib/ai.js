// Talk to the AI the user chose: Claude through Anthropic's SDK, or anything that speaks OpenAI's
// chat completions (OpenAI, Gemini, Ollama, LM Studio, others). One `run` = one answer, tools included.
import Anthropic from '@anthropic-ai/sdk';

export const PROVIDERS = {
  anthropic: { name: 'Claude (Anthropic)', needsKey: true, url: 'https://api.anthropic.com' },
  openai: { name: 'OpenAI', needsKey: true, url: 'https://api.openai.com/v1' },
  gemini: { name: 'Gemini (Google)', needsKey: true, url: 'https://generativelanguage.googleapis.com/v1beta/openai' },
  ollama: { name: 'Ollama on this PC', needsKey: false, url: 'http://127.0.0.1:11434/v1' },
  lmstudio: { name: 'LM Studio on this PC', needsKey: false, url: 'http://127.0.0.1:1234/v1' },
  other: { name: 'Another OpenAI-style address', needsKey: false, url: '' },
};
const MAX_TURNS = 40;
const PREFERRED = 'claude-opus-5-6';

const fail = (message, status) => Object.assign(new Error(message), { status });

// ---------------------------------------------------------------- Claude

const claude = cfg => new Anthropic({ apiKey: cfg.key, authToken: null, baseURL: cfg.url || PROVIDERS.anthropic.url });

function claudeError(err) {
  if (err instanceof Anthropic.APIUserAbortError) return err;
  if (err instanceof Anthropic.AuthenticationError) return fail('Anthropic didn\'t accept the API key.');
  if (err instanceof Anthropic.NotFoundError) return fail('Anthropic doesn\'t know that model. Choose another in Settings.');
  if (err instanceof Anthropic.RateLimitError) return fail('Anthropic\'s rate limit was reached. Try again in a minute.');
  if (err instanceof Anthropic.APIConnectionError) return fail('Anthropic couldn\'t be reached. Is the PC online?');
  if (err instanceof Anthropic.APIError) return fail(`Anthropic answered: ${err.error?.error?.message || err.message}`);
  return err;
}

async function runClaude(cfg, { system, tools, history, onEvent, callTool, signal, maxTurns }) {
  const client = claude(cfg);
  const defs = tools.map(t => ({ name: t.name, description: t.description, input_schema: t.inputSchema }));
  let text = '';
  for (let turn = 0; turn < maxTurns; turn++) {
    let msg;
    try {
      const stream = client.messages.stream({
        model: cfg.model, max_tokens: Math.min(cfg.maxTokens || 32_000, 32_000), system, messages: history,
        cache_control: { type: 'ephemeral' }, ...(defs.length ? { tools: defs } : {}),
      }, { signal });
      onEvent({ type: 'turn' });
      stream.on('text', t => onEvent({ type: 'text', text: t }));
      msg = await stream.finalMessage();
    } catch (err) { throw claudeError(err); }
    if (msg.stop_reason === 'refusal') throw fail('Claude declined to answer that.');
    // The whole content goes back unchanged: thinking blocks are only valid that way.
    history.push({ role: 'assistant', content: msg.content });
    text = msg.content.filter(b => b.type === 'text').map(b => b.text).join('');
    const calls = msg.content.filter(b => b.type === 'tool_use');
    if (msg.stop_reason === 'pause_turn') continue;
    if (msg.stop_reason !== 'tool_use' || !calls.length) {
      // A cut-off answer can hold calls that never ran; each still needs an answer in the history.
      if (calls.length) history.push({ role: 'user', content: calls.map(c => ({ type: 'tool_result', tool_use_id: c.id, is_error: true, content: 'Not run: the answer was cut off.' })) });
      return text;
    }
    const content = [];
    for (const c of calls) {
      const r = await callTool(c.name, c.input);
      content.push({ type: 'tool_result', tool_use_id: c.id, ...(r.isError ? { is_error: true } : {}), content: [
        ...r.texts.map(t => ({ type: 'text', text: t || ' ' })),
        ...(cfg.vision === false ? [] : r.images.map(i => ({ type: 'image', source: { type: 'base64', media_type: i.mime, data: i.base64 } }))),
      ] });
    }
    history.push({ role: 'user', content });
  }
  throw fail('That took too many steps. Try asking for less at once.');
}

// ---------------------------------------------------------------- OpenAI-style

const headers = cfg => ({ 'Content-Type': 'application/json', ...(cfg.key ? { Authorization: `Bearer ${cfg.key}` } : {}) });

async function request(cfg, path, init = {}) {
  let res;
  try { res = await fetch(`${cfg.url.replace(/\/+$/, '')}${path}`, { ...init, headers: headers(cfg), redirect: 'error' }); } catch (err) {
    if (err.name === 'AbortError') throw err;
    throw fail(`${PROVIDERS[cfg.provider].name} couldn't be reached at ${cfg.url}.`);
  }
  if (res.ok) return res;
  const body = await res.text().catch(() => '');
  let why = body.slice(0, 300);
  try { const d = JSON.parse(body); const e = Array.isArray(d) ? d[0]?.error : d.error; why = e?.message || (typeof e === 'string' ? e : why); } catch { /* plain text */ }
  if (res.status === 401 || res.status === 403) throw fail(`${PROVIDERS[cfg.provider].name} didn't accept the API key.`);
  throw fail(`${PROVIDERS[cfg.provider].name} answered ${res.status}: ${why}`);
}

async function* events(res) {
  const dec = new TextDecoder();
  let buf = '';
  for await (const chunk of res.body) {
    buf += dec.decode(chunk, { stream: true });
    let i;
    while ((i = buf.indexOf('\n')) >= 0) {
      const line = buf.slice(0, i).trim();
      buf = buf.slice(i + 1);
      if (!line.startsWith('data:')) continue;
      const data = line.slice(5).trim();
      if (data === '[DONE]') return;
      try { yield JSON.parse(data); } catch { /* keep-alive or half a line */ }
    }
  }
}

// Put streamed pieces of a tool call together. Unknown fields are kept: Gemini needs its own ones sent back.
function mergeCall(calls, d) {
  const i = d.index ?? (d.id ? calls.length : Math.max(calls.length - 1, 0));
  const c = (calls[i] ||= { id: '', type: 'function', function: { name: '', arguments: '' } });
  for (const [k, v] of Object.entries(d)) if (!['index', 'function', 'id', 'type'].includes(k)) c[k] = v;
  if (d.id) c.id = d.id;
  if (d.function?.name) c.function.name += d.function.name;
  if (d.function?.arguments) c.function.arguments += d.function.arguments;
}

async function runOpenAi(cfg, { system, tools, history, onEvent, callTool, signal, maxTurns }) {
  const defs = tools.map(t => ({ type: 'function', function: { name: t.name, description: t.description, parameters: t.inputSchema } }));
  for (let turn = 0; turn < maxTurns; turn++) {
    const res = await request(cfg, '/chat/completions', {
      method: 'POST', signal,
      body: JSON.stringify({ model: cfg.model, stream: true, messages: [{ role: 'system', content: system }, ...history], ...(defs.length ? { tools: defs } : {}) }),
    });
    onEvent({ type: 'turn' });
    let text = '', finish = null;
    const calls = [];
    for await (const e of events(res)) {
      if (e.error) throw fail(`${PROVIDERS[cfg.provider].name}: ${e.error.message || e.error}`);
      const ch = e.choices?.[0];
      if (ch?.delta?.content) { text += ch.delta.content; onEvent({ type: 'text', text: ch.delta.content }); }
      for (const d of ch?.delta?.tool_calls || []) mergeCall(calls, d);
      finish = ch?.finish_reason || finish;
    }
    const got = calls.filter(c => c?.function.name);
    got.forEach((c, n) => { c.id ||= `call_${turn}_${n}`; });
    history.push({ role: 'assistant', content: text || (got.length ? null : ''), ...(got.length ? { tool_calls: got } : {}) });
    if (!got.length) return text;
    const pictures = [];
    for (const c of got) {
      let r, input = null;
      try { input = c.function.arguments.trim() ? JSON.parse(c.function.arguments) : {}; } catch { /* broken JSON */ }
      if (finish === 'length' || !input || typeof input !== 'object' || Array.isArray(input)) r = { texts: ['Not run: the arguments were not complete JSON. Send the call again.'], images: [], isError: true };
      else r = await callTool(c.function.name, input);
      const shown = cfg.vision === false ? 0 : r.images.length;
      history.push({ role: 'tool', tool_call_id: c.id, content: [...r.texts, ...(r.images.length && !shown ? ['(The user can see the picture; you can\'t.)'] : [])].join('\n') || 'done' });
      if (shown) pictures.push({ type: 'text', text: `Picture${shown > 1 ? 's' : ''} from ${c.function.name}:` }, ...r.images.map(i => ({ type: 'image_url', image_url: { url: `data:${i.mime};base64,${i.base64}` } })));
    }
    // Tool answers can only hold text here, so pictures follow as a message of their own.
    if (pictures.length) history.push({ role: 'user', content: pictures });
  }
  throw fail('That took too many steps. Try asking for less at once.');
}

// ----------------------------------------------------------------

// history: the provider's own message list, added to in place. callTool(name, input) -> { texts, images, isError }.
export function run(cfg, o) {
  const opts = { tools: [], history: [], onEvent: () => {}, maxTurns: MAX_TURNS, ...o };
  return cfg.provider === 'anthropic' ? runClaude(cfg, opts) : runOpenAi(cfg, opts);
}

export async function listModels(cfg) {
  if (cfg.provider === 'anthropic') {
    try {
      const out = [];
      for await (const m of claude(cfg).models.list({ limit: 100 })) out.push({ id: m.id, name: m.display_name || m.id, maxTokens: m.max_tokens || null });
      return { models: out, suggested: out.some(m => m.id === PREFERRED) ? PREFERRED : out[0]?.id || '' };
    } catch (err) { throw claudeError(err); }
  }
  const d = await (await request(cfg, '/models', { signal: AbortSignal.timeout(15_000) })).json();
  const models = (d.data || []).map(m => ({ id: String(m.id).replace(/^models\//, ''), name: String(m.id).replace(/^models\//, '') }))
    .filter(m => !/embed|whisper|tts|dall-e|image|audio|realtime|moderation|transcribe|sora|veo|imagen/i.test(m.id)).sort((a, b) => a.id.localeCompare(b.id));
  return { models, suggested: models.length === 1 ? models[0].id : '' };
}
