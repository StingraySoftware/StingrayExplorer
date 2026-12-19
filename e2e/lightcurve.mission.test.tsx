import { afterAll, beforeAll, expect, it } from 'vitest';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { dataApi } from '@/api/dataApi';
import { lightcurveApi } from '@/api/lightcurveApi';
import { restoreAnalyses, savedAnalyses } from '@/api/projectResults';
import { publishBackendEpoch } from '@/api/backendEpoch';
import { BackendStatusProvider } from '@/context/BackendContext';
import LightCurvePage from '@/pages/QuickLook/LightCurve';
import capture from '@/test/rxteLightcurve.json';
import { missionBackend } from './missionBackend';

const backend = missionBackend();
const label = 'Light Curve';
beforeAll(async () => { await backend.start(); });
afterAll(async () => {
  await backend.stop();
  publishBackendEpoch(null, true);
});

const button = (name: string) => screen.getByRole('button', { name });
const curveSelector = () => screen.getByRole('combobox', { name: 'Light curve' });

function open() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  return render(<QueryClientProvider client={client}>
    <BackendStatusProvider source={backend.source}>
      <MemoryRouter><LightCurvePage /></MemoryRouter>
    </BackendStatusProvider>
  </QueryClientProvider>);
}

async function verifyPlot(key: 'default' | 'rounded') {
  const { data } = capture[key];
  await waitFor(() => {
    const plot = document.querySelector<HTMLElement & {
      data: unknown[]; layout: unknown;
    }>('.js-plotly-plot');
    expect(plot?.data[0]).toMatchObject({ x: data.time, y: data.counts });
    expect(plot?.layout).toMatchObject({
      xaxis: { title: { text: 'Time (s)' } },
      yaxis: { title: { text: `Counts / ${data.dt} s bin` } },
    });
    expect(plot?.querySelector('.scatterlayer .js-line')).toBeInTheDocument();
  });
}

async function generate(key: 'default' | 'rounded') {
  const { request, data } = capture[key];
  const observation = (await dataApi.listEventLists()).data?.find(e => e.name === 'm82');
  expect(observation?.dataset_id).toBeTruthy();
  const view = open();
  expect(button('Generate')).toBeDisabled();
  await waitFor(() => expect(screen.getByLabelText('Event list')).not.toHaveAttribute('aria-disabled', 'true'));
  await userEvent.click(screen.getByLabelText('Event list'));
  await userEvent.click(await screen.findByText(/m82 \(3,518 events\)/));
  if (key === 'rounded') {
    fireEvent.change(screen.getByLabelText('Time bin dt (s)'), { target: { value: String(request.dt) } });
    fireEvent.change(screen.getByLabelText('Store as'), { target: { value: request.output_name } });
  }
  await userEvent.click(button('Generate'));
  await waitFor(() => expect(button('Rebin')).toBeEnabled());
  const record = savedAnalyses()[label];
  expect(record.resultInputs).toEqual({ operation: 'lightcurve_from_event_list', ...request,
    expected_dataset_id: observation?.dataset_id });
  expect(record.result).toMatchObject({ name: data.name, time: data.time, counts: data.counts, dt: data.dt });
  const curves = await lightcurveApi.listLightcurves();
  expect(curves.data?.find(row => row.name === data.name)?.result_id).toBe(record.resultIdentity?.resultId);
  await verifyPlot(key);
  return { view, record };
}

async function selectStored() {
  await userEvent.click(curveSelector());
  await userEvent.click(await screen.findByRole('option', { name: /m82_lc / }));
  expect(curveSelector()).toHaveTextContent('m82_lc');
}

it('retains the adjusted RXTE clock through duplicate refusal and project view restoration', async () => {
  const { record, view } = await generate('rounded');
  const warnings = record.warnings;
  expect(warnings.length).toBeGreaterThan(0);
  expect(warnings).toEqual([...new Set(warnings)]);
  const check = () => {
    for (const warning of warnings) expect(screen.getAllByText(warning)).toHaveLength(1);
  };
  check();
  await userEvent.click(button('Generate'));
  expect(await screen.findByText(/latest request failed/)).toBeVisible();
  expect(screen.getByText(/already exists/)).toBeVisible();
  expect(savedAnalyses()[label]).toEqual(record);
  check();
  await verifyPlot('rounded');
  view.unmount();
  restoreAnalyses({ [label]: record });
  open();
  await verifyPlot('rounded');
  check();
  expect(button('Rebin')).toBeDisabled();
});

it('deletes only the selected RXTE light curve and retains its read-only plot', async () => {
  await generate('default');
  await selectStored();
  await userEvent.click(screen.getByLabelText('Delete selected light curve'));
  expect(await screen.findByText(/stored light curve was deleted or replaced/)).toBeVisible();
  expect(button('Rebin')).toBeDisabled();
  expect((await lightcurveApi.listLightcurves()).data?.some(row => row.name === 'm82_lc')).toBe(false);
  await verifyPlot('default');
});

it('keeps the original plot read-only when the real backend restarts on the same port', async () => {
  const { record } = await generate('default');
  await selectStored();
  const original = await backend.source.getBackendStatus();
  await act(async () => { await backend.restart(); });
  const current = await backend.source.getBackendStatus();
  expect(current.port).toBe(original.port);
  expect(current.generation).toBeGreaterThan(original.generation);
  expect((await lightcurveApi.listLightcurves()).data).toEqual([]);
  expect(await screen.findByText(/previous backend session and is read-only/)).toBeVisible();
  expect(screen.getByText(/run the calculation with a new name/i)).toBeVisible();
  expect(screen.queryByRole('button', { name: /Export result/ })).toBeNull();
  expect(button('Rebin')).toBeDisabled();
  expect(curveSelector()).not.toHaveTextContent('m82_lc');
  expect(savedAnalyses()[label].resultInputs).toEqual(record.resultInputs);
  await verifyPlot('default');
});
