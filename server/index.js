// ── Arena backend — vendor-neutral Hono app ─────────────────────────────
// One app, every host: this file is the ONLY server logic in the repo and
// imports nothing platform-specific. Adapters mount it as-is:
//   Cloudflare Pages  functions/api/[[route]].js   (production)
//   Node/VPS/dev      adapters/node/server.js      (`pnpm dev:api`)
//   Netlify           netlify/functions/server.mjs (insurance, untested)
// Routes (shared/backend.js is the single source of truth):
//   GET  /api/health      → {ok:true} — SPA availability probe
//   *    /api/proxy/*     → relay to an https OpenAI-compatible endpoint
//                           (?url=<enc> primary, path-embedded fallback)
//   *    /api/*           → 404 JSON
// Streaming: upstream bodies pass through untouched (ReadableStream), so
// SSE token streams work on Workers AND Node. Upstream non-2xx statuses
// pass through too — the SPA's errorFromResponse() mapping keeps working.
import { Hono } from 'hono';
import { HEALTH_PATH, PROXY_BASE, PROXY_PATH_OFFSET, CANONICAL_BACKEND, UPSTREAM_REQUEST_HEADERS, isAllowedOrigin } from '../shared/backend.js';
import {
  makeSelfHosts, validateTarget, buildUpstreamHeaders, buildResponseHeaders,
  requestedHeaderSubset, preflightHeaders, applyCors, errorResponse,
} from './lib/relay.js';

const SELF_HOSTS = makeSelfHosts([new URL(CANONICAL_BACKEND).host]);
const REQUEST_HEADER_SET = new Set(UPSTREAM_REQUEST_HEADERS);

const app = new Hono();

// JSON 500 that still carries CORS (browsers must be able to read it).
app.onError((err, c) => errorResponse(500, 'Arena proxy crashed: ' + (err?.message || String(err)), c.req.header('origin')));

app.get(HEALTH_PATH, (c) => {
  const headers = applyCors(new Headers({ 'content-type': 'application/json; charset=utf-8' }), c.req.header('origin'));
  return new Response(JSON.stringify({
    ok: true,
    service: 'benchmark-arena-backend',
    version: 1,
    proxy: PROXY_BASE + '?url=<upstream-url>',
  }), { status: 200, headers });
});

// Both spellings: '/api/proxy?url=…' (SPA primary) and '/api/proxy/<url>'.
const relayRoute = async (c) => {
  const origin = c.req.header('origin');
  const method = c.req.method.toUpperCase();

  // Preflight FIRST — before any validation. The browser sends OPTIONS
  // with no Authorization/body, and only our answer unblocks the real call.
  if (method === 'OPTIONS') {
    if (!isAllowedOrigin(origin)) return new Response(null, { status: 403 });
    // Echo the requested headers, filtered to the upstream allowlist.
    const allow = requestedHeaderSubset(c.req.header('access-control-request-headers') || '', REQUEST_HEADER_SET);
    const headers = new Headers();
    const pf = preflightHeaders(origin, allow);
    for (const [k, v] of Object.entries(pf)) headers.set(k, v);
    return new Response(null, { status: 204, headers });
  }

  if (method !== 'GET' && method !== 'POST') {
    return errorResponse(405, 'Only GET and POST are relayed.', origin);
  }

  // Target resolution: `?url=` (primary, encoding-proof) then path form.
  const fromQuery = c.req.query('url');
  const rawTarget = fromQuery || c.req.path.slice(PROXY_PATH_OFFSET);
  const target = validateTarget(rawTarget, { selfHosts: SELF_HOSTS });
  if (!target.ok) return errorResponse(target.status, target.message, origin);

  // Relay: strict allowlist forward, BYOK key rides through untouched.
  const upstreamHeaders = buildUpstreamHeaders(c.req.raw.headers, UPSTREAM_REQUEST_HEADERS);
  let upstream;
  try {
    upstream = await fetch(target.url, {
      method,
      headers: upstreamHeaders,
      ...(method === 'POST' ? { body: await c.req.arrayBuffer() } : {}),
    });
  } catch (e) {
    return errorResponse(502, 'The arena proxy could not reach ' + target.url + ' (' + (e?.message || 'network error') + ').', origin);
  }

  const headers = buildResponseHeaders(upstream.headers);
  headers.set('x-arena-proxy', '1');
  applyCors(headers, origin);
  return new Response(upstream.body, { status: upstream.status, statusText: upstream.statusText, headers });
};

app.all(PROXY_BASE, relayRoute);
app.all(PROXY_BASE + '/*', relayRoute);

// Everything else under /api is a 404 (JSON, CORS-aware, SPA-safe).
app.all('/api/*', (c) => errorResponse(404, 'Unknown API route.', c.req.header('origin')));

export default app;
