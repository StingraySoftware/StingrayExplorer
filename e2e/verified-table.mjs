import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { readFile } from 'node:fs/promises';
import { join } from 'node:path';
import { openCatalog } from './stored-results.mjs';

export async function verifyTable({ page, choose, clickMenu, responseAfter, selectDialog, output }, source) {
  const button = name => page.getByRole('button', { name, exact: true });
  const path = join(output, 'selected-power.json');
  await openCatalog(page, source, () => clickMenu(['File', 'Export...']));
  await choose('Loaded object', /workflow_current \(spectrum\)/);
  await choose('Format', 'JSON');
  await selectDialog('save', path);
  await button('Choose destination').click();
  const receipt = await responseAfter('/api/utilities/io/export', () => button('Export').click());
  const digest = createHash('sha256').update(await readFile(path)).digest('hex');
  assert.equal(receipt.data.sha256, digest);
  assert.equal(receipt.data.result_id, source);
  await button('Use this checksum for import').click();
  const panel = page.getByRole('tabpanel', { name: 'Import table' });
  const adapterPath = join(output, 'explorer_tables.py');
  await selectDialog('save', adapterPath);
  const adapter = await responseAfter('/api/utilities/io/export-table-adapter', () => button('Save Python adapter').click());
  const moduleHash = createHash('sha256').update(await readFile(adapterPath)).digest('hex');
  assert.equal(adapter.data.sha256, moduleHash);
  await panel.getByText(new RegExp('Module SHA-256 ' + moduleHash)).waitFor();
  const hash = panel.getByLabel('Expected SHA-256');
  assert.equal(await hash.inputValue(), digest);
  const submit = button('Verify and import');
  await panel.getByLabel('Imported result name').fill('verified_power');
  assert.ok(await submit.isDisabled());
  await selectDialog('open', path);
  await panel.getByRole('button', { name: 'Choose', exact: true }).click();
  await hash.fill('invalid');
  assert.ok(await submit.isDisabled());
  await hash.fill('0'.repeat(64));
  const pending = page.waitForResponse(item => new URL(item.url()).pathname === '/api/utilities/io/import-table' && item.request().method() === 'POST');
  await submit.click();
  const failure = await (await pending).json();
  assert.equal(failure.success, false);
  assert.match(failure.error, /SHA-256/);
  await hash.fill(digest);
  const result = await responseAfter('/api/utilities/io/import-table', () => submit.click());
  const id = result.data.result_id;
  assert.ok(id && id !== source);
  assert.equal(result.data.provenance.input_source.sha256, digest);
  await panel.getByText('Imported result ID ' + id, { exact: true }).waitFor();
  await panel.getByLabel('Imported result name').fill('next_table');
  return { id, source, digest };
}

export async function recoverTable({ page, choose, responseAfter, selectDialog, output }, table) {
  const panel = page.getByRole('tabpanel', { name: 'Import table' });
  await page.getByRole('tab', { name: 'Import table' }).click();
  assert.equal(await panel.getByLabel('Imported result name').inputValue(), 'next_table');
  assert.equal(await panel.getByLabel('Exported JSON file').inputValue(), '');
  await page.getByRole('tab', { name: 'Stored results' }).click();
  const lookup = await responseAfter('/api/utilities/io/inspect-table', () => choose('Stored result', new RegExp(table.id)));
  assert.equal(lookup.data.result_id, table.id);
  const history = page.getByRole('tabpanel', { name: 'Stored results' });
  await history.getByText('Imported result ID ' + table.id, { exact: true }).waitFor();
  await history.getByRole('button', { name: 'Export selected result' }).click();
  await page.getByText('Source result: ' + table.id, { exact: true }).waitFor();
  assert.equal(await page.getByLabel('Destination', { exact: true }).inputValue(), '');
  const target = join(output, 'recovered-power.json');
  await selectDialog('save', target);
  await page.getByRole('button', { name: 'Choose destination', exact: true }).click();
  const receipt = await responseAfter('/api/utilities/io/export', () =>
    page.getByRole('button', { name: 'Export', exact: true }).click());
  assert.equal(receipt.data.sha256, table.digest);
  assert.equal(receipt.data.result_id, table.id);
  assert.deepEqual(await readFile(target), await readFile(join(output, 'selected-power.json')));
}
