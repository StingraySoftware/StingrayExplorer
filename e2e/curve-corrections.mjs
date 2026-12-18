import assert from 'node:assert/strict';
import { join } from 'node:path';

export async function loadCorrectionCurves({ page, selectDialog, output, responseAfter }) {
  const ids = {};
  await page.getByRole('tab', { name: 'Light Curve', exact: true }).click();
  for (const name of ['raw_signal', 'raw_sky']) {
    await selectDialog('open', join(output, name + '.fits'));
    await responseAfter('/api/lightcurve/inspect-file', () => page.getByRole('button', { name: 'Choose', exact: true }).click());
    await page.getByLabel('Store as', { exact: true }).fill(name);
    const minimum = page.getByLabel('Minimum FITS exposure fraction', { exact: true });
    assert.equal(await minimum.inputValue(), '0.9');
    await minimum.fill('0');
    assert.ok(await page.getByRole('button', { name: 'Load light curve', exact: true }).isDisabled());
    await minimum.fill('0.75');
    const curve = await responseAfter('/api/lightcurve/from-file',
      () => page.getByRole('button', { name: 'Load light curve', exact: true }).click());
    assert.equal(curve.data.n_bins, 32);
    assert.ok(curve.data.result_id);
    assert.equal(curve.data.inputs[0].fracexp_limit, 0.75);
    await page.getByText(/1 bin failed exposure/).waitFor();
    ids[name] = curve.data.result_id;
  }
  return ids;
}

export async function checkCorrections({ page, choose, responseAfter }, ids) {
  const panel = page.getByRole('region', { name: 'Transform light curve' });
  const button = panel.getByRole('button', { name: 'Apply transformation' });
  const edit = (name, value) => panel.getByLabel(name, { exact: true }).fill(value);
  async function view(name) {
    await choose('Light curve', new RegExp(name));
    await page.getByRole('button', { name: 'View', exact: true }).click();
    await page.getByText('Light curve: ' + name, { exact: true }).waitFor();
  }
  async function submit(name, parent) {
    await edit('Output curve name', name);
    const [submission, response, request] = await Promise.all([
      responseAfter('/api/lightcurve/transform', () => button.click()),
      page.waitForResponse(item => /^\/api\/jobs\/[^/]+\/result$/.test(new URL(item.url()).pathname)),
      page.waitForRequest(item => new URL(item.url()).pathname === '/api/lightcurve/transform' && item.method() === 'POST'),
    ]);
    const params = request.postDataJSON();
    assert.equal(params.expected_result_id, ids[parent]);
    assert.equal(new URL(response.url()).pathname, '/api/jobs/' + submission.data.job_id + '/result');
    const result = await response.json();
    assert.ok(result.success, result.message);
    const [product] = result.data.products;
    assert.equal(product.n_bins, 31);
    assert.equal(product.name, name);
    ids[name] = product.result_id;
    await panel.getByRole('button', { name: 'View ' + name, exact: true }).click();
    await page.getByText('Light curve: ' + name, { exact: true }).waitFor();
    console.log('Verified correction', name);
    return params;
  }
  await view('raw_signal');
  await choose('Transformation', 'Correct exposure');
  await edit('Output curve name', 'clean');
  await edit('Minimum exposure fraction', '1.1');
  assert.ok(await button.isDisabled());
  await edit('Minimum exposure fraction', '0.8');
  assert.equal((await submit('clean', 'raw_signal')).min_exposure, 0.8);
  await choose('Transformation', 'Subtract background');
  await choose('Background source', 'Separate light curve');
  await choose('Other light curve', /clean/);
  assert.ok(await button.isDisabled());
  await choose('Other light curve', /raw_sky/);
  await edit('Background scale', '0.25');
  const net = await submit('net', 'clean');
  assert.equal(net.second_result_id, ids.raw_sky);
  assert.equal(net.background_scale, 0.25);
  await choose('Transformation', 'Subtract baseline');
  await edit('Smoothing', '250');
  await edit('Asymmetry', '0.04');
  await edit('Iterations', '5.5');
  assert.ok(await button.isDisabled());
  await edit('Iterations', '6');
  const fitted = await submit('residual', 'net');
  assert.equal(fitted.iterations, 6);
  assert.ok(!('second_name' in fitted));
  await edit('Iterations', '8');
  assert.equal(new Set(Object.values(ids)).size, 5);
  await view('workflow_lc');
}
