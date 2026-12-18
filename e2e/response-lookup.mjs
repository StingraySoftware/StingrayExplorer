import assert from 'node:assert/strict';
import { join } from 'node:path';

export async function checkResponse({ page, navigate, choose, responseAfter, selectDialog, output }, source) {
  const button = name => page.getByRole('button', { name, exact: true });
  const field = name => page.getByLabel(name, { exact: true });
  if (!source) {
    await navigate('/data-ingestion', 'Data Ingestion');
    const item = page.getByRole('listitem').filter({ hasText: 'rmf_calibrated' });
    await item.getByRole('button', { name: 'View details' }).click();
    await page.getByRole('dialog').getByText(/EBOUNDS SHA-256/).waitFor();
    const dialog = page.getByRole('dialog');
    assert.equal(await dialog.locator('h2 :is(h1,h2,h3,h4,h5,h6)').count(), 0);
    await button('Close event details').click();
    await dialog.waitFor({ state: 'hidden' });
    await item.getByRole('button', { name: 'Full preview with all attributes' }).click();
    await dialog.getByRole('tab', { name: 'Energy & PI' }).click();
    await dialog.getByText(/EBOUNDS SHA-256/).waitFor();
    assert.equal(await dialog.locator('h2 :is(h1,h2,h3,h4,h5,h6)').count(), 0);
    await button('Close full preview').click();
    await dialog.waitFor({ state: 'hidden' });
    await navigate('/quicklook/avg-power-spectrum', 'Averaged Power Spectrum');
    return;
  }
  await navigate('/utilities/io', 'General I/O Functionality');
  await page.getByRole('tab', { name: 'RMF utilities', exact: true }).click();
  const select = async name => {
    await selectDialog('open', join(output, name + '.rmf'));
    await button('Choose').click();
  };
  await select('calibration');
  const lookup = field('Lookup value (optional)');
  const inspect = () => responseAfter('/api/utilities/io/inspect-rmf', () => button('Inspect RMF').click());
  await lookup.fill('2.5');
  assert.ok(await button('Inspect RMF').isDisabled());
  await lookup.fill('123');
  const channel = (await inspect()).data;
  assert.equal(channel.preview_rows[0].energy_midpoint, 123.5 / 8);
  await page.getByText('PI channel 123 · 1 matching channel').waitFor();
  await choose('Response lookup', 'Energy (keV)');
  await lookup.fill('20');
  const energy = (await inspect()).data;
  assert.deepEqual(energy.preview_rows.map(row => row.channel), [160]);
  await page.getByText('Energy 20 keV · 1 matching channel').waitFor();
  await choose('Source EventList', /workspace_observation/);
  await page.getByText(/reader derived energies/).waitFor();
  await field('Save as (new EventList name)').fill('rmf_calibrated');
  const [converted, request] = await Promise.all([
    responseAfter('/api/utilities/io/convert-event-list', () => button('Convert and save derived EventList').click()),
    page.waitForRequest(item => new URL(item.url()).pathname === '/api/utilities/io/convert-event-list' && item.method() === 'POST'),
  ]);
  assert.equal(request.postDataJSON().expected_dataset_id, source);
  assert.equal(converted.data.source_dataset_id, source);
  assert.equal(converted.data.provenance.parameters.ebounds_sha256, channel.ebounds_sha256);
  await choose('Source EventList', /rmf_calibrated/);
  await page.getByText(/inspected channel bounds match this observation/).waitFor();
  await select('other_calibration');
  await inspect();
  await page.getByText(/inspected channel bounds differ from this observation/).waitFor();
  await navigate('/quicklook/light-curve', 'Light Curve');
  return { source, derived: converted.data.saved_dataset_id, digest: channel.ebounds_sha256 };
}
