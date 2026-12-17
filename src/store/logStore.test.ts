import { afterEach, expect, it } from 'vitest';
import { useLogStore } from './logStore';

const message = (index: number) => ({
  level: 'info' as const, source: 'python' as const, message: String(index),
});

afterEach(() => useLogStore.getState().clearLogs());

it('publishes a burst of backend output once and keeps the most recent entries in order', async () => {
  const { queueLog, maxLogs } = useLogStore.getState();
  let updates = 0;
  const stop = useLogStore.subscribe(() => { updates++; });
  try {
    for (let index = 0; index < maxLogs + 50; index++) queueLog(message(index));
    await new Promise((resolve) => setTimeout(resolve, 40));
    const { logs } = useLogStore.getState();
    expect(updates).toBe(1);
    expect(logs.map((entry) => entry.message)).toEqual(
      Array.from({ length: maxLogs }, (_, index) => String(index + 50))
    );
    expect(new Set(logs.map((entry) => entry.id)).size).toBe(maxLogs);
    expect(logs[0].timestamp).toBeInstanceOf(Date);
  } finally { stop(); }
});

it('orders immediate messages after pending output and never replays cleared messages', async () => {
  const { addLog, queueLog, clearLogs } = useLogStore.getState();
  queueLog(message(1));
  addLog(message(2));
  expect(useLogStore.getState().logs.map((entry) => entry.message)).toEqual(['1', '2']);
  queueLog(message(3));
  clearLogs();
  queueLog(message(4));
  await new Promise((resolve) => setTimeout(resolve, 40));
  expect(useLogStore.getState().logs.map((entry) => entry.message)).toEqual(['4']);
});
