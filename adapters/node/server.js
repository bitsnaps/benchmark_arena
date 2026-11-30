// ── Node adapter — local dev server AND the VPS/shared-hosting target ───
// Same vendor-neutral app as the Cloudflare adapter (server/index.js);
// `pnpm dev:api` runs this so local development exercises the portable
// core, not a platform mock. Behind Caddy/nginx or in Docker, this is the
// production process for any Node-capable host.
//   dev:      node adapters/node/server.js            (vite proxies /api)
//   prod:     PORT=8080 node adapters/node/server.js  (reverse proxy in front)
import { serve } from '@hono/node-server';
import app from '../../server/index.js';

const port = Number(process.env.PORT || 8787);

serve({ fetch: app.fetch, port }, (info) => {
  console.log(`benchmark-arena backend on http://localhost:${info.port}`);
});
