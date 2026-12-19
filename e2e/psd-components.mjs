import assert from 'node:assert/strict';

export async function checkComponents({ page, navigate, choose, responseAfter }, parent) {
  await navigate('/modeling/builder', 'Model Builder');
  const field = (name) => page.getByLabel(name, { exact: true });
  const button = page.getByRole('button', { name: 'Fit PSD', exact: true });
  const fit = async (name) => {
    await field('Store fit as').fill(name);
    const [submission, delivered] = await Promise.all([
      responseAfter('/api/modeling/fit', () => button.click()),
      page.waitForResponse((response) =>
        /^\/api\/jobs\/[^/]+\/result$/.test(new URL(response.url()).pathname), { timeout: 180_000 }),
    ]);
    assert.ok(submission.data.job_id);
    assert.equal(new URL(delivered.url()).pathname, '/api/jobs/' + submission.data.job_id + '/result');
    const result = await delivered.json();
    assert.equal(result.success, true, result.message);
    await page.getByText('Result ID: ' + result.data.result_id, { exact: true }).waitFor();
    assert.equal(result.data.parent.result_id, parent);
    return result.data;
  };
  await choose('Stored power spectrum', /workflow_current/);
  const simple = await fit('flat_noise');
  await choose('Model preset', 'Component builder');
  await choose('Continuum', 'Bending power law');
  await choose('Lorentzian peaks', /^3$/);
  await field('Lorentzian 3 centroid (Hz) starting value').fill('6.5');
  await choose('Lorentzian peaks', /^2$/);
  await field('Lorentzian 2 FWHM (Hz) lower bound').fill('0');
  assert.equal(await button.isDisabled(), true);
  await field('Lorentzian 2 FWHM (Hz) lower bound').fill('0.001');
  await field('Noise level starting value').fill('0.002');
  await field('Noise level upper bound').fill('1');
  for (const [label, value] of Object.entries({
    'Continuum amplitude': '0.0002', 'Continuum index': '0.35',
    'Bend frequency (Hz)': '1.4', 'Index increase': '1.25',
    'Lorentzian 1 peak height': '0.0005', 'Lorentzian 1 centroid (Hz)': '2.5', 'Lorentzian 1 FWHM (Hz)': '0.4',
    'Lorentzian 2 peak height': '0.02', 'Lorentzian 2 centroid (Hz)': '5', 'Lorentzian 2 FWHM (Hz)': '0.25',
  })) {
    await field(label + ' starting value').fill(value);
    await page.getByRole('checkbox', { name: 'Fix ' + label, exact: true }).check();
  }
  await choose('Model preset', 'Constant noise');
  assert.equal(await field('Noise level starting value').inputValue(), '2');
  await choose('Model preset', 'Component builder');
  assert.equal(await field('Noise level starting value').inputValue(), '0.002');
  const built = await fit('two_peaks');
  assert.equal(built.model, 'components_bend_2');
  assert.equal(built.statistics.n_free, 1);
  assert.deepEqual(built.freq, simple.freq);
  assert.deepEqual(built.power, simple.power);
  assert.deepEqual(Object.keys(built.components).sort(), ['continuum', 'lorentzian', 'lorentzian_2', 'noise']);
  await choose('Lorentzian peaks', /^3$/);
  assert.equal(await field('Lorentzian 3 centroid (Hz) starting value').inputValue(), '6.5');
  await navigate('/modeling/comparison', 'Model Comparison');
  await page.getByRole('button', { name: 'Compare fits on identical bins' }).click();
  await choose('Reference fit', /flat_noise/);
  await choose('Comparison fit', /flat_noise/);
  const compare = page.getByRole('button', { name: 'Compare fits', exact: true });
  assert.equal(await compare.isDisabled(), true);
  await choose('Comparison fit', /two_peaks/);
  const panel = page.getByRole('region', { name: 'Descriptive comparison' });
  await panel.getByLabel('Store as (optional)').fill('fit_comparison');
  const [submitted, completed] = await Promise.all([
    responseAfter('/api/modeling/compare', () => compare.click()),
    page.waitForResponse((response) =>
      /^\/api\/jobs\/[^/]+\/result$/.test(new URL(response.url()).pathname), { timeout: 180_000 }),
  ]);
  assert.equal(new URL(completed.url()).pathname, '/api/jobs/' + submitted.data.job_id + '/result');
  const outcome = await completed.json();
  assert.equal(outcome.success, true, outcome.message);
  assert.equal(outcome.data.fits['1'].result_id, simple.result_id);
  assert.equal(outcome.data.fits['2'].result_id, built.result_id);
  assert.equal(outcome.data.nested, false);
  assert.equal(outcome.data.n_bins, simple.freq.length);
  const table = panel.getByRole('table', { name: 'Fit comparison statistics' });
  await table.getByText(outcome.data.delta_aic[1].toPrecision(8), { exact: true }).first().waitFor();
  await panel.getByLabel('Store as (optional)').fill('next_comparison');
  return { parent, simple: simple.result_id, built: built.result_id, comparison: outcome.stored_result.result_id };
}

