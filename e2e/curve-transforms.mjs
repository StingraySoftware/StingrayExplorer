import assert from 'node:assert/strict';

export async function checkCurveTransforms({ page, choose, responseAfter }, source) {
  const panel = page.getByRole('region', { name: 'Transform light curve' });
  const button = panel.getByRole('button', { name: 'Apply transformation' });
  const output = panel.getByLabel('Output curve name', { exact: true });
  const ids = { workflow_lc: source };
  const submit = async (name, counts, parent = source) => {
    await output.fill(name);
    const [submission, response, request] = await Promise.all([
      responseAfter('/api/lightcurve/transform', () => button.click()),
      page.waitForResponse(item => /^\/api\/jobs\/[^/]+\/result$/.test(new URL(item.url()).pathname)),
      page.waitForRequest(item => new URL(item.url()).pathname === '/api/lightcurve/transform' && item.method() === 'POST'),
    ]);
    assert.equal(request.postDataJSON().expected_result_id, parent);
    assert.equal(new URL(response.url()).pathname, '/api/jobs/' + submission.data.job_id + '/result');
    const result = await response.json();
    assert.ok(result.success, result.message);
    assert.deepEqual(result.data.products.map(product => product.n_bins), counts);
    for (const product of result.data.products) {
      ids[product.name] = product.result_id;
      await panel.getByRole('button', { name: 'Export ' + product.name, exact: true }).waitFor();
    }
    console.log('Verified curve transform', name);
    return request.postDataJSON();
  };
  await output.fill('early');
  assert.ok(await button.isDisabled());
  await panel.getByLabel('Trim start (s)').fill('10');
  await panel.getByLabel('Trim stop (s)').fill('26');
  await submit('early', [256]);
  await choose('Transformation', 'Change reference epoch');
  await panel.getByLabel('New MJD reference').fill('58001');
  await submit('new_epoch', [2048]);
  await choose('Transformation', 'Shift times');
  await panel.getByLabel('Time shift (s)').fill('200');
  await submit('later', [2048]);
  await choose('Transformation', 'Join observations');
  await choose('Other light curve', /workflow_lc/);
  assert.ok(await button.isDisabled());
  await choose('Other light curve', /later/);
  const joined = await submit('joined_runs', [4096]);
  assert.equal(joined.second_result_id, ids.later);
  await panel.getByRole('button', { name: 'View joined_runs' }).click();
  await page.getByText('Light curve: joined_runs', { exact: true }).waitFor();
  await choose('Transformation', 'Split at gaps');
  await submit('run', [2048, 2048], ids.joined_runs);
  await output.fill('unsubmitted_split');
  assert.equal(new Set(Object.values(ids)).size, 7);
  // Return to the original plot before the shared navigation and save checks.
  await choose('Light curve', /workflow_lc/);
  await page.getByRole('button', { name: 'View', exact: true }).click();
  await page.getByText('Result ID: ' + source, { exact: true }).waitFor();
  assert.equal(await output.inputValue(), 'unsubmitted_split');
  return ids;
}
