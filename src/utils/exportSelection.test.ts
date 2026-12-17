import { expect, it } from 'vitest';
import { getObjectKey, upgradeEventKey } from './exportSelection';

it('keeps event export bound to the project dataset across backend restarts and name reuse', () => {
  const events = {
    object_type: 'event_list', name: 'obs:1', result_id: 'first', backend_session_id: 'original',
  };
  const replaced = { ...events, result_id: 'second' };
  const key = getObjectKey(events);
  expect(getObjectKey({ ...events, backend_session_id: 'reopened' })).toBe(key);
  expect(getObjectKey(replaced)).not.toBe(key);
  expect(upgradeEventKey('event_list:obs:1', [events])).toBe(key);
  expect(upgradeEventKey(key, [replaced])).toBe(key);
  expect(upgradeEventKey('event_list:obs', [events])).toBe('event_list:obs');
  expect(upgradeEventKey('lightcurve:obs:1', [events])).toBe('lightcurve:obs:1');
  expect(upgradeEventKey('event_list:obs:1', [{ ...events, result_id: null }])).toBe('event_list:obs:1');
});
