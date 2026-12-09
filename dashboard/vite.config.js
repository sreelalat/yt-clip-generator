import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import seo from './vite-plugin-seo'

// Backend target for the dev proxy. Defaults to the docker-compose service
// name; set VITE_PROXY_TARGET=http://localhost:8000 to run the dev server on
// the host against a backend reachable at localhost (no CORS, same-origin).
const backend = process.env.VITE_PROXY_TARGET || 'http://backend:8000'
const renderer = process.env.VITE_RENDER_TARGET || 'http://renderer:3100'

// Comma-separated hostnames allowed to reach the Vite dev server (e.g. a
// Cloudflare Tunnel domain). Set VITE_ALLOWED_HOSTS=* to allow any host.
const extraHosts = (process.env.VITE_ALLOWED_HOSTS || '')
  .split(',')
  .map((h) => h.trim())
  .filter(Boolean)
const allowedHosts = extraHosts.includes('*') || extraHosts.includes('all')
  ? true
  : ['openshorts.app', 'www.openshorts.app', 'clips.clipupster.dpdns.org', ...extraHosts]

const proxyConfig = {
  '/api': { target: backend, changeOrigin: true },
  '/videos': { target: backend, changeOrigin: true },
  '/thumbnails': { target: backend, changeOrigin: true },
  '/gallery': { target: backend, changeOrigin: true },
  '/video': { target: backend, changeOrigin: true },
  '/render': { target: renderer, changeOrigin: true },
}

// https://vitejs.dev/config/
export default defineConfig({
  // seo() runs on build only. It injects the crawler-visible homepage content
  // into #root and emits the static /alternatives pages, sitemap.xml and
  // llms.txt. See vite-plugin-seo.js.
  plugins: [react(), seo()],
  // The free tools (/youtube-transcript-generator and friends) are static
  // pages emitted by seo(); their behaviour ships as small standalone entries
  // with no React in them. vite-plugin-seo.js finds each entry's hashed file
  // name in the bundle and adds the <script> to its page.
  build: {
    rollupOptions: {
      input: {
        main: 'index.html',
        'tool-transcript': 'tools/transcript.js',
        'tool-metadata': 'tools/metadata.js',
        'tool-vertical': 'tools/vertical.js',
        'tool-paste-link': 'tools/paste-link.js',
      },
    },
  },
  server: {
    allowedHosts,
    hmr: process.env.VITE_HMR === '0' ? false : undefined,
    proxy: proxyConfig,
  },
  preview: {
    allowedHosts,
    proxy: proxyConfig,
  },
})
