import { fileURLToPath, URL } from 'node:url'
import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'

export default defineConfig({
  // GitHub Pages serves the project site under /benchmark_arena/; Cloudflare Pages
  // serves the same repo at the domain root (CF_PAGES=1 is set in every Pages CI
  // build). PUBLIC_BASE wins over both, for a future custom domain or other host.
  base: process.env.PUBLIC_BASE || (process.env.CF_PAGES ? '/' : '/benchmark_arena/'),
  plugins: [vue()],
  // Dev-only: /api goes to the vendor-neutral Node adapter (`pnpm dev:api`,
  // adapters/node/server.js). Zero effect on builds — every host gets /api
  // from its own adapter in production (see docs/spec-server-proxy.md).
  server: {
    proxy: {
      '/api': 'http://localhost:8787',
    },
  },
  // vite preview INHERITS server.proxy by default — without this override
  // the e2e preview proxies /api/* to :8787 (nothing there in CI) and every
  // probe returns a 500 console error. With an empty proxy the SPA probe
  // fails honestly (HTML 200 → JSON check fails → direct mode), exactly
  // like the GitHub Pages mirror, and e2e stays network-free.
  preview: {
    proxy: {},
  },
  resolve: {
    alias: {
      '@': fileURLToPath(new URL('./src', import.meta.url)),
    },
  },
})
