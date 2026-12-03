import { act, renderHook } from '@testing-library/react';
import { beforeEach, describe, expect, it } from 'vitest';
import { publishBackendEpoch } from '@/api/backendEpoch';
import {
  clearDiagnostics, diagnosticKey, diagnosticResult, rememberDiagnostic,
  restoreDiagnostics, savedDiagnostics,
} from '@/api/diagnosticResults';
import { useSpectrumDiagnostic } from './useSpectrumDiagnostic';
import { getWorkspaceChanges, resetWorkspaceChanges } from '@/api/workspaceChanges';

interface Measurement { name: string; result_id: string; value: number }
const source = { workspaceKey: 'science-page', kind: 'band-rms' as const,
  spectrumName: 'spectrum', resultId: 'parent-one', available: true };
const inputs = { name: 'spectrum', expected_result_id: 'parent-one', min_freq: 1, max_freq: 4 };
const measurement = { name: 'spectrum', result_id: 'parent-one', value: 0.2 };
const ok = (data = measurement, warnings: string[] = []) => ({
  success: true, data, error: null, message: '', warnings,
});
function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason: unknown) => void;
  const promise = new Promise<T>((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
}

describe('spectrum diagnostic lifetime', () => {
  beforeEach(() => { publishBackendEpoch(null, true); clearDiagnostics(); resetWorkspaceChanges(); });

  it('owns submitted settings, response values and warnings and restores them on remount without a request', async () => {
    const { result, unmount } = renderHook(() => useSpectrumDiagnostic<Measurement>(source));
    const pending = deferred<ReturnType<typeof ok>>();
    const submitted = { ...inputs, band: [1, 4] };
    const response = ok({ ...measurement }, ['low segment count']);
    let completion!: Promise<boolean>;
    act(() => { completion = result.current.run(() => pending.promise, submitted, 'failed'); });
    expect(getWorkspaceChanges().pending).toBe(true);
    submitted.band[0] = 99;
    await act(async () => { pending.resolve(response); await completion; });
    response.data.value = 99;
    response.warnings.push('changed caller response');
    expect(result.current.data?.value).toBe(0.2);
    expect(result.current.inputs?.band).toEqual([1, 4]);
    expect(result.current.warnings).toEqual(['low segment count']);
    expect(getWorkspaceChanges().pending).toBe(false);
    expect(getWorkspaceChanges().dirty).toBe(true);
    unmount();
    const remounted = renderHook(() => useSpectrumDiagnostic<Measurement>(source));
    expect(remounted.result.current.data?.value).toBe(0.2);
    expect(remounted.result.current.inputs?.band).toEqual([1, 4]);
    expect(remounted.result.current.warnings).toEqual(['low segment count']);
    expect(remounted.result.current.loading).toBe(false);
  });

  it.each(['replacement', 'rename', 'aba', 'availability'] as const)(
    'rejects a pending response after a %s transition', async (transition) => {
      const pending = deferred<ReturnType<typeof ok>>();
      const { result, rerender } = renderHook((props) => useSpectrumDiagnostic<Measurement>(props),
        { initialProps: source });
      let completion!: Promise<boolean>;
      act(() => { completion = result.current.run(() => pending.promise, inputs, 'failed'); });
      if (transition === 'availability') {
        rerender({ ...source, available: false });
        rerender(source);
      } else {
        rerender(transition === 'rename'
          ? { ...source, spectrumName: 'other-name' }
          : { ...source, resultId: 'parent-two' });
        if (transition === 'aba') rerender(source);
      }
      await act(async () => { pending.resolve(ok()); await completion; });
      expect(result.current.data).toBeNull();
      expect(result.current.loading).toBe(false);
      expect(savedDiagnostics()).toEqual({});
    },
  );

  it('rejects a response across a same-generation restart before React rerenders', async () => {
    publishBackendEpoch(4, true);
    const pending = deferred<ReturnType<typeof ok>>();
    const { result, rerender } = renderHook(() => useSpectrumDiagnostic<Measurement>(source));
    let completion!: Promise<boolean>;
    act(() => { completion = result.current.run(() => pending.promise, inputs, 'failed'); });
    publishBackendEpoch(4, false);
    publishBackendEpoch(4, true);
    await act(async () => { pending.resolve(ok()); await completion; });
    rerender();
    expect(result.current.data).toBeNull();
    expect(result.current.loading).toBe(false);
    expect(savedDiagnostics()).toEqual({});
  });

  it('cannot persist a response after unmount', async () => {
    const pending = deferred<ReturnType<typeof ok>>();
    const { result, unmount } = renderHook(() => useSpectrumDiagnostic<Measurement>(source));
    let completion!: Promise<boolean>;
    act(() => { completion = result.current.run(() => pending.promise, inputs, 'failed'); });
    unmount();
    await act(async () => { pending.resolve(ok()); await completion; });
    expect(savedDiagnostics()).toEqual({});
  });

  it('restores matching saved diagnostics read-only and rejects earlier in-flight work with the same parent', async () => {
    rememberDiagnostic({ workspaceKey: source.workspaceKey, kind: source.kind,
      parentName: source.spectrumName, parentResultId: source.resultId,
      data: { ...measurement, value: 0.3 }, inputs }, ['saved warning']);
    const saved = savedDiagnostics();
    const pending = deferred<ReturnType<typeof ok>>();
    const { result, rerender } = renderHook((props) => useSpectrumDiagnostic<Measurement>(props),
      { initialProps: source });
    let completion!: Promise<boolean>;
    act(() => { completion = result.current.run(() => pending.promise, inputs, 'failed'); });
    act(() => restoreDiagnostics(saved));
    await act(async () => { pending.resolve(ok()); await completion; });
    rerender({ ...source, available: false });
    expect(result.current.data?.value).toBe(0.3);
    expect(result.current.warnings).toEqual(['saved warning']);
    expect(result.current.stale).toBe(true);
    expect(result.current.loading).toBe(false);
    let called = false;
    await act(async () => { await result.current.run(async () => { called = true; return ok(); }, inputs, 'failed'); });
    expect(called).toBe(false);
  });

  it('rejects a success payload for a different parent ID or name', async () => {
    const { result } = renderHook(() => useSpectrumDiagnostic<Measurement>(source));
    for (const data of [{ ...measurement, result_id: 'other-id' }, { ...measurement, name: 'other-name' }]) {
      await act(async () => { await result.current.run(async () => ok(data), inputs, 'failed'); });
      expect(result.current.data).toBeNull();
      expect(result.current.error).toMatch(/different spectrum/);
      expect(savedDiagnostics()).toEqual({});
    }
  });

  it('keeps successful data and warnings after a newer failure and ignores older requests', async () => {
    const { result } = renderHook(() => useSpectrumDiagnostic<Measurement>(source));
    const older = deferred<ReturnType<typeof ok>>();
    let abandoned!: Promise<boolean>;
    act(() => { abandoned = result.current.run(() => older.promise, inputs, 'failed'); });
    await act(async () => { await result.current.run(async () => ok(measurement, ['original warning']), inputs, 'failed'); });
    await act(async () => { older.reject(new Error('old failure')); await abandoned; });
    expect(result.current.error).toBeNull();
    await act(async () => {
      await result.current.run(async () => ({ success: false, data: null, message: 'Rejected', error: null }), inputs, 'failed');
    });
    expect(result.current.data).toEqual(measurement);
    expect(result.current.warnings).toEqual(['original warning']);
    expect(result.current.error).toBe('Rejected');
  });

  it('uses separate request lanes for independent diagnostics', async () => {
    const pendingRms = deferred<ReturnType<typeof ok>>();
    const pendingNoise = deferred<ReturnType<typeof ok>>();
    const rms = renderHook(() => useSpectrumDiagnostic<Measurement>(source));
    const noise = renderHook(() => useSpectrumDiagnostic<Measurement>({ ...source, kind: 'white-noise' }));
    let first!: Promise<boolean>;
    let second!: Promise<boolean>;
    act(() => {
      first = rms.result.current.run(() => pendingRms.promise, inputs, 'failed');
      second = noise.result.current.run(() => pendingNoise.promise, inputs, 'failed');
    });
    await act(async () => { pendingNoise.resolve(ok()); await second; pendingRms.resolve(ok()); await first; });
    expect(rms.result.current.data).toEqual(measurement);
    expect(noise.result.current.data).toEqual(measurement);
    expect(Object.keys(savedDiagnostics())).toHaveLength(2);
  });

  it('will not issue a diagnostic without an immutable parent identity', async () => {
    const { result } = renderHook(() => useSpectrumDiagnostic<Measurement>({ ...source, resultId: undefined }));
    let called = false;
    await act(async () => { await result.current.run(async () => { called = true; return ok(); }, inputs, 'failed'); });
    expect(called).toBe(false);
  });

  it('does not issue a request from a retained callback for an abandoned parent', async () => {
    const { result, rerender } = renderHook((props) => useSpectrumDiagnostic<Measurement>(props),
      { initialProps: source });
    const abandonedRun = result.current.run;
    rerender({ ...source, resultId: 'parent-two' });
    let called = false;
    await act(async () => { await abandonedRun(async () => { called = true; return ok(); }, inputs, 'failed'); });
    expect(called).toBe(false);
    expect(getWorkspaceChanges().pending).toBe(false);
  });

  it('validates restored records as one transaction and owns returned snapshots', () => {
    rememberDiagnostic({ workspaceKey: source.workspaceKey, kind: source.kind,
      parentName: source.spectrumName, parentResultId: source.resultId, data: measurement, inputs }, ['saved warning']);
    const saved = savedDiagnostics();
    const key = diagnosticKey(source.workspaceKey, source.kind, source.spectrumName, source.resultId);
    expect(() => restoreDiagnostics({ ...saved, '__diagnostic__:bad': { ...saved[key], result: {} } })).toThrow(/Invalid/);
    expect(diagnosticResult<Measurement>(key)?.result.data).toEqual(measurement);
    (saved[key].result as { data: Measurement }).data.value = 99;
    saved[key].warnings.push('external mutation');
    expect(diagnosticResult<Measurement>(key)?.result.data.value).toBe(0.2);
    expect(diagnosticResult<Measurement>(key)?.warnings).toEqual(['saved warning']);
  });
});
