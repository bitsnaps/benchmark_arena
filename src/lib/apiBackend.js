// ── Arena backend probe + routed fetch (server-proxy integration) ──────
// The SPA is static and lives on several hosts; only some have the
// server-side relay (/api — see docs/spec-server-proxy.md). This module
// probes ONCE per page load, lazily, before the first provider call, and
// exposes routedFetch(): a drop-in fetch wrapper that relays https
// provider URLs through the backend when one is reachable.
//
//   benchmark-arena.pages.dev → own-origin /api            ✓ proxy
//   bitsnaps.github.io        → /api 404 (SPA fallback) →
//                               cross-origin probe of the canonical
//                               backend (CORS-allowed by it) ✓ proxy
//   vite dev :5173            → vite proxies /api to the Node adapter ✓
//   vite preview (CI/e2e)     → /api 404 + canonical probe → direct mode,
//                               byte-for-byte pre-proxy behavior
//
// The probe is honest about SPA fallbacks: a GitHub Pages 404 returns
// index.html with status 200, so the JSON body ({ok:true, service:
// 'benchmark-arena-backend'}) is the real signal, not res.ok.
import { HEALTH_PATH, PROXY_BASE, CANONICAL_BACKEND } from '../../shared/backend.js';

const CANONICAL_HOST = new URL(CANONICAL_BACKEND).host;

// 'unknown' → 'local' (own-origin /api) | 'remote' (canonical fallback) | 'none'
let state = 'unknown';
let probing = null;

async function probeOnce(base, timeoutMs = 4000) {
  try {
    const res = await fetch(base + HEALTH_PATH, { signal: AbortSignal.timeout(timeoutMs) });
    if (!res.ok) return false;
    const j = await res.json();
    return j?.ok === true && j?.service === 'benchmark-arena-backend';
  } catch {
    return false;
  }
}

export function ensureProbed() {
  if (state !== 'unknown') return Promise.resolve(state);
  if (!probing) {
    probing = (async () => {
      if (await probeOnce('')) {
        state = 'local';
        return state;
      }
      // Same-origin has no backend — try the canonical deployment, unless
      // this page IS the canonical deployment (then there is no plan B).
      const onCanonical = globalThis.location?.host === CANONICAL_HOST;
      if (!onCanonical && await probeOnce(CANONICAL_BACKEND)) {
        state = 'remote';
        return state;
      }
      state = 'none';
      return state;
    })().catch(() => {
      state = 'none';
      return state;
    });
  }
  return probing;
}

// fetch-compatible wrapper. https provider URLs get relayed when a backend
// answered the probe; http gateways (Ollama/LM Studio on localhost) and
// relative URLs always go direct. A same-origin RELAY failure is annotated
// with arenaProxyDown so callers can tell it from a CORS block — the relay
// cannot be CORS-blocked (same origin, or CORS-cleared for the GH mirror).
export async function routedFetch(url, init = {}) {
  const st = await ensureProbed();
  if (st === 'none') return fetch(url, init);
  const u = String(url);
  if (!/^https:\/\//i.test(u)) return fetch(url, init);
  const base = st === 'remote' ? CANONICAL_BACKEND : '';
  try {
    return await fetch(base + PROXY_BASE + '?url=' + encodeURIComponent(u), init);
  } catch (e) {
    if (e?.name === 'TypeError') e.arenaProxyDown = true;
    throw e;
  }
}

// Test hook — module state is per-import; vitest workers isolate files, but
// a reset keeps within-file cases independent.
export function _testReset() {
  state = 'unknown';
  probing = null;
}
