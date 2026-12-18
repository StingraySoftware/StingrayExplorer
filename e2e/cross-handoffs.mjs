/** Follow two disjoint PI bands from both cross-spectrum pages into timing. */
import assert from 'node:assert/strict';
import { checkSpectrumWorker } from './spectrum-workers.mjs';

export async function checkCrossHandoffs({ page, navigate, choose, responseAfter }, workers = false, ingestion = false, curvePair = null) {
  const compute = () => page.getByRole('button', { name: 'Compute', exact: true }).click();
  const field = (name) => page.getByLabel(name, { exact: true });
  const bands = [[200, 400], [400, 600]];
  const results = [];
  for (const averaged of [false, true]) {
    const route = averaged ? '/quicklook/avg-cross-spectrum' : '/quicklook/cross-spectrum';
    const heading = averaged ? 'Averaged Cross Spectrum' : 'Cross Spectrum';
    const method = averaged ? 'averaged-cross-spectrum' : 'cross-spectrum';
    await navigate(route, heading);
    if (curvePair) {
      await field('Use stored light curves').click();
      await choose('Light curve 1', /curve_soft/);
      await choose('Light curve 2', /curve_soft/);
      assert.ok(await page.getByRole('button', { name: 'Compute', exact: true }).isDisabled());
      await choose('Light curve 2', /curve_hard/);
    } else {
      await field('Two bands of one event list').click();
      await choose('Event list', /workspace_observation/);
      for (const [index, [low, high]] of bands.entries()) {
        await page.getByRole('button', { name: 'PI', exact: true }).nth(index).click();
        await field('From (PI channel)').nth(index).fill(String(low));
        await field('To (PI channel)').nth(index).fill(String(high));
      }
      await field('Time bin dt (s)').fill('0.125');
    }
    if (averaged) await field('Segment size (s)').fill('4');
    await field('Store as (optional)').fill((curvePair ? 'paired_' : '') + (averaged ? 'workflow_avg_cross' : 'workflow_cross'));
    const endpointPath = curvePair ? '/api/spectrum/lightcurve-pair' : '/api/spectrum/' + method;
    const [submission, created] = await Promise.all([
      page.waitForRequest(item => item.method() === 'POST' && new URL(item.url()).pathname === endpointPath),
      responseAfter(endpointPath, compute),
    ]);
    const direct = created.data;
    if (curvePair) {
      assert.deepEqual(submission.postDataJSON().expected_lightcurve_ids, curvePair);
      assert.deepEqual(direct.inputs.map(input => input.result_id), curvePair);
    } else {
      assert.deepEqual(submission.postDataJSON().expected_dataset_ids, direct.inputs.map(input => input.dataset_id));
    }
    const cross = workers ? await checkSpectrumWorker({ page, responseAfter }, method, direct) : direct;
    const ids = cross.inputs.map((source) => source.dataset_id);
    if (!curvePair) assert.ok(ids[0] && ids.length === 2 && ids[0] === ids[1]);
    await page.getByText('Result ID: ' + cross.result_id, { exact: true }).waitFor();
    if (curvePair && averaged) {
      const map = page.getByRole('region', { name: 'Dynamical cross spectrum' });
      await map.getByLabel('Store cross map as (optional)').fill('dynamic_pair');
      const [submission, delivered] = await Promise.all([
        responseAfter(endpointPath, () => map.getByRole('button', { name: 'Compute cross map' }).click()),
        page.waitForResponse(item => /^\/api\/jobs\/[^/]+\/result$/.test(new URL(item.url()).pathname)),
      ]);
      assert.equal(new URL(delivered.url()).pathname, '/api/jobs/' + submission.data.job_id + '/result');
      const measured = await delivered.json();
      assert.ok(measured.success, measured.message);
      await map.getByText('Result ID: ' + measured.stored_result.result_id, { exact: true }).waitFor();
      assert.equal(measured.data.n_segments, 32);
      assert.equal(measured.data.n_freq, 15);
      await choose('Cross component', 'Phase (rad)');
      await map.locator('.heatmaplayer image').first().waitFor();
      await map.getByLabel('Store cross map as (optional)').fill('pending_map');
    }
    // A draft change must not alter either follow-up calculation.
    if (curvePair) await choose('Light curve 2', /curve_soft/);
    else await field('Time bin dt (s)').fill('0.25');
    for (const target of averaged ? ['time-lags', 'coherence'] : ['time-lags']) {
      if (target === 'coherence') await navigate(route, heading);
      await page.getByRole('button', { name: 'Send to', exact: true }).click();
      if (!averaged) {
        assert.ok(await page.getByRole('menuitem', { name: /Coherence/ }).isDisabled());
      }
      const lag = target === 'time-lags';
      await page.getByRole('menuitem', { name: lag ? 'Time lags' : 'Coherence', exact: true }).click();
      await page.getByRole('heading', { name: lag ? 'Time Lags' : 'Coherence', exact: true }).waitFor();
      assert.equal(await field('Use stored light curves').isChecked(), Boolean(curvePair));
      if (!curvePair) assert.ok(await field('Two bands of one event list').isChecked());
      const endpoint = curvePair ? endpointPath : '/api/timing/' + target;
      const start = Date.now();
      const [submitted, response] = await Promise.all([
        page.waitForRequest((request) =>
          request.method() === 'POST' && new URL(request.url()).pathname === endpoint),
        responseAfter(endpoint, compute),
      ]);
      const params = submitted.postDataJSON();
      if (curvePair) {
        assert.deepEqual(params.expected_lightcurve_ids, curvePair);
        assert.equal(params.operation, lag ? 'time_lags' : 'coherence');
        assert.equal(params.dt, undefined);
      } else {
        assert.deepEqual(params.expected_dataset_ids, ids);
        assert.deepEqual(params.selection_1.pi_range, bands[0]);
        assert.deepEqual(params.selection_2.pi_range, bands[1]);
        assert.equal(params.dt, 0.125);
      }
      assert.equal(params.segment_size, averaged ? 4 : undefined);
      assert.deepEqual(response.data.freq, cross.freq);
      if (lag) {
        if (!curvePair) assert.equal(params.spectrum_type, averaged ? 'averaged' : 'single');
        assert.equal(response.data.phase_lags.length, cross.power_phase.length);
        assert.equal(response.data.time_lags.length, cross.power_phase.length);
        // Stingray takes lag from unnormalized powers. The plotted argument
        // uses Leahy-scaled complex values and can differ by roundoff.
        let maxPhaseDifference = 0;
        for (const [i, phase] of cross.power_phase.entries()) {
          const value = response.data.time_lags[i];
          const lagPhase = response.data.phase_lags[i];
          assert.ok([phase, lagPhase, value].every(Number.isFinite));
          const difference = Math.abs(phase - lagPhase);
          assert.ok(difference <= 4 * Number.EPSILON * Math.max(1, Math.abs(phase)));
          maxPhaseDifference = Math.max(maxPhaseDifference, difference);
          assert.ok(Math.abs(value - lagPhase / (2 * Math.PI * cross.freq[i])) < 1e-12);
        }
        console.log('Maximum phase difference (rad)', maxPhaseDifference);
      } else {
        assert.equal(response.data.n_segments, 32);
        assert.equal(response.data.coherence.length, cross.freq.length);
      }
      results.push({ method, target, bins: cross.freq.length, result_id: cross.result_id });
      if (ingestion && averaged) {
        // The batch contains identical photons with a different dataset ID.
        // Changing one source must leave the other pinned. Temporarily using
        // two bands must not lose the independently selected second source.
        const batchId = await page.evaluate(async () => {
          const { dataApi } = await import('/src/api/dataApi.ts');
          const lists = await dataApi.listEventLists();
          return lists.data.find(item => item.name === 'batch_a').dataset_id;
        });
        assert.ok(batchId && batchId !== ids[0]);
        await field('Two bands of one event list').click();
        await choose('Event list 2', /batch_a/);
        for (const twoBand of [false, true, false]) {
          if (await field('Two bands of one event list').isChecked() !== twoBand) {
            await field('Two bands of one event list').click();
          }
          const [request, recalculated] = await Promise.all([
            page.waitForRequest(item => item.method() === 'POST' && new URL(item.url()).pathname === endpoint),
            responseAfter(endpoint, compute),
          ]);
          const edited = request.postDataJSON();
          assert.deepEqual(edited.expected_dataset_ids, [ids[0], twoBand ? ids[0] : batchId]);
          assert.equal(edited.event_list_2_name, twoBand ? 'workspace_observation' : 'batch_a');
          assert.deepEqual(edited.selection_1, params.selection_1);
          assert.deepEqual(edited.selection_2, params.selection_2);
          assert.deepEqual(recalculated.data.freq, cross.freq);
          const quantity = lag ? 'phase_lags' : 'coherence';
          assert.deepEqual(recalculated.data[quantity], response.data[quantity]);
        }
        console.log('Verified source edits and two-band round trip for', target);
      }
      console.log('Verified', method, 'to', target, 'in', Date.now() - start, 'ms');
    }
  }
  return results;
}
