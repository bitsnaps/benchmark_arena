# spec: server-side relay (anti-CORS backend, vendor-neutral)

Status: shipped (stats-server-1, 2026-11-30). Owner: Ibrahim + Z.
Companion code: `shared/backend.js`, `server/`, `functions/`, `adapters/`, `netlify/`, `src/lib/apiBackend.js`.

## Problem

The arena is BYOK: user-supplied gateway base URLs called straight from the
browser (`/v1/models` listing + `/chat/completions` chat). Providers that do
not answer CORS preflight (Anthropic, DeepSeek, several enterprise gateways…)
die inside the browser with an honest-but-useless error. The fix is a small
server-side relay.

## Architecture (ports & adapters, one core, thin platform entries)

```
shared/backend.js        ← single source of truth: routes, CORS origin
                           allowlist, canonical URL, upstream header rules
server/                  ← THE ONLY server logic (Hono, Web standards only)
  index.js                 GET /api/health · relay /api/proxy · 404 JSON
  lib/relay.js             pure rules: target validation, header hygiene,
                           CORS/preflight — unit-tested without HTTP
functions/api/[[route]].js   Cloudflare Pages adapter (~6 lines) — PROD
adapters/node/server.js      Node adapter — `pnpm dev:api` AND VPS/shared hosting
netlify/functions/server.mjs Netlify adapter (Functions v2) — insurance, untested
```

## §contract — portability rules (the actual lock-in insurance)

1. `server/` + `shared/` use Web standard APIs only. No KV/R2/D1 bindings,
   no CF objects, no platform SDKs — ever.
2. Adapters stay ≤ ~30 lines. Adding a host = one new thin file + its
   config. Zero core changes.
3. Platform deps live only in adapters (`@hono/node-server`); `wrangler`
   stays out of the repo entirely.
4. Tests run against the bare Hono app (`app.request()`) with plain
   Request/Response — `tests/unit/server.test.js` + `tests/unit/apiBackend.test.js`.
   "Works everywhere" is enforced in CI, not hoped for.
5. One config file (`shared/backend.js`) drives both sides, so SPA routing
   and server policy cannot drift.

## §security — why an arbitrary-target relay is safe here

"My Providers" entries are arbitrary user gateways, so a static host
allowlist would kill the feature. The relay is narrowed instead:

1. **HTTPS-only upstreams.** Local http gateways (Ollama, LM Studio) keep
   working same-origin in direct mode; the relay never sees them.
2. **Public dotted domains only.** IP literals (v4/v6), `localhost`,
   `.local`, `.internal`, single-label hosts → 403 (SSRF closed).
3. **Endpoint-shape allowlist.** Upstream paths must end in
   `/chat/completions`, `/completions`, `/responses` or `/models` → the
   relay cannot serve as a generic open proxy; its only use is speaking
   model endpoints with the caller's OWN key (BYOK keys pass through; the
   backend never stores or logs them).
4. **Header hygiene.** Request allowlist only (Authorization, x-api-key,
   x-goog-api-key, anthropic-version, x-title, accept, content-type);
   cookies/Origin/Referer never reach providers; UA/Referer are stamped
   `benchmark-arena-proxy`. Response strips framing/compression/cookies.
5. **CORS to listed origins only** (`shared/backend.js`): the canonical
   pages.dev deployment, the GH Pages mirror, localhost dev. Preflight
   echoes requested headers filtered to the upstream allowlist.
6. **Loop guard.** The relay refuses to relay to itself.
7. Upstream non-2xx statuses pass through untouched, so the SPA's existing
   error mapping (401 key rejected / 429 rate limit / …) keeps working.
8. Backstops: Cloudflare abuse detection + Workers request quota
   (100k/day, free). A per-platform rate limiter, if ever needed, belongs
   in an adapter — never in the core.

## SPA behavior (src/lib/apiBackend.js)

One lazy probe per page load (JSON body is the signal — SPA fallbacks
return index.html with status 200 on 404 hosts, so `res.ok` alone lies):

