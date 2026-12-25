import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createLimiter, hostOk, makeCookie, signedIn } from '../lib/auth.js';

test('cookies can\'t be made up, changed or used for ever', () => {
  const c = makeCookie('key', 1000).split(';')[0];
  assert.ok(signedIn(c, 'key', 2000));
  assert.ok(!signedIn(c, 'other key', 2000) && !signedIn(c, 'key', 1000 + 31 * 86400_000) && !signedIn(c, '', 2000));
  assert.ok(!signedIn(c.replace(/=\d/, '=9'), 'key', 2000) && !signedIn('bambu_site=1.x', 'key', 0) && !signedIn('', 'key'));
});

test('only this PC and home addresses', () => {
  for (const h of ['localhost:8128', '127.0.0.1:8128', '192.168.1.5:8128', '10.0.0.2:8128', 'MyPC:8128', 'mypc.local:8128']) assert.ok(hostOk(h, 8128, ['MyPC']), h);
  for (const h of ['evil.example:8128', 'localhost.evil.example:8128', '8.8.8.8:8128', 'localhost', 'localhost:1', '', undefined, '192.168.1.5.evil.com:8128']) assert.ok(!hostOk(h, 8128, ['MyPC']), String(h));
});

test('wrong passwords slow down, per address and over all', () => {
  let t = 0;
  const l = createLimiter(() => t);
  for (let i = 0; i < 4; i++) l.fail('a');
  assert.equal(l.waitMs('a'), 0);
  l.fail('a');
  assert.equal(l.waitMs('a'), 5000);
  assert.equal(l.waitMs('b'), 0);
  t += 5000; l.fail('a');
  assert.equal(l.waitMs('a'), 10_000);
  for (let i = 0; i < 20; i++) l.fail(`x${i}`);
  assert.ok(l.waitMs('new') > 0, 'many addresses at once');
  t += 3700_000;
  assert.equal(l.waitMs('a'), 0);
});
