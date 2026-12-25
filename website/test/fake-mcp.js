// A stand-in for the printer server: speaks MCP over stdio and writes down every call.
import fs from 'node:fs';
import { createInterface } from 'node:readline';

const log = process.argv[2];
const PNG = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==';
const tool = (name, properties = {}) => ({ name, description: name, inputSchema: { type: 'object', properties } });
const tools = [tool('get_status'), tool('send_print', { job: { type: 'string' } }), tool('stop_print'), tool('set_temperature'), tool('check_build_plate'), tool('list_presets'), tool('pause_and_hold'), tool('get_camera_frame'), tool('calibrate_camera')];
const text = o => ({ content: [{ type: 'text', text: typeof o === 'string' ? o : JSON.stringify(o) }] });
const answers = {
  get_status: () => text({ state: 'idle', job: '', nozzle: 24, nozzle_target: 0, bed: 23, bed_target: 0, messages: [] }),
  check_build_plate: () => ({ content: [{ type: 'text', text: JSON.stringify({ check_id: 'plate-now' }) }, { type: 'image', data: PNG, mimeType: 'image/png' }] }),
  get_camera_frame: () => ({ content: [{ type: 'text', text: '{"camera":{}}' }, { type: 'image', data: PNG, mimeType: 'image/png' }] }),
  send_print: () => text({ sent: true, printer_started: true }),
  stop_print: a => text(a.confirm_code ? { ok: true, stopped: true } : { ok: true, confirm_code: 'abc123', would_cancel: { job: 'cube' } }),
  set_temperature: () => text({ ok: true }),
  list_presets: a => ({ content: [], structuredContent: { result: a.kind === 'process' ? ['0.20mm Standard @BBL P1S'] : ['Bambu PLA Basic @BBL P1S'] } }),
};
createInterface({ input: process.stdin }).on('line', line => {
  const m = JSON.parse(line);
  const reply = result => process.stdout.write(`${JSON.stringify({ jsonrpc: '2.0', id: m.id, result })}\n`);
  if (m.method === 'initialize') reply({ protocolVersion: '2025-06-18', capabilities: {}, serverInfo: { name: 'fake', version: '1' } });
  else if (m.method === 'tools/list') reply({ tools });
  else if (m.method === 'tools/call') {
    if (log) fs.appendFileSync(log, `${JSON.stringify([m.params.name, m.params.arguments])}\n`);
    reply((answers[m.params.name] || (() => ({ ...text('unknown tool'), isError: true })))(m.params.arguments || {}));
  }
});
