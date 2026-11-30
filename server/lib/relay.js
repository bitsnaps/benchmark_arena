// ── Relay core: pure, runtime-agnostic, unit-tested without HTTP ───────
// Every rule the proxy enforces lives here as plain functions over Web
// standard types (URL, Headers). server/index.js only wires them into a
// Hono app. Tests: tests/unit/server.test.js (contract enforced in CI —
// "works everywhere" is proven, not hoped).
//
// Only shared/backend.js (pure constants) is imported — no platform code.
//
// SECURITY MODEL (docs/spec-server-proxy.md §security). "My Providers"
// entries are ARBITRARY user-supplied gateways, so a static host allowlist
// would kill the feature. Instead the relay is narrowed to exactly what
// the arena speaks, which collapses its abuse value to ~zero:
//   1. HTTPS targets only (local http gateways — Ollama etc. — stay in
//      direct browser mode, where they already work same-origin).
//   2. Target host must be a public dotted domain — no IP literals, no
//      localhost/.local/.internal (SSRF), never the arena's own host (no
//      proxy loops).
//   3. Target PATH must end in an OpenAI-compatible endpoint shape:
//      /chat/completions, /completions, /responses or /models. The relay
//      cannot be used as a generic one-URL open proxy — only to speak
//      chat/model endpoints, with the caller's OWN key.
//   4. Request headers: strict allowlist (keys ride Authorization /
//      x-api-key / x-goog-api-key); cookies, Origin and Referer never
//      reach the provider; UA/Referer are replaced with arena identity.
//   5. CORS is answered ONLY to origins in shared/backend.js.
// Cloudflare's own abuse detection and the Workers request quota back all
// of this up; a per-platform rate limiter can be added later WITHOUT
// touching the core (it would live in an adapter, per the contract).

import { isAllowedOrigin, CANONICAL_BACKEND } from '../../shared/backend.js';

const TARGET_PATH_RE = /\/(chat\/completions|completions|responses|models)\/?$/i;
const HOSTNAME_DENY_SUFFIXES = ['.localhost', '.local', '.internal'];
const IPV4_RE = /^\d{1,3}(\.\d{1,3}){3}$/;

// Self-hosts the relay must refuse to relay to (infinite-loop guard).
// Defaults to the canonical deployment host; adapters may add more (e.g.
// their own deploy host) via makeSelfHosts([...]).
export function makeSelfHosts(extra = []) {
  return new Set([new URL(CANONICAL_BACKEND).host, ...extra]);
}

// validateTarget(raw, { selfHosts }) → { ok:true, url } |
//   { ok:false, status, message }. `raw` is the full upstream URL, either
//   path-embedded (/api/proxy/https://gw.test/v1/chat/completions) or the
//   decoded `url` query param. Never throws.
export function validateTarget(raw, { selfHosts } = {}) {
  const t = String(raw ?? '').trim();
  if (!t) return fail(400, 'No upstream URL given. Call ' + "'/api/proxy?url=' + encodeURIComponent(upstreamUrl)");
  let u;
  try {
    u = new URL(t);
  } catch {
    return fail(400, 'Upstream URL does not parse as an absolute URL.');
  }
  if (u.protocol !== 'https:') {
    return fail(400, 'Only https:// upstreams are relayed. Local http gateways (Ollama, LM Studio…) should be called directly from the browser — they work same-origin.');
  }
  const host = u.hostname.toLowerCase();
  if (IPV4_RE.test(host)) return fail(403, 'IP-literal upstreams are not relayed — use the gateway domain.');
  if (host.includes(':')) return fail(403, 'IP-literal upstreams are not relayed — use the gateway domain.');
  if (host === 'localhost' || HOSTNAME_DENY_SUFFIXES.some((s) => host.endsWith(s))) {
    return fail(403, 'Local/internal hostnames are not relayed.');
  }
  if (!host.includes('.')) return fail(403, 'Single-label hostnames are not relayed.');
  // Loop guard is a DEFAULT, not an opt-in: the canonical arena host is
  // always refused, even if an adapter forgets to pass selfHosts.
  if ((selfHosts ?? makeSelfHosts()).has(host)) return fail(403, 'Relaying to the arena itself is not allowed.');
  if (!TARGET_PATH_RE.test(u.pathname)) {
    return fail(400, 'Upstream path must end in an OpenAI-compatible endpoint (/chat/completions, /completions, /responses or /models) — the proxy relays model traffic only, it is not a general-purpose proxy.');
  }
  return { ok: true, url: u.toString() };
}

