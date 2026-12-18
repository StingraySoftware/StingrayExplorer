import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { join } from 'node:path';

export async function checkGtiTable({ page, choose, navigate, selectDialog, responseAfter, output }, curveId) {
  const button = name => page.getByRole('button', { name, exact: true });
  const field = name => page.getByLabel(name, { exact: true });
  const csv = join(output, 'windows.csv');
  const reopened = join(output, 'windows-reopened.csv');
  await navigate('/utilities/gti', 'GTI Functionality');
  if (!curveId) {
    await page.getByRole('table', { name: 'GTI table — exact intervals' }).waitFor();
    await page.getByText(/Read-only GTI snapshot/).waitFor();
    assert.ok(await button('Copy result to table input').isDisabled());
    assert.ok(await button('Export GTI CSV').isEnabled());
    await selectDialog('save', reopened);
    await responseAfter('/api/utilities/gti/table/export', () => button('Export GTI CSV').click());
    assert.deepEqual(await readFile(reopened), await readFile(csv));
    await choose('Interval source', /Light curve condition/);
    assert.equal(await field('Minimum (inclusive)').inputValue(), '900');
    await navigate('/quicklook/avg-power-spectrum', 'Averaged Power Spectrum');
    return;
  }
  await page.getByRole('tab', { name: 'Conditions & tables' }).click();
  await choose('Condition light curve', /workflow_lc/);
  const generate = button('Create GTI table');
  assert.ok(await generate.isDisabled());
  await field('Minimum (inclusive)').fill('480');
  await field('Maximum (exclusive)').fill('480');
  assert.ok(await generate.isDisabled());
  await field('Maximum (exclusive)').fill('784');
  await field('Trim start (s)').fill('0.015625');
  await field('Minimum duration (s)').fill('0.109375');
  const result = await responseAfter('/api/utilities/gti/condition', () => generate.click());
  assert.equal(result.data.metadata.condition.expected_result_id, curveId);
  assert.ok(result.data.interval_count > 1);
  await field('Minimum (inclusive)').fill('900');
  await selectDialog('save', csv);
  const saved = await responseAfter('/api/utilities/gti/table/export', () => button('Export GTI CSV').click());
  assert.ok(saved.data.verified);
  await choose('Interval source', /Import CSV/);
  await selectDialog('open', csv);
  const read = await responseAfter('/api/utilities/gti/table/import', () => button('Import GTI CSV').click());
  assert.deepEqual(read.data.metadata, result.data.metadata);
  assert.deepEqual(read.data.intervals, result.data.intervals);
  assert.equal(read.data.provenance.input_source.sha256, saved.data.sha256);
  await navigate('/quicklook/light-curve', 'Light Curve');
  return { curveId, count: saved.data.interval_count, sha: saved.data.sha256 };
}
