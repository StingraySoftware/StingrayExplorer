import assert from 'node:assert/strict';

export async function checkObservationAverage({ page, navigate, choose, responseAfter }, source) {
  async function submit(endpoint, button) {
    const [submission, response, request] = await Promise.all([
      responseAfter(endpoint, () => button.click()),
      page.waitForResponse(item => /^\/api\/jobs\/[^/]+\/result$/.test(new URL(item.url()).pathname)),
      page.waitForRequest(item => new URL(item.url()).pathname === endpoint && item.method() === 'POST'),
    ]);
    assert.equal(new URL(response.url()).pathname, '/api/jobs/' + submission.data.job_id + '/result');
    const result = await response.json();
    assert.ok(result.success, result.message);
    return [result.data, request.postDataJSON()];
  }
  const panel = page.getByRole('region', { name: 'Transform light curve' });
  const ids = {};
  for (const [name, start, stop] of [['obs_early', 0, 37], ['obs_later', 50, 127]]) {
    await panel.getByLabel('Output curve name', { exact: true }).fill(name);
    await panel.getByLabel('Trim start (s)').fill(String(start));
    await panel.getByLabel('Trim stop (s)').fill(String(stop));
    const [result, request] = await submit('/api/lightcurve/transform',
      panel.getByRole('button', { name: 'Apply transformation' }));
    assert.equal(request.expected_result_id, source);
    ids[name] = result.products[0].result_id;
    await panel.getByRole('button', { name: 'Export ' + name, exact: true }).waitFor();
  }
  await navigate('/quicklook/avg-power-spectrum', 'Averaged Power Spectrum');
  await page.getByRole('button', { name: 'Observations', exact: true }).click();
  const button = page.getByRole('button', { name: 'Compute', exact: true });
  await choose('Add observation', /obs_later/);
  assert.ok(await button.isDisabled());
  await choose('Add observation', /obs_early/);
  await page.getByRole('button', { name: 'Remove obs_early', exact: true }).click();
  assert.ok(await button.isDisabled());
  await choose('Add observation', /obs_early/);
  await page.getByLabel('Segment size (s)', { exact: true }).fill('8');
  await page.getByLabel('Store as (optional)', { exact: true }).fill('obs_pool');
  const background = page.getByLabel('Run as a cancellable background job', { exact: true });
  await background.check();
  const [product, request] = await submit('/api/spectrum/observation-average', button);
  assert.deepEqual(request.expected_lightcurve_ids, [ids.obs_later, ids.obs_early]);
  assert.equal(product.n_segments, 13);
  assert.deepEqual(product.inputs.map(row => row.dropped_tail_bins), [80, 80]);
  await page.getByText('Result ID: ' + product.result_id, { exact: true }).waitFor();
  await page.getByText('obs_later · 9 segments · 72 s', { exact: true }).waitFor();
  await page.getByText('obs_early · 4 segments · 32 s', { exact: true }).waitFor();
  await background.uncheck();
  await page.getByLabel('Store as (optional)', { exact: true }).fill('');
  await page.getByRole('button', { name: 'Event list', exact: true }).click();
  await navigate('/quicklook/light-curve', 'Light Curve');
  return { ...ids, pool: product.result_id };
}
