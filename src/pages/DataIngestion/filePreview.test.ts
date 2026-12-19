import { expect, it } from 'vitest';
import metadata from '@/test/missionFileMetadata.json';
import { describeFileTiming, describeRowRequest } from './filePreview';

// tests.check_rxte_batch metadata captures granted previews of both observations.
it('distinguishes the AstroSat parent header from sampled Crab photon endpoints', () => {
  const parent = describeFileTiming(metadata.crab);
  const sampled = describeFileTiming(metadata.crabEndpoints);
  expect(parent.message).toContain('Header span 7260.72 s');
  expect(parent.message).toContain('Verify exposure');
  expect(parent.goodTime).toBeNull();
  expect(sampled.message).toContain('Endpoint span 0.67 s');
  expect(sampled.goodTime).toBeNull();
});

it('reports RXTE good time separately and limits available rows to the selected file', () => {
  const { rxte, crab } = metadata;
  const timing = describeFileTiming(rxte);
  expect(timing.message).toContain('Header span 102.00 s');
  expect(timing.goodTime).toBe('99.004355 s');
  expect(describeRowRequest(37, 91, rxte.total_events)).toBe('Request up to 91 events from index 37.');
  expect(describeRowRequest(37, 10000, crab.total_events)).toContain('Only 963 rows remain');
  expect(describeRowRequest(crab.total_events, 91, crab.total_events)).toMatch(/must be below/);
  expect(describeRowRequest(37, 10000)).not.toContain('remain');
});
