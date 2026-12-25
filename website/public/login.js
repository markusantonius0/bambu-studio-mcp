'use strict';
const $ = id => document.getElementById(id);
$('login').addEventListener('submit', async e => {
  e.preventDefault();
  $('error').hidden = true;
  $('go').disabled = true;
  try {
    const r = await fetch('/api/login', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ password: $('password').value }) });
    if (r.ok) { location.replace('/'); return; }
    throw new Error((await r.json().catch(() => ({}))).error || 'Signing in didn\'t work.');
  } catch (err) {
    $('error').textContent = err instanceof TypeError ? 'No connection to the PC.' : err.message;
    $('error').hidden = false;
    $('password').select();
  } finally { $('go').disabled = false; }
});
