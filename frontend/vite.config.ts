import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

export default defineConfig({
  plugins: [react()],
  build: {
    rollupOptions: {
      output: {
        manualChunks(id) {
          if (id.includes('/node_modules/@ant-design/icons')) return 'icons'
          if (id.includes('/node_modules/@tanstack/')) return 'query'
          if (id.includes('/node_modules/zrender/')) return 'zrender'
          if (/\/node_modules\/(react|react-dom|scheduler|react-router|react-router-dom)\//.test(id))
            return 'react'
        },
      },
    },
  },
  server: {
    proxy: { '/api': { target: process.env.EDUSTAT_API || 'http://127.0.0.1:8000', changeOrigin: false } },
  },
})
