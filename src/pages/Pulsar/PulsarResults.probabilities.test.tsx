import { cleanup, render, screen, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { PulsarFoldArrays, PulsarView } from '@/types/pulsar';
import PulsarResults from './PulsarResults';

vi.mock('@/components/plots/PlotlyChart', () => ({ default: () => <div /> }));
afterEach(cleanup);

const source = { name: 'recorded-photons', result_id: 'source-id', backend_session_id: 'source-session' };
const commonRequest = { event_list_name: source.name, expected_event_list_id: source.result_id, output_name: 'recorded-pulse', reference_time: '300000000', nbin: 4 };
const profile: PulsarFoldArrays = {
  phase_edges: [0, 0.25, 0.5, 0.75, 1], phase_centers: [0.125, 0.375, 0.625, 0.875],
  counts: [400, 1, 1, 1], exposure: [1, 1, 1, 1], rate: [400, 1, 1, 1],
  rate_error: [20, 1, 1, 1], valid_exposure: [true, true, true, true],
};
function base() {
  return {
    schema: 'fixture-view.v1', full_product_schema: 'fixture.v1', name: 'recorded-pulse', result_id: 'recorded-id', backend_session_id: 'recorded-session', created_at: '2026-11-16T12:00:00Z',
    source_event_list: source, input_snapshot: { identity: source, source_digest: 'a'.repeat(64), metadata: { timesys: 'tdb', timeref: 'solarsystem' }, event_count: 403, gti_count: 1 },
    input_summary: {}, algorithm: 'declared-unit-fixture', public_api_calls: [], warnings: [], limitations: ['Local references remain conditional on their recorded assumptions.'],
    display: { full_record_verified: true, export_full_product_available: true, preview_only: true, sampling: 'all_original_cells' },
    inference: { local_p_values: [0], local_log_p_values: [-7500], local_probability_status: ['asymptotic_uniform_poisson_reference'] },
    statistic: 15000,
  };
}
function fold(kind: 'pulsar_fold' | 'pulsar_phaseogram'): PulsarView {
  const common = { ...base(), settings: { requested: { ...commonRequest, frequency: 7.125 }, effective: { reference_time: '300000000', frequency: 7.125, nbin: 4 } } };
  return kind === 'pulsar_fold' ? { ...common, kind, arrays: structuredClone(profile) } : {
    ...common, kind, arrays: { ...structuredClone(profile), time_edges: [0, 4], time_centers: [2], counts_matrix: [profile.counts], exposure_matrix: [profile.exposure], rate_matrix: [profile.rate], rate_error_matrix: [profile.rate_error], valid_exposure_matrix: [profile.valid_exposure] },
  };
}
function search(): PulsarView {
  return {
    ...base(), kind: 'pulsar_search', arrays: { frequencies: [7, 7.125, 7.25], statistics: [4, 15000, 2], phase_exposure_uniform: [false, true, false] },
    settings: { requested: { ...commonRequest, frequency_min: 7, frequency_max: 7.25, frequency_count: 2049, method: 'z2_n', nharm: 1 }, effective: { reference_time: '300000000', nbin: 4, method: 'z2_n', nharm: 1 } },
    display: { ...base().display, original_frequency_count: 2049, displayed_frequency_count: 3, frequency_indices: [0, 1024, 2048] },
    inference: { local_p_values: [null, 0, null], local_log_p_values: [null, -7500, null], local_probability_status: ['unavailable_nonuniform_phase_exposure', 'asymptotic_uniform_poisson_reference', 'unavailable_nonuniform_phase_exposure'] },
    candidates: [{ index: 1024, frequency: 7.125, statistic: 15000, local_p_value: 0, local_probability_status: 'asymptotic_uniform_poisson_reference' }, { index: 2048, frequency: 7.25, statistic: 2, local_p_value: null, local_probability_status: 'unavailable_nonuniform_phase_exposure' }],
  };
}
function show(result: PulsarView) {
  render(<PulsarResults operation={result.kind === 'pulsar_search' ? 'search' : result.kind === 'pulsar_fold' ? 'fold' : 'phaseogram'} result={result}
    inputs={null} currentInputs={null} identity={null} status="current" warnings={[]} cancelled={false} canHandoff={false} handoff={() => undefined} />);
}

describe('finite log probabilities and explicit numerical underflow', () => {
  it('maps an original candidate index to the sampled inference row and preserves its finite log tail', () => {
    show(search());
    const table = screen.getByRole('table', { name: 'Period search candidates' });
    expect(within(table).getByRole('columnheader', { name: 'Local ln(p)' })).toBeInTheDocument();
    const candidate = within(table).getAllByRole('row')[1];
    expect(within(candidate).getByText('Underflow (stored 0)', { exact: true })).toBeInTheDocument();
    expect(within(candidate).getByText('-7500.000', { exact: true })).toBeInTheDocument();
    expect(within(candidate).getByText('asymptotic_uniform_poisson_reference', { exact: true })).toBeInTheDocument();
  });

  it.each(['pulsar_fold', 'pulsar_phaseogram'] as const)('shows the finite logarithm beside an underflowed %s local probability', (kind) => {
    show(fold(kind));
    expect(screen.getByText(/Local probability: Underflow \(stored 0\)\. Local ln\(p\): -7500\.000\./)).toBeInTheDocument();
    expect(screen.getByText(/Reference status: asymptotic_uniform_poisson_reference/)).toBeInTheDocument();
  });

  it('keeps unsupported candidate probabilities and logarithms unavailable with their reason', () => {
    show(search());
    const candidate = within(screen.getByRole('table', { name: 'Period search candidates' })).getAllByRole('row')[2];
    expect(within(candidate).getAllByText('Unavailable', { exact: true })).toHaveLength(2);
    expect(within(candidate).getByText('unavailable_nonuniform_phase_exposure', { exact: true })).toBeInTheDocument();
    expect(within(candidate).queryByText('Underflow (stored 0)')).not.toBeInTheDocument();
  });
});
