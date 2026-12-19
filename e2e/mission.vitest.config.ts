import { defineConfig } from 'vitest/config';
import renderer from '../vitest.config.ts';

export default defineConfig({
  ...renderer,
  test: {
    ...renderer.test,
    include: ['e2e/*.mission.test.tsx'],
    hookTimeout: 60_000,
    testTimeout: 30_000,
    maxWorkers: 1,
  },
});
