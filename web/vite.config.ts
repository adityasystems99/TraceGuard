import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

// Same-origin paths as in production (/api -> inference API, /agent -> agent), so a
// public/config.json with "apiBaseUrl": "/api" can be tried in `npm run dev`. Without a
// config.json the app talks to http://localhost:8000 / :8001 directly, as before.
const strip = (prefix: string) => (path: string) => path.slice(prefix.length) || '/'

// https://vite.dev/config/
export default defineConfig({
  plugins: [react()],
  build: {
    // Split the big, rarely-changing libraries out of the app chunk: each chunk stays under
    // Vite's 500 kB warning and a redeploy of app code does not invalidate the cached charts.
    rollupOptions: {
      output: {
        manualChunks(id) {
          if (!id.includes('node_modules')) return undefined
          if (/[\\/]node_modules[\\/](react|react-dom|scheduler)[\\/]/.test(id)) return 'react'
          if (/[\\/]node_modules[\\/](recharts|d3-[^\\/]+|victory-vendor|decimal\.js-light|@reduxjs|redux|immer|reselect|es-toolkit|eventemitter3|use-sync-external-store|react-redux|tiny-invariant|clsx)[\\/]/.test(id)) return 'charts'
          return 'vendor'
        },
      },
    },
  },
  server: {
    proxy: {
      '^/api/': { target: 'http://localhost:8000', changeOrigin: true, rewrite: strip('/api') },
      '^/agent/': { target: 'http://localhost:8001', changeOrigin: true, rewrite: strip('/agent') },
    },
  },
})
