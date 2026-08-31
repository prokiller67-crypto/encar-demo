import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

// Дев-сервер фронта проксирует /api на бэкенд FastAPI (порт 8010 — 8000 занят Docker'ом).
// На проде фронт и API отдаются с одного origin, поэтому пути к API — относительные (/api/...).
export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    proxy: {
      '/api': { target: 'http://127.0.0.1:8010', changeOrigin: true },
    },
  },
})
