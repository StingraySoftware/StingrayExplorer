import { expect, it } from 'vitest';
import type { DashboardReport } from '@/api/dashboardApi';
import { combinedFigure } from './CombinedFigure';

import capture from '@/test/rxteDashboard.json';

function fixture(): DashboardReport {
  return structuredClone(capture.report) as unknown as DashboardReport;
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
  expect(data[0]).toMatchObject({ x: capture.report.observations[0].panels.lightcurve.data.time, y: capture.report.observations[0].panels.lightcurve.data.counts, xaxis: 'x', yaxis: 'y' });
  expect(data[0]).not.toHaveProperty('error_y');
  expect(data[1]).not.toHaveProperty('error_y');
  const average = capture.report.observations[0].panels.averaged_power.data;
  expect(data[2]).toMatchObject({ xaxis: 'x3', yaxis: 'y3', error_y: { array: average.power.map(value => value / Math.sqrt(average.n_segments)) } });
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

it('keeps recorded measured arrays when older report metadata omits units', () => {
  const report = fixture();
  const row = report.observations[0];
  delete row.panels!.averaged_power!.data!.metadata!.units;
  const figure = combinedFigure(report, row, true);
  expect(figure.layout.yaxis3?.title).toEqual({ text: 'Power (frac)' });
  expect(figure.data[2]).toMatchObject({ y: row.panels!.averaged_power!.data!.power });
});
