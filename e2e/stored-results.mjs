/** Catalogue admission shared by the remaining genuine file and project workflows. */
import assert from 'node:assert/strict';

/** Wait for the actual catalogue before interacting with its disabled controls. */
export async function openCatalog(page, currentId, open) {
  const started = Date.now();
  const [response] = await Promise.all([
    page.waitForResponse(item =>
      new URL(item.url()).pathname === '/api/utilities/io/exportable-objects' &&
      item.request().method() === 'GET', { timeout: 180_000 }),
    open(),
  ]);
  assert.equal(response.status(), 200);
  const catalog = await response.json();
  assert.equal(catalog.success, true, catalog.message);
  const selected = catalog.data.objects.find(entry => entry.result_id === currentId);
  assert.ok(selected && selected.exportable, selected?.reason ?? 'Missing spectrum identity');
  const verified = Date.now();
  const timing = response.request().timing();
  const interval = (from, to) => from >= 0 && to >= from ? Math.round(to - from) : null;
  const exportTab = page.getByRole('tab', { name: 'Export / conversion', exact: true });
  const exporting = await exportTab.getAttribute('aria-selected') === 'true';
  if (exporting) await page.getByRole('combobox', { name: 'Loaded object', exact: true }).waitFor();
  console.log('Verified catalogue selection from', catalog.data.objects.length, 'objects in', verified - started, 'ms', {
    requestToFirstByteMs: interval(timing.requestStart, timing.responseStart),
    responseBodyMs: interval(timing.responseStart, timing.responseEnd),
    actionToSelectorMs: exporting ? Date.now() - started : null,
  });
}
