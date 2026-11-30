// ── Netlify adapter (Functions v2, Node runtime) — deploy-anywhere ──────
// INSURANCE, NOT CI-COVERED: written to prove the portability contract,
// smoke-test it before actually serving traffic from Netlify.
// `config.path` routes /api/* straight into the vendor-neutral app — no
// redirects file needed.
import app from '../../server/index.js';

export const config = { path: '/api/*' };
export default (request) => app.fetch(request);
