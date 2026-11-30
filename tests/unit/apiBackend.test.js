// ── SPA backend probe + routed fetch — unit tests (node env) ───────────
// Verifies the three deployment postures from src/lib/apiBackend.js:
// local backend, cross-origin canonical fallback, and no backend (direct
// mode, byte-for-byte pre-proxy behavior) — plus the arenaProxyDown
// annotation that lets the UI tell relay failures from CORS blocks.
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { CANONICAL_BACKEND } from '../../shared/backend.js';

let routedFetch, ensureProbed, _testReset;

async function freshModule() {
  vi.resetModules();
  ({ routedFetch, ensureProbed, _testReset } = await import('../../src/lib/apiBackend.js'));
}

const HEALTH = { ok: true, service: 'benchmark-arena-backend' };
const jsonResponse = (body, status = 200) => new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } });

// Dispatch-table fetch: entries are exact URL strings → Response | 'throw'.
function stubFetch(routes) {
  const calls = [];
  const f = vi.fn(async (url) => {
    const key = String(url);
    calls.push(key);
    const r = routes[key] ?? routes['*'];
    if (!r) return new Response('not found', { status: 404 });
    if (r === 'throw') throw new TypeError('Failed to fetch');
    return typeof r === 'function' ? r(key) : r;
  });
  vi.stubGlobal('fetch', f);
  return { f, calls };
}

beforeEach(async () => {
  await freshModule();
  _testReset();
});
afterEach(() => vi.unstubAllGlobals());

describe('backend probe postures', () => {
  it('local: own-origin /api answers → https URLs relay via relative /api/proxy', async () => {
    const { calls } = stubFetch({
      '/api/health': jsonResponse(HEALTH),
    });
    await expect(ensureProbed()).resolves.toBe('local');
    await routedFetch('https://gw.test/v1/models');
    expect(calls.at(-1)).toBe('/api/proxy?url=' + encodeURIComponent('https://gw.test/v1/models'));
  });

  it('remote: own-origin down → canonical backend probe (SPA fallback on GH Pages)', async () => {
    const { calls } = stubFetch({
      '/api/health': 'throw',
      [CANONICAL_BACKEND + '/api/health']: jsonResponse(HEALTH),
    });
    await expect(ensureProbed()).resolves.toBe('remote');
    await routedFetch('https://gw.test/v1/models');
    expect(calls.at(-1)).toBe(CANONICAL_BACKEND + '/api/proxy?url=' + encodeURIComponent('https://gw.test/v1/models'));
  });

  it('SPA-fallback HTML (200 on a 404 page) is NOT mistaken for a backend', async () => {
    stubFetch({
      '/api/health': new Response('<!doctype html><html>…', { status: 200, headers: { 'content-type': 'text/html' } }),
      [CANONICAL_BACKEND + '/api/health']: 'throw',
    });
    await expect(ensureProbed()).resolves.toBe('none');
  });

  it('none: no backend anywhere → direct fetch, URL untouched (pre-proxy behavior)', async () => {
    const { f, calls } = stubFetch({
      '/api/health': 'throw',
      [CANONICAL_BACKEND + '/api/health']: 'throw',
    });
    await expect(ensureProbed()).resolves.toBe('none');
    await routedFetch('https://gw.test/v1/models', { headers: { Authorization: 'Bearer k' } });
    expect(f.mock.calls.at(-1)[0]).toBe('https://gw.test/v1/models');
    expect(calls.filter((c) => c.includes('/api/proxy'))).toHaveLength(0);
  });

  it('http gateways (Ollama/LM Studio) never relay, even with a backend up', async () => {
    const { f } = stubFetch({ '/api/health': jsonResponse(HEALTH) });
    await ensureProbed();
    await routedFetch('http://localhost:11434/v1/models');
    expect(f.mock.calls.at(-1)[0]).toBe('http://localhost:11434/v1/models');
  });

  it('init (method/body/signal) passes through to the relayed call', async () => {
    const { f } = stubFetch({ '/api/health': jsonResponse(HEALTH) });
    await ensureProbed();
    const signal = AbortSignal.abort();
    const body = JSON.stringify({ model: 'm', stream: true });
    await routedFetch('https://gw.test/v1/chat/completions', { method: 'POST', body, signal }).catch(() => {});
    const [url, init] = f.mock.calls.at(-1);
    expect(url).toContain('/api/proxy?url=');
    expect(init.method).toBe('POST');
    expect(init.body).toBe(body);
    expect(init.signal).toBe(signal);
  });
});

describe('relay failure annotation', () => {
  it('a network error while RELAYING is flagged arenaProxyDown (not CORS)', async () => {
    const proxyUrl = '/api/proxy?url=' + encodeURIComponent('https://x/v1/models');
    stubFetch({ '/api/health': jsonResponse(HEALTH), [proxyUrl]: 'throw' });
    await ensureProbed();
    const err = await routedFetch('https://x/v1/models').catch((e) => e);
    expect(err).toBeInstanceOf(TypeError);
    expect(err.arenaProxyDown).toBe(true);
  });

  it('an AbortError from the user pressing Stop propagates unflagged', async () => {
    const abort = Object.assign(new Error('aborted'), { name: 'AbortError' });
    stubFetch({
      '/api/health': jsonResponse(HEALTH),
      '*': async () => { throw abort; },
    });
    await ensureProbed();
    await expect(routedFetch('https://x/v1/models')).rejects.toBe(abort);
  });

  it('direct-mode network errors stay unflagged (CORS semantics preserved)', async () => {
    stubFetch({ '/api/health': 'throw', [CANONICAL_BACKEND + '/api/health']: 'throw', '*': 'throw' });
    await ensureProbed();
    const err = await routedFetch('https://x/v1/models').catch((e) => e);
    expect(err).toBeInstanceOf(TypeError);
    expect(err.arenaProxyDown).toBeUndefined();
  });
});
