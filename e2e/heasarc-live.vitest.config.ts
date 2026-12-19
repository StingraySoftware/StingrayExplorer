import { defineConfig } from 'vitest/config';
import renderer from '../vitest.config.ts';

/** An explicit network qualification, excluded from offline mission runs. */
export default defineConfig({
  ...renderer,
  test: {
    ...renderer.test,
    include: ['e2e/heasarc-live.test.tsx', 'e2e/heasarc-download-live.test.ts'],
    testTimeout: 170_000,
    maxWorkers: 1,
  },
});
