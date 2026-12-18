/** Open a copy of the pre-registry project in an empty application backend. */
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { constants, copyFile, readFile } from 'node:fs/promises';
import { join } from 'node:path';
import { openCatalog } from './stored-results.mjs';

export async function checkLegacyProject({
  page, root, output, selectDialog, responseAfter, clickMenu, navigate, choose, workspaceSettled,
}) {
  const source = join(root, 'python-backend/tests/fixtures/pre_registry_project.srproj');
  const copy = join(output, 'prior.srproj');
  const digest = async path => createHash('sha256').update(await readFile(path)).digest('hex');
  const original = await digest(source);
  await copyFile(source, copy, constants.COPYFILE_EXCL);
  await selectDialog('open', copy);
  const opened = await responseAfter('/api/projects/open', () => clickMenu(['File', 'Open Project...']));
  assert.equal(opened.data.was_empty, true);
  const saved = opened.data.renderer['Power Spectrum'];
  assert.deepEqual(saved.settings, { dt: 0.125 });
  assert.equal(saved.result.name, 'ps');
  const id = saved.result.result_id;
  assert.ok(id);
  await workspaceSettled(true);
  await navigate('/quicklook/power-spectrum', 'Power Spectrum');
  await page.getByText(saved.result.freq.length.toLocaleString() + ' freqs', { exact: true }).waitFor();
  assert.equal(await page.getByRole('button', { name: 'Send to', exact: true }).count(), 0);
  await openCatalog(page, id, () => clickMenu(['File', 'Export...']));
  await choose('Loaded object', /^ps \(spectrum\)/);
  await choose('Format', 'ECSV');
  await selectDialog('save', join(output, 'prior-ps.ecsv'));
  await page.getByRole('button', { name: 'Choose destination', exact: true }).click();
  const receipt = await responseAfter('/api/utilities/io/export', () =>
    page.getByRole('button', { name: 'Export', exact: true }).click());
  assert.equal(receipt.data.verified, true);
  assert.equal(receipt.data.result_id, id);
  assert.equal(receipt.data.row_count, saved.result.freq.length);
  await workspaceSettled();
  await selectDialog('save', join(output, 'prior-resaved.srproj'));
  await responseAfter('/api/projects/save', () => clickMenu(['File', 'Save As...']));
  await workspaceSettled(true);
  assert.equal(await digest(copy), original);
  assert.equal(await digest(source), original);
  return { original, id };
}
