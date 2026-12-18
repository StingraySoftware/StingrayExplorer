import assert from 'node:assert/strict';

/** Create and replace only a disposable child within the isolated test backend. */
export async function checkGtiMask({ page, choose, navigate }, source) {
  const button = name => page.getByRole('button', { name, exact: true });
  const call = async (endpoint, label, expected, success = true) => {
    const [response] = await Promise.all([
      page.waitForResponse(item => item.request().method() === 'POST' &&
        new URL(item.url()).pathname === '/api/utilities/gti/' + endpoint),
      button(label).click(),
    ]);
    assert.equal(response.request().postDataJSON().expected_dataset_id, expected);
    const result = await response.json();
    assert.equal(result.success, success, result.message);
    if (!success) {
      assert.match(result.message, /replaced/);
      return;
    }
    assert.equal(result.data.source_dataset_id, expected);
    return result.data;
  };
  const makeChild = id => page.evaluate(async previous => {
    const { dataApi } = await import('/src/api/dataApi.ts');
    const { apiClient } = await import('/src/api/client.ts');
    if (previous) {
      const removed = await dataApi.deleteEventList('mask_input', previous);
      if (!removed.success) throw new Error(removed.message);
    }
    const result = await apiClient.post('/api/data/derived/filter', {
      event_list_name: 'workspace_observation', output_name: 'mask_input',
      selection: { pi_range: previous ? [300, 450] : [200, 300] },
    });
    if (!result.success) throw new Error(result.message);
    return result.data.dataset_id;
  }, id);
  const old = await makeChild(null);
  assert.ok(old);
  await navigate('/utilities/gti', 'GTI Functionality');
  await button('Refresh event lists').click();
  await choose('Event list to inspect', /mask_input/);
  await call('inspect', 'Inspect effective GTIs', old);
  await page.getByRole('tab', { name: 'Mask & save' }).click();
  await choose('Source event list', /mask_input/);
  const reuse = button('Use inspected effective GTIs from mask_input');
  await reuse.click();
  await call('mask/preview', 'Preview mask', old);
  await page.getByLabel('Save as EventList name').fill('native_mask');
  const current = await makeChild(old);
  assert.ok(current && current !== old);
  await call('mask/save', 'Save as new EventList', old, false);
  await button('Refresh event lists').click();
  await page.getByText(/Preview again before saving/).waitFor();
  await choose('Source event list', /mask_input/);
  // Refresh also clears the hidden Inspection tab, removing its stale handoff.
  await reuse.waitFor({ state: 'detached' });
  assert.ok(await button('Save as new EventList').isDisabled());
  await choose('Source event list', /workspace_observation/);
  await page.getByLabel('Requested mask GTIs').fill('8, 24\n64, 96');
  const preview = await call('mask/preview', 'Preview mask', source);
  const saved = await call('mask/save', 'Save as new EventList', source);
  assert.equal(saved.retained_event_count, preview.retained_event_count);
  assert.equal(saved.retained_exposure_s, 48);
  assert.ok(saved.destination_dataset_id);
  await navigate('/quicklook/light-curve', 'Light Curve');
  return { source, child: saved.destination_dataset_id, count: saved.retained_event_count };
}
