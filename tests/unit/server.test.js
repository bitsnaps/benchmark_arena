// ── Arena backend relay — unit tests (runtime-agnostic by contract) ────
// These run against the BARE Hono app via app.request() — no Workers, no
// Node server, no platform mocks beyond a stubbed global fetch for the
// upstream hop. If these pass, the same app works on every adapter target;
// that is the portability contract from docs/spec-server-proxy.md.
import { describe, it, expect, vi, afterEach } from 'vitest';
import app from '../../server/index.js';
import {
  validateTarget, buildUpstreamHeaders, buildResponseHeaders, requestedHeaderSubset,
} from '../../server/lib/relay.js';
import { UPSTREAM_REQUEST_HEADERS, CANONICAL_BACKEND } from '../../shared/backend.js';

const GH = 'https://bitsnaps.github.io';
const EVIL = 'https://evil.example.com';
const CANONICAL_HOST = new URL(CANONICAL_BACKEND).host;

const enc = encodeURIComponent;
const proxy = (target) => '/api/proxy?url=' + enc(target);

afterEach(() => vi.unstubAllGlobals());

// ── pure relay rules ───────────────────────────────────────────────────
describe('validateTarget — shape allowlist', () => {
  const ok = (t, opts) => expect(validateTarget(t, opts).ok).toBe(true);
  const bad = (t, status) => {
    const r = validateTarget(t);
    expect(r.ok).toBe(false);
    expect(r.status).toBe(status);
  };

  it('accepts OpenAI-compatible endpoint shapes on https domains', () => {
    ok('https://api.anthropic.com/v1/chat/completions');
    ok('https://generativelanguage.googleapis.com/v1beta/openai/chat/completions');
    ok('https://api.groq.com/openai/v1/models');
    ok('https://openrouter.ai/api/v1/chat/completions');
    ok('https://gw.example.com/openai/deployments/gpt-4o/chat/completions?api-version=2024-06-01');
    ok('https://api.deepseek.com/chat/completions');
    ok('https://api.example.com/v1/responses');
  });

  it('rejects non-https upstreams (local gateways stay direct-mode)', () => {
    bad('http://api.example.com/v1/chat/completions', 400);
    bad('ftp://api.example.com/v1/models', 400);
  });

  it('rejects SSRF-ish hosts: IP literals, localhost, internal, single-label', () => {
    bad('https://169.254.169.254/v1/models', 403);
    bad('https://127.0.0.1:11434/v1/models', 403);
    bad('https://[::1]/v1/models', 403);
    bad('https://localhost/v1/models', 403);
    bad('https://metadata.google.internal/v1/models', 403);
    bad('https://box.internal/v1/models', 403);
    bad('https://mybox.local/v1/models', 403);
    bad('https://intranet/v1/models', 403);
  });

  it('never relays to the arena itself (loop guard)', () => {
    bad('https://' + CANONICAL_HOST + '/v1/chat/completions', 403);
    bad('https://' + CANONICAL_HOST + '/v1/models', 403, { selfHosts: new Set([CANONICAL_HOST]) });
  });

  it('rejects anything that is not an OpenAI-compatible endpoint path', () => {
    bad('https://gw.example.com/admin/delete-everything', 400);
    bad('https://example.com/', 400);
    bad('not a url at all', 400);
    bad('', 400);
  });
});

