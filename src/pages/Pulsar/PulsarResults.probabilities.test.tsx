import { cleanup, render, screen, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { afterEach, describe, expect, it } from 'vitest';
import type { PulsarSearchView, PulsarView } from '@/types/pulsar';
import capture from '@/test/nustarPulsarUnderflow.json';
import PulsarResults from './PulsarResults';

// Captured from the actual NuSTAR FPMA measured phase-selected stress case.
// The independent Python reference verifies the grid, both finite log tails,
// source lineage and the explicit limits of the ideal-Poisson interpretation.
afterEach(cleanup);

function show(result: PulsarView) {
  render(<MemoryRouter><PulsarResults operation={result.kind === 'pulsar_search' ? 'search' : result.kind === 'pulsar_fold' ? 'fold' : 'phaseogram'} result={result}
    inputs={null} currentInputs={null} identity={null} status="current" warnings={[]} cancelled={false} canHandoff={false} handoff={() => undefined} /></MemoryRouter>);
}

const search = capture.search as unknown as PulsarSearchView;

describe('finite log probabilities and explicit measured numerical underflow', () => {
  it('maps an original candidate index to the sampled inference row and preserves its finite log tail', () => {
    show(search);
    const table = screen.getByRole('table', { name: 'Period search candidates' });
    expect(within(table).getByRole('columnheader', { name: 'Local ln(p)' })).toBeVisible();
    const candidate = within(table).getAllByRole('row')[1];
    const index = search.candidates[0].index;
    const position = search.display.frequency_indices?.indexOf(index);
    expect(position).toBeDefined();
    expect(position).not.toBe(index);
    expect(within(candidate).getByText(String(index))).toBeVisible();
    expect(within(candidate).getByText('Underflow (stored 0)', { exact: true })).toBeVisible();
    const logTail = capture.search.inference.local_log_p_values[position!];
    expect(logTail).not.toBeNull();
    expect(within(candidate).getByText(logTail!.toPrecision(7), { exact: true })).toBeVisible();
    expect(within(candidate).getByText('asymptotic_uniform_poisson_reference', { exact: true })).toBeVisible();
    const warning = screen.getAllByRole('alert').find(alert =>
      alert.textContent?.includes('deliberately phase-selected for a numerical probability stress test'),
    );
    expect(warning).toBeVisible();
  });

  it.each(['fold', 'phaseogram'] as const)('shows the finite logarithm beside an underflowed measured %s local probability', (kind) => {
    const result = capture[kind];
    show(result as unknown as PulsarView);
    const logTail = result.inference.local_log_p_values[0];
    expect(logTail).not.toBeNull();
    expect(screen.getByText(text => text.includes(`Local probability: Underflow (stored 0). Local ln(p): ${logTail!.toPrecision(7)}.`))).toBeVisible();
    expect(screen.getByText(/Reference status: asymptotic_uniform_poisson_reference/)).toBeVisible();
  });

  it('keeps unsupported candidate probabilities and logarithms unavailable with their reason', () => {
    show(search);
    const rank = search.candidates.findIndex(candidate => candidate.local_p_value === null);
    expect(rank).toBeGreaterThan(0);
    const candidate = within(screen.getByRole('table', { name: 'Period search candidates' })).getAllByRole('row')[rank + 1];
    expect(within(candidate).getAllByText('Unavailable', { exact: true })).toHaveLength(2);
    expect(within(candidate).getByText('unavailable_nonuniform_phase_exposure', { exact: true })).toBeVisible();
    expect(within(candidate).queryByText('Underflow (stored 0)')).toBeNull();
  });
});
