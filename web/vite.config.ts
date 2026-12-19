import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

// Same-origin paths as in production (/api -> inference API, /agent -> agent), so a
// public/config.json with "apiBaseUrl": "/api" can be tried in `npm run dev`. Without a
// config.json the app talks to http://localhost:8000 / :8001 directly, as before.
const strip = (prefix: string) => (path: string) => path.slice(prefix.length) || '/'

// https://vite.dev/config/
export default defineConfig({
  plugins: [react()],
  server: {
    proxy: {
      '^/api/': { target: 'http://localhost:8000', changeOrigin: true, rewrite: strip('/api') },
      '^/agent/': { target: 'http://localhost:8001', changeOrigin: true, rewrite: strip('/agent') },
    },
  },
})