export async function checkPrior({ page, navigate, choose, responseAfter }, parent) {
  const button = name => page.getByRole('button', { name, exact: true });
  const field = name => page.getByLabel(name, { exact: true });
  const run = async (endpoint, label) => {
    const [submission, delivered] = await Promise.all([
      responseAfter(endpoint, () => button(label).click()),
      page.waitForResponse((response) =>
        /^\/api\/jobs\/[^/]+\/result$/.test(new URL(response.url()).pathname), { timeout: 180_000 }),
    ]);
    assert.ok(submission.data.job_id);
    assert.equal(new URL(delivered.url()).pathname, '/api/jobs/' + submission.data.job_id + '/result');
    const result = await delivered.json();
    assert.equal(result.success, true, result.message);
    await page.getByText('Result ID: ' + result.data.result_id, { exact: true }).waitFor();
    return result.data;
  };
  await navigate('/modeling/mle', 'Maximum Likelihood Fitting');
  await choose('Stored power spectrum', /workflow_current/);
  await field('Store fit as').fill('prior_fit');
  const fit = await run('/api/modeling/fit', 'Fit PSD');
  assert.equal(fit.parent.result_id, parent);
  await navigate('/modeling/mcmc', 'MCMC Fitting');
  await choose('Stored fit', /prior_fit/);
  await field('Store posterior as').fill('cauchy_posterior');
  await choose('Noise level prior', 'Truncated Cauchy');
  for (const [label, value] of Object.entries({
    'Noise level lower prior bound': '0.00001', 'Noise level upper prior bound': '1',
    'Noise level prior location': '0.005', 'Noise level prior scale': '0',
    'Walkers': '8', 'Warmup steps': '20', 'Retained steps': '40',
    'Predictive draws': '32', 'Random seed': '114',
  })) await field(label).fill(value);
  assert.equal(await button('Sample posterior').isDisabled(), true);
  await field('Noise level prior scale').fill('0.01');
  await choose('Noise level prior', /^Uniform$/);
  await choose('Noise level prior', 'Truncated Cauchy');
  assert.equal(await field('Noise level prior location').inputValue(), '0.005');
  const data = await run('/api/modeling/sample', 'Sample posterior');
  assert.equal(data.parent_fit.result_id, fit.result_id);
  assert.equal(data.priors.noise.scale, 0.01);
  const table = page.getByRole('table', { name: 'Recorded posterior priors' });
  assert.match(await table.innerText(), /Truncated Cauchy .*location .*scale/);
  await field('Noise level prior scale').fill('0.06');
  return { parent, fit: fit.result_id, posterior: data.result_id };
}

