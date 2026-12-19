import { useState } from 'react';
import { act, cleanup, render, renderHook, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router';
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it } from 'vitest';
import { dataApi, type EventListSummary } from '@/api/dataApi';
import { captureBackendEpoch, publishBackendEpoch } from '@/api/backendEpoch';
import { BackendStatusProvider } from '@/context/BackendContext';
import { useEventLists } from '@/hooks/useEventLists';
import { EMPTY_SELECTION_DRAFT, type SelectionDraft } from '@/utils/eventSelection';
import DerivedEventListsPanel, { describeLineage, nameError } from '@/components/analysis/DerivedEventListsPanel';
import EventListSelector from '@/components/analysis/EventListSelector';
import EventSelectionField from '@/components/analysis/EventSelectionField';
import { modelingBackend } from './modelingBackend';

// The actual source catalogue, photon preview and derived event routes run
// in a detachable, isolated backend process. Its input photons are measured
// RXTE M82 and, when installed, official NuSTAR FPMA/B observations.
const backend = modelingBackend('tests.serve_event_controls');
const clients: QueryClient[] = [];
let catalog: EventListSummary[];
let first: EventListSummary;
let second: EventListSummary;
let originalListReads: number;
const requests = async () => JSON.parse(await backend.command('requests')) as { list_reads: number; submissions: Array<[string, Record<string, unknown>]> };

beforeAll(async () => { await backend.start(); }, 90_000);
beforeEach(async () => {
  publishBackendEpoch(null, true);
  expect(await backend.command('reset')).toBe('reset');
  const response = await dataApi.listEventLists();
  if (!response.success || !response.data) throw new Error(response.message);
  catalog = response.data;
  first = catalog.find(entry => entry.name === 'fpma') ?? catalog.find(entry => entry.name === 'm82-soft')!;
  second = catalog.find(entry => entry.name === 'fpmb') ?? catalog.find(entry => entry.name === 'm82-hard')!;
  expect(first.dataset_id).toBeTruthy();
  expect(second.dataset_id).toBeTruthy();
  originalListReads = (await requests()).list_reads;
  localStorage.removeItem('stingray-explorer:energy-band-presets');
});
afterEach(() => {
  cleanup();
  for (const client of clients.splice(0)) client.clear();
  publishBackendEpoch(null, true);
  localStorage.removeItem('stingray-explorer:energy-band-presets');
});
afterAll(async () => { await backend.stop(); });

function providers() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  clients.push(client);
  const Wrapper = ({ children }: { children: React.ReactNode }) => <QueryClientProvider client={client}>
    <BackendStatusProvider source={backend.source}><MemoryRouter>{children}</MemoryRouter></BackendStatusProvider>
  </QueryClientProvider>;
  return { client, Wrapper };
}

function show(component: React.ReactElement) {
  const { client, Wrapper } = providers();
  return { ...render(component, { wrapper: Wrapper }), client };
}

function Selector({ label = 'Event list', initial = '', capability }: {
  label?: string; initial?: string; capability?: 'pi' | 'energy';
}) {
  const [selected, setSelected] = useState(initial);
  const { data } = useEventLists();
  return <>
    <EventListSelector label={label} value={selected} onChange={setSelected} requiredCapability={capability} />
    <output aria-label={`${label} selected`}>{selected}</output>
    <output aria-label={`${label} identities`}>{data?.map(entry => `${entry.name}:${entry.dataset_id ?? 'unknown'}`).join(' ')}</output>
  </>;
}

async function openSelector(label: string) {
  const dropdown = await waitFor(() => {
    const control = screen.getByLabelText(label);
    expect(control).not.toHaveAttribute('aria-disabled', 'true');
    return control;
  });
  await userEvent.click(dropdown);
}

async function select(label: string, name: string) {
  await openSelector(label);
  await userEvent.click(await screen.findByRole('option', { name: new RegExp(`^${name}(?:\\s|$)`) }));
}

