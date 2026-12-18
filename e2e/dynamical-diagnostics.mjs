import assert from 'node:assert/strict';

export async function checkDynamicalDiagnostics({ page, choose, responseAfter }, parent) {
  const panel = page.getByRole('region', { name: 'Dynamical diagnostics' });
  const button = panel.getByRole('button', { name: 'Compute diagnostic' });
  const fill = (name, value) => panel.getByLabel(name, { exact: true }).fill(value);
  await panel.waitFor();
  assert.ok(await button.isDisabled());
  await fill('Band start (Hz)', '2.5');
  await fill('Band end (Hz)', '3.5');
  const ids = { parent };
  for (const [method, label] of [
    ['ridge', 'Track peak frequency'], ['rebin', 'Rebin time and frequency'],
    ['shift_add', 'Shift and add'], ['band_rms', 'Fractional rms by segment'],
  ]) {
    if (method !== 'ridge') await choose('Diagnostic', label);
    if (method === 'rebin') {
      await fill('Time grouping', '0');
      assert.ok(await button.isDisabled());
      await fill('Time grouping', '2');
      await fill('Frequency grouping', '3');
    }
    if (method === 'band_rms') await fill('Fractional noise density (1/Hz)', '0.0001');
    await fill('Store diagnostic as (optional)', 'native_' + method);
    const [response, submitted] = await Promise.all([
      page.waitForResponse(item => /^\/api\/jobs\/[^/]+\/result$/.test(new URL(item.url()).pathname)),
      responseAfter('/api/spectrum/dynamical-diagnostic', () => button.click()),
    ]);
    assert.equal(new URL(response.url()).pathname, '/api/jobs/' + submitted.data.job_id + '/result');
    const product = await response.json();
    assert.ok(product.success, product.message);
    assert.equal(product.data.method, method);
    assert.equal(product.data.parent_result_id, parent);
    ids[method] = product.stored_result.result_id;
    await panel.getByText('Result ID: ' + ids[method], { exact: true }).waitFor();
    await panel.getByRole('button', { name: 'Export result' }).waitFor();
    console.log('Verified dynamical method', method);
  }
  await fill('Band end (Hz)', '3.25');
  return ids;
}
