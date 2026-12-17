import { expect, it } from 'vitest';
import { peakSearchDraft } from './PeakSearch';

it('keeps the original frequency and never expands a filtered observation to all photons', () => {
  const event = { name: 'obs', dataset_id: 'event-1' };
  const spectrum = { name: 'ps', freq: [1, 2], power: [3, 5], n_freq: 2, df: 1, inputs: [event] };
  expect(peakSearchDraft(spectrum, 2)?.selectedSource).toBe('["obs","event-1"]');
  expect(peakSearchDraft({ ...spectrum, inputs: [{ ...event, selection: { detector_ids: [1] } }] }, 2)).toBeNull();
  expect(peakSearchDraft({ ...spectrum, inputs: [{ name: 'lc', result_id: 'lc-1' }] }, 2)).toBeNull();
  expect(peakSearchDraft({ ...spectrum, df: [1, 2] }, 2)).toBeNull();
  expect(peakSearchDraft(spectrum, 0)).toBeNull();
});