describe('header hygiene', () => {
  it('forwards only the allowlist, stamps arena identity', () => {
    const req = new Headers({
      authorization: 'Bearer sk-user',
      'x-api-key': 'alt-key',
      cookie: 'session=steal-me',
      origin: EVIL,
      referer: EVIL,
      'x-tracking': 'nope',
      'content-type': 'application/json',
      'anthropic-version': '2023-06-01',
    });
    const out = buildUpstreamHeaders(req, UPSTREAM_REQUEST_HEADERS);
    expect(out.get('authorization')).toBe('Bearer sk-user');
    expect(out.get('x-api-key')).toBe('alt-key');
    expect(out.get('anthropic-version')).toBe('2023-06-01');
    expect(out.get('content-type')).toBe('application/json');
    expect(out.get('cookie')).toBeNull();
    expect(out.get('origin')).toBeNull();
    expect(out.get('x-tracking')).toBeNull();
    expect(out.get('referer')).toBe('https://benchmark-arena.pages.dev/');
    expect(out.get('user-agent')).toContain('benchmark-arena-proxy');
  });

  it('strips framing/compression/cookie headers from the upstream response', () => {
    const up = new Headers({
      'content-type': 'text/event-stream',
      'content-encoding': 'gzip',
      'content-length': '1234',
      'transfer-encoding': 'chunked',
      'set-cookie': 'a=b',
      'x-request-id': 'keep-me',
    });
    const out = buildResponseHeaders(up);
    expect(out.get('content-type')).toBe('text/event-stream');
    expect(out.get('x-request-id')).toBe('keep-me');
    expect(out.get('content-encoding')).toBeNull();
    expect(out.get('content-length')).toBeNull();
    expect(out.get('transfer-encoding')).toBeNull();
    expect(out.get('set-cookie')).toBeNull();
  });

  it('preflight header echo is filtered to the upstream allowlist', () => {
    const subset = requestedHeaderSubset('Authorization, Content-Type, X-Custom, x-api-key', new Set(UPSTREAM_REQUEST_HEADERS));
    expect(subset.has('authorization')).toBe(true);
    expect(subset.has('content-type')).toBe(true);
    expect(subset.has('x-api-key')).toBe(true);
    expect(subset.has('x-custom')).toBe(false);
  });
});

// ── the app, end to end (no platform) ──────────────────────────────────
describe('GET /api/health', () => {
  it('answers ok to same-origin callers', async () => {
    const res = await app.request('/api/health');
    expect(res.status).toBe(200);
    const j = await res.json();
    expect(j.ok).toBe(true);
    expect(j.service).toBe('benchmark-arena-backend');
    expect(res.headers.get('access-control-allow-origin')).toBeNull();
  });

  it('answers CORS to allowed origins only', async () => {
    const res = await app.request('/api/health', { headers: { Origin: GH } });
    expect(res.headers.get('access-control-allow-origin')).toBe(GH);
    const evil = await app.request('/api/health', { headers: { Origin: EVIL } });
    expect(evil.headers.get('access-control-allow-origin')).toBeNull();
  });
});

