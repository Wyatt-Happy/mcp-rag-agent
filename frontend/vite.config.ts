import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'
import { existsSync, readFileSync, realpathSync } from 'node:fs'

export default defineConfig(({ mode }) => ({
  plugins: [vue({ script: { fs: {
    fileExists: existsSync,
    readFile: file => { try { return readFileSync(file, 'utf8') } catch { return undefined } },
    realpath: realpathSync,
  } } })],
  build: {
    rolldownOptions: {
      output: {
        manualChunks(id) {
          const normalized = id.replace(/\\/g, '/')
          if (normalized.includes('node_modules/katex/')) return 'vendor-katex'
          if (normalized.includes('node_modules/element-plus/') || normalized.includes('node_modules/@element-plus/')) return 'vendor-element'
          if (normalized.includes('node_modules/vue/') || normalized.includes('node_modules/@vue/')) return 'vendor-vue'
        },
      },
    },
  },
  server: mode === 'demo' ? {} : {
    proxy: { '/api': { target: process.env.MCP_RAG_BACKEND_URL || 'http://127.0.0.1:8000', changeOrigin: false } },
  },
}))
