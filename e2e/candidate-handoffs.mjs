/** A full-band 5 Hz signal goes to fitting, search, folding and a phaseogram. */
import assert from 'node:assert/strict';

export async function checkCandidateHandoffs({ page, navigate, choose, responseAfter, spin = false }) {
  const button = (name) => page.getByRole('button', { name, exact: true });
  const field = (name) => page.getByLabel(name, { exact: true });
  const heading = (name) => page.getByRole('heading', { name, exact: true }).waitFor();
  const identity = (id) => page.getByText('Result ID: ' + id, { exact: true }).waitFor();
  const run = async (endpoint, label) => {
    const [submission, submitted, delivered] = await Promise.all([
      responseAfter(endpoint, () => button(label).click()),
      page.waitForRequest((request) =>
        request.method() === 'POST' && new URL(request.url()).pathname === endpoint),
      page.waitForResponse((response) =>
        /^\/api\/jobs\/[^/]+\/result$/.test(new URL(response.url()).pathname), { timeout: 180_000 }),
    ]);
    const id = submission.data.job_id;
    assert.ok(id);
    assert.equal(new URL(delivered.url()).pathname, '/api/jobs/' + id + '/result');
    const response = await delivered.json();
    assert.equal(response.success, true);
    await identity(response.data.result_id);
    return { params: submitted.postDataJSON(), result: response.data };
  };

  await navigate('/quicklook/power-spectrum', 'Power Spectrum');
  await choose('Event list', /workspace_observation/);
  await field('Time bin dt (s)').fill('0.0625');
  await field('Store as (optional)').fill('signal_source');
  const spectrum = (await responseAfter('/api/spectrum/power-spectrum', () => button('Compute').click())).data;
  await identity(spectrum.result_id);
  const eventId = spectrum.inputs[0].dataset_id;
  assert.ok(eventId && !spectrum.inputs[0].selection);
  await button('Send to').click();
  await page.getByRole('menuitem', { name: 'Fit a model', exact: true }).click();
  await heading('Maximum Likelihood Fitting');
  assert.equal(Number(await field('Minimum frequency (Hz)').inputValue()), spectrum.freq[0]);
  assert.equal(Number(await field('Maximum frequency (Hz)').inputValue()), spectrum.freq.at(-1));
  const fit = await run('/api/modeling/fit', 'Fit PSD');
  assert.equal(fit.params.expected_result_id, spectrum.result_id);
  assert.equal(fit.result.parent.result_id, spectrum.result_id);
  assert.equal(fit.result.parent.backend_session_id, spectrum.backend_session_id);
  assert.deepEqual(fit.result.freq, spectrum.freq);
  assert.deepEqual(fit.result.power, spectrum.power);
  console.log('Verified fit on the original', fit.result.freq.length, 'frequency bins');

  await navigate('/quicklook/power-spectrum', 'Power Spectrum');
  await identity(spectrum.result_id);
  await responseAfter('/api/spectrum/significant-powers', () => button('Find significant powers').click());
  await button('Search around 5 Hz').click();
  await heading('Period Search');
  const observer = 'TIMEREF places times at the observer or Earth.';
  await page.getByText(observer, { exact: false }).first().waitFor();
  const derivatives = spin ? { fdot: -0.000002, fddot: 3e-9 } : {};
  if (spin) {
    await field('Frequency derivative (Hz/s)').fill('-2e-6');
    await field('Second derivative (Hz/s²)').fill('3e-9');
  }
  const search = await run('/api/pulsar/search', 'Search periods');
  assert.equal(search.params.expected_event_list_id, eventId);
  assert.equal(search.params.frequency_count, 101);
  assert.equal(search.params.frequency_min, 5 - spectrum.df / 2);
  assert.equal(search.params.frequency_max, 5 + spectrum.df / 2);
  assert.ok(search.result.warnings.some((message) => message.startsWith(observer)));
  assert.ok(search.result.warnings.some((message) => message.startsWith('TIMESYS differs')));
  assert.equal(search.params.fdot, derivatives.fdot);
  assert.equal(search.params.fddot, derivatives.fddot);
  const peak = search.result.candidates[0];
  assert.ok(Math.abs(peak.frequency - 5) <= spectrum.df / 2);
  const epoch = search.result.settings.effective.reference_time;
  const ids = { spectrum: spectrum.result_id, fit: fit.result.result_id, search: search.result.result_id };
  for (const [action, title, endpoint, label] of [
    ['Fold candidate 1', 'Phase Folding', 'fold', 'Fold events'],
    ['Open phaseogram', 'Phaseogram', 'phaseogram', 'Create phaseogram'],
  ]) {
    await button(action).click();
    await heading(title);
    assert.equal(Number(await field('Frequency (Hz)').inputValue()), peak.frequency);
    const product = await run('/api/pulsar/' + endpoint, label);
    assert.equal(product.params.expected_event_list_id, eventId);
    assert.ok(product.result.warnings.some((message) => message.startsWith(observer)));
    assert.equal(product.params.fdot, derivatives.fdot);
    assert.equal(product.params.fddot, derivatives.fddot);
    assert.equal(product.params.frequency, peak.frequency);
    assert.equal(product.params.nbin, search.params.nbin);
    assert.equal(product.result.source_event_list.result_id, eventId);
    assert.equal(product.result.settings.effective.reference_time, epoch);
    ids[endpoint] = product.result.result_id;
    console.log('Verified', title, 'at', peak.frequency, 'Hz');
  }
  await navigate('/quicklook/power-spectrum', 'Power Spectrum');
  await field('Store as (optional)').fill('');
  return { ids, eventId, frequency: peak.frequency, epoch, ...derivatives };
}
