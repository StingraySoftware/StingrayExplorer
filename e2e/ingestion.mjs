/** Native grants, actual FITS inspection and ingestion, including out-of-order replies. */
import assert from 'node:assert/strict';
import { constants } from 'node:fs';
import { createHash } from 'node:crypto';
import { copyFile, mkdir, readdir, readFile, stat, writeFile } from 'node:fs/promises';
import { join } from 'node:path';
import { holdFirstResponse } from './workspace_observations.mjs';

/** Follow the M82 first-run example in docs/source/data.rst. */
export async function checkBundledExample({ page, selectDialog, clickMenu, choose, navigate, responseAfter, output, poll }) {
  const sample = 'xte_gx_test.evt.gz';
  const path = join(output, sample);
  await copyFile(new URL('../files/data/' + sample, import.meta.url), path, constants.COPYFILE_EXCL);
  const sha256 = createHash('sha256').update(await readFile(path)).digest('hex');
  assert.equal(sha256, '34fe9cbfe71bf89b5bec24e93adc113557c3a09349e90f51476beb8a24bfbf6d');
  await selectDialog('open', path);
  await clickMenu(['File', 'Open Data File...']);
  const button = name => page.getByRole('button', { name, exact: true });
  const field = name => page.getByLabel(name, { exact: true });
  await field('Event list name for ' + sample).fill('example');
  await button('Load Event List').click();
  const observation = await poll(() => page.evaluate(async () => {
    const { dataApi } = await import('/src/api/dataApi.ts');
    return (await dataApi.listEventLists()).data?.find(row => row.name === 'example');
  }), row => !!row, 'bundled example');
  assert.equal(observation.n_events, 3518);
  await navigate('/quicklook/light-curve', 'Light Curve');
  await choose('Event list', /example/);
  await field('Time bin dt (s)').fill('0.125');
  await field('Store as').fill('demo');
  const curve = await responseAfter('/api/lightcurve/from-event-list', () => button('Generate').click());
  assert.equal(curve.data.n_bins, 792);
  assert.equal(curve.data.counts.reduce((sum, value) => sum + value, 0), 3415);
  await navigate('/quicklook/power-spectrum', 'Power Spectrum');
  await choose('Event list', /example/);
  await field('Time bin dt (s)').fill('0.125');
  await choose('Normalization', 'leahy');
  await field('Store as (optional)').fill('demo_power');
  const ps = await responseAfter('/api/spectrum/power-spectrum', () => button('Compute').click());
  assert.equal(ps.data.freq.length, 395);
  ps.data.freq.forEach((f, index) => assert.ok(Math.abs(f - (index + 1) / 99) <= 2e-15));
  assert.equal(ps.data.norm, 'leahy');
  assert.equal(ps.data.inputs[0].dataset_id, observation.dataset_id);
  assert.ok(ps.data.result_id && curve.data.result_id);
  await page.getByText('Result ID: ' + ps.data.result_id, { exact: true }).waitFor();
  await field('Store as (optional)').fill('');
  return { sample, sha256, eventId: observation.dataset_id, curveId: curve.data.result_id, powerId: ps.data.result_id };
}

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

  const large = await responseAfter(endpoint, () => choose('large_rate'));
  assert.equal(large.data.tables[0].n_rows, 2_000_001);
  const exportWarning = page.getByText(/exceeds the 2 million row export limit/);
  await exportWarning.waitFor();
  assert.equal(await button('Load light curve').isEnabled(), true);

  // A manually supplied epoch describes the selected observation. A
  // custom output name remains an edit when a different file is chosen.
  await responseAfter(endpoint, () => choose('epoch_first'));
  const epoch = field('Reference epoch MJDREF');
  await epoch.fill('58001');
  assert.equal(await exportWarning.count(), 0);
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

  await chooseTable(/HDU 2 · RATE_ALT/);
  const select = async (label, name) => {
    await page.getByRole('combobox', { name: label, exact: true }).click();
    await page.getByRole('option', { name, exact: true }).click();
  };
  const band = page.getByRole('combobox', { name: 'Energy band', exact: true });
  assert.equal(await band.count(), 0);
  await select('Rate column', 'RATE1');
  assert.equal(await band.count(), 1);
  await select('Energy band', 'Band 2');
  await select('Rate column', 'RATE');
  assert.equal(await band.count(), 0);
  await select('Rate column', 'COUNTS');
  const bandIndex = page.getByRole('spinbutton', { name: 'Energy band', exact: true });
  for (const invalid of ['', '-1', '1.5', '257']) {
    await bandIndex.fill(invalid);
    assert.equal(await button('Load light curve').isDisabled(), true);
  }
  await bandIndex.fill('256');
  assert.equal(await button('Load light curve').isEnabled(), true);
  await select('Rate column', 'RATE1');
  assert.equal(await band.innerText(), 'Band 0');
  await select('Energy band', 'Band 2');
  await field('Store as').fill('band_rate');
  const multi = await responseAfter('/api/lightcurve/from-file', () => button('Load light curve').click());
  assert.equal(multi.data.inputs[0].rate_column, 'RATE1');
  assert.equal(multi.data.inputs[0].band, 2);
  assert.equal(multi.data.inputs[0].mjdref, 59123);
  assert.ok(multi.data.result_id);
  console.log('Verified scalar to three-band rate column selection');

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
  const scanTimes = field('Scan all photon times (for unsorted files)');
  assert.equal(await scanTimes.isChecked(), false);
  await scanTimes.check();
  await field('Start Time (s)').fill('16');
  await field('End Time (s)').fill('32');
  const [submitted] = await Promise.all([
    page.waitForRequest(item => item.method() === 'POST' && new URL(item.url()).pathname === '/api/jobs/submit-load'),
    button('Load Event List').click(),
  ]);
  assert.equal(submitted.postDataJSON().scan_all_times, true);
  const [inRange] = await waitForNames('by_time');
  assert.ok(inRange > 0 && inRange < whole);
  await selectDialog('open', join(output, 'by_offset.evt'));
  await responseAfter('/api/data/check-size', () => button('Browse Files').click());
  await field('Partial loading').check();
  assert.equal(await scanTimes.isChecked(), false);
  await field('Start Time (s)').fill('12361.25');
  await field('End Time (s)').fill('12377.25');
  await page.getByText(/absolute times on the event clock/).waitFor();
  await button('Load Event List').click();
  const [offsetCount] = await waitForNames('by_offset');
  assert.equal(offsetCount, inRange);
  await selectDialog('open', join(output, 'by_independent.evt'));
  await responseAfter('/api/data/check-size', () => button('Browse Files').click());
  await field('Partial loading').check();
  await field('Start Time (s)').fill('0');
  await field('End Time (s)').fill('16');
  await button('Load Event List').click();
  const [independentCount] = await waitForNames('by_independent');
  assert.equal(independentCount, inRange);
  const independent = page.getByRole('listitem').filter({ has: page.getByText('by_independent', { exact: true }) });
  await independent.getByText('1 GTI warning', { exact: true }).waitFor();
  assert.equal(await independent.locator('p div, span div').count(), 0);
  await selectDialog('open', join(output, 'by_units.evt'));
  await responseAfter('/api/data/check-size', () => button('Browse Files').click());
  await field('Partial loading').check();
  await field('Start Time (s)').fill('12361.25');
  await field('End Time (s)').fill('12377.25');
  await button('Load Event List').click();
  const [unitCount] = await waitForNames('by_units');
  assert.ok(unitCount > 0 && unitCount < whole);
  const converted = page.getByRole('listitem').filter({ has: page.getByText('by_units', { exact: true }) });
  await converted.getByText('2 GTI warnings', { exact: true }).waitFor();

  const noGtiPath = join(output, 'no_gti.evt');
  const crabSha256 = createHash('sha256').update(await readFile(noGtiPath)).digest('hex');
  assert.equal(crabSha256, 'c8b71a5caf767852d31cadec887d6cc70d63344d6fcf598ba7fd7d77553d9fe4');
  await selectDialog('open', noGtiPath);
  await responseAfter('/api/data/check-size', () => button('Browse Files').click());
  await field('Partial loading').check();
  const metadata = await responseAfter('/api/data/metadata', () => button('Get File Metadata').click());
  assert.equal(metadata.data.gti_count, 0);
  assert.equal(metadata.data.mission, 'ASTROSAT');
  assert.equal(metadata.data.total_gti_time, null);
  const start = 399101682.29276115;
  assert.deepEqual(metadata.data.time_range, [start, 399108943.0170641]);
  await poll(() => field('Start Time (s)').inputValue(), value => Number(value) === start, 'absolute start');
  await poll(() => field('End Time (s)').inputValue(), value => Number(value) === start + 100, 'absolute end');
  // The original header spans the parent observation. Stop at row 91 (exclusive).
  await field('End Time (s)').fill('399101682.45432115');
  await button('Load Event List').click();
  const [noGtiCount] = await waitForNames('no_gti');
  assert.equal(noGtiCount, 91);
  const noGti = page.getByRole('listitem').filter({ has: page.getByText('no_gti', { exact: true }) });
  await noGti.getByText('1 GTI warning', { exact: true }).waitFor();

  await selectDialog('open', join(output, 'endpoints.evt'));
  await responseAfter('/api/data/check-size', () => button('Browse Files').click());
  await field('Partial loading').check();
  const estimated = await responseAfter('/api/data/metadata', () => button('Get File Metadata').click());
  assert.deepEqual(estimated.data.time_range, [start, 399101682.9618612]);
  assert.equal(estimated.data.time_range_from_rows, true);
  await page.getByText(/Only the first and last photon times were sampled/).waitFor();
  assert.equal(Number(await field('Start Time (s)').inputValue()), start);
  assert.equal(Number(await field('End Time (s)').inputValue()), 399101682.96186125);
  await button('Load Event List').click();
  const [endpointCount] = await waitForNames('endpoints');
  assert.equal(endpointCount, 1000);
  await page.getByRole('listitem').filter({ has: page.getByText('endpoints', { exact: true }) })
    .getByText('2 GTI warnings', { exact: true }).waitFor();

  await browse('by_index');
  await field('Partial loading').check();
  await page.getByText('Load by Time Range', { exact: true }).click();
  await page.getByRole('option', { name: 'Load by Event Count' }).click();
  await field('Start Index').fill('37');
  await field('Event Count').fill('1234');
  await button('Load Event List').click();
  const [count] = await waitForNames('by_index');
  assert.equal(count, 1234);
  const row = page.getByRole('listitem').filter({ has: page.getByText('by_index', { exact: true }) });
  await row.getByRole('button', { name: 'Export to a native-selected destination' }).click();
  await page.getByRole('radio', { name: /ASCII ECSV/ }).check();
  await selectDialog('save', join(output, 'by_index.ecsv'));
  const receipt = await responseAfter('/api/utilities/io/export', () => button('Choose Location').click());
  assert.equal(receipt.data.object_name, 'by_index');
  assert.equal(receipt.data.row_count, count);
  assert.ok(receipt.data.result_id);
  assert.equal(receipt.data.provenance.input_source.result_id, receipt.data.result_id);
  return {
    whole, inRange, count, manualId: manual.data.result_id, bandId: multi.data.result_id,
    eventId: receipt.data.result_id, offsetCount, independentCount, unitCount, crabSha256, noGtiCount, endpointCount,
  };
}

