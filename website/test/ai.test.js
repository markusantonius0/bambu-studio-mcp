import { test } from 'node:test';
import assert from 'node:assert/strict';
import { listModels, run } from '../lib/ai.js';
import { fakeAi } from './fake-ai.js';

const tools = [{ name: 'get_camera_frame', description: 'a picture', inputSchema: { type: 'object', properties: {} } }];
const picture = async () => ({ texts: ['{"at":1}'], images: [{ mime: 'image/png', base64: 'QUJD' }], isError: false });

for (const provider of ['anthropic', 'ollama']) {
  test(`${provider}: words, a tool with a picture, and the history for the next question`, async () => {
    const ai = await fakeAi([{ text: 'Let me look.', thinking: 'sig-1', calls: [['get_camera_frame', {}]] }, { text: 'It looks fine.' }]);
    const history = [{ role: 'user', content: 'How is it?' }], seen = [];
    const text = await run(ai.cfg(provider), { system: 'S', tools, history, callTool: picture, onEvent: e => seen.push(e) });
    assert.equal(text, 'It looks fine.');
    assert.equal(seen.filter(e => e.type === 'text').map(e => e.text).join(''), 'Let me look.It looks fine.');
    const second = JSON.stringify(ai.requests[1].body);
    assert.match(second, /QUJD/, 'the picture reaches the AI');
    assert.equal(history.at(-1).role, 'assistant');
    if (provider === 'anthropic') {
      assert.match(second, /sig-1/, 'thinking goes back unchanged');
      for (const k of ['temperature', 'top_p', 'tool_choice']) assert.ok(!(k in ai.requests[0].body));
    }
    assert.equal(ai.requests[0].headers.authorization, 'Bearer k-123');
    ai.close();
  });
}

test('an AI that can\'t see pictures isn\'t sent any', async () => {
  const ai = await fakeAi([{ calls: [['get_camera_frame', {}]] }, { text: 'ok' }]);
  await run({ ...ai.cfg('ollama'), vision: false }, { system: 'S', tools, history: [{ role: 'user', content: 'x' }], callTool: picture });
  assert.doesNotMatch(JSON.stringify(ai.requests[1].body), /QUJD/);
  ai.close();
});

test('fields a service adds to a tool call are sent back (Gemini needs its signature)', async () => {
  const ai = await fakeAi([{ calls: [['get_camera_frame', {}]], extra: { google: { thought_signature: 'zz' } } }, { text: 'ok' }]);
  await run(ai.cfg('ollama'), { system: 'S', tools, history: [{ role: 'user', content: 'x' }], callTool: picture });
  assert.match(JSON.stringify(ai.requests[1].body), /thought_signature":"zz/);
  ai.close();
});

test('broken arguments never reach the printer', async () => {
  const ai = await fakeAi([{ calls: [['get_camera_frame', '{"a": ']] }, { text: 'ok' }]);
  let ran = 0;
  await run(ai.cfg('ollama'), { system: 'S', tools, history: [{ role: 'user', content: 'x' }], callTool: async () => { ran++; return picture(); } });
  assert.equal(ran, 0);
  ai.close();
});

test('a cut-off Claude answer runs no tools and stays usable', async () => {
  const ai = await fakeAi([{ calls: [['get_camera_frame', {}]], stop: 'max_tokens' }]);
  const history = [{ role: 'user', content: 'x' }];
  await run(ai.cfg('anthropic'), { system: 'S', tools, history, callTool: () => assert.fail('must not run') });
  assert.equal(history.at(-1).content[0].type, 'tool_result');
  ai.close();
});

test('plain messages for a wrong key and a refusal', async () => {
  const ai = await fakeAi([{ status: 401 }, { status: 401 }, { text: '', stop: 'refusal' }]);
  const ask = p => run(ai.cfg(p), { system: 'S', history: [{ role: 'user', content: 'x' }] });
  await assert.rejects(ask('anthropic'), /didn't accept the API key/);
  await assert.rejects(ask('ollama'), /didn't accept the API key/);
  await assert.rejects(ask('anthropic'), /declined/);
  ai.close();
  await assert.rejects(run({ provider: 'ollama', model: 'm', url: 'http://127.0.0.1:9/v1', key: '' }, { system: 'S', history: [] }), /couldn't be reached/);
});

test('model lists', async () => {
  const ai = await fakeAi([]);
  assert.deepEqual(await listModels(ai.cfg('anthropic')), { models: [{ id: 'claude-opus-5-6', name: 'Claude Opus 5.6', maxTokens: 128000 }], suggested: 'claude-opus-5-6' });
  assert.deepEqual((await listModels(ai.cfg('ollama'))).models.map(m => m.id), ['local-model']);
  ai.close();
});
