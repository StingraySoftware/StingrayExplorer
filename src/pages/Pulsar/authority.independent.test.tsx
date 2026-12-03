import { act, cleanup, fireEvent, render, renderHook, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { Link, MemoryRouter, Route, Routes } from 'react-router';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { captureBackendEpoch, publishBackendEpoch } from '@/api/backendEpoch';
import type { ApiResponse } from '@/api/client';
import type { EventListSummary } from '@/api/dataApi';
import { PULSAR_DEFAULTS, PULSAR_DRAFT_KEYS, usePulsarDraft } from '@/api/pulsarDraft';
import { PULSAR_LABELS, pulsarSessions, type PulsarOperation } from '@/api/pulsarSession';
import { restoreAnalyses, savedAnalyses } from '@/api/projectResults';
import { getWorkspaceChanges, resetWorkspaceChanges } from '@/api/workspaceChanges';
import { restoreWorkspaceSession, setWorkspaceFields, workspaceSession } from '@/api/workspaceSession';
import { BackendContext } from '@/context/BackendContext';
import type { PulsarAnalysisRequest, PulsarView } from '@/types/pulsar';
import PulsarWorkbench from './PulsarWorkbench';
import { usePulsarAuthority } from './usePulsarAuthority';

const operations: PulsarOperation[] = ['search', 'fold', 'phaseogram'];

vi.mock('@/components/plots/PlotlyChart', () => ({
  default: ({ data }: { data: unknown }) => <output aria-label="Independent rendered Pulsar plot">{JSON.stringify(data)}</output>,
}));

function authority(operation: PulsarOperation) {
  const key = PULSAR_DRAFT_KEYS[operation];
  const saved = workspaceSession().fields[key];
  const previous = saved !== null && typeof saved === 'object' && !Array.isArray(saved) ? saved : PULSAR_DEFAULTS[operation];
  const selectedSource = JSON.stringify(['source-a', 'id-a']);
  act(() => setWorkspaceFields({ [key]: { ...previous, selectedSource } }));
  const initial = { key: JSON.stringify([captureBackendEpoch().version, selectedSource]), missing: false };
  return renderHook(({ key, missing }) => {
    const draft = usePulsarDraft(operation);
    return { draft, authority: usePulsarAuthority(pulsarSessions[operation], key, missing, draft.isCurrent) };
  }, { initialProps: initial });
}

beforeEach(() => {
  publishBackendEpoch(1, true);
  for (const session of Object.values(pulsarSessions)) {
    session.invalidate();
    session.selectSource('');
  }
});
afterEach(() => {
  cleanup();
  publishBackendEpoch(null, true);
});

describe.each(operations)('independent %s authority interleavings', (operation) => {
  it('refuses an old committed callback during a same-generation backend restart before React commits', () => {
    const view = authority(operation);
    const previous = view.result.current.authority;
    expect(previous.capture()).not.toBeNull();
    act(() => {
      publishBackendEpoch(1, false);
      publishBackendEpoch(1, true);
      expect(previous.capture()).toBeNull();
      expect(previous.canCancel()).toBe(false);
    });
    view.rerender({ key: JSON.stringify([captureBackendEpoch().version, JSON.stringify(['source-a', 'id-a'])]), missing: false });
    expect(view.result.current.authority.capture()).not.toBeNull();
  });

  it('refuses the previously enabled callback immediately after an external invalid raw draft edit', () => {
    const view = authority(operation);
    const previous = view.result.current.authority.capture;
    act(() => {
      setWorkspaceFields({ [PULSAR_DRAFT_KEYS[operation]]: { ...PULSAR_DEFAULTS[operation], frequency: '' } });
      expect(previous()).toBeNull();
    });
    expect(view.result.current.draft.text('frequency')).toBe('');
  });

  it('does not regain previous request authority after the source changes away and back', () => {
    const view = authority(operation);
    const session = pulsarSessions[operation];
    const oldSource = view.result.current.authority.capture();
    expect(oldSource).not.toBeNull();
    view.rerender({ key: JSON.stringify([captureBackendEpoch().version, JSON.stringify(['source-b', 'id-b'])]), missing: false });
    view.rerender({ key: JSON.stringify([captureBackendEpoch().version, JSON.stringify(['source-a', 'id-a'])]), missing: false });
    expect(session.isSourceCurrent(oldSource!)).toBe(false);
    expect(view.result.current.authority.capture()).not.toBeNull();
  });

  it('invalidates an already submitted source token when its catalog entry disappears and later returns', () => {
    const view = authority(operation);
    const source = view.result.current.authority.capture();
    view.rerender({ key: JSON.stringify([captureBackendEpoch().version, JSON.stringify(['source-a', 'id-a'])]), missing: true });
    expect(pulsarSessions[operation].isSourceCurrent(source!)).toBe(false);
    view.rerender({ key: JSON.stringify([captureBackendEpoch().version, JSON.stringify(['source-a', 'id-a'])]), missing: false });
    expect(pulsarSessions[operation].isSourceCurrent(source!)).toBe(false);
  });

  it('rejects project restoration even when it restores an equivalent source and draft before React commits', () => {
    restoreWorkspaceSession({ version: 1, fields: { [PULSAR_DRAFT_KEYS[operation]]: { ...PULSAR_DEFAULTS[operation] } } });
    const view = authority(operation);
    const previous = view.result.current.authority.capture;
    const priorWorkspace = workspaceSession();
    act(() => {
      restoreWorkspaceSession(structuredClone(priorWorkspace));
      restoreAnalyses({});
      expect(previous()).toBeNull();
    });
    expect(view.result.current.authority.capture()).not.toBeNull();
  });

  it('cannot use an unmounted committed callback to run or cancel another operation', () => {
    const view = authority(operation);
    const previous = view.result.current.authority;
    view.unmount();
    expect(previous.capture()).toBeNull();
    expect(previous.canCancel()).toBe(false);
  });
});

describe('independent Pulsar raw workspace preservation', () => {
  it('renders defaults for all three uninitialized workflows without changing the project', () => {
    resetWorkspaceChanges();
    const before = workspaceSession();
    const view = renderHook(() => [usePulsarDraft('search'), usePulsarDraft('fold'), usePulsarDraft('phaseogram')]);
    expect(view.result.current.map((draft) => draft.text('outputName'))).toEqual(['pulsar_search', 'pulsar_fold', 'pulsar_phaseogram']);
    expect(workspaceSession()).toEqual(before);
    expect(getWorkspaceChanges()).toMatchObject({ dirty: false, pending: false });
  });

  it.each(operations)('retains malformed %s restored values and extension metadata until explicit repair', (operation) => {
    const key = PULSAR_DRAFT_KEYS[operation];
    const malformed = { ...PULSAR_DEFAULTS[operation], referenceTime: 59000, frequency: null, extension: { retained: ['timing advisory'] } };
    restoreWorkspaceSession({ version: 1, fields: { [key]: malformed } });
    resetWorkspaceChanges();
    const view = renderHook(() => usePulsarDraft(operation));
    expect(view.result.current.malformed).toBe(true);
    expect(view.result.current.text('referenceTime')).toBe('');
    expect(view.result.current.text('frequency')).toBe('');
    expect(workspaceSession().fields[key]).toEqual(malformed);
    expect(getWorkspaceChanges().dirty).toBe(false);
    act(() => view.result.current.update('referenceTime', '59000.0000000000001'));
    expect(workspaceSession().fields[key]).toEqual({ ...malformed, referenceTime: '59000.0000000000001' });
    expect(view.result.current.malformed).toBe(true);
    act(() => view.result.current.update('frequency', '1'));
    expect(view.result.current.malformed).toBe(false);
    expect(workspaceSession().fields[key]).toEqual({ ...malformed, referenceTime: '59000.0000000000001', frequency: '1' });
  });

  it('an edit in one workflow leaves the other two committed drafts and source authority current', () => {
    const search = authority('search');
    const folding = authority('fold');
    const phaseogram = authority('phaseogram');
    const oldSearch = search.result.current.authority.capture;
    const oldFold = folding.result.current.authority.capture;
    const oldPhaseogram = phaseogram.result.current.authority.capture;
    act(() => {
      search.result.current.draft.update('frequencyCount', '');
      expect(oldSearch()).toBeNull();
      expect(oldFold()).not.toBeNull();
      expect(oldPhaseogram()).not.toBeNull();
    });
    expect(workspaceSession().fields[PULSAR_DRAFT_KEYS.fold]).toEqual({ ...PULSAR_DEFAULTS.fold, selectedSource: JSON.stringify(['source-a', 'id-a']) });
    expect(workspaceSession().fields[PULSAR_DRAFT_KEYS.phaseogram]).toEqual({ ...PULSAR_DEFAULTS.phaseogram, selectedSource: JSON.stringify(['source-a', 'id-a']) });
  });
});

const uiLabels = {
  search: { run: 'Search periods', cancel: 'Cancel search', region: 'Pulsar search result' },
  fold: { run: 'Fold events', cancel: 'Cancel folding', region: 'Pulsar folding result' },
  phaseogram: { run: 'Create phaseogram', cancel: 'Cancel phaseogram', region: 'Pulsar phaseogram result' },
};
const uiPaths = { search: '/pulsar/search', fold: '/pulsar/folding', phaseogram: '/pulsar/phaseogram' };
const sourceA: EventListSummary = { name: 'coherent-photons-a', dataset_id: 'native-input-a', n_events: 128, time_range: [0, 32], gti_count: 1 };
const sourceB: EventListSummary = { name: 'coherent-photons-b', dataset_id: 'native-input-b', n_events: 128, time_range: [0, 32], gti_count: 1 };
const clients: QueryClient[] = [];

function response<T>(data: T): ApiResponse<T> { return { success: true, data, message: 'Done', error: null, warnings: [] }; }
function json(payload: unknown) { return new Response(JSON.stringify(payload), { status: 200, headers: { 'Content-Type': 'application/json' } }); }
function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((complete) => { resolve = complete; });
  return { promise, resolve };
}
function requestFor(operation: PulsarOperation): PulsarAnalysisRequest {
  const common = { event_list_name: sourceA.name, expected_event_list_id: sourceA.dataset_id!, output_name: `submitted-${operation}`, reference_time: null, nbin: 32 };
  if (operation === 'search') return { ...common, frequency_min: 0.9, frequency_max: 1.1, frequency_count: 101, method: 'epoch_folding', nharm: 2 };
  if (operation === 'phaseogram') return { ...common, frequency: 1, nt: 32 };
  return { ...common, frequency: 1 };
}
function product(operation: PulsarOperation, id = `completed-${operation}`, requested = requestFor(operation)): PulsarView {
  const kind = operation === 'fold' ? 'pulsar_fold' : operation === 'search' ? 'pulsar_search' : 'pulsar_phaseogram';
  const source = { name: requested.event_list_name, result_id: requested.expected_event_list_id, backend_session_id: 'source-session' };
  const common = {
    schema: `stingray-explorer.${kind.replace('_', '-')}-view.v1`, full_product_schema: `stingray-explorer.${kind.replace('_', '-')}.v1`,
    name: requested.output_name, result_id: id, backend_session_id: 'analysis-session', created_at: '2026-11-16T12:00:00.000Z',
    source_event_list: source,
    input_snapshot: { identity: source, metadata: { mjdref: '59000.123456789012345', timesys: 'tdb', timeref: 'solarsystem' }, source_digest: 'a'.repeat(64), event_count: 128, gti_count: 1 },
    settings: { requested, effective: { reference_time: requested.reference_time ?? '0', nbin: requested.nbin, frequency: 1, method: 'epoch_folding' as const, nharm: 2, nt: 32 } },
    input_summary: { input_events: 128, selected_events: 128, excluded_events: 0, gti: [[0, 32]], exposure: 32 },
    inference: { status: 'unavailable', reason: 'Recorded exposure assumptions require explicit evaluation.', search_probability_status: 'unavailable' },
    algorithm: 'independently-declared-ui-fixture', public_api_calls: [], warnings: ['Preserved timing advisory.'], limitations: ['The supplied event times are used without clock correction.'],
    display: { export_full_product_available: true, full_record_verified: true, preview_only: true, sampling: 'all_original_cells' },
  };
  const phase = {
    phase_edges: Array.from({ length: 33 }, (_, index) => index / 32), phase_centers: Array.from({ length: 32 }, (_, index) => (index + 0.5) / 32),
    counts: Array(32).fill(4) as number[], exposure: Array(32).fill(1) as number[], rate: Array(32).fill(4) as number[], rate_error: Array(32).fill(2) as number[], valid_exposure: Array(32).fill(true) as boolean[],
  };
  if (operation === 'search') return {
    ...common, kind: 'pulsar_search', arrays: { frequencies: [0.9, 1, 1.1], statistics: [10, 60, 12], phase_exposure_uniform: [true, true, true], local_p_values: [null, null, null], local_log_p_values: [null, null, null] },
    candidates: [{ index: 50, frequency: 1, statistic: 60, local_p_value: null, local_log_p_value: null }],
    display: { ...common.display, original_frequency_count: 101, displayed_frequency_count: 3, frequency_indices: [0, 50, 100], sampling: 'evenly_spaced_original_indices_plus_candidates' },
  };
  if (operation === 'fold') return { ...common, kind: 'pulsar_fold', arrays: phase, display: { ...common.display, original_shape: [32], displayed_shape: [32] } };
  return {
    ...common, kind: 'pulsar_phaseogram', arrays: { ...phase, time_edges: [0, 16, 32], time_centers: [8, 24], counts_matrix: [Array(32).fill(2) as number[], Array(32).fill(2) as number[]], exposure_matrix: [Array(32).fill(0.5) as number[], Array(32).fill(0.5) as number[]], rate_matrix: [phase.rate, phase.rate], rate_error_matrix: [phase.rate_error, phase.rate_error], valid_exposure_matrix: [phase.valid_exposure, phase.valid_exposure] },
    display: { ...common.display, original_shape: [2, 32], displayed_shape: [2, 32] },
  };
}

