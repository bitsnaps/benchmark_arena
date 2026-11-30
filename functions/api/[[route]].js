// ── Cloudflare Pages adapter — the ONLY Cloudflare-specific file ────────
// Pages Functions are matched BEFORE static assets, so /api/* lands here
// and everything else falls through to the built SPA. The app itself is
// vendor-neutral (server/ + shared/, Web standard Request/Response only);
// swapping hosts means writing one new adapter, never touching the core.
// See docs/spec-server-proxy.md.
import app from '../../server/index.js';

export const onRequest = (ctx) => app.fetch(ctx.request, ctx.env, ctx);
