/** Only touches disposable objects created in this isolated workflow. */
import assert from 'node:assert/strict';

export async function checkSelectionRemoval({ page, choose, navigate }, curveId) {
  const match = (method, path) => page.waitForResponse(item =>
    item.request().method() === method && new URL(item.url()).pathname === path);
  const event = async oldId => page.evaluate(async previous => {
    const { dataApi } = await import('/src/api/dataApi.ts');
    const { apiClient } = await import('/src/api/client.ts');
    if (previous) {
      const removed = await dataApi.deleteEventList('temporary_events', previous);
      if (!removed.success) throw new Error(removed.message);
    }
    const created = await apiClient.post('/api/data/derived/filter', {
      event_list_name: 'workspace_observation', output_name: 'temporary_events', selection: { pi_range: [200, 202] },
    });
    if (!created.success) throw new Error(created.message);
    const list = await dataApi.listEventLists();
    return list.data.find(row => row.name === 'temporary_events').dataset_id;
  }, oldId);
  const first = await event(null);
  assert.ok(first);
  await navigate('/quicklook/event-list', 'Event List');
  // The new row was made through the API outside the five-second query cache.
  await page.getByRole('button', { name: 'Refresh event lists' }).click();
  let summary;
  for (const [suffix, action] of [
    ['', () => page.getByText('temporary_events', { exact: true }).click()],
    ['/full-preview', () => page.getByRole('tab', { name: 'Distributions' }).click()],
  ]) {
    const [response] = await Promise.all([match('GET', '/api/data/temporary_events' + suffix), action()]);
    assert.equal(new URL(response.url()).searchParams.get('expected_dataset_id'), first);
    const { data } = await response.json();
    assert.equal(data.dataset_id, first);
    assert.ok(data.good_time_count_rate > 0);
    if (!suffix) {
      await page.getByText('Good-time rate (cts/s)', { exact: true }).waitFor();
      summary = data;
    } else {
      assert.deepEqual(data.per_gti_rates, summary.per_gti_rates);
      assert.equal(data.good_time_count_rate, summary.good_time_count_rate);
    }
  }
  await page.getByRole('button', { name: 'Delete temporary_events', exact: true }).click();
  const confirm = page.getByRole('dialog').getByRole('button', { name: 'Delete', exact: true });
  await confirm.waitFor();
  const replacement = await event(first);
  assert.ok(replacement && replacement !== first);
  const [refusal] = await Promise.all([match('DELETE', '/api/data/temporary_events'), confirm.click()]);
  assert.equal(new URL(refusal.url()).searchParams.get('expected_dataset_id'), first);
  assert.equal((await refusal.json()).success, false);
  await page.getByRole('button', { name: 'Refresh event lists' }).click();
  await page.getByText(/original observation is unavailable/).waitFor();
  const temporary = await page.evaluate(async id => {
    const { dataApi } = await import('/src/api/dataApi.ts');
    const { lightcurveApi } = await import('/src/api/lightcurveApi.ts');
    const removed = await dataApi.deleteEventList('temporary_events', id);
    if (!removed.success) throw new Error(removed.message);
    const curve = await lightcurveApi.createFromArrays({
      times: [0.5, 1.5, 2.5], counts: [3, 5, 7], dt: 1, output_name: 'temporary_curve',
    });
    return curve.data.result_id;
  }, replacement);
  assert.ok(temporary);
  await navigate('/quicklook/light-curve', 'Light Curve');
  await choose('Light curve', /temporary_curve/);
  const [deletion] = await Promise.all([
    match('DELETE', '/api/lightcurve/temporary_curve'),
    page.getByRole('button', { name: 'Delete selected light curve' }).click(),
  ]);
  assert.equal(new URL(deletion.url()).searchParams.get('expected_result_id'), temporary);
  assert.ok((await deletion.json()).success);
  await choose('Light curve', /workflow_lc/);
  const [view] = await Promise.all([
    match('GET', '/api/lightcurve/workflow_lc'),
    page.getByRole('button', { name: 'View', exact: true }).click(),
  ]);
  assert.equal(new URL(view.url()).searchParams.get('expected_result_id'), curveId);
  assert.equal((await view.json()).data.result_id, curveId);
}