function Field({ initial = EMPTY_SELECTION_DRAFT, spectral = true, source = first.name }: {
  initial?: SelectionDraft; spectral?: boolean; source?: string;
}) {
  const [draft, setDraft] = useState(initial);
  return <><EventSelectionField eventListName={source} value={draft} spectral={spectral} onChange={setDraft} />
    <output aria-label="Current photons draft">{JSON.stringify(draft)}</output></>;
}

function Derived() {
  const { data } = useEventLists();
  const [created, setCreated] = useState(0);
  return <><DerivedEventListsPanel eventLists={data ?? []} onCreated={() => setCreated(count => count + 1)} />
    <output aria-label="Created count">{created}</output></>;
}

async function product(name: string) {
  const response = await dataApi.listEventLists();
  const item = response.data?.find(entry => entry.name === name);
  if (!item) throw new Error(`Missing actual derived event list ${name}`);
  return item;
}

function sourceBand() {
  const nustar = first.mission?.toLowerCase() === 'nustar';
  return { label: nustar ? 'NuSTAR 3–10 keV' : 'RXTE 2–10 keV', low: nustar ? 3 : 2, high: 10 };
}

describe('real EventList catalogue and selector', () => {
  it('returns actual measured catalogue summaries through the query hook', async () => {
    const { Wrapper } = providers();
    const { result } = renderHook(() => useEventLists(), { wrapper: Wrapper });
    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(result.current.data).toEqual(catalog);
  });

  it('surfaces actual backend success:false catalogue validation as a query error', async () => {
    const error = await backend.command('damage-catalogue');
    const { Wrapper } = providers();
    const { result } = renderHook(() => useEventLists(), { wrapper: Wrapper });
    await waitFor(() => expect(result.current.isError).toBe(true));
    expect(result.current.error?.message).toBe(error);
  });

  it('lists and selects measured loaded observations', async () => {
    show(<Selector />);
    await select('Event list', second.name);
    expect(screen.getByLabelText('Event list selected')).toHaveTextContent(second.name);
    expect(screen.getByLabelText('Event list identities')).toHaveTextContent(second.dataset_id!);
  });

  it('shows an empty state and refreshes the actual catalogue when observations are loaded', async () => {
    expect(await backend.command('empty')).toBe('empty');
    show(<Selector />);
    expect(await screen.findByText(/No event lists loaded/)).toBeVisible();
    expect(screen.getByRole('link', { name: /Load data/ })).toHaveAttribute('href', '/data-ingestion');
    expect(await backend.command('reset')).toBe('reset');
    await userEvent.click(screen.getByRole('button', { name: 'Refresh event lists' }));
    await select('Event list', first.name);
    expect(screen.getByLabelText('Event list selected')).toHaveTextContent(first.name);
  });

  it('shows actual catalogue errors and its refresh affordance', async () => {
    const error = await backend.command('damage-catalogue');
    show(<Selector />);
    expect(await screen.findByText(/Failed to load event lists/)).toHaveTextContent(error);
    expect(screen.getByRole('button', { name: 'Refresh event lists' })).toBeVisible();
  });

  it('shares one HTTP list request across independent selector instances', async () => {
    show(<><Selector label="Event list 1" /><Selector label="Event list 2" /></>);
    await select('Event list 2', first.name);
    expect(screen.getByLabelText('Event list 2 selected')).toHaveTextContent(first.name);
    expect(screen.getByLabelText('Event list 1 selected')).toBeEmptyDOMElement();
    expect((await requests()).list_reads).toBe(originalListReads + 1);
  });

  it('disables genuine observations with an absent PI column', async () => {
    expect(catalog.find(item => item.name === 'without-pi')?.has_pi).toBe(false);
    show(<Selector label="PI EventList" capability="pi" />);
    await openSelector('PI EventList');
    expect(screen.getByRole('option', { name: /without-pi.*no PI\/channel data/ })).toHaveAttribute('aria-disabled', 'true');
    expect(screen.getByRole('option', { name: new RegExp(`^${first.name} `) })).not.toHaveAttribute('aria-disabled', 'true');
  });
});

