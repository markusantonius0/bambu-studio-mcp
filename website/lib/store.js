// Tiny JSON file store: read once, write atomically (temp file + rename) on every change.
import fs from 'node:fs';
import path from 'node:path';

export function jsonStore(file, fallback) {
  let value;
  try { value = JSON.parse(fs.readFileSync(file, 'utf8')); } catch { value = structuredClone(fallback); }
  return {
    get: () => value,
    set(v) {
      value = v;
      fs.mkdirSync(path.dirname(file), { recursive: true });
      const tmp = `${file}.${process.pid}.tmp`;
      fs.writeFileSync(tmp, JSON.stringify(v, null, 2));
      fs.renameSync(tmp, file);
      return value;
    },
    update(fn) { return this.set(fn(structuredClone(value))); },
  };
}
