import { fileURLToPath, URL } from 'node:url'
import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'

export default defineConfig({
  // GitHub Pages serves the project site under /benchmark_arena/; Cloudflare Pages
  // serves the same repo at the domain root (CF_PAGES=1 is set in every Pages CI
  // build). PUBLIC_BASE wins over both, for a future custom domain or other host.
  base: process.env.PUBLIC_BASE || (process.env.CF_PAGES ? '/' : '/benchmark_arena/'),
  plugins: [vue()],
  resolve: {
    alias: {
      '@': fileURLToPath(new URL('./src', import.meta.url)),
    },
  },
})
