import assert from 'node:assert/strict';

export async function checkCrossProducts({ page, navigate, responseAfter }, transfers) {
  const products = [];
  for (const averaged of [false, true]) {
    const prefix = averaged ? 'avg' : 'single';
    const method = averaged ? 'averaged-cross-spectrum' : 'cross-spectrum';
    const source = transfers.find(row => row.method === method).result_id;
    await navigate(averaged ? '/quicklook/avg-cross-spectrum' : '/quicklook/cross-spectrum',
      averaged ? 'Averaged Cross Spectrum' : 'Cross Spectrum');
    const conversion = page.getByRole('region', { name: 'Cross normalization' });
    await conversion.getByLabel('Store conversion as (optional)').fill(prefix + '_fractional');
    const result = await responseAfter('/api/spectrum/renormalize-cross', () =>
      conversion.getByRole('button', { name: 'Convert cross spectrum' }).click());
    assert.equal(result.data.provenance.parent_result.result_id, source);
    assert.equal(result.data.norm, 'frac');
    await conversion.getByText('Result ID: ' + result.data.result_id, { exact: true }).waitFor();
    const panel = page.getByRole('region', { name: 'Cospectral significance' });
    const check = panel.getByRole('button', { name: 'Test cospectral peaks' });
    assert.ok(await check.isDisabled());
    await panel.getByLabel('Both channels have independent white Poisson noise').check();
    await panel.getByLabel('Store probabilities as (optional)').fill(prefix + '_probabilities');
    const [submission, response] = await Promise.all([
      responseAfter('/api/spectrum/cospectral-significance', () => check.click()),
      page.waitForResponse(item => /^\/api\/jobs\/[^/]+\/result$/.test(new URL(item.url()).pathname)),
    ]);
    assert.equal(new URL(response.url()).pathname, '/api/jobs/' + submission.data.job_id + '/result');
    const peaks = await response.json();
    assert.ok(peaks.success, peaks.message);
    assert.equal(peaks.data.parent_result_id, source);
    assert.equal(peaks.data.n_trials, averaged ? 15 : 511);
    await panel.getByText('Result ID: ' + peaks.stored_result.result_id, { exact: true }).waitFor();
    await panel.getByLabel('Family-wise probability').fill('0.025');
    const cov = page.getByRole('region', { name: 'Complex covariance' });
    const calculate = cov.getByRole('button', { name: 'Compute complex covariance' });
    await cov.getByLabel('Reference noise').fill('-1');
    assert.ok(await calculate.isDisabled());
    await cov.getByLabel('Reference noise').fill('');
    await cov.getByLabel('Store covariance as (optional)').fill(prefix + '_covariance');
    const product = await responseAfter('/api/spectrum/complex-covariance', () => calculate.click());
    assert.equal(product.data.parent_result_id, source);
    assert.ok(product.data.defined.some(Boolean));
    assert.ok(product.data.defined.some(value => !value));
    const covariance = product.stored_result.result_id;
    await cov.getByText('Result ID: ' + covariance, { exact: true }).waitFor();
    await cov.getByLabel('Reference noise').fill('0');
    products.push({ prefix, source, copy: result.data.result_id, peaks: peaks.stored_result.result_id, covariance });
  }
  return products;
}

export async function checkDelayFits({ page, navigate, responseAfter }, transfers) {
  const delays = [];
  for (const averaged of [false, true]) {
    const method = averaged ? 'averaged-cross-spectrum' : 'cross-spectrum';
    const source = transfers.find(row => row.method === method).result_id;
    await navigate(averaged ? '/quicklook/avg-cross-spectrum' : '/quicklook/cross-spectrum',
      averaged ? 'Averaged Cross Spectrum' : 'Cross Spectrum');
    const panel = page.getByRole('region', { name: 'Cross-spectrum delay fit' });
    const button = panel.getByRole('button', { name: 'Fit complex delay' });
    const limit = panel.getByLabel('Delay limit (s)');
    await limit.fill('-1');
    assert.ok(await button.isDisabled());
    await limit.fill('0.85');
    const name = (averaged ? 'avg' : 'single') + '_delay';
    await panel.getByLabel('Store delay fit as (optional)').fill(name);
    const [submission, response] = await Promise.all([
      responseAfter('/api/modeling/cross-delay', () => button.click()),
      page.waitForResponse(item => /^\/api\/jobs\/[^/]+\/result$/.test(new URL(item.url()).pathname)),
    ]);
    assert.equal(new URL(response.url()).pathname, '/api/jobs/' + submission.data.job_id + '/result');
    const fit = await response.json();
    assert.ok(fit.success, fit.message);
    assert.equal(fit.data.parent_result_id, source);
    assert.equal(fit.data.freq.length, averaged ? 15 : 511);
    const id = fit.stored_result.result_id;
    await panel.getByText('Result ID: ' + id, { exact: true }).waitFor();
    await limit.fill('0.37');
    delays.push({ name, source, id });
  }
  return delays;
}
