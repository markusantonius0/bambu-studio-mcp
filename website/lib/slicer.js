// Uploaded models and the slice tasks that turn them into jobs (slice_model on the MCP server).
// Slicing never prints anything: a sliced job only goes to the printer from the queue.
import crypto from 'node:crypto';
import fs from 'node:fs';
import fsp from 'node:fs/promises';
import path from 'node:path';
import { pipeline } from 'node:stream/promises';
import { Transform } from 'node:stream';

export const MODEL_EXT = ['.stl', '.3mf', '.obj', '.step', '.stp'];
export const PLATES = ['Textured PEI Plate', 'Cool Plate', 'Engineering Plate', 'High Temp Plate', 'Cool Plate (SuperTack)'];

export function safeName(name) {
  const base = path.basename(String(name || 'model')).replace(/[^\w.\- ]+/g, '_').replace(/^\.+/, '').slice(0, 100);
  return base || 'model';
}

// Turn the form's simple choices into slice_model arguments.
export function sliceArgs(file, opts = {}, defaults = {}) {
  const o = { ...defaults, ...opts };
  const args = { models: [file] };
  const isProject = path.extname(file).toLowerCase() === '.3mf';
  if (o.name) args.name = safeName(o.name).replace(/\.[^.]+$/, '').slice(0, 60);
  if (PLATES.includes(o.plate)) args.plate = o.plate;
  if (isProject && o.projectSettings) {
    args.use_project_settings = true;
    if (Number.isInteger(+o.plateIndex) && +o.plateIndex >= 1) args.plate_index = +o.plateIndex;
    return args;
  }
  if (typeof o.process === 'string' && o.process) args.process = o.process;
  if (typeof o.filament === 'string' && o.filament) args.filaments = [o.filament];
  const overrides = {};
  if (o.supports) { overrides.enable_support = 1; overrides.support_type = 'tree(auto)'; }
  if (o.brim) { overrides.brim_type = 'outer_only'; overrides.brim_width = 5; }
  const walls = Number(o.walls);
  if (Number.isInteger(walls) && walls >= 1 && walls <= 8) overrides.wall_loops = walls;
  const infill = Number(o.infill);
  if (Number.isFinite(infill) && infill >= 0 && infill <= 100) overrides.sparse_infill_density = `${Math.round(infill)}%`;
  if (Object.keys(overrides).length) args.overrides = overrides;
  args.orient = o.orient === 'as_is' ? 'as_is' : 'auto';
  return args;
}

export function createSlicer({ mcp, dataDir, library, getDefaults = () => ({}), onChange = () => {}, log = console }) {
  const upDir = path.join(dataDir, 'uploads');
  const tasks = new Map(); // id -> task

  async function saveUpload(name, body, maxBytes) {
    const ext = path.extname(name).toLowerCase();
    if (!MODEL_EXT.includes(ext)) {
      const err = new Error(`That file type isn't supported. Use ${MODEL_EXT.join(', ')}.`);
      err.status = 415;
      throw err;
    }
    const id = crypto.randomBytes(6).toString('hex');
    const dir = path.join(upDir, id);
    await fsp.mkdir(dir, { recursive: true });
    const file = path.join(dir, safeName(name));
    let total = 0;
    const limit = new Transform({
      transform(chunk, _e, cb) {
        total += chunk.length;
        if (total > maxBytes) { const e = new Error('That file is over 100 MB.'); e.status = 413; return cb(e); }
        cb(null, chunk);
      },
    });
    try {
      await pipeline(body, limit, fs.createWriteStream(file));
    } catch (err) {
      await fsp.rm(dir, { recursive: true, force: true });
      throw err;
    }
    if (total === 0) { await fsp.rm(dir, { recursive: true, force: true }); const e = new Error('The file was empty.'); e.status = 400; throw e; }
    return { id, file, name: path.basename(file), size: total };
  }

  function pub(t) {
    return { id: t.id, name: t.name, status: t.status, startedAt: t.startedAt, endedAt: t.endedAt || null, error: t.error || null, job: t.job || null, options: t.options };
  }

  function start(upload, options) {
    const id = crypto.randomBytes(6).toString('hex');
    const t = { id, name: upload.name, status: 'slicing', startedAt: Date.now(), options };
    tasks.set(id, t);
    onChange(pub(t));
    const args = sliceArgs(upload.file, { name: upload.name.replace(/\.[^.]+$/, ''), ...options }, getDefaults());
    mcp.call('slice_model', args, { timeoutMs: 20 * 60_000 }).then(r => {
      const data = Array.isArray(r.data) ? r.data[0] : r.data;
      if (r.isError || !data || data.error || !data.job_dir) {
        t.status = 'failed';
        t.error = data?.studio_message || data?.error || mcp.errorText(r);
      } else {
        t.status = 'done';
        t.job = path.basename(data.job_dir);
      }
    }).catch(err => {
      t.status = 'failed';
      t.error = `Slicing failed: ${err.message}`;
      log.error?.('slice:', err);
    }).finally(() => {
      t.endedAt = Date.now();
      onChange(pub(t));
    });
    return pub(t);
  }

  return {
    saveUpload,
    start,
    list: () => [...tasks.values()].filter(t => t.status === 'slicing' || Date.now() - (t.endedAt || 0) < 30 * 60_000).map(pub).reverse(),
    dismiss: id => tasks.delete(id),
  };
}
