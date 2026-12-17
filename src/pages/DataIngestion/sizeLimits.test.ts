import { describe, expect, it } from 'vitest';
import { archiveSizeWarning, batchFileOverLimit, downloadGuidance, exportRowWarning, recommendPartialLoading } from './sizeLimits';

const limit = 8 * 1024 ** 3;

describe('event input size guidance', () => {
  it('treats listing sizes as estimates and separates the two limits', () => {
    expect(archiveSizeWarning(0)).toBeNull();
    expect(archiveSizeWarning(limit)).toBeNull();
    expect(archiveSizeWarning(20 * 1024 ** 3)).toContain('8 GiB');
    expect(archiveSizeWarning(20 * 1024 ** 3 + 1)).toContain('20 GiB');
  });

  it('distinguishes a saved download from an event file that can be opened', () => {
    expect(downloadGuidance(limit)).toContain('Local File');
    expect(downloadGuidance(limit + 1)).toMatch(/saved.*8 GiB/i);
    expect(downloadGuidance(limit + 1)).not.toContain('Use "Local File"');
  });

  it('keeps RAM recommendations for supported sizes, including the boundary', () => {
    expect(recommendPartialLoading({ file_size_bytes: limit, recommend_lazy: true })).toBe(true);
    expect(recommendPartialLoading({ file_size_bytes: limit, recommend_lazy: false })).toBe(false);
    expect(recommendPartialLoading({ file_size_bytes: limit + 1, recommend_lazy: true })).toBe(false);
  });

  it('uses exact bytes for each file, even if a rounded batch estimate hides the excess', () => {
    const files = [limit, limit, limit + 1].map(size_bytes => ({ size_bytes, size_mb: 8192 }));
    expect(files.map(batchFileOverLimit)).toEqual([false, false, true]);
  });

  it('accepts old batch estimates and avoids classifying rounded boundary values', () => {
    expect(batchFileOverLimit({ size_mb: 8192 })).toBe(false);
    expect(batchFileOverLimit({ size_mb: 8192.1 })).toBe(true);
  });
});

it('separates event and light-curve export limits from the input size limit', () => {
  expect(exportRowWarning(2_000_000, 'event')).toBeNull();
  expect(exportRowWarning(2_000_001, 'event')).toMatch(/2 million.*smaller.*range/i);
  expect(exportRowWarning(2_000_001, 'lightcurve')).toMatch(/2 million.*bins/i);
});
