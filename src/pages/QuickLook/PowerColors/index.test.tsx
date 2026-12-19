import { expect, it } from 'vitest';
import { fireEvent, screen, waitFor } from '@testing-library/react';
import { restoreAnalyses, savedAnalyses } from '@/api/projectResults';
import { quickLookFields } from '@/api/quickLookFields';
import { restoreWorkspaceSession } from '@/api/workspaceSession';
import { openEnergyForm } from '@/test/rxteEnergyForms';
import capture from '@/test/nicerPositivePowerColors.json';
import PowerColorsPage from './index';

// The actual result from the independently qualified NICER/MAXI J1820+070
// tutorial selection retains three detected colours and a missing segment.
// This also exercises reopening the measured snapshot on machines that have
// no copy of the large original FITS observation.
function reopen() {
  const { data, request } = capture;
  const fields = quickLookFields.PowerColors;
  restoreWorkspaceSession({ version: 1, fields: {
    [fields.eventList]: request.event_list_name,
    'QuickLook/PowerColors:datasetId': request.expected_dataset_id,
    'QuickLook/PowerColors:outputName': request.output_name,
    [fields.dt]: String(request.dt), [fields.segmentSize]: String(request.segment_size),
    [fields.bands]: Object.entries(request.freq_ranges).map(([label, [lo, hi]]) => ({ label, fmin: String(lo), fmax: String(hi) })),
  } });
  restoreAnalyses({ 'Power Colors': {
    result: data, resultInputs: { operation: 'power_colors', ...request },
    resultIdentity: {
      resultId: data.provenance.result_id, backendSessionId: data.provenance.backend_session_id,
      backendGeneration: 1, completedAt: data.provenance.created_at,
    }, warnings: [], stale: true,
  } });
  openEnergyForm(<PowerColorsPage />, [{
    name: request.event_list_name, dataset_id: request.expected_dataset_id,
    n_events: capture.source.selection.n_photons,
    time_range: [0, capture.source.selection.time_range_relative_seconds[1]], gti_count: 1,
  }]);
}

type Graph = HTMLElement & { data: unknown[]; layout: unknown };
async function graphs() {
  await waitFor(() => expect(document.querySelectorAll('.js-plotly-plot')).toHaveLength(3));
  return document.querySelectorAll<Graph>('.js-plotly-plot');
}

it('keeps actual backend ratios, missing segment and frozen bands when restored inputs are edited', async () => {
  reopen();
  const data = capture.data;
  const original = savedAnalyses()['Power Colors'];
  expect(data.valid_segments).toEqual([true, false, true, true]);
  const plots = await graphs();
  await waitFor(() => expect(plots[1].data[0]).toMatchObject({
    x: data.pc1, y: data.pc2,
    error_x: { array: data.pc1_err }, error_y: { array: data.pc2_err },
  }));
  fireEvent.change(screen.getAllByLabelText('f min')[0], { target: { value: '0.08' } });
  expect(screen.getByText(/Inputs have changed since this result/)).toBeVisible();
  expect(screen.getByText(/^A: 0.0625–0.5 Hz; B:/)).toBeVisible();
  expect(savedAnalyses()['Power Colors']).toEqual(original);
  expect(plots[1].data[0]).toMatchObject({ x: data.pc1, y: data.pc2 });
});

it('plots measured hue, rms, their uncertainties and the defined reference centre', async () => {
  reopen();
  const data = capture.data;
  expect(screen.getByText('Hue–rms diagram')).toBeVisible();
  const plots = await graphs();
  await waitFor(() => {
    expect(plots[2].data[0]).toMatchObject({
      x: data.hue, y: data.total_rms,
      error_x: { array: data.hue_err }, error_y: { array: data.total_rms_err },
    });
    expect(plots[2].layout).toMatchObject({ xaxis: { range: [0, 360] } });
    expect(plots[1].data[1]).toMatchObject({ x: [data.hue_center[0]], y: [data.hue_center[1]] });
  });
});
