import assert from 'node:assert/strict';

export async function checkEventSplits({ page, navigate, choose, responseAfter }, source) {
  await navigate('/data-ingestion', 'Data Ingestion');
  const panel = page.getByRole('region', { name: 'Split event list' });
  const button = name => page.getByRole('button', { name, exact: true });
  const tab = name => page.getByRole('tab', { name, exact: true });
  const field = name => page.getByLabel(name, { exact: true });
  const prefix = field('Event list prefix');
  if (!source) {
    await panel.waitFor();
    assert.equal(await prefix.inputValue(), 'pending_name');
    await panel.getByText(/native_chunk_04 ·/).waitFor();
    await navigate('/quicklook/avg-power-spectrum', 'Averaged Power Spectrum');
    return;
  }
  await tab('Split').click();
  await choose('Observation to split', /workspace_observation/);
  await choose('Split by', /Fixed time windows/);
  await prefix.fill('native_chunk');
  const duration = field('Window duration (s)');
  await duration.fill('0');
  assert.ok(await button('Split event list').isDisabled());
  await duration.fill('32');
  const endpoint = '/api/data/derived/split';
  const [submitted, started, completed] = await Promise.all([
    page.waitForRequest(item => item.method() === 'POST' && new URL(item.url()).pathname === endpoint),
    responseAfter(endpoint, () => button('Split event list').click()),
    page.waitForResponse(item => /^\/api\/jobs\/[^/]+\/result$/.test(new URL(item.url()).pathname), { timeout: 90000 }),
  ]);
  assert.equal(submitted.postDataJSON().expected_dataset_id, source);
  assert.equal(new URL(completed.url()).pathname, '/api/jobs/' + started.data.job_id + '/result');
  const { products, excluded } = (await completed.json()).data;
  assert.equal(excluded, 0);
  assert.equal(products.length, 4);
  await panel.getByText(/native_chunk_04 ·/).waitFor();
  await page.getByText('The first output name is in use', { exact: true }).waitFor();
  assert.ok(await button('Split event list').isDisabled());
  await prefix.fill('pending_name');
  await tab('Join').click();
  await field('Event lists to join').click();
  for (const index of [1, 0]) {
    await page.getByRole('option', { name: new RegExp(products[index].name) }).click();
  }
  await page.keyboard.press('Escape');
  await field('New event list name').fill('native_rejoined');
  const [request, result] = await Promise.all([
    page.waitForRequest(item => item.method() === 'POST' && new URL(item.url()).pathname === '/api/data/derived/join'),
    responseAfter('/api/data/derived/join', () => button('Create event list').click()),
  ]);
  assert.deepEqual(request.postDataJSON().expected_dataset_ids, [products[1].dataset_id, products[0].dataset_id]);
  assert.equal(result.data.n_events, products[0].n_events + products[1].n_events);
  await tab('Split').click();
  await navigate('/quicklook/light-curve', 'Light Curve');
  return { products, source, joined: result.data.dataset_id };
}
