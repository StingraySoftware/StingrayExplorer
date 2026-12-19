/** Optional source-workflow checks using real calculations and native export grants. */
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { join } from 'node:path';

export async function makeStoredPairs(page, spectrum) {
  // Use the renderer client so these calls share the Electron session, workload
  // tracking, FastAPI validation and scientific services used by the forms.
  return page.evaluate(async (source) => {
    const { apiClient } = await import('/src/api/client.ts');
    async function compute(endpoint, request) {
      const response = await apiClient.post('/api/' + endpoint, { ...request, background: false });
      if (!response.success || !response.data?.result_id) {
        throw new Error(endpoint + ': ' + (response.error || response.message || 'Missing result identity'));
      }
      return response.data;
    }
    const continuum = {
      noise: { value: 2, lower: 0.1, upper: 100, fixed: false },
      continuum_amplitude: { value: 0, lower: 0, upper: 0, fixed: true },
      continuum_index: { value: 1, lower: 1, upper: 1, fixed: true },
    };
    const parameters = {
      ...continuum,
      lorentzian_amplitude: { value: 0.5, lower: 0, upper: 100, fixed: false },
      lorentzian_frequency: { value: 2, lower: 0.5, upper: 6, fixed: false },
      lorentzian_fwhm: { value: 0.5, lower: 0.25, upper: 2, fixed: false },
    };
    const fit = {
      name: source.name, expected_result_id: source.result_id, min_freq: 0.5, max_freq: 6,
      max_iterations: 500, starts: 3,
    };
    const base = await compute('modeling/fit', {
      ...fit, parameters: continuum, output_name: 'history_base', model: 'power_law_constant',
    });
    const candidate = await compute('modeling/fit', {
      ...fit, parameters, output_name: 'history_candidate', model: 'power_law_lorentzian_constant',
    });
    const identify = (product) => ({ name: product.name, id: product.result_id, session: product.backend_session_id });
    const pairs = { psd_fit: [identify(base), identify(candidate)] };
    for (const index of [0, 1]) {
      const seed = 2026111506 + index;
      const make = async (endpoint, kind, request) => {
        const product = await compute(endpoint, { ...request, output_name: 'history_' + kind + '_' + index });
        (pairs[kind] ??= []).push(identify(product));
        return product;
      };
      const observation = await make('simulator/generate', 'simulated_observation', {
        seed, recipe: {
          duration: 32, dt: 0.0625, mean_rate: 64, red_rms: 0.1, red_timescale: 2,
          qpo_rms: 0.2, qpo_frequency: 2, qpo_fwhm: 0.5, segment_size: 8,
          gti: [[0, 12], [16, 32]], generate_events: true,
        },
      });
      await make('simulator/recover', 'qpo_recovery', {
        seed, observation_name: observation.name, expected_observation_id: observation.result_id,
        calibration_trials: 32, null_trials: 32, injection_trials: 32, injection_rms: [0.15],
        alpha: 0.05, min_freq: 0.5, max_freq: 6, parameters, max_iterations: 200, starts: 3,
      });
      const events = observation.native_outputs.events;
      if (!events?.result_id) throw new Error('Missing native event list identity');
      const pulsar = {
        event_list_name: events.name, expected_event_list_id: events.result_id,
        reference_time: '0', nbin: 16,
      };
      await make('pulsar/search', 'pulsar_search', {
        ...pulsar, frequency_min: 1.9, frequency_max: 2.1, frequency_count: 17,
        method: 'epoch_folding', nharm: 2,
      });
      await make('pulsar/fold', 'pulsar_fold', { ...pulsar, frequency: 2 + index / 1000 });
      await make('pulsar/phaseogram', 'pulsar_phaseogram', { ...pulsar, frequency: 2 + index / 1000, nt: 8 });
      const posterior = await make('modeling/sample', 'psd_posterior', {
        seed, fit_name: base.name, expected_fit_id: base.result_id,
        priors: { noise: { kind: 'log_uniform', lower: 0.1, upper: 20 } },
        walkers: 8, warmup_steps: 500, sample_steps: 5000, predictive_draws: 32,
      });
      await make('modeling/assess', 'psd_assessment', {
        seed, null_fit_name: base.name, expected_null_fit_id: base.result_id,
        alternative_fit_name: candidate.name, expected_alternative_fit_id: candidate.result_id,
        posterior_name: posterior.name, expected_posterior_id: posterior.result_id,
        simulations: 32, max_iterations: 500, starts: 3,
      });
    }
    return pairs;
  }, { name: spectrum.name, result_id: spectrum.result_id });
}

function dataRows(ecsv) {
  return ecsv.split(/\r?\n/).filter((line) => !line.startsWith('#')).join('\n');
}

/** Wait for the actual catalogue before interacting with its disabled controls. */
export async function openCatalog(page, currentId, open) {
  const started = Date.now();
  const [response] = await Promise.all([
    page.waitForResponse(item =>
      new URL(item.url()).pathname === '/api/utilities/io/exportable-objects' &&
      item.request().method() === 'GET', { timeout: 180_000 }),
    open(),
  ]);
  assert.equal(response.status(), 200);
  const catalog = await response.json();
  assert.equal(catalog.success, true, catalog.message);
  const selected = catalog.data.objects.find(entry => entry.result_id === currentId);
  assert.ok(selected && selected.exportable, selected?.reason ?? 'Missing spectrum identity');
  const verified = Date.now();
  const timing = response.request().timing();
  const interval = (from, to) => from >= 0 && to >= from ? Math.round(to - from) : null;
  const exportTab = page.getByRole('tab', { name: 'Export / conversion', exact: true });
  const exporting = await exportTab.getAttribute('aria-selected') === 'true';
  if (exporting) await page.getByRole('combobox', { name: 'Loaded object', exact: true }).waitFor();
  console.log('Verified catalogue selection from', catalog.data.objects.length, 'objects in', verified - started, 'ms', {
    requestToFirstByteMs: interval(timing.requestStart, timing.responseStart),
    responseBodyMs: interval(timing.responseStart, timing.responseEnd),
    actionToSelectorMs: exporting ? Date.now() - started : null,
  });
}

