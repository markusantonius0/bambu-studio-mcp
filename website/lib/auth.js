// Sign-in with one password, for this PC and phones on the home network.
import crypto from 'node:crypto';
import os from 'node:os';

const COOKIE = 'bambu_site';
const DAYS = 30;
const FREE_TRIES = 5;

export function checkPassword(password, rec) {
  if (!rec?.hash) return false;
  const want = Buffer.from(rec.hash, 'base64');
  const got = crypto.scryptSync(String(password), Buffer.from(rec.salt, 'base64'), want.length, { N: rec.n, r: rec.r, p: rec.p, maxmem: 128 * rec.n * rec.r * 2 });
  return crypto.timingSafeEqual(got, want);
}

// Wrong tries slow down: five are free, then 5 s, 10 s, 20 s ... up to 15 minutes. Counted per address and over all.
export function createLimiter(now = Date.now) {
  const seen = new Map();
  const wait = r => (!r || r.n < FREE_TRIES ? 0 : Math.max(0, r.at + Math.min(15 * 60_000, 5000 * 2 ** (r.n - FREE_TRIES)) - now()));
  const get = k => { const r = seen.get(k); if (r && now() - r.at > 3600_000) { seen.delete(k); return null; } return r; };
  return {
    waitMs: ip => Math.max(wait(get(ip)), wait(get('*') && { ...get('*'), n: get('*').n - 15 })),
    fail(ip) { for (const k of [ip, '*']) { const r = get(k) || { n: 0 }; seen.set(k, { n: r.n + 1, at: now() }); } },
    ok(ip) { seen.delete(ip); },
  };
}

const sign = (key, text) => crypto.createHmac('sha256', key).update(text).digest('base64url');

export function makeCookie(key, now = Date.now()) {
  const until = String(now + DAYS * 86400_000);
  return `${COOKIE}=${until}.${sign(key, until)}; HttpOnly; SameSite=Strict; Path=/; Max-Age=${DAYS * 86400}`;
}
export const clearCookie = `${COOKIE}=; HttpOnly; SameSite=Strict; Path=/; Max-Age=0`;

export function signedIn(header, key, now = Date.now()) {
  const v = String(header || '').split(';').map(c => c.trim()).find(c => c.startsWith(`${COOKIE}=`))?.slice(COOKIE.length + 1);
  if (!v || !key) return false;
  const [until, mac] = v.split('.');
  const want = Buffer.from(sign(key, until));
  const got = Buffer.from(mac || '');
  return want.length === got.length && crypto.timingSafeEqual(want, got) && Number(until) > now;
}

// Only this PC's own names and home addresses. A web page elsewhere could otherwise point its own name here.
export function hostOk(host, port, names = [os.hostname()]) {
  const m = String(host || '').toLowerCase().match(/^([a-z0-9.-]+)(?::(\d+))?$/);
  if (!m || (m[2] || '80') !== String(port)) return false;
  const h = m[1];
  if (h === 'localhost' || h === '127.0.0.1') return true;
  if (/^(192\.168\.\d{1,3}\.\d{1,3}|10\.\d{1,3}\.\d{1,3}\.\d{1,3}|172\.(1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3})$/.test(h)) return true;
  return names.some(n => [n, `${n}.local`, `${n}.lan`, `${n}.home`].map(x => x.toLowerCase()).includes(h));
}

// A page on another site can't change anything here.
export const originOk = req => ['GET', 'HEAD'].includes(req.method) || req.headers.origin === `http://${req.headers.host}`;
