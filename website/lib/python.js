// Short calls to the Python side: the printer's details, and keeping keys encrypted for the Windows user.
import { spawn } from 'node:child_process';

export function runPython([command, ...args], input = '', timeoutMs = 30_000) {
  return new Promise((resolve, reject) => {
    const p = spawn(command, args, { stdio: ['pipe', 'pipe', 'pipe'], windowsHide: true });
    const out = [], err = [];
    const t = setTimeout(() => { p.kill(); reject(new Error('That took too long.')); }, timeoutMs);
    p.stdout.on('data', d => out.push(d));
    p.stderr.on('data', d => err.push(d));
    p.on('error', e => { clearTimeout(t); reject(e); });
    p.on('close', code => {
      clearTimeout(t);
      if (code) reject(new Error(Buffer.concat(err).toString('utf8').trim().split('\n').at(-1) || 'It failed.'));
      else resolve(Buffer.concat(out).toString('utf8'));
    });
    p.stdin.on('error', () => {});
    p.stdin.end(input);
  });
}
