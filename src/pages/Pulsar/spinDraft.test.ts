import { act, cleanup, renderHook } from '@testing-library/react';
import { afterEach, expect, it } from 'vitest';
import { PULSAR_DEFAULTS, PULSAR_DRAFT_KEYS, usePulsarDraft } from '@/api/pulsarDraft';
import { restoreWorkspaceSession, workspaceSession } from '@/api/workspaceSession';
import { pulsarInputs } from './validation';

afterEach(() => {
  cleanup();
  restoreWorkspaceSession({ version: 1, fields: {} });
});

it('keeps constant frequency for older drafts and preserves explicitly invalid derivatives', () => {
  const key = PULSAR_DRAFT_KEYS.fold;
  const legacy: Record<string, unknown> = { ...PULSAR_DEFAULTS.fold };
  delete legacy.fdot;
  delete legacy.fddot;
  restoreWorkspaceSession({ version: 1, fields: { [key]: legacy } });
  const { result } = renderHook(() => usePulsarDraft('fold'));
  const parsed = () => pulsarInputs('fold', result.current, undefined);
  expect(parsed().request).toMatchObject({ frequency: 1 });
  expect(parsed().request).not.toHaveProperty('fdot');
  expect(workspaceSession().fields[key]).toEqual(legacy);
  for (const bad of ['', 'NaN', '1e-500', '1e900', '0x10']) {
    act(() => result.current.update('fdot', bad));
    expect(parsed().request).toBeNull();
    expect(result.current.text('fdot')).toBe(bad);
  }
  act(() => result.current.update('fdot', '-2e-6'));
  act(() => result.current.update('fddot', '3e-9'));
  expect(parsed().request).toMatchObject({ fdot: -2e-6, fddot: 3e-9 });
});
