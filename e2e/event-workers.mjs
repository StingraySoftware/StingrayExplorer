/** Compare the real QuickLook event forms and their queued calculations. */
import assert from 'node:assert/strict';

const workflows = [
  ['auto-correlation', 'Auto Correlation', 'correlation/auto-correlation'],
  ['cross-correlation', 'Cross Correlation', 'correlation/cross-correlation'],
  ['rms-energy-spectrum', 'RMS Energy Spectrum', 'varenergy/rms-spectrum'],
  ['lag-energy-spectrum', 'Lag-Energy Spectrum', 'varenergy/lag-spectrum'],
  ['excess-variance-spectrum', 'Excess Variance Spectrum', 'varenergy/excess-variance'],
  ['variable-energy-spectrum', 'Variable Energy Spectrum', 'varenergy/variable-energy-spectrum'],
  ['covariance-spectrum', 'Covariance Spectrum', 'varenergy/covariance-spectrum'],
  ['avg-covariance-spectrum', 'Averaged Covariance Spectrum', 'varenergy/avg-covariance-spectrum'],
  ['color-diagrams', 'Colour Diagrams', 'varenergy/color-evolution'],
];

async function runNamedWorker(page, compute, direct, name, path) {
  const [submission, delivered] = await Promise.all([
    compute(),
    page.waitForResponse((response) =>
      /^\/api\/jobs\/[^/]+\/result$/.test(new URL(response.url()).pathname), { timeout: 180_000 }),
  ]);
  const id = submission.data.job_id;
  assert.ok(id);
  assert.equal(new URL(delivered.url()).pathname, '/api/jobs/' + id + '/result');
  const worker = await delivered.json();
  assert.equal(worker.success, true);
  assert.deepEqual(worker.data, direct.data, 'Worker mismatch for ' + path);
  assert.equal(worker.stored_result.name, name);
  const resultId = worker.stored_result.result_id;
  assert.ok(resultId);
  await page.getByText('Result ID: ' + resultId, { exact: true }).waitFor();
  return resultId;
}

export async function checkEventWorkers({ page, navigate, choose, responseAfter }, correlationsOnly = false) {
  const identities = {};
  const datasetId = await page.evaluate(async () => {
    const { dataApi } = await import('/src/api/dataApi.ts');
    const lists = await dataApi.listEventLists();
    return lists.data.find(item => item.name === 'workspace_observation').dataset_id;
  });
  assert.ok(datasetId);
  const field = (name) => page.getByLabel(name, { exact: true });
  for (const [route, heading, path] of workflows) {
    if (correlationsOnly && !path.startsWith('correlation/')) continue;
    await navigate('/quicklook/' + route, heading);
    if (route === 'cross-correlation') await field('Two bands of one event list').click();
    await choose('Event list', /workspace_observation/);
    if (route === 'cross-correlation') {
      for (const index of [0, 1]) {
        await page.getByRole('button', { name: 'PI', exact: true }).nth(index).click();
        await field('From (PI channel)').nth(index).fill(String(200 + 200 * index));
        await field('To (PI channel)').nth(index).fill(String(400 + 200 * index));
      }
    }
    if (route !== 'color-diagrams') {
      await field(route === 'avg-covariance-spectrum' ? 'Time bin (s)' : 'Time bin dt (s)').fill('0.0625');
    }
    const background = field('Run as a cancellable background job');
    assert.equal(await background.isChecked(), false);
    const compute = async () => {
      const endpoint = '/api/' + path;
      const click = () => page.getByRole('button', { name: 'Compute', exact: true }).click();
      const [request, result] = await Promise.all([
        page.waitForRequest(item => item.method() === 'POST' && new URL(item.url()).pathname === endpoint),
        responseAfter(endpoint, click),
      ]);
      if (route === 'cross-correlation') {
        assert.deepEqual(request.postDataJSON().expected_dataset_ids, [datasetId, datasetId]);
      } else {
        assert.equal(request.postDataJSON().expected_dataset_id, datasetId, path);
      }
      return result;
    };
    const direct = await compute();
    assert.ok(!direct.stored_result);
    const name = 'queued_' + route;
    await field('Store as (optional)').fill(name);
    await background.check();
    const resultId = await runNamedWorker(page, compute, direct, name, path);
    identities[heading] = resultId;
    console.log('Verified', heading, 'direct and worker output');
  }
  return identities;
}

