/** Native grants, actual FITS inspection and ingestion, including out-of-order replies. */
import assert from 'node:assert/strict';
import { copyFile, stat } from 'node:fs/promises';
import { join } from 'node:path';
import { holdFirstResponse } from './workspace_observations.mjs';

export async function checkIngestion({ page, selectDialog, responseAfter, fixture, output, poll }) {
  const button = (name) => page.getByRole('button', { name, exact: true });
  const tab = (name) => page.getByRole('tab', { name, exact: true }).click();
  const field = (name) => page.getByLabel(name, { exact: true });
  const choose = async (name) => {
    await selectDialog('open', join(output, name + '.fits'));
    await button('Choose').click();
  };
  await tab('Light Curve');
  // Delay only the first genuine inspection response. The second file has a
  // different shape and name. The older response must not rename it or change
  // the table attached to its grant.
  const endpoint = '/api/lightcurve/inspect-file';
  await holdFirstResponse(page, endpoint, async () => {
    const previous = await responseAfter(endpoint, () => choose('early_rate'));
    assert.equal(previous.data.tables[0].n_rows, 64);
  }, async () => {
    const fresh = await responseAfter(endpoint, () => choose('selected_rate'));
    assert.equal(fresh.data.tables[0].n_rows, 128);
    await page.getByText(/128 bins · times in seconds/).waitFor();
  });
  assert.equal(await field('Store as').inputValue(), 'selected_rate');
  assert.equal(await page.getByText(/128 bins · times in seconds/).count(), 1);
  const curve = await responseAfter('/api/lightcurve/from-file', () => button('Load light curve').click());
  assert.equal(curve.data.name, 'selected_rate');
  assert.equal(curve.data.n_bins, 128);
  assert.equal(curve.data.dt, 1);
  console.log('Verified out-of-order inspections and the selected light curve');

  // A manually supplied epoch describes the selected observation. A
  // custom output name remains an edit when a different file is chosen.
  await responseAfter(endpoint, () => choose('epoch_first'));
  const epoch = field('Reference epoch MJDREF');
  await epoch.fill('58001');
  await field('Store as').fill('custom_rate');
  assert.equal(await button('Load light curve').isEnabled(), true);
  await responseAfter(endpoint, () => choose('epoch_second'));
  await page.getByText(/112 bins · times in seconds/).waitFor();
  assert.equal(await field('Store as').inputValue(), 'custom_rate');
  assert.equal(await epoch.inputValue(), '');
  assert.equal(await button('Load light curve').isDisabled(), true);
  await epoch.fill('59002.5');
  const chooseTable = async (label) => {
    await page.getByRole('combobox', { name: 'Table', exact: true }).click();
    await page.getByRole('option', { name: label }).click();
  };
  await chooseTable(/HDU 2 · RATE_ALT/);
  assert.equal(await epoch.inputValue(), '');
  assert.equal(await button('Load light curve').isDisabled(), true);
  await epoch.fill('59123');
  await chooseTable(/HDU 1 · RATE /);
  assert.equal(await epoch.inputValue(), '59002.5');
  const manual = await responseAfter('/api/lightcurve/from-file', () => button('Load light curve').click());
  assert.equal(manual.data.name, 'custom_rate');
  assert.ok(manual.data.result_id);
  assert.equal(manual.data.n_bins, 112);
  assert.equal(manual.data.inputs[0].mjdref, 59002.5);
  assert.equal(manual.data.inputs[0].mjdref_source, 'request');
  console.log('Verified manual epoch and custom name on a different observation');

  await tab('Local File');
  const bytes = (await stat(fixture)).size;
  const browse = async (name, batch = false) => {
    const path = join(output, name + '.evt');
    await copyFile(fixture, path);
    await selectDialog('open', path);
    const checked = await responseAfter(batch ? '/api/data/check-batch-size' : '/api/data/check-size',
      () => button('Browse Files').click());
    if (batch) {
      assert.deepEqual(checked.data.files.map(file => file.size_bytes), [bytes, bytes]);
    } else {
      assert.equal(checked.data.file_size_bytes, bytes);
    }
  };
  const waitForNames = async (...names) => {
    const loaded = await poll(async () => page.evaluate(async () => {
      const { dataApi } = await import('/src/api/dataApi.ts');
      return dataApi.listEventLists();
    }), (payload) => payload.success && names.every(name => payload.data.some(row => row.name === name)),
    'loaded ' + names.join(', '));
    return names.map(name => loaded.data.find(row => row.name === name).n_events);
  };
  await browse('batch_a');
  await browse('batch_b', true);
  await button('Load 2 Event Lists').click();
  const [whole, a, b] = await waitForNames('workspace_observation', 'batch_a', 'batch_b');
  assert.ok(whole > 0 && a === whole && b === whole);
  console.log('Verified exact batch sizes and both observations');

  await browse('by_time');
  await button('Advanced Options').click();
  await field('Partial loading').check();
  await field('Start Time (s)').fill('16');
  await field('End Time (s)').fill('32');
  await button('Load Event List').click();
  const [inRange] = await waitForNames('by_time');
  assert.ok(inRange > 0 && inRange < whole);
  await browse('by_index');
  await field('Partial loading').check();
  await page.getByText('Load by Time Range', { exact: true }).click();
  await page.getByRole('option', { name: 'Load by Event Count' }).click();
  await field('Start Index').fill('37');
  await field('Event Count').fill('1234');
  await button('Load Event List').click();
  const [count] = await waitForNames('by_index');
  assert.equal(count, 1234);
  return { whole, inRange, count, manualId: manual.data.result_id };
}
