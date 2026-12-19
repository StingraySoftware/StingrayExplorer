/** Native combined dashboard acceptance for actual measured observations. */
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { join } from 'node:path';

export function compareSeries(actual, expected) {
  assert.equal(actual.length, expected.length);
  for (let i = 0; i < expected.length; i++) {
    assert.ok(Math.abs(actual[i]-expected[i]) <= 1e-12+Math.abs(expected[i])*1e-12,
      `Sample ${i}: ${actual[i]}, expected ${expected[i]}`);
  }
}

export async function inspectCombined(page, row, reference) {
  const region = page.getByRole('region', { name: 'Combined figure for ' + row.name });
  const plot = region.locator('.js-plotly-plot');
  await plot.locator('.errorbar').first().waitFor();
  const graph = await plot.evaluate(live => ({
    traces: live.data.map(t => [t.x, t.y, t.error_y?.array ?? null]),
    axes: ['xaxis', 'xaxis2', 'xaxis3', 'yaxis', 'yaxis2', 'yaxis3'].map(key => live.layout[key].title.text),
  }));
  const { lightcurve, power, averaged_power: avg } = row.panels;
  assert.deepEqual(graph.traces[0], [lightcurve.data.time, lightcurve.data.counts, null]);
  assert.deepEqual(graph.traces[1], [power.data.freq, power.data.power, null]);
  assert.equal(avg.data.n_segments, reference.averaged_power.n_segments);
  assert.deepEqual(graph.traces[2].slice(0, 2), [avg.data.freq, avg.data.power]);
  compareSeries(graph.traces[2][2], reference.averaged_power.standard_error);
  assert.deepEqual(graph.axes, ['Time (s)', 'Frequency (Hz)', 'Frequency (Hz)', 'Counts per bin', 'Power (leahy)', 'Power (leahy)']);
  return plot;
}

export async function checkDashboardFigure({ page, electronApp, output, poll }, row, reference) {
  const name = row.name;
  await page.getByLabel('Combine panels for ' + name).check();
  const region = page.getByRole('region', { name: 'Combined figure for ' + name });
  const controls = region.locator('..');
  await controls.getByLabel('Approximate averaged power errors (±1 SE)').check();
  const plot = await inspectCombined(page, row, reference);
  const drag = plot.locator('.x3y3 .nsewdrag');
  await drag.scrollIntoViewIfNeeded();
  const box = await drag.boundingBox();
  assert.ok(box);
  await page.mouse.move(box.x + 0.15 * box.width, box.y + 0.1 * box.height);
  await page.mouse.down();
  await page.mouse.move(box.x + 0.8 * box.width, box.y + 0.9 * box.height, { steps: 8 });
  await page.mouse.up();
  const range = await poll(() => plot.evaluate(graph => graph.layout.xaxis3.range),
    values => values && values[0] > 0.1 && values[1] < 3.9, 'third panel zoom', 10000);
  const downloads = {};
  for (const format of ['svg', 'png']) {
    const path = join(output, name.toLowerCase() + '-combined.' + format);
    await electronApp.evaluate(({ session }, destination) => {
      globalThis.__dashboardDownload = null;
      session.defaultSession.once('will-download', (_event, item) => {
        item.setSavePath(destination);
        item.once('done', (_doneEvent, status) => { globalThis.__dashboardDownload = { status, filename: item.getFilename() }; });
      });
    }, path);
    // Drive the real Plotly toolbar, using a keyboard for SVG and the mouse for PNG.
    if (format === 'svg') {
      const control = plot.getByRole('button', { name: /download plot as svg/i });
      await control.focus();
      assert.equal(await control.evaluate(button => button === document.activeElement), true);
      await page.keyboard.press('Enter');
    } else {
      await plot.hover();
      await plot.locator('.modebar-btn[data-title*="' + format + '" i]').click();
    }
    const download = await poll(() => electronApp.evaluate(() => globalThis.__dashboardDownload),
      Boolean, 'multi-panel ' + format, 30000);
    assert.equal(download.status, 'completed');
    assert.ok(download.filename.toLowerCase().endsWith('.' + format));
    const bytes = await readFile(path);
    if (format === 'png') {
      assert.equal(bytes.subarray(0, 8).toString('hex'), '89504e470d0a1a0a');
      assert.ok(bytes.readUInt32BE(16) >= 950 && bytes.readUInt32BE(20) >= 770);
      downloads[format] = { path, size: bytes.length, width: bytes.readUInt32BE(16), height: bytes.readUInt32BE(20) };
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
    downloads[format] = { path, size: bytes.length, ...checks };
  }
  console.log('Verified dashboard SVG and PNG with zoom, axes, powers and uncertainties', name);
  return { range, downloads };
}
