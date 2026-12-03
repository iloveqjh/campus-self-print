import { defineConfig } from 'vite';
import vue from '@vitejs/plugin-vue';

export default defineConfig({
  plugins: [vue()],
  server: {
    port: 5174,
    strictPort: true,
    proxy: { '/api': 'http://127.0.0.1:8010' },
  },
  build: {
    target: ['chrome90', 'firefox90', 'safari15'],
    chunkSizeWarningLimit: 1200,
  },
});
