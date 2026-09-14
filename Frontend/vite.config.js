import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

export default defineConfig({
  plugins: [react(), {
    name: 'require-page-default-export',
    generateBundle() {
      // React.lazy needs a default export even when Rollup can build an empty module.
      for (const id of this.getModuleIds()) {
        const info = this.getModuleInfo(id)
        if (id.replaceAll('\\', '/').includes('/src/pages/') && info.dynamicImporters.length && !info.exports.includes('default')) {
          this.error(`Lazy page has no default export: ${id}`)
        }
      }
    },
  }],
  build: { manifest: true },
  server: {
    port: 5173,
    proxy: {
      '/api': {
        target: 'http://localhost:8000',
        changeOrigin: true,
      },
    }
  }
})
