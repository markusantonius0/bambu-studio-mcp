import { test } from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { createLibrary } from '../lib/library.js';

test('jobs in any language are listed, and nothing outside the folder', async () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'bsm-lib-'));
  for (const n of ['20270101-120000-Módel_würfel', '20270101-120001-绕线器', '20270101-120002-cube-1', 'other']) {
    fs.mkdirSync(path.join(dir, n));
    fs.writeFileSync(path.join(dir, n, 'job.json'), '{"confirm_token":"t"}');
  }
  const lib = createLibrary({ jobsDir: dir });
  assert.deepEqual((await lib.list()).map(j => j.name), ['cube-1', '绕线器', 'Módel würfel']);
  for (const bad of ['..', '../other', '20270101-120000-../../x', '20270101-120000-a/b', '20270101-120000-a\\b', '20270101-120000-..', null, 5]) assert.equal(await lib.read(bad), null, String(bad));
});