describe('real mission photon selection', () => {
  it('applies the mission-specific energy preset and displays the actual independently counted selection', async () => {
    const band = sourceBand();
    const reference = JSON.parse(await backend.command(`reference ${first.name} ${band.low} ${band.high}`)) as {
      n_events: number; parent_n_events: number; energy_coverage: [number, number]; detector_coverage: number[] | null; exposure: number;
    };
    show(<Field />);
    await screen.findByText(`All ${reference.parent_n_events.toLocaleString()} events`);
    await userEvent.click(screen.getByRole('button', { name: 'Energy' }));
    await userEvent.click(screen.getByLabelText('Photon selection: band presets'));
    await userEvent.click(await screen.findByRole('menuitem', { name: band.label }));
    expect(screen.getByLabelText('Current photons draft')).toHaveTextContent(`"low":"${band.low}"`);
    expect(screen.getByLabelText('Current photons draft')).toHaveTextContent(`"high":"${band.high}"`);
    const share = (100 * reference.n_events / reference.parent_n_events).toFixed(1);
    const detectors = reference.detector_coverage ?? [];
    const detectorText = detectors.length > 8 ? ` · ${detectors.length} detectors` : detectors.length > 0
      ? ` · Detector${detectors.length > 1 ? 's' : ''} ${detectors.join(', ')}` : '';
    expect(await screen.findByTestId('selection-preview')).toHaveTextContent(
      `${reference.n_events.toLocaleString()} of ${reference.parent_n_events.toLocaleString()} events (${share}%) · ${reference.energy_coverage[0].toFixed(2)}–${reference.energy_coverage[1].toFixed(2)} keV${detectorText} · ${reference.exposure.toFixed(1)} s exposure`
    );
    expect((await requests()).submissions).toContainEqual(['/api/data/selection-preview', {
      event_list_name: first.name, expected_dataset_id: first.dataset_id, selection: { energy_range: [band.low, band.high] },
    }]);
  });

  it('shows the actual backend refusal of an empty energy selection', async () => {
    show(<Field initial={{ ...EMPTY_SELECTION_DRAFT, mode: 'energy', low: '10000', high: '10100' }} />);
    expect(await screen.findByText(/selection leaves no events/i)).toBeVisible();
  });

  it('reports an invalid range without sending a preview request', async () => {
    show(<Field initial={{ ...EMPTY_SELECTION_DRAFT, mode: 'energy', low: '10', high: '3' }} />);
    expect(await screen.findByText('Energy range: lower bound must be below the upper bound')).toBeVisible();
    expect((await requests()).submissions).toHaveLength(0);
  });

  it('saves and reuses a custom band without altering the measured source', async () => {
    show(<Field initial={{ ...EMPTY_SELECTION_DRAFT, mode: 'energy', low: '4', high: '12' }} />);
    await userEvent.click(screen.getByLabelText('Photon selection: band presets'));
    await userEvent.click(await screen.findByRole('menuitem', { name: /Save current band/ }));
    expect(JSON.parse(localStorage.getItem('stingray-explorer:energy-band-presets') ?? '[]')).toEqual([{ label: '4–12 keV', range: [4, 12] }]);
    await userEvent.click(screen.getByLabelText('Photon selection: band presets'));
    expect(await screen.findByRole('menuitem', { name: /4–12 keV/ })).toBeVisible();
  });

  it('hides the energy axis while keeping time filters for measured energy-resolved workflows', async () => {
    show(<Field spectral={false} />);
    await screen.findByText(`All ${first.n_events.toLocaleString()} events`);
    expect(screen.queryByRole('button', { name: 'Energy' })).not.toBeInTheDocument();
    await userEvent.click(screen.getByLabelText('Photon selection: more filters'));
    expect(screen.getByLabelText('Time intervals (s)')).toBeVisible();
  });

  it('disables energy cuts but retains PI selection for actual arrivals without an energy column', async () => {
    show(<Field source="without-energy" />);
    await waitFor(() => expect(screen.getByRole('button', { name: 'Energy' })).toBeDisabled());
    expect(screen.getByRole('button', { name: 'PI' })).toBeEnabled();
  });
});