function fail(status, message) {
  return { ok: false, status, message };
}

// buildUpstreamHeaders(requestHeaders) → Headers for the upstream fetch:
// allowlist copied, arena identity stamped, everything else dropped.
const ARENA_UA = 'benchmark-arena-proxy (+https://benchmark-arena.pages.dev)';

export function buildUpstreamHeaders(incoming, upstreamRequestHeaders) {
  const out = new Headers();
  for (const name of upstreamRequestHeaders) {
    const v = incoming.get(name);
    if (v) out.set(name, v);
  }
  if (!out.has('accept')) out.set('accept', '*/*');
  out.set('user-agent', ARENA_UA);
  out.set('referer', 'https://benchmark-arena.pages.dev/');
  return out;
}

// buildResponseHeaders(upstreamHeaders) → headers for OUR Response:
// pass-through minus hop-by-hop + framing + cookies (fetch already
// decompressed the body, so content-encoding/length would now lie).
const RESPONSE_DROP = new Set([
  'connection', 'keep-alive', 'proxy-authenticate', 'proxy-authorization',
  'te', 'trailer', 'transfer-encoding', 'upgrade',
  'content-encoding', 'content-length', 'set-cookie',
]);

export function buildResponseHeaders(upstreamHeaders) {
  const out = new Headers();
  for (const [name, value] of upstreamHeaders.entries()) {
    if (!RESPONSE_DROP.has(name.toLowerCase())) out.set(name, value);
  }
  return out;
}

// CORS answers — only for origins in the shared allowlist; the rest get
// no CORS headers at all (browser blocks, curl unaffected).
export function corsHeaders(origin) {
  if (!origin || !isAllowedOrigin(origin)) return null;
  const h = {
    'access-control-allow-origin': origin,
    'access-control-allow-methods': 'GET, POST, OPTIONS',
    'access-control-max-age': '86400',
    vary: 'Origin',
  };
  return h;
}

// Preflight: echo back the requested headers MINUS anything outside the
// upstream allowlist (`allowedSet`, supplied by index.js from
// shared/backend.js); authorization/content-type are always fine.
export function preflightHeaders(origin, requestedAllowHeaders) {
  const base = corsHeaders(origin);
  if (!base) return null;
  return {
    ...base,
    'access-control-allow-headers': [...requestedAllowHeaders].join(', ') || 'authorization, content-type',
  };
}

export function requestedHeaderSubset(requestHeadersValue, allowedSet = new Set()) {
  const requested = requestHeadersValue.split(',').map((s) => s.trim().toLowerCase()).filter(Boolean);
  const allowed = new Set(requested.filter((h) => allowedSet.has(h)));
  allowed.add('authorization');
  allowed.add('content-type');
  return allowed;
}

export function applyCors(headers, origin) {
  const extra = corsHeaders(origin);
  if (extra) for (const [k, v] of Object.entries(extra)) headers.set(k, v);
  return headers;
}

// JSON error body with CORS applied — same shape the providers use, so the
// SPA's existing errorFromResponse parsing works on relay rejections too.
export function errorResponse(status, message, origin) {
  const headers = applyCors(new Headers({ 'content-type': 'application/json; charset=utf-8' }), origin);
  return new Response(JSON.stringify({ error: { message } }), { status, headers });
}
