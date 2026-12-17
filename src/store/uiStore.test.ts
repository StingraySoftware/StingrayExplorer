import { expect, it } from 'vitest';
import { useUIStore } from './uiStore';

it('keeps the unread count aligned with the last 50 notifications during bursts', () => {
  const { addNotification, markNotificationRead, clearNotifications } = useUIStore.getState();
  clearNotifications();
  try {
    for (let i = 0; i < 51; i++) {
      addNotification({ type: 'info', title: 'Analysis finished', message: String(i) });
    }
    const { notifications, unreadNotificationCount } = useUIStore.getState();
    expect(notifications).toHaveLength(50);
    expect(unreadNotificationCount).toBe(50);
    markNotificationRead(notifications[49].id);
    expect(useUIStore.getState().unreadNotificationCount).toBe(49);
    addNotification({ type: 'info', title: 'Analysis finished', message: '51' });
    expect(useUIStore.getState().unreadNotificationCount).toBe(50);
  } finally {
    clearNotifications();
  }
});