export async function checkGroupedFit({ page, navigate, choose, responseAfter }) {
  const button = name => page.getByRole('button', { name, exact: true });
  const field = name => page.getByLabel(name, { exact: true });
  const identity = id => page.getByText('Result ID: ' + id, { exact: true }).waitFor();
  await navigate('/quicklook/power-spectrum', 'Power Spectrum');
  await choose('Event list', /workspace_observation/);
  await field('Time bin dt (s)').fill('0.0625');
  await field('Store as (optional)').fill('group_source');
  const spectrum = (await responseAfter('/api/spectrum/power-spectrum', () => button('Compute').click())).data;
  await identity(spectrum.result_id);
  await field('Log rebin fraction f').fill('0.1');
  await field('Store rebinned as').fill('grouped_source');
  const grouped = (await responseAfter('/api/spectrum/rebin', () => button('Rebin').click())).data;
  await identity(grouped.result_id);
  await button('Send to').click();
  await page.getByRole('menuitem', { name: 'Fit a model', exact: true }).click();
  await page.getByRole('heading', { name: 'Maximum Likelihood Fitting' }).waitFor();
  const consent = page.getByRole('checkbox', { name: 'Use grouped Gamma likelihood' });
  await consent.waitFor();
  assert.equal(await button('Fit PSD').isDisabled(), true);
  await consent.check();
  await field('Store fit as').fill('grouped_fit');
  const [submitted, completed] = await Promise.all([
    responseAfter('/api/modeling/fit', () => button('Fit PSD').click()),
    page.waitForResponse((response) =>
      /^\/api\/jobs\/[^/]+\/result$/.test(new URL(response.url()).pathname), { timeout: 180_000 }),
  ]);
  assert.equal(new URL(completed.url()).pathname, '/api/jobs/' + submitted.data.job_id + '/result');
  const outcome = await completed.json();
  assert.equal(outcome.success, true, outcome.message);
  const fit = outcome.data;
  await identity(fit.result_id);
  assert.equal(fit.parent.result_id, grouped.result_id);
  assert.equal(fit.settings.requested.grouped_parent_id, spectrum.result_id);
  assert.equal(fit.grouping.bin_counts.length, grouped.freq.length);
  assert.ok(new Set(fit.grouping.bin_counts).size > 1);
  await consent.uncheck();
  assert.equal(await button('Fit PSD').isDisabled(), true);
  return { parent: spectrum.result_id, grouped: grouped.result_id, fit: fit.result_id };
}

