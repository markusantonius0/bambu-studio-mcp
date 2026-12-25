// Stand-ins for the AI services, over real HTTP. `script` is a list of answers: { text, calls: [[name, args]] }.
import http from 'node:http';

export async function fakeAi(script) {
  const requests = [];
  const server = http.createServer(async (req, res) => {
    let raw = '';
    for await (const c of req) raw += c;
    const body = raw ? JSON.parse(raw) : null;
    requests.push({ url: req.url, headers: req.headers, body });
    if (req.url.includes('/models')) {
      res.setHeader('content-type', 'application/json');
      return res.end(JSON.stringify(req.url.startsWith('/v1/') && req.headers['anthropic-version']
        ? { data: [{ type: 'model', id: 'claude-opus-5-6', display_name: 'Claude Opus 5.6', created_at: '2026-01-01T00:00:00Z', max_tokens: 128000 }], has_more: false, first_id: 'a', last_id: 'a' }
        : { data: [{ id: 'local-model' }, { id: 'text-embedding-x' }] }));
    }
    const next = script.shift() || { text: 'ok' };
    if (next.status) { res.statusCode = next.status; res.setHeader('content-type', 'application/json'); return res.end(JSON.stringify({ type: 'error', error: { type: 'x', message: next.message || 'no' } })); }
    res.setHeader('content-type', 'text/event-stream');
    const say = (o, name) => res.write(`${name ? `event: ${name}\n` : ''}data: ${typeof o === 'string' ? o : JSON.stringify(o)}\n\n`);
    if (next.hang) { req.on('close', () => {}); return; }
    if (body.messages && req.url.endsWith('/messages')) {
      say({ type: 'message_start', message: { id: 'm', type: 'message', role: 'assistant', model: body.model, content: [], stop_reason: null, stop_sequence: null, usage: { input_tokens: 1, output_tokens: 1 } } }, 'message_start');
      let i = 0;
      const block = (start, deltas) => { say({ type: 'content_block_start', index: i, content_block: start }, 'content_block_start'); for (const d of deltas) say({ type: 'content_block_delta', index: i, delta: d }, 'content_block_delta'); say({ type: 'content_block_stop', index: i }, 'content_block_stop'); i++; };
      if (next.thinking) block({ type: 'thinking', thinking: '', signature: '' }, [{ type: 'signature_delta', signature: next.thinking }]);
      if (next.text) block({ type: 'text', text: '' }, [{ type: 'text_delta', text: next.text }]);
      (next.calls || []).forEach(([name, args], n) => block({ type: 'tool_use', id: `tu_${requests.length}_${n}`, name, input: {} }, [{ type: 'input_json_delta', partial_json: JSON.stringify(args) }]));
      say({ type: 'message_delta', delta: { stop_reason: next.stop || (next.calls ? 'tool_use' : 'end_turn'), stop_sequence: null }, usage: { output_tokens: 5 } }, 'message_delta');
      say({ type: 'message_stop' }, 'message_stop');
    } else {
      if (next.text) for (const part of next.text.match(/.{1,4}/gs)) say({ choices: [{ delta: { content: part } }] });
      (next.calls || []).forEach(([name, args], n) => {
        const s = typeof args === 'string' ? args : JSON.stringify(args);
        say({ choices: [{ delta: { tool_calls: [{ index: n, id: `c${requests.length}_${n}`, type: 'function', function: { name, arguments: '' }, ...(next.extra ? { extra_content: next.extra } : {}) }] } }] });
        for (const part of s.match(/.{1,7}/gs) || []) say({ choices: [{ delta: { tool_calls: [{ index: n, function: { arguments: part } }] } }] });
      });
      say({ choices: [{ delta: {}, finish_reason: next.calls ? 'tool_calls' : 'stop' }] });
      say('[DONE]');
    }
    res.end();
  });
  await new Promise(r => server.listen(0, '127.0.0.1', r));
  const base = `http://127.0.0.1:${server.address().port}`;
  return { requests, base, script, close: () => { server.closeAllConnections(); server.close(); }, cfg: p => ({ provider: p, model: p === 'anthropic' ? 'claude-opus-5-6' : 'local-model', url: p === 'anthropic' ? base : `${base}/v1`, key: 'k-123', vision: true }) };
}
