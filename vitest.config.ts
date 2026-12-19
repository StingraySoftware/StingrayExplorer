import { defineConfig } from 'vitest/config';
import react from '@vitejs/plugin-react';
import { fileURLToPath } from 'node:url';

export default defineConfig({
  // Tests configure their own disposable backends and never load local credentials.
  envDir: false,
  plugins: [react()],
  resolve: {
    alias: {
      '@': fileURLToPath(new URL('./src', import.meta.url)),
    },
  },
  test: {
    environment: 'jsdom',
    // Resolve the extensionless Plotly distribution import through Vite,
    // just as the renderer does, so tests can mount the real chart.
    server: { deps: { inline: ['react-plotly.js'] } },
    // Bound concurrent DOM environments so interactive tests retain their
    // existing timeouts on busy development machines and CI runners.
    maxWorkers: 4,
    // Required for @testing-library/react v16 auto-cleanup between tests
    globals: true,
    setupFiles: ['src/test/setup.ts'],
    include: ['src/**/*.test.{ts,tsx}'],
  },
});
