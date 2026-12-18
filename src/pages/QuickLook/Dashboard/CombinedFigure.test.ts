import { expect, it } from 'vitest';
import type { DashboardReport } from '@/api/dashboardApi';
import { combinedFigure } from './CombinedFigure';

function fixture(): DashboardReport {
  const base = { dt: 1, warnings: [] };
  const spectrum = { ...base, freq: [1, 2], power: [4, 9], norm: 'frac' as const, metadata: { units: { power: '1 / Hz' } } };
  return {
    result_id: 'report-id', backend_session_id: 'session', failures: 0, created_at: '2026-12-18',
    config: { version: 1, layout: { columns: 2 }, panels: ['lightcurve', 'power', 'averaged_power'],
      analysis: { dt: 1, segment_size: 4, norm: 'frac', selection: { pi_range: [50, 90] } } },
    observations: [{ dataset_id: 'a', name: '<b>Counter & 2</b>', panels: {
      lightcurve: { data: { ...base, result_id: 'curve', time: [0.5, 2.5], counts: [3, 5] } },
      power: { data: { ...spectrum, result_id: 'single' } },
      averaged_power: { data: { ...spectrum, n_segments: 9, segment_size: 4, result_id: 'average' } },
    } }],
  };
}

it('keeps selection, units and bins, and draws errors only for independent averages', () => {
  const report = fixture();
  const before = structuredClone(report);
  const { data, layout } = combinedFigure(report, report.observations[0], true);
  expect(layout.paper_bgcolor).toBe('#ffffff');
  expect(layout.font?.color).toBe('#182535');
  expect(layout.xaxis3?.domain).toEqual([0, 1]);
  expect(layout.title?.text).toContain('PI 50–90');
  expect(layout.title?.text).toContain('&lt;b&gt;Counter &amp; 2&lt;/b&gt;');
  expect(layout.yaxis3?.title).toEqual({ text: 'Power (frac, 1 / Hz)' });
  expect(data[0]).toMatchObject({ y: [3, null, 5], xaxis: 'x', yaxis: 'y' });
  expect(data[0]).not.toHaveProperty('error_y');
  expect(data[1]).not.toHaveProperty('error_y');
  expect(data[2]).toMatchObject({ xaxis: 'x3', yaxis: 'y3', error_y: { array: [4 / 3, 3] } });
  expect(layout.yaxis3?.domain?.[1]).toBeLessThan(layout.yaxis?.domain?.[0] ?? 0);
  expect(report).toEqual(before);
});

it('preserves panel order and marks failed panels without inventing a trace', () => {
  const report = fixture();
  report.config.layout.columns = 1;
  const row = report.observations[0];
  row.panels!.power = { error: 'GTI gap' };
  const figure = combinedFigure(report, row, false);
  expect(figure.data).toHaveLength(2);
  expect(figure.data[1]).toMatchObject({ xaxis: 'x3', yaxis: 'y3' });
  expect(figure.layout.annotations?.[1].text).toContain('unavailable');
  expect(figure.data[1]).not.toHaveProperty('error_y');
});

it('omits unsupported errors for one segment or an undefined power', () => {
  const report = fixture();
  const row = report.observations[0];
  const average = row.panels!.averaged_power!.data!;
  average.n_segments = 1;
  expect(combinedFigure(report, row, true).data[2]).not.toHaveProperty('error_y');
  average.n_segments = 2;
  average.power![0] = null;
  expect(combinedFigure(report, row, true).data[2]).not.toHaveProperty('error_y');
});
