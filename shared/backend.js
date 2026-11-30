// ── Shared backend config (server ↔ SPA single source of truth) ────────
// Consumed by BOTH sides:
//   • server/ (Hono app — CORS decisions, route table)
//   • src/lib/apiBackend.js (health probe + routed fetch)
//
// Portability contract (docs/spec-server-proxy.md §contract): this file and
// everything under server/ use Web standard APIs ONLY — no KV/R2/D1
// bindings, no CF-specific imports, no platform SDKs. All platform-specific
// code lives in thin adapters (≤ ~30 lines each):
//   functions/api/[[route]].js    Cloudflare Pages (production)
//   adapters/node/server.js       Node — local dev (`pnpm dev:api`) + VPS
//   netlify/functions/server.mjs  Netlify Functions v2 (written, untested)
// Adding a host = one new adapter file. The core never changes.

// Route table (also mirrored in docs/spec-server-proxy.md).
export const API_PREFIX = '/api';
export const HEALTH_PATH = '/api/health';
// /api/proxy — query-form is primary ('/api/proxy?url='), path-embedded
// ('/api/proxy/<url>') is the fallback; PROXY_PATH_OFFSET slices it off.
export const PROXY_BASE = '/api/proxy';
export const PROXY_PATH_OFFSET = PROXY_BASE.length + 1;

// Canonical backend deployment. The SPA on hosts with no server side
// (GitHub Pages mirror) falls back to probing THIS URL cross-origin — the
// backend answers CORS to the allowed origins below. Override via env
// (PUBLIC_BACKEND_URL) when a custom domain appears; both sides read the
// same constant, so they cannot drift.
export const CANONICAL_BACKEND = 'https://benchmark-arena.pages.dev';

// Origins allowed to CALL the backend, compared by HOST (so every
// port/protocol flavor of local dev works, and the GH Pages mirror — which
// has no server of its own — may relay through the canonical deployment).
export const ALLOWED_ORIGIN_HOSTS = [
  'benchmark-arena.pages.dev', // Cloudflare Pages (canonical deployment)
  'bitsnaps.github.io',        // GitHub Pages mirror (no local backend)
  'localhost',                 // vite dev (:5173) + Node adapter (:8787)
  '127.0.0.1',
];

// Hosts WITHOUT their own backend that may use the canonical one as their
// relay (SPA-side probe fallback, src/lib/apiBackend.js). Deliberately NOT
// "everywhere": on localhost previews/CI and unknown embedders the SPA
// stays in direct mode — no surprise cross-origin hops, no e2e network
// dependency on production.
export const MIRROR_BACKEND_HOSTS = ['bitsnaps.github.io'];

// Hosts whose own origin CAN serve /api (production deployments). Local
// dev is covered by the import.meta.env.DEV build flag instead — putting
// localhost here would make vite preview (CI/e2e) probe and pollute the
// console with a doomed 404. Future custom domain: add it here.
export const BACKEND_CAPABLE_HOSTS = [
  'benchmark-arena.pages.dev', // canonical Cloudflare Pages deployment
];

// isAllowedOrigin('https://bitsnaps.github.io/benchmark_arena/') → true.
// Undefined/same-origin callers (curl, same-page fetch) → false: no CORS
// headers needed when the request never crossed an origin.
export function isAllowedOrigin(origin) {
  if (!origin) return false;
  try {
    return ALLOWED_ORIGIN_HOSTS.includes(new URL(String(origin)).host);
  } catch {
    return false;
  }
}

// Upstream request headers the proxy is willing to carry (BYOK keys ride
// here). Everything else — cookies, Origin, Referer, tracking headers — is
// dropped; User-Agent and Referer are REPLACED with the arena identity so
// targets can attribute proxy traffic.
export const UPSTREAM_REQUEST_HEADERS = [
  'authorization',      // OpenAI-compatible Bearer keys
  'x-api-key',          // some gateways (Anthropic-native shapes)
  'x-goog-api-key',     // Google AI Studio
  'anthropic-version',  // Anthropic API versioning
  'x-title',            // OpenRouter app attribution (optional)
  'accept',
  'content-type',
];