/** Exercise real validation and job failures without contacting a remote service. */
export async function checkRemoteIngestion({ page, responseAfter, poll, selectDialog, output }) {
  const button = (name) => page.getByRole('button', { name, exact: true });
  const tab = (name) => page.getByRole('tab', { name, exact: true }).click();
  const field = (name) => page.getByLabel(name, { exact: true });
  await tab('From URL');
  const submit = '/api/jobs/submit-url';
  const refused = 'https://example.invalid:444/first.evt';
  const next = 'https://example.invalid:444/next.evt';
  const checkJob = async (job) => {
    const status = await poll(() => page.evaluate(async (id) => {
      const { jobApi } = await import('/src/api/jobApi.ts');
      return jobApi.getJob(id);
    }, job.id), (response) => response.success && response.data.status === 'failed', 'URL policy refusal');
    assert.ok(!JSON.stringify(status).includes('example.invalid'));
    assert.equal(status.data.type, 'load_from_url');
  };
  await field('URL').fill(refused);
  await field('Event List Name').fill('refused_remote');
  let first;
  await holdFirstResponse(page, submit, async () => {
    first = await responseAfter(submit, () => button('Fetch from URL').click());
  }, async () => {
    await field('URL').fill(next);
    await field('Event List Name').fill('next_remote');
  });
  const after = [await field('URL').inputValue(), await field('Event List Name').inputValue()];
  await checkJob(first.data);
  console.log('Verified local URL job refusal and public job redaction');
  await tab('Browse HEASARC');
  await button('ObsID').click();
  // A slash is forbidden by the request schema. No catalogue lookup runs.
  await field('Observation ID').fill('invalid/id');
  const endpoint = '/api/archive/search/obsid';
  const search = button('Search HEASARC');
  const reject = async () => {
    const [response] = await Promise.all([
      page.waitForResponse(item => new URL(item.url()).pathname === endpoint && item.request().method() === 'POST'),
      search.click(),
    ]);
    assert.equal(response.status(), 422);
  };
  let missionChanged;
  await holdFirstResponse(page, endpoint, reject, async () => {
    await page.getByRole('combobox', { name: 'Mission', exact: true }).click();
    await page.getByRole('option', { name: /NuSTAR/ }).first().click();
    await page.getByRole('listbox').waitFor({ state: 'hidden' });
    missionChanged = await search.isVisible() && await search.isEnabled();
  });
  assert.deepEqual({ after, missionChanged }, { after: [next, 'next_remote'], missionChanged: true });
  await reject();
  await search.waitFor();
  await checkListingRetry(page);
  await checkArchiveRefusal(page, selectDialog, output);
  await tab('From URL');
  const second = await responseAfter(submit, () => button('Fetch from URL').click());
  assert.notEqual(first.data.id, second.data.id);
  await checkJob(second.data);
  assert.equal(await field('URL').inputValue(), '');
  assert.equal(await field('Event List Name').inputValue(), '');
  const loaded = await page.evaluate(async () => {
    const { dataApi } = await import('/src/api/dataApi.ts');
    return (await dataApi.listEventLists()).data.map(item => item.name);
  });
  assert.ok(!loaded.includes('refused_remote') && !loaded.includes('next_remote'));
  await tab('Local File');
}