describe('real derived mission EventLists', () => {
  it('stores the precisely selected photons under a new name and retains the parent identity', async () => {
    const band = sourceBand();
    const reference = JSON.parse(await backend.command(`reference ${first.name} ${band.low} ${band.high}`)) as { n_events: number };
    show(<Derived />);
    await select('Source event list', first.name);
    await userEvent.click(screen.getByRole('button', { name: 'Energy' }));
    await userEvent.type(screen.getByLabelText('From (keV)'), String(band.low));
    await userEvent.type(screen.getByLabelText('To (keV)'), String(band.high));
    const create = screen.getByRole('button', { name: 'Create event list' });
    expect(create).toBeDisabled();
    await userEvent.type(screen.getByLabelText('New event list name'), 'filtered source');
    await userEvent.click(create);
    expect(await screen.findByText(`Created 'filtered source' (${reference.n_events.toLocaleString()} events), filtered from '${first.name}'.`)).toBeVisible();
    const stored = await product('filtered source');
    expect(stored.n_events).toBe(reference.n_events);
    expect(stored.lineage?.parents[0].dataset_id).toBe(first.dataset_id);
    expect((await product(first.name)).dataset_id).toBe(first.dataset_id);
    expect(screen.getByLabelText('Created count')).toHaveTextContent('1');
    expect((await requests()).submissions).toContainEqual(['/api/data/derived/filter', {
      event_list_name: first.name, expected_dataset_id: first.dataset_id, selection: { energy_range: [band.low, band.high] }, output_name: 'filtered source',
    }]);
  });

  it('joins real detector streams or disjoint measured PI bands with selected GTI policy and identities', async () => {
    show(<Derived />);
    await userEvent.click(screen.getByRole('tab', { name: 'Join' }));
    await userEvent.click(screen.getByLabelText('Event lists to join'));
    const listbox = await screen.findByRole('listbox');
    await userEvent.click(within(listbox).getByRole('option', { name: new RegExp(first.name) }));
    await userEvent.click(within(listbox).getByRole('option', { name: new RegExp(second.name) }));
    await userEvent.keyboard('{Escape}');
    await userEvent.type(screen.getByLabelText('New event list name'), 'joined-observation');
    await userEvent.click(screen.getByRole('button', { name: 'Create event list' }));
    await screen.findByText(/Created 'joined-observation'/);
    const stored = await product('joined-observation');
    expect(stored.lineage?.parents.map(parent => parent.dataset_id)).toEqual([first.dataset_id, second.dataset_id]);
    expect(describeLineage(stored.lineage!)).toBe(`joined from '${first.name}' + '${second.name}'`);
    expect((await requests()).submissions).toContainEqual(['/api/data/derived/join', {
      event_list_names: [first.name, second.name], expected_dataset_ids: [first.dataset_id, second.dataset_id], gti_strategy: 'infer', output_name: 'joined-observation',
    }]);
  });

  it('applies a real paralyzable dead-time selection without modifying the parent', async () => {
    show(<Derived />);
    await userEvent.click(screen.getByRole('tab', { name: 'Dead time' }));
    await select('Source event list', first.name);
    await userEvent.click(screen.getByLabelText('Paralyzable detector'));
    await userEvent.type(screen.getByLabelText('New event list name'), 'deadtime-product');
    await userEvent.click(screen.getByRole('button', { name: 'Create event list' }));
    await screen.findByText(/Created 'deadtime-product'/);
    const stored = await product('deadtime-product');
    expect(stored.n_events).toBeLessThanOrEqual(first.n_events);
    expect(stored.lineage?.parents[0].dataset_id).toBe(first.dataset_id);
    expect((await product(first.name)).n_events).toBe(first.n_events);
    expect((await requests()).submissions).toContainEqual(['/api/data/derived/deadtime', {
      event_list_name: first.name, expected_dataset_id: first.dataset_id, dead_time: 0.0025, paralyzable: true, output_name: 'deadtime-product',
    }]);
  });

  it('refuses an occupied name unfired and displays actual missing-source errors from a stale visible list', async () => {
    show(<Derived />);
    await userEvent.click(screen.getByRole('tab', { name: 'Sort' }));
    await select('Source event list', first.name);
    await userEvent.type(screen.getByLabelText('New event list name'), second.name);
    expect(screen.getByText('An event list with this name already exists')).toBeVisible();
    expect(screen.getByRole('button', { name: 'Create event list' })).toBeDisabled();
    expect((await requests()).submissions).toHaveLength(0);
    await userEvent.clear(screen.getByLabelText('New event list name'));
    await userEvent.type(screen.getByLabelText('New event list name'), 'sorted');
    expect(await backend.command(`remove ${first.name}`)).toBe('removed');
    await userEvent.click(screen.getByRole('button', { name: 'Create event list' }));
    expect(await screen.findByText(/not found|no longer available/i)).toBeVisible();
    expect((await dataApi.listEventLists()).data?.some(item => item.name === 'sorted')).toBe(false);
  });

  it('points PI calibration at the existing RMF utility and validates names', async () => {
    show(<Derived />);
    await userEvent.click(screen.getByRole('tab', { name: 'PI → energy' }));
    expect(screen.getByRole('link', { name: 'General I/O → RMF utilities' })).toHaveAttribute('href', '/utilities/io');
    expect(nameError('fpma 3-10 keV')).toBeNull();
    expect(nameError(' x')).toMatch(/whitespace/);
    expect(nameError('a+b')).toMatch(/letters, digits/);
  });
});

