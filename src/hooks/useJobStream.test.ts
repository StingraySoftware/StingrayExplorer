import { afterEach, describe, expect, it } from 'vitest';
import { buildCompletionMessage, handleBatchWarnings } from './useJobStream';
import { useUIStore } from '@/store/uiStore';
import capture from '@/test/rxteJobView.json';
import type { Job } from '@/types/job';

const { m82, close, batch } = capture.jobs as Record<keyof typeof capture.jobs, Job>;

describe('redacted job stream presentation', () => {
  afterEach(() => useUIStore.getState().clearNotifications());

  it('identifies the warning category without reporting a spurious count', () => {
    expect(buildCompletionMessage(m82)).toBe('Load m82 (3,518 events, 101.71s photon span, GTI warnings)');
  });

  it('retains the nonzero span of arrivals ten RXTE ticks apart', () => {
    expect(buildCompletionMessage(close)).toBe(
      `Load close (2 events, ${10 * 2 ** -20}s photon span, GTI warnings)`,
    );
  });

  it('uses redacted batch names and generic errors without requiring a path', () => {
    expect(buildCompletionMessage(batch)).toBe(`${batch.display_name} (1/2 files loaded)`);
    handleBatchWarnings(batch, useUIStore.getState().addNotification);
    const { notifications, unreadNotificationCount } = useUIStore.getState();
    expect(unreadNotificationCount).toBe(1);
    expect(notifications).toHaveLength(1);
    expect(notifications[0]).toMatchObject({
      type: 'error',
      title: 'Failed: past_end',
      message: 'The selected file could not be loaded',
    });
    expect(JSON.stringify({ jobs: capture.jobs, notifications })).not.toMatch(/file_path|grant|url|params/);
  });
});
