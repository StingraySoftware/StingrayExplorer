import assert from 'node:assert/strict';

export async function checkCurveLikelihood({ page, navigate, choose, responseAfter }, ordinary, weighted) {
  await navigate('/modeling/mle', 'Maximum Likelihood Fitting');
  await page.getByRole('button', { name: 'Fit a light curve in the time domain' }).click();
  const panel = page.getByRole('region', { name: 'Light curve likelihood' });
  const button = panel.getByRole('button', { name: 'Fit light curve', exact: true });
  const ids = {};
  for (const [method, source, id] of [['poisson', /workflow_lc/, ordinary], ['ou', /weighted_signal/, weighted]]) {
    await choose('Curve to fit', source);
    if (method === 'ou') {
      await choose('Rate model', 'Gaussian process (OU)');
      assert.equal(await button.isDisabled(), true);
      await panel.getByLabel('Stationary rms (counts/s)').fill('35');
      await panel.getByLabel('Correlation time (s)').fill('0.4');
    }
    await panel.getByLabel('Store as (optional)').fill('fit_' + method);
    const [submission, delivered] = await Promise.all([
      responseAfter('/api/modeling/lightcurve', () => button.click()),
      page.waitForResponse(item => /^\/api\/jobs\/[^/]+\/result$/.test(new URL(item.url()).pathname)),
    ]);
    assert.ok(submission.data.job_id);
    assert.equal(new URL(delivered.url()).pathname, '/api/jobs/' + submission.data.job_id + '/result');
    const result = await delivered.json();
    assert.equal(result.success, true, result.message);
    assert.equal(result.data.lightcurve_id, id);
    assert.equal(result.data.method, method);
    assert.equal(result.data.offset.length, 2048);
    await panel.getByText(/mean rate .*counts\/s/).filter({ hasText: result.data.mean_rate.toPrecision(7) }).waitFor();
    ids[method] = result.stored_result.result_id;
  }
  await panel.getByLabel('Correlation time (s)').fill('0.85');
  return ids;
}
