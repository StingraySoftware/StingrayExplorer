import { afterAll, beforeAll, expect, it } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { type ReactNode } from 'react';
import { apiClient } from '@/api/client';
import { dashboardApi, type DashboardReport } from '@/api/dashboardApi';
import { lightcurveApi } from '@/api/lightcurveApi';
import { publishBackendEpoch } from '@/api/backendEpoch';
import { restoreAnalyses, savedAnalyses, type SavedAnalysis } from '@/api/projectResults';
import { restoreWorkspaceSession, workspaceSession, type WorkspaceSession } from '@/api/workspaceSession';
import { BackendStatusProvider } from '@/context/BackendContext';
import Dashboard from '@/pages/QuickLook/Dashboard';
import LightCurvePage from '@/pages/QuickLook/LightCurve';
import CurveLikelihood from '@/components/modeling/CurveLikelihood';
import { modelingBackend } from './modelingBackend';

const backend = modelingBackend('tests.serve_dashboard_curves');
interface PanelReference { time?: number[]; counts?: number[]; freq?: number[]; power?: number[]; standard_error?: number[]; n_segments?: number }
interface FitReference { offset: number[]; rate: number[]; predicted_rate: number[]; mean_rate: number; mean_error: number; residual: number[]; log_density: number[]; log_likelihood: number }
interface Reference {
  dashboard: Record<string, Record<string, PanelReference>>;
  weighted: { time: number[]; counts: number[]; errors: number[] };
  ou: FitReference;
  poisson: FitReference;
}
let reference: Reference;
async function command<T>(name: string): Promise<T> { return JSON.parse(await backend.command(name)); }
beforeAll(async () => { await backend.start(); reference = await command<Reference>('reference'); });
afterAll(async () => { await backend.stop(); publishBackendEpoch(null, true); });

const button = (name: string) => screen.getByRole('button', { name });
const change = (label: string, value: string) => fireEvent.change(screen.getByLabelText(label), { target: { value } });
function open(page: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  const view = render(<QueryClientProvider client={client}>
    <BackendStatusProvider source={backend.source}><MemoryRouter>{page}</MemoryRouter></BackendStatusProvider>
  </QueryClientProvider>);
  return { ...view, client };
}
function compare(values: number[] | undefined, expected: number[]) {
  expect(values).toHaveLength(expected.length);
  values?.forEach((value, i) => expect(Math.abs(value-expected[i])).toBeLessThanOrEqual(1e-12+Math.abs(expected[i])*1e-12));
}
interface Plot extends HTMLElement {
  data: { x: number[]; y: number[]; error_y?: { array: number[]; visible: boolean } }[];
  layout: unknown;
}
const plots = (root: ParentNode = document) => Array.from(root.querySelectorAll<Plot>('.js-plotly-plot'));
async function file(name: string, mode: 'read' | 'write') { return command<{ path: string; grant: string }>(`grant ${name} ${mode}`); }

