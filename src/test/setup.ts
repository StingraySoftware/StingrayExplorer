import { beforeEach } from 'vitest';
import { restoreWorkspaceSession } from '@/api/workspaceSession';
import { restoreAnalyses } from '@/api/projectResults';
import { resetWorkspaceChanges } from '@/api/workspaceChanges';
beforeEach(() => { restoreWorkspaceSession(); restoreAnalyses({}); resetWorkspaceChanges(); });
import '@testing-library/jest-dom/vitest';

// MUI useMediaQuery requires matchMedia, absent in jsdom
if (!window.matchMedia) {
  window.matchMedia = (query: string): MediaQueryList =>
    ({
      matches: false,
      media: query,
      onchange: null,
      addListener: () => undefined,
      removeListener: () => undefined,
      addEventListener: () => undefined,
      removeEventListener: () => undefined,
      dispatchEvent: () => false,
    }) as MediaQueryList;
}
