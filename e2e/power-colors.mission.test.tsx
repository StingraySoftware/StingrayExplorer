import { afterAll, beforeAll, expect, it } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { dataApi } from '@/api/dataApi';
import { savedAnalyses } from '@/api/projectResults';
import { publishBackendEpoch } from '@/api/backendEpoch';
import { BackendStatusProvider } from '@/context/BackendContext';
import { selectM82 } from '@/test/rxteEnergyForms';
import PowerColorsPage from '@/pages/QuickLook/PowerColors';
import capture from '@/test/rxtePowerColors.json';
import { missionBackend } from './missionBackend';

const backend = missionBackend();
beforeAll(async () => { await backend.start(); });
afterAll(async () => {
  await backend.stop();
  publishBackendEpoch(null, true);
});

const button = () => screen.getByRole('button', { name: 'Compute' });
const change = (field: string, value: string) =>
  fireEvent.change(screen.getByLabelText(field), { target: { value } });

it('preserves actual RXTE band powers, units, warnings and identities through form edits and refusals', async () => {
  const observation = (await dataApi.listEventLists()).data?.find(item => item.name === 'm82');
  if (!observation?.dataset_id) throw new Error('Missing RXTE observation');
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  render(<QueryClientProvider client={client}>
    <BackendStatusProvider source={backend.source}>
      <MemoryRouter><PowerColorsPage /></MemoryRouter>
    </BackendStatusProvider>
  </QueryClientProvider>);
  await waitFor(() => expect(screen.getByLabelText('Event list')).not.toHaveAttribute('aria-disabled', 'true'));
  await selectM82();
  expect(screen.getByLabelText('Time bin dt (s)')).toHaveValue('0.015625');
  expect(screen.getByLabelText('Segment size (s)')).toHaveValue('512');
  expect(screen.getAllByLabelText('f min').map(el => (el as HTMLInputElement).value))
    .toEqual(['0.00390625', '0.03125', '0.25', '2']);
  expect(screen.getAllByLabelText('f max').map(el => (el as HTMLInputElement).value))
    .toEqual(['0.03125', '0.25', '2', '16']);
  // The actual short observation cannot support the canonical 512 s grid.
  await userEvent.click(button());
  expect(await screen.findByRole('alert')).toHaveTextContent(/segment|duration|GTI/i);
  expect(savedAnalyses()['Power Colors']).toBeUndefined();
  change('Time bin dt (s)', '0.03125');
  expect(button()).toBeDisabled();
  expect(screen.getByText(/available Fourier support/)).toBeVisible();
  change('Time bin dt (s)', '0.015625');
  change('Segment size (s)', '64');
  expect(button()).toBeDisabled();
  expect(screen.getByText(/Fourier resolution/)).toBeVisible();

  change('Segment size (s)', '16');
  for (const [i, bounds] of Object.values(capture.request.freq_ranges).entries()) {
    fireEvent.change(screen.getAllByLabelText('f min')[i], { target: { value: String(bounds[0]) } });
    fireEvent.change(screen.getAllByLabelText('f max')[i], { target: { value: String(bounds[1]) } });
  }
  await userEvent.click(screen.getByRole('button', { name: 'PI' }));
  change('From (PI channel)', '0');
  change('To (PI channel)', '64');
  change('Store as (optional)', '../bad');
  expect(button()).toBeDisabled();
  change('Store as (optional)', capture.request.output_name);
  expect(button()).toBeEnabled();
  await userEvent.click(button());
  expect(await screen.findByText(/No segment has a positive/)).toBeVisible();
  expect(screen.getByText(/No segment has valid power colours/)).toBeVisible();
  const record = savedAnalyses()['Power Colors'];
  expect(record.resultInputs).toEqual({ operation: 'power_colors', ...capture.request,
    expected_dataset_id: observation.dataset_id });
  expect(record.result).toMatchObject({
    name: capture.data.name, time: capture.data.time,
    power_colors: capture.data.power_colors, band_variance_errors: capture.data.band_variance_errors,
    pc1: capture.data.pc1, pc2: capture.data.pc2, hue: capture.data.hue,
    total_rms: capture.data.total_rms, valid_segments: capture.data.valid_segments,
  });
  for (const warning of capture.warnings) expect(screen.getAllByText(warning)).toHaveLength(1);
  type Chart = HTMLElement & { data: unknown[]; layout: unknown };
  await waitFor(() => {
    const plots = document.querySelectorAll<Chart>('.js-plotly-plot');
    expect(plots).toHaveLength(1);
    expect(plots[0].layout).toMatchObject({
      xaxis: { title: { text: 'Time (s)' } },
      yaxis: { type: 'linear', title: { text: 'Fractional variance (rms/mean)²' } },
    });
    expect(plots[0].data).toHaveLength(4);
    for (const [i, label] of capture.data.band_order.entries()) {
      const key = label as keyof typeof capture.data.power_colors;
      expect(plots[0].data[i]).toMatchObject({
        x: capture.data.time, y: capture.data.power_colors[key],
        error_y: { array: capture.data.band_variance_errors[key], visible: true },
      });
    }
  });
  expect(capture.data.power_colors.A.some(value => value < 0)).toBe(true);
  await userEvent.click(button());
  expect(await screen.findByText(/already exists/i)).toBeVisible();
  expect(savedAnalyses()['Power Colors'].resultIdentity).toEqual(record.resultIdentity);
  fireEvent.change(screen.getAllByLabelText('f min')[0], { target: { value: '0.08' } });
  expect(screen.getByText(/Inputs have changed since this result/)).toBeVisible();
  expect(screen.getByText(/^A: 0.0625–0.125 Hz; B:/)).toBeVisible();
  expect(savedAnalyses()['Power Colors'].result).toEqual(record.result);
  for (const warning of capture.warnings) expect(screen.getAllByText(warning)).toHaveLength(1);
  fireEvent.change(screen.getAllByLabelText('f min')[0], { target: { value: '0.0625' } });
  change('Store as (optional)', '');
  await userEvent.click(button());
  await waitFor(() => {
    expect(savedAnalyses()['Power Colors'].result).toMatchObject({
      name: null, power_colors: capture.data.power_colors,
    });
  });
  const unnamed = savedAnalyses()['Power Colors'];
  expect(unnamed.resultInputs).not.toHaveProperty('output_name');
  expect(unnamed.resultIdentity?.resultId).not.toBe(record.resultIdentity?.resultId);
});