describe('independent Pulsar workbench request and restoration authority', () => {
  let catalog: EventListSummary[];
  let submitted: Record<PulsarOperation, Array<Record<string, unknown>>>;
  let queued: Record<PulsarOperation, Array<Promise<ApiResponse<PulsarView>>>>;
  let reads: Record<PulsarOperation, number>;
  let statuses: Map<string, 'running' | 'completed' | 'cancelled'>;
  let nextStatus: 'running' | 'completed';
  let cancelled: string[];
  let observedCancelled: string[];
  let unexpected: string[];

  function Application({ operation }: { operation: PulsarOperation }) {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
    clients.push(client);
    return <QueryClientProvider client={client}><BackendContext.Provider value={{ generation: 1, phase: 'ready', port: 50001, isReady: true, error: null }}>
      <MemoryRouter initialEntries={[uiPaths[operation]]}><Routes>
        {operations.map((current) => <Route key={current} path={uiPaths[current]} element={<><Link to="/away">Leave Pulsar</Link><PulsarWorkbench operation={current} /></>} />)}
        <Route path="/away" element={<>{operations.map((current) => <Link key={current} to={uiPaths[current]}>Return to {current}</Link>)}</>} />
      </Routes></MemoryRouter>
    </BackendContext.Provider></QueryClientProvider>;
  }
  const stored = (operation: PulsarOperation) => savedAnalyses()[PULSAR_LABELS[operation]];
  const run = (operation: PulsarOperation) => screen.getByRole('button', { name: new RegExp(`^${uiLabels[operation].run}$`) });
  async function select(name = sourceA.name) {
    await userEvent.click(await screen.findByRole('combobox', { name: 'Event list' }));
    await userEvent.click(await screen.findByRole('option', { name: new RegExp(`^${name}(?:\\s|$)`) }));
  }
  async function configure(operation: PulsarOperation) {
    await select();
    fireEvent.change(screen.getByLabelText('Store result as'), { target: { value: `submitted-${operation}` } });
    await waitFor(() => expect(run(operation)).toBeEnabled());
  }
  async function begin(operation: PulsarOperation) {
    await configure(operation);
    await userEvent.click(run(operation));
    await waitFor(() => expect(submitted[operation]).toHaveLength(1));
  }
  async function settle(pending: ReturnType<typeof deferred<ApiResponse<PulsarView>>>, value: ApiResponse<PulsarView>) {
    await act(async () => { pending.resolve(value); await pending.promise; });
    await waitFor(() => expect(getWorkspaceChanges().pending).toBe(false));
  }
  function restore(operation: PulsarOperation, value = product(operation)) {
    restoreAnalyses({ [PULSAR_LABELS[operation]]: {
      result: value, resultInputs: value.settings.requested as unknown as Readonly<Record<string, unknown>>,
      resultIdentity: { resultId: value.result_id, backendSessionId: value.backend_session_id, backendGeneration: 1, completedAt: value.created_at },
      warnings: ['Saved timing warning.'], stale: true,
    } });
  }
  beforeEach(() => {
    catalog = structuredClone([sourceA, sourceB]); submitted = { search: [], fold: [], phaseogram: [] };
    queued = { search: [], fold: [], phaseogram: [] }; reads = { search: 0, fold: 0, phaseogram: 0 };
    statuses = new Map(); nextStatus = 'completed'; cancelled = []; observedCancelled = []; unexpected = [];
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, options?: RequestInit) => {
      const path = new URL(String(input)).pathname;
      if (path === '/api/data/') return json(response(catalog));
      const start = path.match(/^\/api\/pulsar\/(search|fold|phaseogram)$/);
      if (start) {
        const operation = start[1] as PulsarOperation;
        submitted[operation].push(JSON.parse(String(options?.body)) as Record<string, unknown>);
        const id = `pulsar-${operation}-${submitted[operation].length}`; statuses.set(id, nextStatus);
        return json(response({ job_id: id }));
      }
      const match = path.match(/^\/api\/jobs\/(pulsar-(search|fold|phaseogram)-\d+)(?:\/(cancel|result))?$/);
      if (match) {
        const [, id, kind, action] = match; const operation = kind as PulsarOperation;
        if (action === 'cancel') { statuses.set(id, 'cancelled'); cancelled.push(id); return json(response({ id, status: 'cancelled' })); }
        if (action === 'result') {
          const result = queued[operation][reads[operation]++];
          if (!result) throw new Error(`No independent ${operation} response queued`);
          return json(await result);
        }
        if (statuses.get(id) === 'cancelled') observedCancelled.push(id);
        return json(response({ id, type: 'analysis', status: statuses.get(id), progress: 0.5, progress_message: `Running ${operation}`, total_items: 1, completed_items: 0,
          created_at: '2026-11-16T12:00:00.000Z', started_at: null, completed_at: null, result: null, error: null, display_name: operation, partial_count: 0 }));
      }
      unexpected.push(path); throw new Error(`Unexpected Pulsar request: ${path}`);
    }));
  });
  afterEach(() => {
    cleanup();
    for (const client of clients.splice(0)) client.clear();
    expect(unexpected).toEqual([]);
    vi.unstubAllGlobals();
  });

  describe.each(operations)('%s result continuity', (operation) => {
    it('refuses a previously enabled DOM submit immediately after the raw draft changes before React commits', async () => {
      render(<Application operation={operation} />); await configure(operation);
      const oldButton = run(operation);
      const key = PULSAR_DRAFT_KEYS[operation];
      const previous = workspaceSession().fields[key] as Record<string, unknown>;
      act(() => {
        setWorkspaceFields({ [key]: { ...previous, nbin: '' } });
        expect(oldButton).toBeEnabled(); fireEvent.click(oldButton);
      });
      await act(async () => { await new Promise((complete) => setTimeout(complete, 0)); });
      expect(submitted[operation]).toHaveLength(0);
      expect(getWorkspaceChanges().pending).toBe(false);
      expect(screen.getByLabelText('Phase bins')).toHaveValue('');
    });

    it('does not borrow restored project authority from a previously enabled DOM submit', async () => {
      render(<Application operation={operation} />); await configure(operation);
      const oldButton = run(operation);
      act(() => {
        restore(operation, product(operation, `restored-${operation}`));
        expect(oldButton).toBeEnabled(); fireEvent.click(oldButton);
      });
      await act(async () => { await new Promise((complete) => setTimeout(complete, 0)); });
      expect(submitted[operation]).toHaveLength(0);
      expect(stored(operation)?.resultIdentity?.resultId).toBe(`restored-${operation}`);
    });

    it('does not submit from an old enabled DOM through a same-generation readiness transition', async () => {
      render(<Application operation={operation} />); await configure(operation);
      const oldButton = run(operation);
      act(() => {
        publishBackendEpoch(1, false); publishBackendEpoch(1, true);
        expect(oldButton).toBeEnabled(); fireEvent.click(oldButton);
      });
      await act(async () => { await new Promise((complete) => setTimeout(complete, 0)); });
      expect(submitted[operation]).toHaveLength(0);
    });

    it('completes an accepted job away from the page while retaining a distinct unsent draft', async () => {
      const pending = deferred<ApiResponse<PulsarView>>(); queued[operation].push(pending.promise);
      render(<Application operation={operation} />); await begin(operation);
      fireEvent.change(screen.getByLabelText('Store result as'), { target: { value: 'unsent-separate-analysis' } });
      fireEvent.change(screen.getByLabelText('Reference epoch (s)'), { target: { value: '59000.0000000000001' } });
      await userEvent.click(screen.getByRole('link', { name: 'Leave Pulsar' }));
      expect(getWorkspaceChanges().pending).toBe(true);
      await settle(pending, response(product(operation)));
      expect(stored(operation)?.resultIdentity?.resultId).toBe(`completed-${operation}`);
      expect(stored(operation)?.resultInputs).toMatchObject({ output_name: `submitted-${operation}`, reference_time: null });
      await userEvent.click(screen.getByRole('link', { name: `Return to ${operation}` }));
      expect(await screen.findByText(`Result ID: completed-${operation}`, { exact: true })).toBeInTheDocument();
      expect(screen.getByLabelText('Store result as')).toHaveValue('unsent-separate-analysis');
      expect(screen.getByLabelText('Reference epoch (s)')).toHaveValue('59000.0000000000001');
      expect(submitted[operation]).toHaveLength(1);
    });

    it('discards an old job after a same-generation backend restart', async () => {
      const pending = deferred<ApiResponse<PulsarView>>(); queued[operation].push(pending.promise);
      render(<Application operation={operation} />); await begin(operation);
      act(() => { publishBackendEpoch(1, false); publishBackendEpoch(1, true); });
      await settle(pending, response(product(operation)));
      expect(stored(operation)).toBeUndefined();
    });

    it('does not let a source A-B-A transition confer authority on an earlier completion', async () => {
      const pending = deferred<ApiResponse<PulsarView>>(); queued[operation].push(pending.promise);
      render(<Application operation={operation} />); await begin(operation);
      await select(sourceB.name); await select(sourceA.name);
      await settle(pending, response(product(operation)));
      expect(stored(operation)).toBeUndefined();
    });

    it('invalidates off-route source A-B-A workspace changes before accepting a detached completion', async () => {
      const pending = deferred<ApiResponse<PulsarView>>(); queued[operation].push(pending.promise);
      render(<Application operation={operation} />); await begin(operation);
      await userEvent.click(screen.getByRole('link', { name: 'Leave Pulsar' }));
      const key = PULSAR_DRAFT_KEYS[operation];
      const old = workspaceSession().fields[key] as Record<string, unknown>;
      act(() => {
        setWorkspaceFields({ [key]: { ...old, selectedSource: JSON.stringify([sourceB.name, sourceB.dataset_id]) } });
        setWorkspaceFields({ [key]: { ...old, selectedSource: JSON.stringify([sourceA.name, sourceA.dataset_id]) } });
      });
      await settle(pending, response(product(operation)));
      expect(stored(operation)).toBeUndefined();
    });

    it('rejects a completion after a refresh discovers a same-name source identity replacement', async () => {
      const pending = deferred<ApiResponse<PulsarView>>(); queued[operation].push(pending.promise);
      render(<Application operation={operation} />); await begin(operation);
      catalog = catalog.map((item) => item.name === sourceA.name ? { ...item, dataset_id: 'replacement-input-a' } : item);
      await userEvent.click(screen.getByRole('button', { name: 'Refresh event lists' }));
      await screen.findByText(/The selected source is unavailable or its immutable identity changed/);
      await settle(pending, response(product(operation)));
      expect(stored(operation)).toBeUndefined();
    });

    it.each(['source', 'epoch'] as const)('rejects a returned product that contradicts the submitted %s', async (field) => {
      const pending = deferred<ApiResponse<PulsarView>>(); queued[operation].push(pending.promise);
      render(<Application operation={operation} />); await begin(operation);
      const wrong = product(operation);
      if (field === 'source') wrong.source_event_list.result_id = 'different-native-input';
      else wrong.settings.requested.reference_time = '12.25';
      await settle(pending, response(wrong));
      expect(stored(operation)).toBeUndefined();
      expect(screen.getByText(/The returned Pulsar result does not match/)).toBeInTheDocument();
    });

    it('restores a read-only result without submitting and fences the older pending worker', async () => {
      const pending = deferred<ApiResponse<PulsarView>>(); queued[operation].push(pending.promise);
      render(<Application operation={operation} />); await begin(operation);
      const saved = product(operation, `reopened-${operation}`);
      act(() => restore(operation, saved));
      await settle(pending, response(product(operation)));
      const region = await screen.findByRole('region', { name: uiLabels[operation].region });
      expect(within(region).getByText(`Result ID: reopened-${operation}`, { exact: true })).toBeInTheDocument();
      expect(within(region).getByText(/Read-only/)).toBeInTheDocument();
      expect(stored(operation)?.resultIdentity?.resultId).toBe(`reopened-${operation}`);
      expect(submitted[operation]).toHaveLength(1);
    });

    it('opens a saved snapshot without any scientific POST or result refetch', async () => {
      restore(operation);
      render(<Application operation={operation} />);
      const region = await screen.findByRole('region', { name: uiLabels[operation].region });
      expect(within(region).getByText(/Read-only/)).toBeInTheDocument();
      expect(within(region).getByText('Preserved timing advisory.')).toBeInTheDocument();
      expect(submitted).toEqual({ search: [], fold: [], phaseogram: [] });
      expect(reads).toEqual({ search: 0, fold: 0, phaseogram: 0 });
    });

    it('preserves the last result and its frozen settings after a later scientific failure', async () => {
      queued[operation].push(Promise.resolve(response(product(operation))));
      render(<Application operation={operation} />); await begin(operation);
      await screen.findByText(`Result ID: completed-${operation}`, { exact: true });
      const previous = structuredClone(stored(operation)?.resultInputs);
      queued[operation].push(Promise.resolve({ success: false, data: null, message: 'The declared timing calculation was refused.', error: null, warnings: ['New timing refusal advisory.'] }));
      fireEvent.change(screen.getByLabelText('Store result as'), { target: { value: 'failed-second-analysis' } });
      await userEvent.click(run(operation));
      await screen.findByText('The declared timing calculation was refused.');
      expect(stored(operation)?.resultIdentity?.resultId).toBe(`completed-${operation}`);
      expect(stored(operation)?.resultInputs).toEqual(previous);
      expect(screen.getByText('New timing refusal advisory.')).toBeInTheDocument();
    });

    it('cancels only its active worker while preserving the completed scientific product', async () => {
      queued[operation].push(Promise.resolve(response(product(operation))));
      render(<Application operation={operation} />); await begin(operation);
      await screen.findByText(`Result ID: completed-${operation}`, { exact: true });
      nextStatus = 'running';
      fireEvent.change(screen.getByLabelText('Store result as'), { target: { value: 'cancelled-second-analysis' } });
      await userEvent.click(run(operation));
      await userEvent.click(await screen.findByRole('button', { name: uiLabels[operation].cancel }));
      await screen.findByText('The background analysis was cancelled');
      expect(cancelled).toEqual([`pulsar-${operation}-2`]);
      expect(reads[operation]).toBe(1);
      expect(stored(operation)?.resultIdentity?.resultId).toBe(`completed-${operation}`);
    });

    it('does not cancel an old tracked worker through a DOM callback after project restoration', async () => {
      nextStatus = 'running';
      render(<Application operation={operation} />); await begin(operation);
      const oldCancel = await screen.findByRole('button', { name: uiLabels[operation].cancel });
      act(() => {
        restore(operation, product(operation, `restored-${operation}`));
        fireEvent.click(oldCancel);
      });
      expect(cancelled).toHaveLength(0);
      // Let the transport finish after checking the authority boundary. The
      // restored result, rather than this old worker, owns the workspace.
      statuses.set(`pulsar-${operation}-1`, 'cancelled');
      await waitFor(() => expect(observedCancelled).toContain(`pulsar-${operation}-1`));
      await waitFor(() => expect(getWorkspaceChanges().pending).toBe(false));
      expect(stored(operation)?.resultIdentity?.resultId).toBe(`restored-${operation}`);
    });
  });

  it.each(['fold', 'phaseogram'] as const)('hands a search candidate to %s with its exact source and effective decimal epoch', async (destination) => {
    const requested = { ...requestFor('search'), reference_time: '1000000000.000000000001' };
    const completed = product('search', 'selected-search', requested);
    queued.search.push(Promise.resolve(response(completed)));
    render(<Application operation="search" />);
    await configure('search');
    fireEvent.change(screen.getByLabelText('Reference epoch (s)'), { target: { value: requested.reference_time } });
    await userEvent.click(run('search'));
    await screen.findByText('Result ID: selected-search', { exact: true });
    fireEvent.change(screen.getByLabelText('Reference epoch (s)'), { target: { value: 'unsent malformed epoch' } });
    await userEvent.click(screen.getByRole('button', { name: destination === 'fold' ? 'Fold candidate 1' : 'Phaseogram candidate 1' }));
    expect(await screen.findByRole('button', { name: new RegExp(`^${uiLabels[destination].run}$`) })).toBeEnabled();
    expect(screen.getByRole('combobox', { name: 'Event list' })).toHaveTextContent(sourceA.name);
    expect(screen.getByLabelText('Frequency (Hz)')).toHaveValue('1');
    expect(screen.getByLabelText('Reference epoch (s)')).toHaveValue('1000000000.000000000001');
    expect(submitted[destination]).toHaveLength(0);
    expect(workspaceSession().fields[PULSAR_DRAFT_KEYS[destination]]).toMatchObject({ selectedSource: JSON.stringify([sourceA.name, sourceA.dataset_id]), frequency: '1', referenceTime: '1000000000.000000000001', nbin: '32' });
  });

  it('keeps historical candidate handoffs disabled when opening a saved search', async () => {
    restore('search'); render(<Application operation="search" />);
    expect(await screen.findByRole('button', { name: 'Fold candidate 1' })).toBeDisabled();
    expect(screen.getByRole('button', { name: 'Phaseogram candidate 1' })).toBeDisabled();
    expect(submitted).toEqual({ search: [], fold: [], phaseogram: [] });
  });

  it('renders a zero-exposure profile bin as a missing rate while retaining its raw count and exposure', async () => {
    const saved = product('fold');
    if (saved.kind !== 'pulsar_fold') throw new Error('Independent fixture kind mismatch');
    saved.arrays.counts[0] = 0;
    saved.arrays.exposure[0] = 0;
    saved.arrays.rate[0] = 0;
    saved.arrays.rate_error[0] = 0;
    saved.arrays.valid_exposure[0] = false;
    restore('fold', saved); render(<Application operation="fold" />);
    const image = await screen.findByRole('img', { name: 'Folded pulse profile' });
    const data = JSON.parse(within(image).getByLabelText('Independent rendered Pulsar plot').textContent!);
    expect(data[0].y[0]).toBeNull();
    expect(data[0].y[1]).toBe(4);
    expect(data[0].connectgaps).toBe(false);
    const row = within(screen.getByRole('table', { name: 'Pulse profile numerical values' })).getAllByRole('row')[1];
    const cells = within(row).getAllByRole('cell');
    expect(cells[1]).toHaveTextContent(/^0$/);
    expect(cells[2]).toHaveTextContent(/^0\.000000$/);
    expect(cells[3]).toHaveTextContent('Unavailable');
    expect(cells[4]).toHaveTextContent('Unavailable');
    expect(submitted.fold).toHaveLength(0);
  });

  it('renders unobserved phaseogram cells as missing without concealing measured zero-count cells', async () => {
    const saved = product('phaseogram');
    if (saved.kind !== 'pulsar_phaseogram') throw new Error('Independent fixture kind mismatch');
    saved.arrays.counts_matrix[0][0] = 0;
    saved.arrays.exposure_matrix[0][0] = 0;
    saved.arrays.rate_matrix[0] = [...saved.arrays.rate_matrix[0]];
    saved.arrays.rate_matrix[0][0] = 0;
    saved.arrays.valid_exposure_matrix[0] = [...saved.arrays.valid_exposure_matrix[0]];
    saved.arrays.valid_exposure_matrix[0][0] = false;
    saved.arrays.counts_matrix[0][1] = 0;
    saved.arrays.rate_matrix[0][1] = 0;
    saved.arrays.valid_exposure_matrix[0][1] = true;
    restore('phaseogram', saved); render(<Application operation="phaseogram" />);
    const image = await screen.findByRole('img', { name: 'Pulse phaseogram' });
    const data = JSON.parse(within(image).getByLabelText('Independent rendered Pulsar plot').textContent!);
    expect(data[0].type).toBe('heatmap');
    expect(data[0].z[0][0]).toBeNull();
    expect(data[0].z[0][1]).toBe(0);
    expect(data[0].z[1][0]).toBe(4);
    expect(saved.arrays.counts_matrix[0][0]).toBe(0);
    expect(saved.arrays.exposure_matrix[0][0]).toBe(0);
    expect(submitted.phaseogram).toHaveLength(0);
  });
});
