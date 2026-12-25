// Keeps a recent printer status in memory so phones never wait on Bambu Studio.
// With a smart plug set up, it is checked first (a few seconds); get_status only runs when the plug is on,
// because with the printer off it takes over a minute to give up.
import { EventEmitter } from 'node:events';

export function createMonitor({ mcp, now = Date.now, log = console, fastMs = 20_000, slowMs = 60_000, offMs = 120_000 }) {
  const events = new EventEmitter();
  events.setMaxListeners(50);
  let state = {
    plug: 'none', // none (no plug set up) | on | off | unknown
    status: null, // last get_status result
    error: null, // why status is missing
    updatedAt: 0,
    checking: false,
  };
  let lastViewer = 0;
  let timer = null;
  let stopped = false;
  let camera = null; // { base64, mime, at, info }

  const snapshot = () => ({ ...state, busy: mcp.busy() });

  function set(patch) {
    const prev = state;
    state = { ...state, ...patch };
    events.emit('status', snapshot(), prev);
  }

  async function plugState() {
    try {
      if (!(await mcp.tools()).some(t => t.name === 'printer_power')) return 'none';
      const r = await mcp.call('printer_power', { action: 'state' }, { timeoutMs: 30_000 });
      const p = String(r.data?.plug || '').toLowerCase();
      return p === 'on' || p === 'off' ? p : 'unknown';
    } catch (err) {
      log.error?.('plug state:', err.message);
      return 'unknown';
    }
  }

  async function refresh() {
    if (state.checking) return snapshot();
    set({ checking: true });
    try {
      const plug = await plugState();
      if (plug === 'off') {
        set({ plug, status: null, error: 'The printer is switched off at its smart plug.', updatedAt: now() });
        return snapshot();
      }
      try {
        const r = await mcp.call('get_status', {}, { timeoutMs: 120_000 });
        const why = r.isError || !r.data ? mcp.errorText(r) : null;
        // Another program (the user's AI app, setup) is using Bambu Studio: what was read last still counts.
        if (why && /^Bambu Studio is busy/.test(why)) set({ plug, updatedAt: state.status ? state.updatedAt : now(), error: state.status ? null : why });
        else if (why) set({ plug, status: null, error: why, updatedAt: now() });
        else set({ plug, status: r.data, error: null, updatedAt: now() });
      } catch (err) {
        set({ plug, status: null, error: `Couldn't read the printer: ${err.message}`, updatedAt: now() });
      }
      return snapshot();
    } finally {
      set({ checking: false });
    }
  }

  function interval() {
    if (state.plug === 'off') return offMs;
    const watching = now() - lastViewer < 90_000;
    const printing = state.status?.state === 'printing';
    return watching || printing ? fastMs : slowMs;
  }

  function loop() {
    if (stopped) return;
    refresh().catch(err => log.error?.('monitor:', err)).finally(() => {
      if (!stopped) timer = setTimeout(loop, interval());
    });
  }

  async function cameraFrame({ maxAgeMs = 20_000 } = {}) {
    if (camera && now() - camera.at < maxAgeMs) return camera;
    const r = await mcp.call('get_camera_frame', {}, { timeoutMs: 120_000 });
    if (r.isError || !r.images.length) throw new Error(mcp.errorText(r));
    camera = { ...r.images[0], at: now(), info: r.data?.camera || null };
    return camera;
  }

  return {
    events,
    start() { stopped = false; loop(); },
    stop() { stopped = true; clearTimeout(timer); },
    viewer() {
      const wasIdle = now() - lastViewer > 90_000;
      lastViewer = now();
      // Someone just opened the app: refresh now if the last read is stale.
      if (wasIdle && now() - state.updatedAt > fastMs && !state.checking) {
        clearTimeout(timer);
        loop();
      }
    },
    refresh,
    snapshot,
    cameraFrame,
    lastCamera: () => camera,
  };
}