it('runs, compares, combines, saves and reopens six actual RXTE and NICER dashboard panels', async () => {
  const view = open(<Dashboard />);
  await userEvent.click(await screen.findByRole('checkbox', { name: 'M82' }));
  await userEvent.click(await screen.findByRole('checkbox', { name: 'NICER' }));
  change('Segment size (s)', '8');
  await waitFor(() => expect(button('Run dashboard')).toBeEnabled());
  await userEvent.click(button('Run dashboard'));
  const section = await screen.findByRole('region', { name: 'Dashboard report' }, { timeout: 30_000 });
  const record = savedAnalyses()['QuickLook dashboard'];
  const report = record.result as DashboardReport;
  expect(report.failures).toBe(0);
  expect(report.observations.map(row => row.name)).toEqual(['M82', 'NICER']);
  const expectedAxes = [
    { xaxis: { title: { text: 'Time (s)' } }, yaxis: { title: { text: 'Counts per bin' } } },
    { xaxis: { title: { text: 'Frequency (Hz)' } }, yaxis: { title: { text: 'Power (leahy)' } } },
    { xaxis: { title: { text: 'Frequency (Hz)' } }, yaxis: { title: { text: 'Power (leahy)' } } },
  ];
  await waitFor(() => expect(plots(section)).toHaveLength(6), { timeout: 15_000 });
  for (const [i, row] of report.observations.entries()) {
    expect(within(section).getByText(`Dataset ID: ${row.dataset_id}`)).toBeVisible();
    for (const [j, key] of report.config.panels.entries()) {
      const actual = row.panels?.[key]?.data;
      expect(actual).toBeDefined();
      const expected = reference.dashboard[row.name][key];
      const x = expected.time ?? expected.freq!;
      const y = expected.counts ?? expected.power!;
      expect(actual?.time ?? actual?.freq).toEqual(x);
      compare((actual?.counts ?? actual?.power) as number[], y);
      const plot = plots(section)[i*3+j];
      expect(plot.data[0].x).toEqual(x);
      compare(plot.data[0].y, y);
      expect(plot.layout).toMatchObject(expectedAxes[j]);
    }
  }
  for (const row of report.observations) {
    await userEvent.click(screen.getByRole('checkbox', { name: `Combine panels for ${row.name}` }));
    const region = screen.getByRole('region', { name: `Combined figure for ${row.name}` });
    const controls = region.parentElement!;
    await userEvent.click(within(controls).getByRole('checkbox', { name: 'Approximate averaged power errors (±1 SE)' }));
    await waitFor(() => {
      const plot = plots(region)[0];
      expect(plot?.data).toHaveLength(3);
      const expected = reference.dashboard[row.name].averaged_power;
      compare(plot?.data[2].error_y?.array, expected.standard_error!);
      expect(plot?.data[2].error_y?.visible).toBe(true);
      expect(plot?.layout).toMatchObject({ xaxis3: expectedAxes[2].xaxis, yaxis3: expectedAxes[2].yaxis });
    });
  }
  // Source renderer has no native picker. Exercise its fail-closed path,
  // then use the real grant-bearing backend routes for the file operations.
  await userEvent.click(button('Save configuration'));
  expect(await screen.findByText('The native file picker is unavailable.')).toBeVisible();
  expect((await dashboardApi.save(await file('config.json', 'write'), report.config)).success).toBe(true);
  expect((await dashboardApi.load(await file('config.json', 'read'))).data).toEqual(report.config);
  expect((await dashboardApi.save(await file('report.json', 'write'), report)).success).toBe(true);
  expect((await dashboardApi.replay(await file('replay.py', 'write'), report)).success).toBe(true);
  expect((await dashboardApi.replay(await file('replay.py', 'write'), report)).success).toBe(false);
  const project = await file('dashboard.srproj', 'write');
  const saved = await apiClient.post('/api/projects/save', { destination_path: project.path, destination_grant: project.grant,
    renderer: savedAnalyses(), workspace: workspaceSession() });
  expect(saved.success, saved.message).toBe(true);
  const exported = await command<{ output: string; report: DashboardReport }>('verify-exported');
  expect(exported.output).toContain('Reproduced 6 panels. Originally unavailable: 0');
  expect(exported.report).toEqual(report);
  view.unmount();
  const conflicting = await file('dashboard.srproj', 'read');
  const conflict = await apiClient.post('/api/projects/open', { file_path: conflicting.path, file_grant: conflicting.grant });
  expect(conflict.success).toBe(false);
  expect(conflict.message).toMatch(/conflict with the current workspace/);
  expect(await command('empty-workspace')).toBe('cleared');
  const archive = await file('dashboard.srproj', 'read');
  const reopened = await apiClient.post<{ renderer: Record<string, SavedAnalysis>; workspace: WorkspaceSession }>('/api/projects/open',
    { file_path: archive.path, file_grant: archive.grant });
  expect(reopened.success, reopened.message).toBe(true);
  restoreAnalyses(reopened.data!.renderer);
  restoreWorkspaceSession(reopened.data!.workspace);
  open(<Dashboard />);
  expect(await screen.findByText('This report is from an earlier backend session.')).toBeVisible();
  expect(savedAnalyses()['QuickLook dashboard'].result).toEqual(report);
  await waitFor(() => {
    for (const row of report.observations) expect(plots(screen.getByRole('region', { name: `Combined figure for ${row.name}` }))[0]?.data[2].error_y?.visible).toBe(true);
  });
  expect((await command<string[]>('requests')).filter(path => path === '/api/dashboard/run')).toHaveLength(1);
}, 120_000);