| Host | Probe result | Provider calls |
| --- | --- | --- |
| benchmark-arena.pages.dev | `local` | https URLs → own-origin `/api/proxy` |
| bitsnaps.github.io | `remote` | https URLs → cross-origin to canonical backend (CORS-allowed) |
| vite dev :5173 | `local` | vite proxies `/api` → Node adapter |
| vite preview (CI/e2e) | — (no probe sent) | direct fetch — byte-for-byte pre-proxy behavior |

The probe is host-gated: it only fires on `import.meta.env.DEV`, on
`BACKEND_CAPABLE_HOSTS` (deployments + localhost dev) or on mirror hosts —
so CI/e2e previews send zero `/api` requests (a doomed probe would 404 and
pollute the console, which e2e asserts clean).

Relay network failures are annotated `arenaProxyDown` so the UI never
claims CORS for what is actually a backend outage.

### Provider 403s are provider policy, not relay artifacts (2026-12-01 probe)

Probed all 20 catalog endpoints twice (direct datacenter egress, and via
the live CF relay) with a dummy key: **every provider answered identically
on both paths** — no provider treats Cloudflare-relayed requests differently.
Known 401/403 signatures that are NOT key problems get dedicated hints in
`errorFromResponse` (src/lib/chat.js): OpenAI geo-fence
(`unsupported_country_region_territory`), Anthropic region fence
(`Request not allowed`), and NVIDIA NIM's org-permission fence
(`{"detail":"Authorization failed"}` — the NGC org needs the "Public API
Endpoints" permission; /models is public and passes while chat 403s).

### OpenCode Zen's "Free usage limit" 429 is an entitlement response, not a usage meter (2026-12-07 probe)

Ibrahim saw the Zen 429 instantly on a fresh day with free model
`big-pickle` while the CLI worked fine. Probed both Zen endpoints
(`/inference/openai/v1` — the documented one, and legacy `/zen/v1`) with a
matrix of auth headers, User-Agents, and paths (direct + CF relay):

- **No auth, or `x-api-key` (ignored), or `Bearer public` (the CLI's
  keyless free-mode sentinel) → 429 `FreeUsageLimitError`** — the exact
  message users see. It is the response for requests the gateway cannot
  entitle, metered per IP; shared datacenter egress (CF relay included)
  finds the anonymous bucket already drained.
- **A malformed/unknown Bearer key → plain 401 `Invalid credential`** on
  every path, every User-Agent (node, `opencode/stable/x/y`, browser).
  So the relay forwards auth faithfully and UA plays no role in auth.
- CLI source (anomalyco/opencode): the opencode provider speaks Bearer on
  the OpenAI-compatible base, authenticates Console/inference as the
  signed-in member (OAuth) or `OPENCODE_API_KEY`, and only falls back to
  `apiKey: "public"` (free models, no account) when neither exists.

Fixes: a 429 hint in `errorFromResponse` explains the entitlement
semantics (key saved? free models are for OpenCode apps; API use needs
Go), `testConnection` now discloses when the probe went out without a key
(Zen's public list would otherwise green-light a keyless setup), and
`KNOWN_ENDPOINTS` prefills the catalog `opencode-zen` group with the
documented base URL.

## Runbooks

- **Dev:** `pnpm dev:api` (:8787) + `pnpm dev` (:5173, proxies /api).
- **Cloudflare (prod):** push to main → Pages build → functions deploy with
  the site. Verify: `curl https://benchmark-arena.pages.dev/api/health`.
- **Netlify:** connect repo; `netlify.toml` + `netlify/functions/server.mjs`
  route `/api/*`. Smoke-test streaming before serving traffic.
- **VPS / shared Node host:** `PORT=8080 node adapters/node/server.js`
  behind Caddy/nginx (static files stay with the web server; only `/api`
  goes to the Node process). Docker wraps the same command.

## Deliberate non-goals (v1)

No per-provider direct|proxy UI (uniform auto policy — arbitrary BYOK
gateways make a global switch strictly better; revisit only if a user
needs forcing direct), no server-held keys (that is the auth/Postgres
backlog), no rate limiting (backstops above suffice for now).