/** Drive the real SSE endpoint with a native destination and a locally refused URL. */
async function checkArchiveRefusal(page, selectDialog, output) {
  const directory = join(output, 'archive-refusal');
  await mkdir(directory);
  const path = join(directory, 'protected.evt');
  await selectDialog('save', path);
  const attempt = async (mode) => {
    const operation = await page.evaluateHandle(async () => {
      const { archiveApi } = await import('/src/api/archiveApi.ts');
      const destination = await window.electronAPI.saveGrantedFile({ defaultPath: 'protected.evt' });
      if (!destination) throw new Error('Missing native selection');
      return async (cancel) => {
        const controller = new AbortController();
        if (cancel) controller.abort();
        const messages = [];
        try {
          for await (const event of archiveApi.downloadToDiskSSE({
            url: 'https://example.invalid:444/invalid.evt',
            destination_path: destination.path,
            destination_grant: destination.grant,
            signal: controller.signal,
          })) {
            if (event.type !== 'error') throw new Error('Unexpected archive publication');
            messages.push(event.error);
          }
        } catch (error) {
          if (!cancel || error.name !== 'AbortError') throw error;
          return ['cancelled'];
        }
        return messages;
      };
    });
    try {
      if (mode === 'occupied') await writeFile(path, 'existing file', { flag: 'wx' });
      return await operation.evaluate((run, cancel) => run(cancel), mode === 'cancel');
    } finally {
      await operation.dispose();
    }
  };
  assert.deepEqual(await attempt('cancel'), ['cancelled']);
  assert.deepEqual(await attempt('refuse'), ['The selected URL is not an approved HEASARC archive download']);
  assert.deepEqual(await readdir(directory), []);
  assert.deepEqual(await attempt('occupied'), ['A file already exists at the selected destination']);
  assert.equal(await readFile(path, 'utf8'), 'existing file');
  assert.deepEqual(await readdir(directory), ['protected.evt']);
}