it('bins signed measured PI weights, preserves errors and binds the weight draft to its observation', async () => {
  open(<LightCurvePage />);
  const weight = () => screen.getByLabelText('Event weight column (optional)');
  expect(weight()).toBeDisabled();
  await waitFor(() => expect(screen.getByLabelText('Event list')).not.toHaveAttribute('aria-disabled', 'true'));
  const choose = async (name: string) => {
    await userEvent.click(screen.getByLabelText('Event list'));
    await userEvent.click(await screen.findByRole('option', { name: new RegExp(`^${name} \\(`) }));
  };
  await choose('M82');
  change('Store as', 'weighted_m82');
  change('Event weight column (optional)', 'bad!');
  expect(button('Generate')).toBeDisabled();
  change('Event weight column (optional)', 'missing_weight');
  await userEvent.click(button('Generate'));
  expect(await screen.findByText(/Load a numeric weight column with one value per event in Additional Columns/, {}, { timeout: 30_000 })).toBeVisible();
  expect((await lightcurveApi.listLightcurves()).data?.some(row => row.name === 'weighted_m82')).toBe(false);
  change('Event weight column (optional)', 'pi_contrast');
  await userEvent.click(button('Generate'));
  expect(await screen.findByText('Weights from pi_contrast', {}, { timeout: 30_000 })).toBeVisible();
  const record = savedAnalyses()['Light Curve'];
  const result = record.result as { time: number[]; counts: number[]; dt: number };
  expect(result.time).toEqual(reference.weighted.time);
  compare(result.counts, reference.weighted.counts);
  const stored = await command<{ errors: number[]; id: string }>('weighted-errors');
  expect(stored.id).toEqual(record.resultIdentity?.resultId);
  compare(stored.errors, reference.weighted.errors);
  await waitFor(() => expect(plots()[0]?.layout).toMatchObject({ yaxis: { title: { text: 'Sum of weights / 1 s bin' } } }));
  compare(plots()[0].data[0].y, reference.weighted.counts);
  await choose('NICER');
  expect(weight()).toHaveValue('');
  await choose('M82');
  expect(weight()).toHaveValue('pi_contrast');
  change('Event weight column (optional)', '');
  change('Store as', 'ordinary_m82');
  await userEvent.click(button('Generate'));
  await waitFor(() => expect(savedAnalyses()['Light Curve'].resultInputs).toMatchObject({ operation: 'lightcurve_from_event_list', output_name: 'ordinary_m82' }));
  const ordinary = savedAnalyses()['Light Curve'];
  expect(ordinary.resultIdentity?.resultId).not.toEqual(stored.id);
  expect((ordinary.result as { counts: number[] }).counts).toEqual(Array.from({ length: 64 }, (_, i) => reference.dashboard.M82.lightcurve.counts!.slice(i*8,(i+1)*8).reduce((a,b) => a+b, 0)));
  expect((await lightcurveApi.listLightcurves()).data?.find(row => row.name === 'weighted_m82')?.result_id).toEqual(stored.id);
}, 90_000);

it('runs the Poisson and OU fits through the real controls and refuses a replaced curve identity', async () => {
  const view = open(<CurveLikelihood />);
  await userEvent.click(button('Fit a light curve in the time domain'));
  const fit = button('Fit light curve');
  const select = async (label: string, choice: RegExp) => {
    await userEvent.click(screen.getByRole('combobox', { name: label }));
    await userEvent.click(await screen.findByRole('option', { name: choice }));
  };
  const verify = async (method: 'poisson' | 'ou', output: string) => {
    await waitFor(() => expect(savedAnalyses()['Light curve likelihood']?.resultInputs).toMatchObject({ method, output_name: output }), { timeout: 30_000 });
    const record = savedAnalyses()['Light curve likelihood'];
    const result = record.result as FitReference;
    const expected = reference[method];
    for (const key of ['offset','rate','predicted_rate','residual','log_density'] as const) compare(result[key], expected[key]);
    for (const key of ['mean_rate','mean_error','log_likelihood'] as const) compare([result[key]], [expected[key]]);
    expect(await screen.findByRole('button', { name: `Export result for ${output} (analysis result)` })).toBeVisible();
    await waitFor(() => {
      expect(plots()).toHaveLength(2);
      expect(plots()[0].data[0].x).toEqual(result.offset);
      compare(plots()[0].data[0].y, expected.rate);
      compare(plots()[0].data[1].y, expected.predicted_rate);
      compare(plots()[1].data[0].y, expected.residual);
      expect(plots()[0].layout).toMatchObject({ xaxis: { title: { text: 'Offset from first observed center (s)' } }, yaxis: { title: { text: 'Rate (counts/s)' } } });
      expect(plots()[1].layout).toMatchObject({ yaxis: { title: { text: method === 'ou' ? 'Standardized innovation' : 'Deviance residual' } } });
    });
    return record;
  };
  await select('Curve to fit', /^counting /);
  change('Store as (optional)', 'counting_fit');
  await userEvent.click(fit);
  await verify('poisson', 'counting_fit');
  await select('Curve to fit', /^contrast /);
  await select('Rate model', /Gaussian process/);
  expect(fit).toBeDisabled();
  change('Stationary rms (counts/s)', '1.3');
  change('Correlation time (s)', '2.1');
  change('Store as (optional)', 'contrast_fit');
  await userEvent.click(fit);
  const original = await verify('ou', 'contrast_fit');
  const identity = await command<string>('replace-contrast');
  expect(identity).not.toEqual(original.resultInputs?.expected_result_id);
  await view.client.invalidateQueries({ queryKey: ['lightcurves'] });
  expect(await screen.findByText('The original light curve is unavailable. Select a light curve to continue.')).toBeVisible();
  expect(fit).toBeDisabled();
  expect(savedAnalyses()['Light curve likelihood']).toEqual(original);
  await select('Curve to fit', /^contrast /);
  expect(fit).toBeEnabled();
}, 90_000);
