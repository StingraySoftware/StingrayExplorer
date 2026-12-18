import { parseNumber } from '@/utils/numbers';
import type { GtiEdges } from '@/api/gtiApi';

export function thresholds(low: string, high: string) {
  const minimum = low.trim() ? parseNumber(low) : undefined;
  const maximum = high.trim() ? parseNumber(high) : undefined;
  if (minimum === null || maximum === null ||
    (minimum === undefined && maximum === undefined) ||
    (minimum !== undefined && maximum !== undefined && minimum >= maximum)) return null;
  return { minimum, maximum };
}

export function edgeFilter(start: string, stop: string, duration: string): GtiEdges | null {
  const a = parseNumber(start), b = parseNumber(stop), length = parseNumber(duration);
  if (a === null || b === null || length === null || a < 0 || b < 0 || length < 0) return null;
  return { trim_start_s: a, trim_stop_s: b, min_duration_s: length };
}
