import { beforeEach } from 'vitest';
import { restoreWorkspaceSession } from '@/api/workspaceSession';
import { restoreAnalyses } from '@/api/projectResults';
import { resetWorkspaceChanges } from '@/api/workspaceChanges';
beforeEach(() => { restoreWorkspaceSession(); restoreAnalyses({}); resetWorkspaceChanges(); });
import '@testing-library/jest-dom/vitest';
