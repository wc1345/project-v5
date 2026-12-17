import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

const apiTarget = process.env.V5_API_TARGET || 'http://127.0.0.1:8787'
const webPort = Number(process.env.V5_WEB_PORT || 5173)

export default defineConfig({
  plugins: [react()],
  server: {
    port: webPort,
    host: '127.0.0.1',
    proxy: {
      '/api': {
        target: apiTarget,
        changeOrigin: true,
      },
    },
  },
  build: {
    outDir: 'dist',
    sourcemap: false,
  },
})
