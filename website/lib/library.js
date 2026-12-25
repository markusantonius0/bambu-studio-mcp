// Sliced jobs, read straight from the MCP server's jobs/ folder (job.json + preview.png),
// so listing them never waits on Bambu Studio.
import fs from 'node:fs';
import fsp from 'node:fs/promises';
import path from 'node:path';

export const JOB_RE = /^\d{8}-\d{6}-[\p{L}\p{M}\p{N}_.\- ]{1,120}$/u;

export function createLibrary({ jobsDir }) {
  function dirOf(job) {
    if (typeof job !== 'string' || !JOB_RE.test(job) || job.includes('..')) return null;
    const d = path.join(jobsDir, job);
    return path.dirname(d) === path.resolve(jobsDir) ? d : null;
  }

  function prettyName(job) {
    return job.replace(/^\d{8}-\d{6}-/, '').replace(/[_]+/g, ' ').trim();
  }

  function createdAt(job) {
    const m = job.match(/^(\d{4})(\d{2})(\d{2})-(\d{2})(\d{2})(\d{2})/);
    return m ? new Date(+m[1], +m[2] - 1, +m[3], +m[4], +m[5], +m[6]).getTime() : null;
  }

  async function read(job) {
    const d = dirOf(job);
    if (!d) return null;
    let s;
    try { s = JSON.parse(await fsp.readFile(path.join(d, 'job.json'), 'utf8')); } catch { return null; }
    return {
      job,
      name: prettyName(job),
      created: createdAt(job),
      time_s: s.time_s ?? null,
      time_human: s.time_human ?? null,
      filament_g: Array.isArray(s.filament_g) ? s.filament_g.reduce((a, b) => a + (+b || 0), 0) : null,
      layers: s.layers ?? null,
      max_z: s.max_z ?? null,
      warnings: Array.isArray(s.warnings) ? s.warnings.slice(0, 6) : [],
      settings: s.settings_used || {},
      makerworld: !!s.makerworld,
      hasPreview: fs.existsSync(path.join(d, 'preview.png')),
      confirmToken: s.confirm_token || null,
    };
  }

  // Public view: everything except the confirm token (the server keeps that to itself).
  const pub = j => j && (({ confirmToken, ...rest }) => ({ ...rest, ready: !!confirmToken }))(j);

  async function list(limit = 40) {
    let names = [];
    try { names = (await fsp.readdir(jobsDir, { withFileTypes: true })).filter(e => e.isDirectory() && JOB_RE.test(e.name)).map(e => e.name); } catch { return []; }
    names.sort().reverse();
    const out = [];
    for (const n of names) {
      const j = await read(n);
      if (j) out.push(pub(j));
      if (out.length >= limit) break;
    }
    return out;
  }

  return {
    list,
    read,
    pub,
    dirOf,
    preview: job => { const d = dirOf(job); return d ? path.join(d, 'preview.png') : null; },
    prettyName,
  };
}
