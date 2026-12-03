import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { BackendContext } from '@/context/BackendContext';
import { publishBackendEpoch } from '@/api/backendEpoch';
import { PULSAR_DEFAULTS, PULSAR_DRAFT_KEYS } from '@/api/pulsarDraft';
import type { PulsarOperation } from '@/api/pulsarSession';
import { restoreWorkspaceSession, workspaceSession } from '@/api/workspaceSession';
import type { EventListSummary } from '@/api/dataApi';
import PulsarWorkbench from './PulsarWorkbench';

const source: EventListSummary = { name: 'coherent-events', dataset_id: 'immutable-events-id', n_events: 1200, time_range: [300000000, 300000032], gti_count: 2 };
const clients: QueryClient[] = [];
let catalog: EventListSummary[];
let posted: { operation: string; request: Record<string, unknown> }[];
let unexpected: string[];
const runs = { search: 'Search periods', fold: 'Fold events', phaseogram: 'Create phaseogram' };
function mount(operation: PulsarOperation) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } }); clients.push(client);
  return render(<QueryClientProvider client={client}><BackendContext.Provider value={{ generation: 1, phase: 'ready', port: 50001, isReady: true, error: null }}><MemoryRouter><PulsarWorkbench operation={operation} /></MemoryRouter></BackendContext.Provider></QueryClientProvider>);
}
function draft(operation: PulsarOperation, extra: Record<string, unknown> = {}) {
  return { ...PULSAR_DEFAULTS[operation], selectedSource: JSON.stringify([source.name, source.dataset_id]), ...extra };
}
function seed(operation: PulsarOperation, extra: Record<string, unknown> = {}) {
  restoreWorkspaceSession({ version: 1, fields: { [PULSAR_DRAFT_KEYS[operation]]: draft(operation, extra) } });
}
function change(label: string, value: string) { fireEvent.change(screen.getByLabelText(label), { target: { value } }); }
beforeEach(() => {
  publishBackendEpoch(1, true); catalog = structuredClone([source]); posted = []; unexpected = [];
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, options?: RequestInit) => {
    const path = new URL(String(input)).pathname;
    if (path === '/api/data/') return new Response(JSON.stringify({ success: true, data: catalog, message: 'Loaded', error: null }));
    if (/^\/api\/pulsar\/(search|fold|phaseogram)$/.test(path)) {
      posted.push({ operation: path.split('/').at(-1)!, request: JSON.parse(String(options?.body)) as Record<string, unknown> });
      return new Response(JSON.stringify({ success: false, data: null, message: 'Declared request received', error: null, warnings: ['Worker admission advisory.'] }));
    }
    unexpected.push(path); throw new Error(`Unexpected request ${path}`);
  }));
});
afterEach(() => {
  expect(unexpected).toEqual([]); cleanup(); for (const client of clients.splice(0)) client.clear();
  vi.unstubAllGlobals(); publishBackendEpoch(null, true);
});

describe.each(['search', 'fold', 'phaseogram'] as PulsarOperation[])('%s timing controls', (operation) => {
  it('requires a deliberate native identity selection and submits its complete declared request', async () => {
    mount(operation);
    const run = screen.getByRole('button', { name: runs[operation] }); expect(run).toBeDisabled();
    await userEvent.click(await screen.findByRole('combobox', { name: 'Event list' }));
    await userEvent.click(await screen.findByRole('option', { name: /^coherent-events/ }));
    change('Store result as', '  coherent-result  '); change('Reference epoch (s)', '300000000.000000000000001');
    expect(run).toBeEnabled(); await userEvent.click(run);
    await waitFor(() => expect(posted).toHaveLength(1));
    expect(posted[0]).toEqual({ operation, request: {
      event_list_name: source.name, expected_event_list_id: source.dataset_id, output_name: 'coherent-result',
      reference_time: '300000000.000000000000001', nbin: 32, background: true,
      ...(operation === 'search' ? { frequency_min: 0.9, frequency_max: 1.1, frequency_count: 101, method: 'epoch_folding', nharm: 2 }
        : operation === 'phaseogram' ? { frequency: 1, nt: 32 } : { frequency: 1 }),
    } });
    await screen.findByText('Declared request received');
  });

  it('preserves an exact decimal epoch and leaves a blank epoch as an explicit backend default', async () => {
    seed(operation, { referenceTime: '' }); mount(operation);
    const run = screen.getByRole('button', { name: runs[operation] }); await waitFor(() => expect(run).toBeEnabled());
    await userEvent.click(run); await waitFor(() => expect(posted).toHaveLength(1));
    expect(posted[0].request.reference_time).toBeNull();
    expect(workspaceSession().fields[PULSAR_DRAFT_KEYS[operation]]).toMatchObject({ referenceTime: '' });
  });

  it('refuses malformed names, epochs and phase bins without repairing the unsent draft', async () => {
    seed(operation); mount(operation);
    const run = screen.getByRole('button', { name: runs[operation] }); await waitFor(() => expect(run).toBeEnabled());
    for (const [label, values, valid] of [
      ['Store result as', ['', '../escape', 'x'.repeat(65)], 'valid-name'],
      ['Reference epoch (s)', ['NaN', 'Infinity', '1,2', '0x10', '1e309'], '300000000.000000000000001'],
      ['Phase bins', ['', '3', '257', '16.5', 'NaN'], '32'],
    ] as const) {
      for (const value of values) {
        change(label, value); expect(screen.getByLabelText(label)).toHaveValue(value); expect(run, `${label}=${value}`).toBeDisabled();
        fireEvent.click(run); expect(posted).toHaveLength(0);
      }
      change(label, valid); expect(run).toBeEnabled();
    }
  });

  it('retains malformed restored values until explicit repair and does not enable the worker', async () => {
    seed(operation, { frequency: null, referenceTime: 300000000, extension: { retain: true } });
    const before = workspaceSession(); mount(operation);
    await screen.findByRole('combobox', { name: 'Event list' });
    expect(screen.getByRole('button', { name: runs[operation] })).toBeDisabled();
    expect(workspaceSession()).toEqual(before); expect(posted).toHaveLength(0);
  });

  it('does not turn a same-name event list without an immutable identity into an authorized source', async () => {
    catalog = [{ ...source, dataset_id: undefined }]; seed(operation); mount(operation);
    await screen.findByText('The selected source is unavailable or its immutable identity changed. Choose a current event list explicitly.');
    expect(screen.getByRole('button', { name: runs[operation] })).toBeDisabled(); expect(posted).toHaveLength(0);
  });
});