describe('proxy relay', () => {
  function stubUpstream(handler) {
    const upstreamFetch = vi.fn(handler);
    vi.stubGlobal('fetch', upstreamFetch);
    return upstreamFetch;
  }

  it('relays GET to the validated upstream and passes the body through', async () => {
    const up = stubUpstream(async () => new Response('{"data":[1,2]}', {
      status: 200,
      headers: { 'content-type': 'application/json', 'x-request-id': 'req-1' },
    }));
    const res = await app.request(proxy('https://gw.test/v1/models'));
    expect(res.status).toBe(200);
    expect(await res.text()).toBe('{"data":[1,2]}');
    expect(res.headers.get('x-arena-proxy')).toBe('1');
    expect(res.headers.get('x-request-id')).toBe('req-1');
    const [url, init] = up.mock.calls[0];
    expect(url).toBe('https://gw.test/v1/models');
    expect(init.method).toBe('GET');
    expect(init.body).toBeUndefined();
  });

  it('relays POST with the allowlisted headers and the JSON body', async () => {
    const up = stubUpstream(async () => new Response('{"choices":[]}', { status: 200, headers: { 'content-type': 'application/json' } }));
    const res = await app.request(proxy('https://gw.test/v1/chat/completions'), {
      method: 'POST',
      headers: {
        'content-type': 'application/json',
        authorization: 'Bearer sk-test',
        cookie: 'nope=1',
        'x-unknown': 'dropped',
      },
      body: JSON.stringify({ model: 'm1', messages: [{ role: 'user', content: 'hi' }], stream: true }),
    });
    expect(res.status).toBe(200);
    const [url, init] = up.mock.calls[0];
    expect(init.method).toBe('POST');
    expect(init.headers.get('authorization')).toBe('Bearer sk-test');
    expect(init.headers.get('cookie')).toBeNull();
    expect(init.headers.get('x-unknown')).toBeNull();
    expect(new TextDecoder().decode(init.body)).toContain('"model":"m1"');
  });

  it('passes upstream error statuses through untouched (SPA mapping keeps working)', async () => {
    stubUpstream(async () => new Response(JSON.stringify({ error: { message: 'bad key' } }), { status: 401, headers: { 'content-type': 'application/json' } }));
    const res = await app.request(proxy('https://gw.test/v1/models'), { headers: { authorization: 'Bearer wrong' } });
    expect(res.status).toBe(401);
    expect((await res.json()).error.message).toBe('bad key');
  });

  it('streams SSE bodies through (Workers AND Node rely on this)', async () => {
    stubUpstream(async () => new Response(new ReadableStream({
      start(c) {
        c.enqueue(new TextEncoder().encode('data: {"choices":[{"delta":{"content":"he"}}]}\n\n'));
        c.enqueue(new TextEncoder().encode('data: [DONE]\n\n'));
        c.close();
      },
    }), { status: 200, headers: { 'content-type': 'text/event-stream' } }));
    const res = await app.request(proxy('https://gw.test/v1/chat/completions'), { method: 'POST', body: '{"stream":true}' });
    expect(res.status).toBe(200);
    expect(res.headers.get('content-type')).toBe('text/event-stream');
    expect(await res.text()).toContain('[DONE]');
  });

  it('maps upstream network failure to a readable 502', async () => {
    stubUpstream(async () => { throw new TypeError('connect ECONNREFUSED'); });
    const res = await app.request(proxy('https://unreachable.test/v1/models'));
    expect(res.status).toBe(502);
    expect((await res.json()).error.message).toContain('could not reach');
  });

  it('rejects invalid targets with the documented statuses', async () => {
    stubUpstream(async () => { throw new Error('upstream must never be called'); });
    expect((await app.request(proxy('http://gw.test/v1/models'))).status).toBe(400);
    expect((await app.request(proxy('https://169.254.169.254/v1/models'))).status).toBe(403);
    expect((await app.request(proxy('https://gw.test/not-an-endpoint'))).status).toBe(400);
    expect((await app.request('/api/proxy')).status).toBe(400);
  });

  it('accepts the path-embedded form too', async () => {
    const up = stubUpstream(async () => new Response('{}', { headers: { 'content-type': 'application/json' } }));
    const res = await app.request('/api/proxy/https://gw.test/v1/chat/completions');
    expect(res.status).toBe(200);
    expect(up.mock.calls[0][0]).toBe('https://gw.test/v1/chat/completions');
  });

  it('handles CORS preflight for allowed origins only', async () => {
    const ok = await app.request(proxy('https://gw.test/v1/models'), {
      method: 'OPTIONS',
      headers: { Origin: GH, 'Access-Control-Request-Method': 'POST', 'Access-Control-Request-Headers': 'authorization, content-type' },
    });
    expect(ok.status).toBe(204);
    expect(ok.headers.get('access-control-allow-origin')).toBe(GH);
    expect(ok.headers.get('access-control-allow-methods')).toContain('POST');
    expect(ok.headers.get('access-control-allow-headers')).toContain('authorization');

    const evil = await app.request(proxy('https://gw.test/v1/models'), {
      method: 'OPTIONS',
      headers: { Origin: EVIL, 'Access-Control-Request-Method': 'POST' },
    });
    expect(evil.status).toBe(403);
    expect(evil.headers.get('access-control-allow-origin')).toBeNull();
  });

  it('answers errors with CORS so browsers can read them', async () => {
    const res = await app.request(proxy('http://gw.test/v1/models'), { headers: { Origin: GH } });
    expect(res.status).toBe(400);
    expect(res.headers.get('access-control-allow-origin')).toBe(GH);
  });

  it('405s non-GET/POST methods and 404s unknown /api routes', async () => {
    stubUpstream(async () => { throw new Error('never'); });
    expect((await app.request(proxy('https://gw.test/v1/models'), { method: 'DELETE' })).status).toBe(405);
    const nf = await app.request('/api/nope');
    expect(nf.status).toBe(404);
    expect((await nf.json()).error.message).toContain('Unknown API route');
  });
});