describe('real catalogue authority transitions', () => {
  it('clears a selected name when a real replacement backend loads the same name with a new identity', async () => {
    show(<Selector />);
    const original = catalog.find(entry => entry.name === 'm82')!;
    await waitFor(() => expect(screen.getByLabelText('Event list identities')).toHaveTextContent(original.dataset_id!));
    await select('Event list', 'm82');
    expect(screen.getByLabelText('Event list selected')).toHaveTextContent('m82');
    await act(async () => { await backend.restart(); });
    const newCatalogue = await dataApi.listEventLists();
    const replacement = newCatalogue.data?.find(entry => entry.name === 'm82');
    expect(replacement?.dataset_id).not.toBe(original.dataset_id);
    await waitFor(() => expect(screen.getByLabelText('Event list selected')).toBeEmptyDOMElement());
    await waitFor(() => expect(screen.getByLabelText('Event list identities')).toHaveTextContent(replacement!.dataset_id!));
  }, 60_000);

  it('does not populate the new generation catalogue from the completed old held response', async () => {
    const original = catalog.find(entry => entry.name === 'm82')!;
    expect(await backend.command('hold-list')).toBe('armed');
    const held = backend.nextControlLine();
    const { client } = show(<Selector />);
    expect(await held).toBe('held catalogue 200');
    await act(async () => { await backend.restart(); });
    const replacement = (await dataApi.listEventLists()).data?.find(entry => entry.name === 'm82');
    expect(replacement?.dataset_id).not.toBe(original.dataset_id);
    await waitFor(() => expect(screen.getByLabelText('Event list identities')).toHaveTextContent(replacement!.dataset_id!));
    expect(screen.getByLabelText('Event list identities')).not.toHaveTextContent(original.dataset_id!);
    const current = captureBackendEpoch();
    const records = client.getQueryData<EventListSummary[]>(['eventLists', current.generation, current.version]);
    expect(records?.find(entry => entry.name === 'm82')?.dataset_id).toBe(replacement?.dataset_id);
  }, 60_000);

  it('does not fetch or retain selection while the actual backend is stopped', async () => {
    await backend.stop();
    try {
      const { client } = show(<Selector initial="m82" />);
      expect(await screen.findByText(/Waiting for the backend/)).toBeVisible();
      await waitFor(() => expect(screen.getByLabelText('Event list selected')).toBeEmptyDOMElement());
      expect(client.getQueryCache().getAll().every(query => query.state.fetchStatus === 'idle')).toBe(true);
    } finally { await backend.start(); }
  }, 60_000);

  it('clears a replaced identity in the same backend but allows its deliberate replacement to be selected', async () => {
    const { client } = show(<Selector />);
    const original = catalog.find(entry => entry.name === 'm82')!;
    await waitFor(() => expect(screen.getByLabelText('Event list identities')).toHaveTextContent(original.dataset_id!));
    await select('Event list', 'm82');
    const newId = await backend.command('replace-m82');
    expect(newId).not.toBe(original.dataset_id);
    await act(async () => { await client.invalidateQueries({ queryKey: ['eventLists'] }); });
    await waitFor(() => expect(screen.getByLabelText('Event list selected')).toBeEmptyDOMElement());
    await select('Event list', 'm82');
    await act(async () => { await client.invalidateQueries({ queryKey: ['eventLists'] }); });
    expect(screen.getByLabelText('Event list selected')).toHaveTextContent('m82');
  });

  it('does not confuse deliberate selection of a different measured dataset with replacement', async () => {
    const { client } = show(<Selector />);
    await select('Event list', first.name);
    await select('Event list', second.name);
    await act(async () => { await client.invalidateQueries({ queryKey: ['eventLists'] }); });
    expect(screen.getByLabelText('Event list selected')).toHaveTextContent(second.name);
  });

  it('retains a real legacy dataset with absent identity until its known identity becomes unverifiable', async () => {
    expect(await backend.command('legacy-m82')).toBe('legacy');
    const { client } = show(<Selector />);
    await waitFor(() => expect(screen.getByLabelText('Event list identities')).toHaveTextContent('m82:unknown'));
    await select('Event list', 'm82');
    await act(async () => { await client.invalidateQueries({ queryKey: ['eventLists'] }); });
    expect(screen.getByLabelText('Event list selected')).toHaveTextContent('m82');
    const known = await backend.command('identify-m82');
    await act(async () => { await client.invalidateQueries({ queryKey: ['eventLists'] }); });
    await waitFor(() => expect(screen.getByLabelText('Event list identities')).toHaveTextContent(`m82:${known}`));
    expect(screen.getByLabelText('Event list selected')).toHaveTextContent('m82');
    expect(await backend.command('legacy-m82')).toBe('legacy');
    await act(async () => { await client.invalidateQueries({ queryKey: ['eventLists'] }); });
    await waitFor(() => expect(screen.getByLabelText('Event list selected')).toBeEmptyDOMElement());
  });

  it('pins the visible real dataset identity while a replacement catalogue is held', async () => {
    const { client } = show(<Selector />);
    const original = catalog.find(entry => entry.name === 'm82')!;
    await waitFor(() => expect(screen.getByLabelText('Event list identities')).toHaveTextContent(original.dataset_id!));
    const replacement = await backend.command('replace-m82');
    expect(replacement).not.toBe(original.dataset_id);
    expect(await backend.command('hold-list')).toBe('armed');
    const held = backend.nextControlLine();
    let refresh!: Promise<void>;
    act(() => { refresh = client.invalidateQueries({ queryKey: ['eventLists'] }); });
    try {
      expect(await held).toBe('held catalogue 200');
      await select('Event list', 'm82');
      expect(screen.getByLabelText('Event list selected')).toHaveTextContent('m82');
      await act(async () => { expect(await backend.command('release')).toBe('released'); await refresh; });
      await waitFor(() => expect(screen.getByLabelText('Event list selected')).toBeEmptyDOMElement());
      await waitFor(() => expect(screen.getByLabelText('Event list identities')).toHaveTextContent(replacement));
    } finally { await backend.command('release'); }
  });
});