export async function checkColourHandoffs({ page, navigate, choose, responseAfter }, reuseWorker) {
  const field = name => page.getByLabel(name, { exact: true });
  const button = name => page.getByRole('button', { name, exact: true });
  const colourPage = () => navigate('/quicklook/color-diagrams', 'Colour Diagrams');
  await colourPage();
  const id = await page.evaluate(async () => {
    const { dataApi } = await import('/src/api/dataApi.ts');
    const lists = await dataApi.listEventLists();
    return lists.data.find(item => item.name === 'workspace_observation').dataset_id;
  });
  assert.ok(id);
  if (!reuseWorker) {
    await choose('Event list', /workspace_observation/);
    const endpoint = '/api/varenergy/color-evolution';
    const [submitted, response] = await Promise.all([
      page.waitForRequest(item => item.method() === 'POST' && new URL(item.url()).pathname === endpoint),
      responseAfter(endpoint, () => button('Compute').click()),
    ]);
    assert.equal(submitted.postDataJSON().expected_dataset_id, id);
    assert.equal(response.data.source_dataset_id, id);
  }
  // Follow the completed result even after an unsent change.
  await field('Segment size (s)').fill('32');
  const send = async name => {
    await button('Send to').click();
    await page.getByRole('menuitem', { name, exact: true }).click();
  };
  await send('Light curve of the intensity band');
  await page.getByRole('heading', { name: 'Light Curve', exact: true }).waitFor();
  assert.equal(await field('Time bin dt (s)').inputValue(), '16');
  await field('Store as').fill('colour_intensity');
  const checked = async (endpoint, action) => {
    const [submitted, response] = await Promise.all([
      page.waitForRequest(item => item.method() === 'POST' && new URL(item.url()).pathname === endpoint),
      responseAfter(endpoint, action),
    ]);
    const input = submitted.postDataJSON();
    assert.equal(input.event_list_name, 'workspace_observation');
    assert.equal(input.expected_dataset_id, id);
    return [input, response.data];
  };
  const [curveRequest, curve] = await checked('/api/lightcurve/from-event-list', () => button('Generate').click());
  assert.deepEqual(curveRequest.selection.energy_range, [0.5, 10]);
  assert.equal(curve.inputs[0].dataset_id, id);
  assert.equal(curve.n_bins, 8);
  await colourPage();
  await send('Power colours');
  await page.getByRole('heading', { name: 'Power Colors', exact: true }).waitFor();
  assert.equal(await field('Segment size (s)').inputValue(), '16');
  await field('Time bin dt (s)').fill('0.0625');
  const edges = ['0.0625', '0.5', '1', '2', '4'];
  for (let i = 0; i < 4; i++) {
    await field('f min').nth(i).fill(edges[i]);
    await field('f max').nth(i).fill(edges[i + 1]);
  }
  await field('Store as (optional)').fill('colour_powers');
  const [powerRequest, powers] = await checked('/api/timing/power-colors', () => button('Compute').click());
  assert.equal(powerRequest.selection, undefined);
  assert.equal(powers.provenance.input_source.dataset_id, id);
  assert.equal(powers.time.length, 8);
  return { id, curveId: curve.result_id, powerId: powers.provenance.result_id };
}

export async function checkDeadtimeWorkers({ page, navigate, choose, responseAfter }) {
  await navigate('/quicklook/dead-time-corrections', 'Dead Time Corrections');
  const field = (name) => page.getByLabel(name, { exact: true });
  await choose('Event list', /counter_1/);
  await choose('Detector 1 event list', /counter_1/);
  await choose('Detector 2 event list', /counter_2/);
  await field('PDS segment size (s)').fill('8');
  await field('FAD segment size (s)').fill('2');
  const identities = {};
  for (const [index, path, title, button] of [
    [0, 'pds-correction', 'Dead-time PDS Correction', 'Compute correction'],
    [1, 'fad-correction', 'FAD Correction', 'Compute FAD'],
  ]) {
    const compute = () => responseAfter('/api/deadtime/' + path,
      () => page.getByRole('button', { name: button, exact: true }).click(), 180_000);
    const direct = await compute();
    const name = 'queued_' + path;
    await field('Store as (optional)').nth(index).fill(name);
    await field('Run as a cancellable background job').nth(index).check();
    const resultId = await runNamedWorker(page, compute, direct, name, path);
    identities[title] = resultId;
    console.log('Verified', title, 'direct and worker output');
  }
  return identities;
}