/** Both IDs fail local validation. Only the current observation may show an error. */
async function checkListingRetry(page) {
  const path = '/api/archive/list-files';
  const refused = async (action) => {
    const [response] = await Promise.all([
      page.waitForResponse(item => new URL(item.url()).pathname === path && item.request().method() === 'POST'),
      action(),
    ]);
    assert.equal(response.status(), 422);
    return (await response.json()).detail[0].msg;
  };
  const dialog = page.getByRole('dialog').filter({ hasText: 'Browse Files:' });
  const alert = dialog.getByRole('alert');
  const controller = await page.evaluateHandle(async () => {
    const { mountObservationDialog } = await import('/e2e/observation_dialog.tsx');
    return mountObservationDialog();
  });
  const show = id => refused(() => controller.evaluate((mounted, value) => mounted.show(value), id));
  try {
    let first, second;
    await holdFirstResponse(page, path, async () => {
      first = await show('invalid/id');
    }, async () => {
      second = await show('');
      assert.notEqual(first, second);
      await alert.getByText('obsid: ' + second, { exact: true }).waitFor();
    });
    assert.ok((await alert.innerText()).includes(second), 'Older listing replaced the current error');
    const retry = dialog.getByRole('button', { name: 'Retry' });
    assert.equal(await refused(() => retry.click()), second);
    await retry.waitFor();
    assert.equal(await dialog.getByRole('button', { name: 'Download' }).isDisabled(), true);
  } finally {
    await controller.evaluate(mounted => mounted.close());
    await controller.dispose();
  }
}