describe('bounded search and phaseogram controls', () => {
  it('submits unbinned harmonic controls while preserving the declared frequency grid', async () => {
    seed('search', { method: 'z2_n', frequencyMin: '7', frequencyMax: '7.25', frequencyCount: '513', nharm: '3', nbin: '64' }); mount('search');
    const run = screen.getByRole('button', { name: runs.search }); await waitFor(() => expect(run).toBeEnabled());
    await userEvent.click(run); await waitFor(() => expect(posted).toHaveLength(1));
    expect(posted[0].request).toMatchObject({ method: 'z2_n', frequency_min: 7, frequency_max: 7.25, frequency_count: 513, nharm: 3, nbin: 64 });
  });

  it('checks the event-frequency-harmonic budget before submitting', async () => {
    catalog = [{ ...source, n_events: 48000 }]; seed('search', { method: 'z2_n', frequencyCount: '1025' }); mount('search');
    const run = screen.getByRole('button', { name: runs.search }); await waitFor(() => expect(run).toBeEnabled());
    change('Frequency samples', '1050'); expect(run).toBeDisabled(); fireEvent.click(run); expect(posted).toHaveLength(0);
    change('Frequency samples', '1025'); expect(run).toBeEnabled();
  });

  it('refuses reversed or collapsed frequency bounds and fractional grid or harmonic controls', async () => {
    seed('search'); mount('search'); const run = screen.getByRole('button', { name: runs.search }); await waitFor(() => expect(run).toBeEnabled());
    for (const [label, invalid, valid] of [
      ['Minimum frequency (Hz)', '1.1', '0.9'], ['Minimum frequency (Hz)', '0', '0.9'], ['Maximum frequency (Hz)', '1e7', '1.1'],
      ['Frequency samples', '1', '101'], ['Frequency samples', '8193', '101'], ['Frequency samples', '17.5', '101'],
      ['Harmonics', '0', '2'], ['Harmonics', '17', '2'], ['Harmonics', '1.5', '2'],
    ]) { change(label, invalid); expect(run, `${label}=${invalid}`).toBeDisabled(); fireEvent.click(run); change(label, valid); expect(run).toBeEnabled(); }
    expect(posted).toHaveLength(0);
  });

  it('preserves unsupported search method text without choosing a replacement', async () => {
    seed('search', { method: 'future-search' }); mount('search');
    await screen.findByText('Unsupported saved method'); expect(screen.getByRole('button', { name: runs.search })).toBeDisabled();
    expect(workspaceSession().fields[PULSAR_DRAFT_KEYS.search]).toMatchObject({ method: 'future-search' }); expect(posted).toHaveLength(0);
  });

  it('keeps invalid phaseogram time bins visible and sends no job', async () => {
    seed('phaseogram'); mount('phaseogram'); const run = screen.getByRole('button', { name: runs.phaseogram }); await waitFor(() => expect(run).toBeEnabled());
    for (const value of ['', '0', '513', '2.5', 'Infinity']) {
      change('Time bins', value); expect(run).toBeDisabled(); expect(screen.getByLabelText('Time bins')).toHaveValue(value); fireEvent.click(run);
    }
    expect(posted).toHaveLength(0); change('Time bins', '64'); expect(run).toBeEnabled();
  });
});
