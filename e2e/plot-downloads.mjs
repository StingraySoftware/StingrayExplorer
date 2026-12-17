/** Save Plotly's own downloads into the isolated acceptance directory. */
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { join } from 'node:path';

export async function checkPlotDownloads({ electronApp, page, output, poll }, resultId) {
  const identity = page.getByText('Result ID: ' + resultId, { exact: true });
  await identity.waitFor();
  const plot = page.locator('.js-plotly-plot').filter({ has: page.locator('.xtitle') });
  await plot.locator('.xtitle').filter({ hasText: 'Frequency (Hz)' }).waitFor();
  const paths = {};
  for (const format of ['svg', 'png']) {
    const path = join(output, 'averaged-spectrum.' + format);
    // The test chooses the save location. Electron still has to receive the
    // actual download and finish writing it before we inspect its contents.
    await electronApp.evaluate(({ session }, destination) => {
      globalThis.__figureDownload = null;
      session.defaultSession.once('will-download', (_event, item) => {
        const filename = item.getFilename();
        item.setSavePath(destination);
        item.once('done', (_doneEvent, status) => {
          globalThis.__figureDownload = { status, filename };
        });
      });
    }, path);
    await plot.hover();
    await plot.locator('.modebar-btn[data-title*="' + format + '" i]').click();
    const download = await poll(
      () => electronApp.evaluate(() => globalThis.__figureDownload), Boolean, format + ' download', 30_000);
    assert.equal(download.status, 'completed');
    assert.ok(download.filename.toLowerCase().endsWith('.' + format));
    const bytes = await readFile(path);
    if (format === 'svg') {
      const verified = await plot.evaluate((display, svg) => {
        const document = new DOMParser().parseFromString(svg, 'image/svg+xml');
        const labels = (root) => [...root.querySelectorAll('.xtitle, .ytitle, .xtick text, .ytick text')]
          .map((node) => node.textContent);
        return {
          type: document.documentElement.localName,
          data: !!document.querySelector('.scatterlayer .trace, .glimages image'),
          exported: labels(document), displayed: labels(display),
        };
      }, bytes.toString('utf8'));
      assert.equal(verified.type, 'svg');
      assert.ok(verified.data && verified.displayed.includes('Frequency (Hz)') && verified.displayed.includes('Power'));
      assert.deepEqual(verified.exported, verified.displayed);
    } else {
      assert.equal(bytes.subarray(0, 8).toString('hex'), '89504e470d0a1a0a');
      assert.ok(bytes.readUInt32BE(16) > 0 && bytes.readUInt32BE(20) > 0);
    }
    await identity.waitFor();
    paths[format] = path;
  }
  return paths;
}
