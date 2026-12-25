// One long-lived MCP server, called one tool at a time: the tools drive a single Bambu Studio window.
// MCP over stdio is one JSON message per line, so no library is needed for the few calls used here.
import { spawn } from 'node:child_process';
import { createInterface } from 'node:readline';

export function createMcp({ command, args, env = process.env, log = console }) {
  let conn = null; // { child, pending, ready, tools }
  let chain = Promise.resolve();
  let busy = null; // { tool, since }

  function connect() {
    if (conn) return conn.ready;
    const child = spawn(command, args, { env, stdio: ['pipe', 'pipe', 'pipe'], windowsHide: true });
    const c = { child, pending: new Map(), next: 1, tools: [] };
    conn = c;
    const end = why => {
      if (conn === c) conn = null;
      for (const p of c.pending.values()) p.reject(new Error(why));
      c.pending.clear();
    };
    child.on('error', err => end(`The printer server didn't start: ${err.message}`));
    child.on('exit', () => end('The printer server closed.'));
    child.stdin.on('error', () => {});
    child.stderr.on('data', d => { const s = String(d).trim(); if (s) log.error?.(`[mcp] ${s.slice(0, 500)}`); });
    createInterface({ input: child.stdout }).on('line', line => {
      let m;
      try { m = JSON.parse(line); } catch { return; }
      const p = m.id != null && !m.method ? c.pending.get(m.id) : null;
      if (p) { c.pending.delete(m.id); if (m.error) p.reject(new Error(m.error.message)); else p.resolve(m.result); }
      else if (m.id != null && m.method) c.write({ id: m.id, error: { code: -32601, message: 'not supported' } });
    });
    c.write = m => child.stdin.write(`${JSON.stringify({ jsonrpc: '2.0', ...m })}\n`);
    c.ask = (method, params, timeoutMs) => new Promise((resolve, reject) => {
      const id = c.next++;
      const t = setTimeout(() => { c.pending.delete(id); reject(new Error(`${method === 'tools/call' ? params.name : method} timed out`)); }, timeoutMs);
      c.pending.set(id, { resolve: v => { clearTimeout(t); resolve(v); }, reject: e => { clearTimeout(t); reject(e); } });
      c.write({ id, method, params });
    });
    c.ready = (async () => {
      await c.ask('initialize', { protocolVersion: '2025-06-18', capabilities: {}, clientInfo: { name: 'bambu-studio-website', version: '1.0.0' } }, 60_000);
      c.write({ method: 'notifications/initialized' });
      let cursor;
      do {
        const r = await c.ask('tools/list', cursor ? { cursor } : {}, 30_000);
        c.tools.push(...r.tools);
        cursor = r.nextCursor;
      } while (cursor);
      return c;
    })();
    c.ready.catch(() => { if (conn === c) { conn = null; child.kill(); } });
    return c.ready;
  }

  // { data, texts, images, isError }. data: the first JSON object or array found.
  function parse(res) {
    const texts = [], images = [];
    let data = res.structuredContent?.result ?? res.structuredContent ?? null;
    for (const block of res.content || []) {
      if (block.type === 'text') {
        texts.push(block.text);
        if (data == null) { try { data = JSON.parse(block.text); } catch { /* plain text */ } }
      } else if (block.type === 'image') images.push({ mime: block.mimeType || 'image/png', base64: block.data });
    }
    return { data, texts, images, isError: !!res.isError };
  }

  // Queue a tool call. Slicing and sending can take several minutes.
  function call(tool, args = {}, { timeoutMs = 180_000 } = {}) {
    const run = async () => {
      busy = { tool, since: Date.now() };
      try {
        const c = await connect();
        try { return parse(await c.ask('tools/call', { name: tool, arguments: args }, timeoutMs)); }
        catch (err) { if (/timed out/.test(err.message)) c.child.kill(); throw err; } // wedged: the next call starts a fresh one
      } finally { busy = null; }
    };
    const p = chain.then(run, run);
    chain = p.catch(() => {});
    return p;
  }

  // The tool's own text for a failed result.
  function errorText(r) {
    if (!r) return 'No answer from the printer server.';
    if (r.data?.error) return String(r.data.error);
    return (r.texts.join(' ') || 'The printer server reported an error.').replace(/^Error executing tool \w+:?\s*/, '').slice(0, 600) || 'The printer server reported an error.';
  }

  return { call, errorText, busy: () => busy && { ...busy }, tools: async () => (await connect()).tools, close() { conn?.child.kill(); } };
}
