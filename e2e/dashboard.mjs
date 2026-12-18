import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { join } from 'node:path';

export async function checkDashboard({ page, selectDialog, clickMenu, responseAfter, output, electronApp, poll }) {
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
  await checkCombined({ page, electronApp, output, poll }, report);
  return report.result_id;
}

async function checkCombined({ page, electronApp, output, poll }, report) {
  const name = 'workspace_observation';
  await page.getByLabel('Combine panels for ' + name).check();
  await page.getByLabel('Approximate averaged power errors (±1 SE)').check();
  const region = page.getByRole('region', { name: 'Combined figure for ' + name });
  const plot = region.locator('.js-plotly-plot');
  await plot.locator('.errorbar').first().waitFor();
  const panels = report.observations[0].panels;
  const points = await plot.evaluate(graph => graph.data.map(t => [t.x, t.y, t.error_y?.array ?? null]));
  assert.deepEqual(points[0], [panels.lightcurve.data.time, panels.lightcurve.data.counts, null]);
  assert.deepEqual(points[1], [panels.power.data.freq, panels.power.data.power, null]);
  const avg = panels.averaged_power.data;
  assert.equal(avg.n_segments, 16);
  assert.deepEqual(points[2], [avg.freq, avg.power, avg.power.map(p => p / 4)]);

  const drag = plot.locator('.x3y3 .nsewdrag');
  await drag.scrollIntoViewIfNeeded();
  const box = await drag.boundingBox();
  assert.ok(box);
  await page.mouse.move(box.x + 0.15 * box.width, box.y + 0.1 * box.height);
  await page.mouse.down();
  await page.mouse.move(box.x + 0.8 * box.width, box.y + 0.9 * box.height, { steps: 8 });
  await page.mouse.up();
  await poll(() => plot.evaluate(graph => graph.layout.xaxis3.range),
    range => range && range[0] > 0.1 && range[1] < 3.9, 'third panel zoom', 10000);

  for (const format of ['svg', 'png']) {
    const path = join(output, 'dashboard-combined.' + format);
    await electronApp.evaluate(({ session }, destination) => {
      globalThis.__dashboardDownload = null;
      session.defaultSession.once('will-download', (_event, item) => {
        item.setSavePath(destination);
        item.once('done', (_doneEvent, status) => { globalThis.__dashboardDownload = status; });
      });
    }, path);
    await plot.hover();
    await plot.locator('.modebar-btn[data-title*="' + format + '" i]').click();
    const status = await poll(() => electronApp.evaluate(() => globalThis.__dashboardDownload),
      Boolean, 'multi-panel ' + format, 30000);
    assert.equal(status, 'completed');
    const bytes = await readFile(path);
    if (format === 'png') {
      assert.equal(bytes.subarray(0, 8).toString('hex'), '89504e470d0a1a0a');
      assert.ok(bytes.readUInt32BE(16) >= 950 && bytes.readUInt32BE(20) >= 770);
      continue;
    }
    const checks = await plot.evaluate((live, svg) => {
      const file = new DOMParser().parseFromString(svg, 'image/svg+xml');
      const labels = root => [...root.querySelectorAll('.gtitle, .annotation-text, .g-xtitle text, .g-x2title text, .g-x3title text, .g-ytitle text, .g-y2title text, .g-y3title text, .x3tick text')]
        .map(item => item.textContent);
      const lines = root => [...root.querySelectorAll('.js-line, .yerror')].map(p => p.getAttribute('d'));
      const paper = file.documentElement.firstElementChild.style;
      return { paper: [paper.fill, paper.fillOpacity], file: labels(file), live: labels(live), samePaths: JSON.stringify(lines(file)) === JSON.stringify(lines(live)),
        powers: file.querySelectorAll('.scatterlayer .trace').length, errors: file.querySelectorAll('.yerror').length };
    }, bytes.toString('utf8'));
    assert.deepEqual(checks.paper, ['rgb(255, 255, 255)', '1']);
    assert.equal(checks.powers, 3);
    assert.ok(checks.errors > 0);
    assert.deepEqual(checks.file, checks.live);
    assert.ok(checks.file.some(text => text.includes(name)));
    assert.ok(checks.file.includes('Time (s)') && checks.file.includes('Frequency (Hz)'));
    assert.ok(checks.samePaths, 'SVG data and uncertainty paths must match the displayed selection');
  }
  console.log('Verified dashboard SVG and PNG with zoom, axes, powers and uncertainties');
}
