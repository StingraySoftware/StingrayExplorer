/** Exercise the real QuickLook controls and the application's job polling loop. */
import assert from 'node:assert/strict';

function controls(page) {
  return {
    output: page.getByLabel('Store as (optional)', { exact: true }),
    background: page.getByLabel('Run as a cancellable background job', { exact: true }),
    compute: page.getByRole('button', { name: 'Compute', exact: true }),
    cancel: page.getByRole('button', { name: 'Cancel analysis', exact: true }),
  };
}

export async function checkSpectrumWorker({ page, responseAfter }, method, direct) {
  const { output, background, compute } = controls(page);
  const name = 'worker_' + method.replaceAll('-', '_');
  assert.equal(await background.isChecked(), false);
  await output.fill(name);
  await background.check();
  const [submitted, completed] = await Promise.all([
    responseAfter('/api/spectrum/' + method, () => compute.click()),
    page.waitForResponse((response) =>
      /^\/api\/jobs\/[^/]+\/result$/.test(new URL(response.url()).pathname), { timeout: 180_000 }),
  ]);
  assert.ok(submitted.data.job_id);
  assert.equal(new URL(completed.url()).pathname, '/api/jobs/' + submitted.data.job_id + '/result');
  const response = await completed.json();
  assert.ok(response.success, response.message);
  const worker = response.data;
  assert.equal(worker.name, name);
  assert.ok(worker.result_id && worker.result_id !== direct.result_id);
  for (const key of ['backend_session_id', 'operation', 'inputs', 'warnings', 'norm', 'dt',
    'segment_size', 'n_segments', 'freq', 'power', 'power_phase', 'metadata']) {
    assert.deepEqual(worker[key], direct[key], method + ' worker differs for ' + key);
  }
  await page.getByText('Result ID: ' + worker.result_id, { exact: true }).waitFor();
  await background.uncheck();
  console.log('Verified', method, 'worker against', direct.freq.length, 'direct bins');
  return worker;
}

export async function cancelCurveWorker({ page, navigate, responseAfter }, previous) {
  const { output, background, compute, cancel } = controls(page);
  await output.fill('withdrawn_curve_spectrum');
  await background.check();
  const started = await responseAfter('/api/spectrum/averaged-power-spectrum', () => compute.click());
  assert.ok(started.data.job_id);
  const submittedAt = Date.now();
  await cancel.waitFor();
  await navigate('/quicklook/light-curve', 'Light Curve');
  await navigate('/quicklook/avg-power-spectrum', 'Averaged Power Spectrum');
  const returnedAfter = Date.now() - submittedAt;
  let clickedAfter;
  try {
    await responseAfter('/api/jobs/' + started.data.job_id + '/cancel', async () => {
      await cancel.click();
      clickedAfter = Date.now() - submittedAt;
    });
  } catch (error) {
    // Distinguish a worker finishing during navigation from a missing POST.
    // Preserve the original failure and never report a completed job as cancelled.
    const status = await page.evaluate(async (id) => {
      const { jobApi } = await import('/src/api/jobApi.ts');
      return (await jobApi.getJob(id)).data?.status;
    }, started.data.job_id).catch(() => 'unavailable');
    console.error('Cancellation failed', { returnedAfter, clickedAfter, status });
    throw error;
  }
  console.log('Cancellation submitted', { returnedAfter, clickedAfter });
  await cancel.waitFor({ state: 'hidden' });
  await page.getByText('The background analysis was cancelled', { exact: true }).first().waitFor();
  await page.getByText('Result ID: ' + previous.result_id, { exact: true }).waitFor();
  assert.equal(await page.getByText(/The latest request failed/).count(), 0);
  await background.uncheck();
  await output.fill(previous.name);
  const published = await page.evaluate(async () => {
    const { spectrumApi } = await import('/src/api/spectrumApi.ts');
    const response = await spectrumApi.listSpectra();
    if (!response.success) throw new Error(response.message);
    return response.data.map(({ name, result_id }) => ({ name, result_id }));
  });
  assert.ok(published.some((item) => item.name === previous.name && item.result_id === previous.result_id));
  assert.ok(!published.some((item) => item.name === 'withdrawn_curve_spectrum'));
}
