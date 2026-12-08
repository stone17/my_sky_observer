import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'

// Unit tests exercise local-calendar logic (observing evenings, DST); pin a zone
// with a DST transition so results are identical on every machine/CI runner.
if (process.env.VITEST) process.env.TZ = 'America/New_York'

// https://vitejs.dev/config/
export default defineConfig({
  plugins: [vue()],
  build: {
    outDir: 'dist', // Default, but good to be explicit if we change python to serve dist
    emptyOutDir: true
  },
  server: {
    proxy: {
      '/api': 'http://127.0.0.1:8000',
      '/cache': 'http://127.0.0.1:8000',
      '/sky_atlas': 'http://127.0.0.1:8000'
    }
  },
  test: {
    include: ['tests/**/*.test.js'],
    environment: 'node'
  }
})
