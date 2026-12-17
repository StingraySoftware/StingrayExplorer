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

export async function checkEventWorkers({ page, navigate, choose, responseAfter }) {
  const identities = {};
  const field = (name) => page.getByLabel(name, { exact: true });
  for (const [route, heading, path] of workflows) {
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
    const compute = () => responseAfter('/api/' + path,
      () => page.getByRole('button', { name: 'Compute', exact: true }).click());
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
