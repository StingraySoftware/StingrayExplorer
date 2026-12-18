import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { join } from 'node:path';

export async function checkDashboard({ page, selectDialog, clickMenu, responseAfter, output }) {
  const button = name => page.getByRole('button', { name, exact: true });
  const field = name => page.getByLabel(name, { exact: true });
  const configPath = join(output, 'dashboard.json');
  const reportPath = join(output, 'dashboard-report.json');
  await clickMenu(['Analysis', 'QuickLook', 'Dashboard']);
  await page.getByRole('heading', { name: 'QuickLook dashboard', exact: true }).waitFor();
  await field('workspace_observation').check();
  await field('dashboard_counter').check();
  await field('Segment size (s)').fill('8');
  await selectDialog('save', configPath);
  await responseAfter('/api/dashboard/save', () => button('Save configuration').click());
  const config = JSON.parse(await readFile(configPath, 'utf8'));
  assert.deepEqual(config, {
    version: 1, panels: ['lightcurve', 'power', 'averaged_power'],
    analysis: { dt: 0.125, segment_size: 8, norm: 'leahy' }, layout: { columns: 2 },
  });
  await field('Time bin dt (s)').fill('0.25');
  await field('Power spectrum').uncheck();
  await selectDialog('open', configPath);
  await responseAfter('/api/dashboard/open', () => button('Open configuration').click());
  await page.getByText('Configuration loaded. Observation choices kept.', { exact: true }).waitFor();
  assert.equal(await field('Time bin dt (s)').inputValue(), '0.125');
  assert.ok(await field('Power spectrum').isChecked());
  const started = await responseAfter('/api/dashboard/run', () => button('Run dashboard').click());
  assert.ok(started.data.job_id);
  const region = page.getByRole('region', { name: 'Dashboard report' });
  await region.waitFor({ timeout: 90000 });
  assert.equal(await region.getByRole('heading', { level: 4 }).count(), 6);
  await region.locator('.js-plotly-plot').nth(5).waitFor();
  await field('Time bin dt (s)').fill('0.375');
  await selectDialog('save', reportPath);
  await responseAfter('/api/dashboard/save', () => button('Export report').click());
  const report = JSON.parse(await readFile(reportPath, 'utf8'));
  assert.deepEqual(report.config, config);
  assert.equal(report.failures, 0);
  assert.deepEqual(report.observations.map(item => item.name), ['workspace_observation', 'dashboard_counter']);
  assert.notEqual(report.observations[0].dataset_id, report.observations[1].dataset_id);
  return report.result_id;
}