export async function checkGroupedPosterior({ page, navigate, choose, responseAfter }, observationId) {
  const button = name => page.getByRole('button', { name, exact: true });
  const field = name => page.getByLabel(name, { exact: true });
  const identity = id => page.getByText('Result ID: ' + id, { exact: true }).waitFor();
  const run = async (endpoint, label) => {
    const [submission, delivered] = await Promise.all([
      responseAfter(endpoint, () => button(label).click()),
      page.waitForResponse(response => /^\/api\/jobs\/[^/]+\/result$/.test(new URL(response.url()).pathname),
        { timeout: 180_000 }),
    ]);
    assert.ok(submission.data.job_id);
    assert.equal(new URL(delivered.url()).pathname, '/api/jobs/' + submission.data.job_id + '/result');
    const result = await delivered.json();
    assert.equal(result.success, true, result.message);
    await identity(result.data.result_id);
    return result.data;
  };
  await navigate('/quicklook/avg-power-spectrum', 'Averaged Power Spectrum');
  await choose('Event list', /example/);
  await field('Time bin dt (s)').fill('0.0625');
  await field('Segment size (s)').fill('8');
  await choose('Normalization', 'leahy');
  await field('Store as (optional)').fill('group_source');
  const spectrum = (await responseAfter('/api/spectrum/averaged-power-spectrum', () => button('Compute').click())).data;
  assert.equal(spectrum.inputs[0].dataset_id, observationId);
  assert.equal(spectrum.n_segments, 12);
  await identity(spectrum.result_id);
  await field('Log rebin fraction f').fill('0.2');
  await field('Store rebinned as').fill('grouped_source');
  const grouped = (await responseAfter('/api/spectrum/rebin', () => button('Rebin').click())).data;
  await identity(grouped.result_id);
  await button('Send to').click();
  await page.getByRole('menuitem', { name: 'Fit a model', exact: true }).click();
  await page.getByRole('heading', { name: 'Maximum Likelihood Fitting' }).waitFor();
  const consent = page.getByRole('checkbox', { name: 'Use grouped Gamma likelihood' });
  await consent.waitFor();
  assert.equal(await button('Fit PSD').isDisabled(), true);
  await consent.check();
  await field('Store fit as').fill('grouped_fit');
  const fit = await run('/api/modeling/fit', 'Fit PSD');
  assert.equal(fit.parent.result_id, grouped.result_id);
  assert.equal(fit.settings.requested.grouped_parent_id, spectrum.result_id);
  assert.equal(fit.model, 'constant');
  assert.equal(fit.m, 12);
  assert.ok(new Set(fit.grouping.bin_counts).size > 1);
  await navigate('/modeling/mcmc', 'MCMC Fitting');
  await choose('Stored fit', /grouped_fit/);
  await page.getByText(/Grouped Gamma sampling uses the temporal averaging count/).waitFor();
  await choose('Noise level prior', 'Log-uniform');
  for (const [label, value] of Object.entries({
    'Noise level lower prior bound': '0.1', 'Noise level upper prior bound': '10',
    'Walkers': '4', 'Warmup steps': '20', 'Retained steps': '40',
    'Predictive draws': '32', 'Random seed': '1932', 'Store posterior as': 'grouped_posterior',
  })) await field(label).fill(value);
  const posterior = await run('/api/modeling/sample', 'Sample posterior');
  assert.equal(posterior.parent_fit.result_id, fit.result_id);
  assert.equal(posterior.source_spectrum.result_id, grouped.result_id);
  assert.deepEqual(posterior.grouping, fit.grouping);
  assert.deepEqual(posterior.freq, fit.freq);
  assert.deepEqual(posterior.power, fit.power);
  await page.getByText(/Grouped-bin posterior with 12 temporal averages/).waitFor();
  const rendered = await checkGroupedPosteriorPlot(page, posterior);
  await field('Noise level upper prior bound').fill('9');
  await field('Store posterior as').fill('unsent_grouped_posterior');
  return {
    parent: spectrum.result_id, grouped: grouped.result_id, fit: fit.result_id,
    originalSpectrum: spectrum, groupedSpectrum: grouped, fitResult: fit, posterior, rendered,
  };
}

export async function checkGroupedPosteriorPlot(page, posterior) {
  const plot = page.getByRole('img', { name: 'Posterior predictive spectrum', exact: true }).locator('.js-plotly-plot');
  await plot.waitFor({ timeout: 60_000 });
  await plot.locator('.xtitle').waitFor({ timeout: 60_000 });
  const rendered = await plot.evaluate(graph => ({
    traces: graph.data.map(trace => ({ name: trace.name, x: Array.from(trace.x), y: Array.from(trace.y) })),
    x: graph.layout.xaxis.title.text, y: graph.layout.yaxis.title.text,
  }));
  assert.equal(rendered.x, 'Frequency (Hz)');
  assert.equal(rendered.y, 'Power (leahy)');
  const observed = rendered.traces.find(trace => trace.name === 'Observed powers');
  const prediction = rendered.traces.find(trace => trace.name === 'Observed-power predictive interval');
  assert.deepEqual(observed.x, posterior.freq);
  assert.deepEqual(observed.y, posterior.power);
  assert.deepEqual(prediction.x, posterior.freq);
  assert.deepEqual(prediction.y, posterior.predictive.observed_power_quantiles.at(-1));
  return rendered;
}