export async function checkStoredPairs({
  page, navigate, choose, responseAfter, selectDialog, output, currentId, workspaceSettled,
}, pairs, stage) {
  const computations = [];
  function track(request) {
    if (request.method() === 'POST' && /^\/api\/(modeling|simulator|pulsar)\//.test(new URL(request.url()).pathname)) {
      computations.push(new URL(request.url()).pathname);
    }
  }
  page.on('request', track);
  try {
    if (stage === 'original') {
      await openCatalog(page, currentId,
        () => page.getByRole('button', { name: 'Export result for workflow_current (spectrum)', exact: true }).click());
      await page.getByRole('heading', { name: 'General I/O Functionality', exact: true }).waitFor();
      await page.getByText('Spectrum result: ' + currentId, { exact: true }).waitFor();
    } else {
      await openCatalog(page, currentId,
        () => navigate('/utilities/io', 'General I/O Functionality'));
    }
    assert.equal(Object.keys(pairs).length, 8);
    for (const [kind, [earlier, latest]] of Object.entries(pairs)) {
      assert.notEqual(earlier.id, latest.id);
      await page.getByRole('tab', { name: 'Stored results', exact: true }).click();
      for (const product of [latest, earlier]) {
        await choose('Stored result', new RegExp(product.id));
        const identity = page.getByRole('region', { name: 'Result identity', exact: true });
        await identity.getByText('Result ID: ' + product.id, { exact: true }).waitFor();
        await identity.getByText('Backend session: ' + product.session, { exact: true }).waitFor();
        await identity.getByText('Stored result: ' + product.name, { exact: true }).waitFor();
        await identity.getByRole('button', { name: 'Original calculation inputs' }).click();
        await identity.getByText('output name', { exact: true }).waitFor();
        await identity.getByText(product.name, { exact: true }).waitFor();
        if (kind.startsWith('psd_')) await identity.getByText('Recorded provenance').waitFor();
      }
      const path = join(output, stage + '-' + kind + '.ecsv');
      await page.getByRole('button', { name: 'Export selected result' }).click();
      await page.getByText('Source result: ' + earlier.id, { exact: true }).waitFor();
      if (stage === 'reopened' && kind === 'psd_fit') await workspaceSettled(true);
      await choose('Format', 'ECSV');
      assert.equal(await page.getByLabel('Destination', { exact: true }).inputValue(), '');
      if (kind !== 'psd_fit') await page.getByText(/^Previous successful export to /).waitFor();
      await selectDialog('save', path);
      await page.getByRole('button', { name: 'Choose destination', exact: true }).click();
      const receipt = await responseAfter('/api/utilities/io/export', () =>
        page.getByRole('button', { name: 'Export', exact: true }).click(), 180_000);
      assert.equal(receipt.data.verified, true);
      assert.equal(receipt.data.result_id, earlier.id);
      const exported = await readFile(path, 'utf8');
      assert.ok(exported.includes(earlier.id) && !exported.includes(latest.id));
      if (stage === 'reopened') {
        const original = await readFile(join(output, 'original-' + kind + '.ecsv'), 'utf8');
        assert.ok(dataRows(original) === dataRows(exported), 'ECSV rows changed after reopen for ' + kind);
      }
      console.log('Verified', stage, kind);
    }
    assert.deepEqual(computations, []);
  } finally {
    page.off('request', track);
  }
}

/** After testing the original draft and export, recompute from the earlier native light curve. */
export async function checkSimulationHandoff({ page, choose, responseAfter }, pairs) {
  const observation = pairs.simulated_observation[0];
  await page.getByRole('tab', { name: 'Stored results', exact: true }).click();
  await choose('Stored result', new RegExp(observation.id));
  const result = page.getByRole('region', { name: 'Simulated observation result' });
  await result.getByText('Result ID: ' + observation.id, { exact: true }).waitFor();
  await result.getByRole('button', { name: 'Send to', exact: true }).click();
  await page.getByRole('menuitem', { name: 'Averaged power spectrum', exact: true }).click();
  await page.getByRole('heading', { name: 'Averaged Power Spectrum', exact: true }).waitFor();
  assert.equal(await page.getByLabel('Segment size (s)', { exact: true }).inputValue(), '8');
  // The earlier named spectrum is still stored. Use an anonymous calculation.
  await page.getByLabel('Store as (optional)', { exact: true }).fill('');
  const endpoint = '/api/spectrum/averaged-power-spectrum';
  const [submitted, response] = await Promise.all([
    page.waitForRequest((request) =>
      request.method() === 'POST' && new URL(request.url()).pathname === endpoint),
    responseAfter(endpoint, () => page.getByRole('button', { name: 'Compute', exact: true }).click()),
  ]);
  const params = submitted.postDataJSON();
  const { inputs, freq, power, norm } = response.data;
  assert.equal(params.segment_size, 8);
  assert.equal(params.norm, 'leahy');
  assert.equal(norm, params.norm);
  assert.equal(inputs[0].kind, 'lightcurve');
  assert.equal(inputs[0].dt, 0.0625);
  assert.ok(params.expected_lightcurve_id);
  assert.equal(inputs[0].result_id, params.expected_lightcurve_id);
  assert.equal(inputs[0].name, params.lightcurve_name);
  assert.equal(inputs[0].lineage.inputs[0].result_id, observation.id);
  return { freq, power, lightcurveId: inputs[0].result_id };
}
