/** Actual stored scientific results on a packaged Linux app, with native project and export pickers. */
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { execFileSync, spawn } from 'node:child_process';
import { once } from 'node:events';
import { mkdir, readFile, realpath, stat, writeFile } from 'node:fs/promises';
import { createRequire } from 'node:module';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { networkInterfaces } from 'node:os';
import { parseArgs } from 'node:util';
import { recordApplicationProcesses, watchApplicationExit } from './native_evidence.mjs';

const { values } = parseArgs({ options: {
  'package-root': { type: 'string' }, 'tools-dir': { type: 'string' }, python: { type: 'string' },
  cases: { type: 'string' }, output: { type: 'string' }, 'private-xvfb': { type: 'boolean' },
  'recovery-handoff': { type: 'boolean' },
  'supplemental-pairs': { type: 'boolean' },
  'resume-evidence': { type: 'string' },
  'package-executable-sha256': { type: 'string' }, 'package-asar-sha256': { type: 'string' },
  'package-backend-sha256': { type: 'string' },
} });
assert.ok(process.platform === 'linux' && values['private-xvfb']);
assert.ok(Object.values(networkInterfaces()).flat().every(address => address.internal));
const output = resolve(values.output);
await mkdir(output);
const cases = JSON.parse(await readFile(values.cases, 'utf8'));
assert.ok(!(values['recovery-handoff'] && values['supplemental-pairs']));
assert.ok(!values['resume-evidence'] || !values['recovery-handoff']);
const expectedKinds = values['supplemental-pairs']
  ? ['pulsar_fold', 'pulsar_phaseogram', 'simulated_observation', 'qpo_recovery']
  : ['psd_fit', 'psd_posterior', 'psd_assessment', 'pulsar_search', 'pulsar_fold',
    'pulsar_phaseogram', 'simulated_observation', 'qpo_recovery'];
const allFamilies = cases.flatMap(item => item.families);
assert.deepEqual(allFamilies.map(family => family.kind).sort(), [...expectedKinds].sort());
for (const testCase of cases) {
  assert.match(testCase.label, /^[a-z0-9_-]+$/);
  assert.match(testCase.sha256, /^[a-f0-9]{64}$/);
  if (testCase.additionalProject) assert.match(testCase.additionalProject.sha256, /^[a-f0-9]{64}$/);
  for (const family of testCase.families) {
    assert.ok(family.products.length >= 1 && family.products.length <= 2);
    if (values['supplemental-pairs']) assert.equal(family.products.length, 2);
    assert.equal(new Set(family.products.map(product => product.id)).size, family.products.length);
    for (const product of family.products) assert.match(product.name, /^[A-Za-z0-9_-]+$/);
    if (family.products.length === 2) assert.ok(family.products[0].created_at < family.products[1].created_at);
  }
}
const { _electron: electron } = createRequire(join(resolve(values['tools-dir']), 'package.json'))('playwright');
const picker = join(dirname(fileURLToPath(import.meta.url)), 'native-linux-workspace-picker.py');
const python = resolve(values.python);
const packageRoot = await realpath(values['package-root']);
const executable = join(packageRoot, 'stingray-explorer');
const asar = join(packageRoot, 'resources/app.asar');
const backend = join(packageRoot, 'resources/python-backend/stingray-backend');
const sha = async path => createHash('sha256').update(await readFile(path)).digest('hex');
async function binding() {
  return { executable_sha256: await sha(executable), asar_sha256: await sha(asar), backend_sha256: await sha(backend) };
}
const packageBinding = await binding();
assert.deepEqual(packageBinding, {
  executable_sha256: values['package-executable-sha256'], asar_sha256: values['package-asar-sha256'],
  backend_sha256: values['package-backend-sha256'],
});

let app, page, exitReceipt, runDir, owned;
const report = { packageBinding, cases: [], status: 'pending',
  historical_pair_gaps: allFamilies.filter(family => family.products.length < 2).map(family => family.kind), open_timings: [] };
const delay = ms => new Promise(resolve => setTimeout(resolve, ms));
const button = name => page.getByRole('button', { name, exact: true });
const tab = name => page.getByRole('tab', { name, exact: true });
const draft = () => page.getByLabel('Imported result name', { exact: true });
const identity = () => page.getByRole('region', { name: 'Result identity', exact: true });
function children() {
  return JSON.parse(execFileSync(python, ['-B', '-c', `
import json, psutil, sys
rows = []
for p in psutil.Process(int(sys.argv[1])).children(recursive=True):
    try:
        rows.append(dict(pid=p.pid, created=p.create_time(), executable=p.exe()))
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        pass
print(json.dumps(rows))
`, String(app.process().pid)], { encoding: 'utf8' }));
}
async function until(get, test, title, timeout = 60_000) {
  const deadline = Date.now() + timeout;
  do {
    const value = await get();
    if (test(value)) return value;
    await delay(100);
  } while (Date.now() < deadline);
  throw Error('Timed out waiting for ' + title);
}
async function launch(name) {
  runDir = join(output, name);
  await mkdir(runDir);
  const paths = Object.fromEntries(['cwd', 'empty-path', 'tmp', 'config', 'cache', 'data', 'profile'].map(key => [key, join(runDir, key)]));
  await Promise.all(Object.values(paths).map(path => mkdir(path)));
  app = await electron.launch({
    executablePath: executable, cwd: paths.cwd,
    args: [`--user-data-dir=${paths.profile}`, '--ozone-platform=x11'], chromiumSandbox: true, timeout: 120_000,
    env: { PATH: paths['empty-path'], TMPDIR: paths.tmp, LANG: 'en_US.UTF-8', NODE_ENV: 'development',
      ELECTRON_RENDERER_URL: 'http://127.0.0.1:1/must-not-be-used', DISPLAY: process.env.DISPLAY,
      XAUTHORITY: process.env.XAUTHORITY, DBUS_SESSION_BUS_ADDRESS: process.env.DBUS_SESSION_BUS_ADDRESS,
      XDG_RUNTIME_DIR: process.env.XDG_RUNTIME_DIR, XDG_CONFIG_HOME: paths.config,
      XDG_CACHE_HOME: paths.cache, XDG_DATA_HOME: paths.data },
  });
  exitReceipt = watchApplicationExit(app.process(), runDir);
  page = await app.firstWindow();
  page.setDefaultTimeout(45_000);
  await page.waitForURL(url => url.protocol === 'file:');
  await page.waitForFunction(async () => (await window.electronAPI.getBackendStatus()).phase === 'ready', { timeout: 180_000 });
  const shell = await app.evaluate(({ app }) => ({ packaged: app.isPackaged, asar: app.getAppPath(),
    executable: process.execPath, userData: app.getPath('userData'), noSandbox: app.commandLine.hasSwitch('no-sandbox') }));
  assert.deepEqual(shell, { packaged: true, asar, executable, userData: paths.profile, noSandbox: false });
  assert.equal(await page.evaluate(() => window.electronAPI.isDev()), false);
  owned = children();
  assert.ok(owned.some(child => child.executable === backend));
}
async function menu(label, submenu = 'File') {
  await app.evaluate(({ Menu }, { label, submenu }) => {
    const category = Menu.getApplicationMenu().items.find(item => item.label.replaceAll('&', '') === submenu);
    const item = category.submenu.items.find(item => item.label.replaceAll('&', '') === label);
    if (!item?.enabled) throw Error('Missing or disabled menu command ' + label);
    item.click();
  }, { label, submenu });
}
async function selectNative(path, action) {
  const input = spawn('/usr/bin/python3', [picker, 'select', path], { stdio: 'inherit' });
  try {
    await Promise.all([action(), once(input, 'exit').then(([code]) => assert.equal(code, 0, 'Actual GTK chooser'))]);
  } finally {
    if (input.exitCode === null && input.signalCode === null) input.kill();
  }
}
async function responseAfter(endpoint, action) {
  const started = Date.now();
  const [response] = await Promise.all([
    page.waitForResponse(item => new URL(item.url()).pathname === endpoint && item.request().method() === 'POST',
      { timeout: endpoint === '/api/projects/open' ? 360_000 : 120_000 }),
    action(),
  ]);
  const payload = await response.json();
  assert.equal(response.status(), 200, endpoint);
  assert.equal(payload.success, true, payload.message);
  if (endpoint === '/api/projects/open') {
    const timing = response.request().timing();
    report.open_timings.push({
      stage: runDir.split('/').at(-1), action_ms: Date.now() - started,
      request_to_response_ms: Math.round(timing.responseEnd - timing.requestStart),
      merged: payload.data.merged, state_revision: payload.data.state_revision,
    });
  }
  return payload.data;
}
async function select(label, value) {
  await page.getByRole('combobox', { name: label, exact: true }).click();
  await page.getByRole('option', { name: value }).click();
}
async function navigateIO() {
  await page.evaluate(() => { location.hash = '/utilities/io'; });
  await page.getByRole('heading', { name: 'General I/O Functionality', exact: true }).waitFor();
  await tab('Import table').click();
  await draft().waitFor();
}
async function plotData() {
  const graphs = page.locator('.js-plotly-plot');
  await graphs.first().waitFor();
  const read = () => graphs.evaluateAll(nodes => nodes.map(node => ({
    data: node.data?.map(trace => Object.fromEntries(['x', 'y', 'z', 'error_x', 'error_y'].filter(key => key in trace).map(key => [key, trace[key]]))),
    titles: Object.fromEntries(Object.entries(node.layout ?? {}).filter(([key]) => /^[xyz]axis\d*$/.test(key)).map(([key, axis]) => [key, axis.title])),
  })));
  return until(read, plots => plots.length && plots.every(plot => plot.data?.length), 'stored Plotly arrays');
}
async function inspect(product) {
  const selected = page.getByRole('combobox', { name: 'Stored result', exact: true });
  await until(() => selected.isEnabled(), Boolean, 'actual stored-result catalogue');
  const [response] = await Promise.all([
    page.waitForResponse(item => {
      const url = new URL(item.url());
      return item.request().method() === 'GET' && url.searchParams.get('expected_result_id') === product.id;
    }), select('Stored result', new RegExp(product.id)),
  ]);
  const view = await response.json();
  assert.equal(response.status(), 200);
  assert.equal(view.success, true, view.message);
  assert.equal(view.data.result_id, product.id);
  assert.equal(view.data.name, product.name);
  assert.equal(view.data.backend_session_id, product.session);
  const panel = identity();
  await panel.getByText('Result ID: ' + product.id, { exact: true }).waitFor();
  await panel.getByText('Backend session: ' + product.session, { exact: true }).waitFor();
  await panel.getByText('Stored result: ' + product.name, { exact: true }).waitFor();
  await panel.getByRole('button', { name: 'Original calculation inputs' }).click();
  await panel.getByText('output name', { exact: true }).waitFor();
  await panel.getByText(product.name, { exact: true }).waitFor();
  const plots = await plotData();
  return { view: view.data, plots };
}
function dataRows(path) {
  return readFile(path, 'utf8').then(text => text.split(/\r?\n/).filter(line => !line.startsWith('#')).join('\n'));
}
function verifyEcsv(original, reopened) {
  return JSON.parse(execFileSync(python, ['-B', '-c', `
import json, sys, numpy as np
from astropy.table import Table
first, second = [Table.read(path, format='ascii.ecsv') for path in sys.argv[1:]]
assert first.colnames == second.colnames
assert first.meta == second.meta
for name in first.colnames:
    a, b = first[name], second[name]
    assert a.dtype == b.dtype and a.unit == b.unit
    np.testing.assert_array_equal(np.ma.getmaskarray(a), np.ma.getmaskarray(b))
    np.testing.assert_array_equal(a, b)
print(json.dumps(dict(rows=len(first), columns={name: str(first[name].unit) for name in first.colnames})))
`, original, reopened], { encoding: 'utf8' }));
}
async function exportEarlier(product, latest, path) {
  await button('Export selected result').click();
  await page.getByText('Source result: ' + product.id, { exact: true }).waitFor();
  const format = page.getByRole('combobox', { name: 'Format', exact: true });
  if ((await format.innerText()) !== 'ECSV') await select('Format', 'ECSV');
  assert.equal(await page.getByLabel('Destination', { exact: true }).inputValue(), '');
  await selectNative(path, () => button('Choose destination').click());
  const receipt = await responseAfter('/api/utilities/io/export', () => button('Export').click());
  assert.equal(receipt.verified, true);
  assert.equal(receipt.result_id, product.id);
  assert.ok((await stat(path)).size > 0);
  const contents = await readFile(path, 'utf8');
  assert.ok(contents.includes(product.id));
  if (latest) assert.ok(!contents.includes(latest.id));
  return { sha256: await sha(path), rows: receipt.row_count };
}
async function quit() {
  owned.push(...children());
  const request = app.evaluate(({ app }) => app.quit()).catch(error => { if (!exitReceipt()) throw error; });
  let discarded = false;
  const exit = await until(async () => {
    if (exitReceipt()) return exitReceipt();
    if (!discarded && !page.isClosed()) {
      const discard = button('Discard changes and continue');
      if (await discard.isVisible().catch(() => false) && await discard.isEnabled().catch(() => false)) {
        discarded = true;
        await discard.click({ timeout: 10_000 }).catch(error => { if (!page.isClosed() && !exitReceipt()) throw error; });
      }
    }
    return exitReceipt();
  }, Boolean, 'actual clean quit', 90_000);
  await request;
  await delay(500);
  recordApplicationProcesses(python, runDir, exit, owned);
  app = undefined;
}

// After Chromium deliberately destroys the original renderer Playwright's Page
// remains marked crashed. Its Electron owner can inspect the new document.
async function replacementEvaluate(fn, argument) {
  return app.evaluate(({ BrowserWindow }, { source, argument }) => {
    const windows = BrowserWindow.getAllWindows();
    if (windows.length !== 1 || new URL(windows[0].webContents.getURL()).protocol !== 'file:') {
      throw Error('Expected only the isolated packaged renderer');
    }
    return windows[0].webContents.executeJavaScript(`(${source})(${JSON.stringify(argument ?? null)})`);
  }, { source: fn.toString(), argument });
}
async function clickReplacement(role, name) {
  await replacementEvaluate(({ role, name }) => {
    const item = [...document.querySelectorAll(`[role="${role}"]`)].find(node => node.textContent.trim() === name);
    if (!item) throw Error(`Missing ${role}: ${name}`);
    item.click();
  }, { role, name });
}
async function exerciseHandoffAndRecovery(testCase) {
  const project = resolve(testCase.path);
  assert.equal(await sha(project), testCase.sha256);
  const observation = testCase.families.find(family => family.kind === 'simulated_observation').products[0];
  await launch('handoff-recovery');
  await responseAfter('/api/projects/open', () => selectNative(project, () => menu('Open Project...')));
  await navigateIO();
  await tab('Stored results').click();
  const { view } = await inspect(observation);
  const curve = view.native_outputs.lightcurve;
  const expected = view.psd.data;
  assert.equal(expected.norm, 'leahy');
  const region = page.getByRole('region', { name: 'Simulated observation result', exact: true });
  await region.getByRole('button', { name: 'Send to', exact: true }).click();
  await page.getByRole('menuitem', { name: 'Averaged power spectrum', exact: true }).click();
  await page.getByRole('heading', { name: 'Averaged Power Spectrum', exact: true }).waitFor();
  assert.equal(await page.getByLabel('Segment size (s)', { exact: true }).inputValue(), String(expected.segment_size));
  const spectrumName = 'history_handoff_spectrum';
  await page.getByLabel('Store as (optional)', { exact: true }).fill(spectrumName);
  const endpoint = '/api/spectrum/averaged-power-spectrum';
  const [submitted, recomputed] = await Promise.all([
    page.waitForRequest(request => request.method() === 'POST' && new URL(request.url()).pathname === endpoint),
    responseAfter(endpoint, () => button('Compute').click()),
  ]);
  const params = submitted.postDataJSON();
  assert.equal(params.expected_lightcurve_id, curve.result_id);
  assert.equal(params.lightcurve_name, curve.name);
  assert.equal(params.segment_size, expected.segment_size);
  assert.equal(params.norm, expected.norm);
  assert.equal(recomputed.inputs[0].lineage.inputs[0].result_id, observation.id);
  assert.equal(recomputed.inputs[0].result_id, curve.result_id);
  assert.equal(recomputed.inputs[0].kind, 'lightcurve');
  assert.equal(recomputed.inputs[0].dt, view.recipe.effective.dt);
  assert.equal(recomputed.norm, expected.norm);
  assert.deepEqual(recomputed.freq, expected.freq);
  assert.equal(recomputed.power.length, expected.power.length);
  const differences = [];
  for (const [index, power] of recomputed.power.entries()) {
    const error = Math.abs(power - expected.power[index]);
    assert.ok(error <= 1e-12 + 5e-12 * Math.abs(expected.power[index]));
    differences.push(error);
  }
  const exportedSpectrum = join(output, spectrumName + '.ecsv');
  await navigateIO();
  await tab('Export / conversion').click();
  await select('Loaded object', new RegExp(`^${spectrumName}(?: |$)`));
  const format = page.getByRole('combobox', { name: 'Format', exact: true });
  if ((await format.innerText()) !== 'ECSV') await select('Format', 'ECSV');
  await selectNative(exportedSpectrum, () => button('Choose destination').click());
  const receipt = await responseAfter('/api/utilities/io/export', () => button('Export').click());
  assert.equal(receipt.verified, true);
  assert.equal(receipt.result_id, recomputed.result_id);
  // Independent segment histogram FFT on the exact archived observed count
  // bins. The gaps are omitted, never zero-filled into the estimate.
  const direct = JSON.parse(execFileSync(python, ['-B', '-c', `
import json, sys, numpy as np
from astropy.table import Table
from astropy import units as u
sys.path.insert(0, sys.argv[2])
from check_simulator_exports import observation_periodogram
v = json.load(sys.stdin)
view = v['view']
freq, power, segments = observation_periodogram(view['counts'], view['recipe']['effective'],
                                               view['observed_mask'], view['gti'])
actual = v['result']
np.testing.assert_array_equal(actual['freq'], freq)
np.testing.assert_allclose(actual['power'], power, rtol=5e-12, atol=1e-12)
table = Table.read(sys.argv[1], format='ascii.ecsv')
np.testing.assert_array_equal(table['freq'], freq)
np.testing.assert_allclose(table['power'], power, rtol=5e-12, atol=1e-12)
np.testing.assert_allclose(table['power_err'], power / np.sqrt(segments), rtol=5e-12, atol=1e-12)
assert table['freq'].unit == u.Hz
assert u.Unit(table['power'].unit or '') == u.dimensionless_unscaled
assert u.Unit(table['power_err'].unit or '') == u.dimensionless_unscaled
print(json.dumps(dict(segments=segments, bins=len(power), max_power_difference=float(np.max(np.abs(actual['power']-power))), max_error_difference=float(np.max(np.abs(table['power_err']-power/np.sqrt(segments)))))))
`, exportedSpectrum, dirname(fileURLToPath(import.meta.url))], { input: JSON.stringify({ view, result: recomputed }), encoding: 'utf8' }));
  const handoff = { source: observation, curve, params, direct, max_archived_difference: Math.max(...differences) };
  await writeFile(join(output, 'handoff.json'), JSON.stringify({ handoff, view, recomputed }, null, 2));
  report.handoff = handoff;

  const checkpoint = join(output, 'handoff-checkpoint.srproj');
  const [statusResponse] = await Promise.all([
    page.waitForResponse(item => new URL(item.url()).pathname === '/api/projects/status' && item.request().method() === 'GET'),
    responseAfter('/api/projects/save', () => selectNative(checkpoint, () => menu('Save As...'))),
  ]);
  await until(() => button('Save analysis project').isEnabled(), Boolean, 'actual saved checkpoint');
  const before = (await statusResponse.json()).data;
  const generation = (await page.evaluate(() => window.electronAPI.getBackendStatus())).generation;
  const savedDigest = await sha(checkpoint);
  const backendBefore = children().find(child => child.executable === backend);
  await app.evaluate(async ({ BrowserWindow }) => {
    const windows = BrowserWindow.getAllWindows();
    if (windows.length !== 1 || new URL(windows[0].webContents.getURL()).protocol !== 'file:') throw Error('Wrong renderer');
    const contents = windows[0].webContents;
    const gone = new Promise((resolve, reject) => {
      const timer = setTimeout(() => reject(Error('Renderer did not exit')), 20_000);
      contents.once('render-process-gone', (_event, details) => { clearTimeout(timer); resolve(details); });
    });
    contents.forcefullyCrashRenderer();
    const details = await gone;
    if (details.reason !== 'crashed' && details.reason !== 'killed') throw Error('Unexpected renderer exit ' + details.reason);
  });
  await menu('Reload', 'View');
  await until(() => app.evaluate(({ BrowserWindow }) => {
    const wc = BrowserWindow.getAllWindows()[0].webContents;
    return !wc.isCrashed() && !wc.isLoadingMainFrame();
  }), Boolean, 'new renderer');
  await until(() => replacementEvaluate(() => document.body?.innerText.includes('Backend Ready')).catch(() => false), Boolean, 'replacement renderer backend');
  // Observe only the public workspace status response. The production
  // workspace status bridge polls this endpoint on each ready renderer.
  await app.evaluate(async ({ BrowserWindow }) => {
    const observer = BrowserWindow.getAllWindows()[0].webContents.debugger;
    observer.attach('1.3');
    globalThis.storedHistoryStatus = null;
    const ids = new Set();
    observer.on('message', (_event, method, params) => {
      if (method === 'Network.responseReceived' && new URL(params.response.url).pathname === '/api/projects/status') ids.add(params.requestId);
      if (method === 'Network.loadingFinished' && ids.delete(params.requestId)) {
        void observer.sendCommand('Network.getResponseBody', { requestId: params.requestId }).then(response => {
          globalThis.storedHistoryStatus = JSON.parse(response.body).data;
        }).catch(() => {});
      }
    });
    await observer.sendCommand('Network.enable');
  });
  const after = await until(() => app.evaluate(() => globalThis.storedHistoryStatus), Boolean, 'replacement public workspace status');
  assert.deepEqual(after, before);
  assert.equal(await replacementEvaluate(async () => (await window.electronAPI.getBackendStatus()).generation), generation);
  assert.deepEqual(children().find(child => child.executable === backend), backendBefore);
  await replacementEvaluate(() => { location.hash = '/utilities/io'; });
  await until(() => replacementEvaluate(() => [...document.querySelectorAll('[role="tab"]')].some(node => node.textContent === 'Stored results')), Boolean, 'replacement I/O page');
  await clickReplacement('tab', 'Stored results');
  await until(() => replacementEvaluate(() => {
    const trigger = document.querySelector('[role="combobox"][aria-labelledby*="stored-result-label"]');
    if (!trigger || trigger.getAttribute('aria-disabled') === 'true') return false;
    trigger.dispatchEvent(new MouseEvent('mousedown', { bubbles: true, button: 0 }));
    return true;
  }), Boolean, 'replacement stored catalogue');
  await until(() => replacementEvaluate(id => [...document.querySelectorAll('[role="option"]')].some(node => node.textContent.includes(id)), observation.id), Boolean, 'retained observation identity');
  await replacementEvaluate(id => [...document.querySelectorAll('[role="option"]')].find(node => node.textContent.includes(id)).click(), observation.id);
  await until(() => replacementEvaluate(id => document.body.innerText.includes('Result ID: ' + id), observation.id), Boolean, 'retained scientific result');
  const graph = await until(() => replacementEvaluate(() => {
    const node = document.querySelector('[aria-label="Generated power spectrum"] .js-plotly-plot');
    return node?.data?.length ? { x: Array.from(node.data[0].x), y: Array.from(node.data[0].y) } : null;
  }), Boolean, 'retained observed spectrum plot');
  assert.deepEqual(graph, { x: expected.freq, y: expected.power });
  await app.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows()[0].webContents.debugger.detach());
  assert.equal(await sha(project), testCase.sha256);
  assert.equal(await sha(checkpoint), savedDigest);
  owned.push(...children());
  await app.evaluate(({ app }) => { app.quit(); });
  const end = await until(async () => {
    if (exitReceipt()) return exitReceipt();
    await replacementEvaluate(() => {
      const discard = [...document.querySelectorAll('[role="dialog"] button')].find(node => node.textContent === 'Discard changes and continue');
      if (discard && !discard.disabled) discard.click();
    }).catch(() => {});
    return exitReceipt();
  }, Boolean, 'replacement renderer clean exit', 90_000);
  await delay(500);
  recordApplicationProcesses(python, runDir, end, owned);
  app = undefined;
  report.recovery = { before, after, generation, backend: backendBefore, checkpoint_sha256: savedDigest,
    observation_id: observation.id, plot_bins: graph.x.length, clean_exit: end.code };
}

try {
  if (values['recovery-handoff']) {
    await exerciseHandoffAndRecovery(cases.find(item => item.label === 'simulator'));
  } else {
    const previousDirectory = values['resume-evidence'] ? resolve(values['resume-evidence']) : null;
    const previousReport = previousDirectory ? JSON.parse(await readFile(join(previousDirectory, 'qualification.json'), 'utf8')) : null;
    if (previousReport) assert.deepEqual(previousReport.packageBinding, packageBinding);
    for (const testCase of cases) {
      const original = resolve(testCase.path);
      assert.equal(await sha(original), testCase.sha256);
      const draftValue = `unsubmitted_${testCase.label}`;
      const reference = new Map();
      const additional = testCase.additionalProject;
      if (additional) assert.equal(await sha(additional.path), additional.sha256);
      const previous = previousReport?.cases.find(item => item.label === testCase.label && item.stages.length === 1 && item.stages[0].stage === 'original');
      const originalOutput = previous ? previousDirectory : output;
      const saved = join(originalOutput, testCase.label + '.srproj');
      const caseReport = { label: testCase.label, input_sha256: testCase.sha256,
        ...(additional ? { merged_input_sha256: additional.sha256 } : {}), stages: [] };
      report.cases.push(caseReport);
      if (previous) {
        assert.equal(previous.input_sha256, testCase.sha256);
        assert.equal(previous.merged_input_sha256, additional?.sha256);
        assert.equal(await sha(saved), previous.saved_sha256);
        assert.equal(previous.stages[0].draft, draftValue);
        assert.deepEqual(previous.stages[0].scientificPosts, []);
        Object.assign(caseReport, previous, { resumed_from: previousDirectory });
        for (const family of testCase.families) {
          for (const product of family.products) {
            const capture = JSON.parse(await readFile(join(previousDirectory, `${testCase.label}-original`, product.name + '.json'), 'utf8'));
            assert.equal(capture.view.result_id, product.id);
            reference.set(product.id, capture);
          }
        }
        caseReport.archive_preservation = JSON.parse(execFileSync(python, ['-B',
          join(dirname(fileURLToPath(import.meta.url)), 'check_stored_history_archive.py'),
          '--saved', saved, original, ...(additional ? [additional.path] : [])], { encoding: 'utf8' }));
      }
      for (const stage of previous ? ['reopened'] : ['original', 'reopened']) {
        await launch(`${testCase.label}-${stage}`);
        const errors = [], scientificPosts = [], products = [];
        page.on('pageerror', error => errors.push(String(error)));
        page.on('request', request => {
          const path = new URL(request.url()).pathname;
          if (request.method() === 'POST' && /^\/api\/(modeling|simulator|pulsar|spectrum)\//.test(path)) scientificPosts.push(path);
        });
        const opened = await responseAfter('/api/projects/open', () => selectNative(stage === 'original' ? original : saved, () => menu('Open Project...')));
        assert.equal(opened.was_empty, true);
        if (stage === 'original' && additional) {
          await until(() => button('Save analysis project').isEnabled(), Boolean, 'first archive loaded');
          const merged = await responseAfter('/api/projects/open', () => selectNative(additional.path, () => menu('Open Project...')));
          assert.equal(merged.was_empty, false);
          assert.equal(merged.merged, true);
          assert.equal(merged.backend_session_id, opened.backend_session_id);
          assert.ok(merged.state_revision > opened.state_revision);
          caseReport.merge = { session: merged.backend_session_id, before_revision: opened.state_revision, after_revision: merged.state_revision };
        }
        await navigateIO();
        if (stage === 'original') await draft().fill(draftValue);
        else assert.equal(await draft().inputValue(), draftValue);
        for (const family of testCase.families) {
          await tab('Stored results').click();
          for (const product of [...family.products].reverse()) {
            const capture = await inspect(product);
            if (stage === 'original') reference.set(product.id, capture);
            else assert.deepEqual(capture, reference.get(product.id), `stored view changed for ${product.id}`);
            await writeFile(join(runDir, product.name + '.json'), JSON.stringify(capture), { flag: 'wx' });
          }
          const [earlier, latest] = family.products;
          const path = join(output, `${testCase.label}-${stage}-${family.kind}.ecsv`);
          const receipt = await exportEarlier(earlier, latest, path);
          if (stage === 'reopened') {
            const first = join(originalOutput, `${testCase.label}-original-${family.kind}.ecsv`);
            assert.equal(await dataRows(path), await dataRows(first));
            receipt.independent = verifyEcsv(first, path);
          }
          await tab('Import table').click();
          assert.equal(await draft().inputValue(), draftValue);
          products.push({ kind: family.kind, ids: family.products.map(product => product.id), ...receipt });
          console.log(testCase.label, stage, family.kind, family.products.map(product => product.id));
        }
        assert.deepEqual(scientificPosts, []);
        if (stage === 'original') {
          await responseAfter('/api/projects/save', () => selectNative(saved, () => menu('Save As...')));
          await until(() => button('Save analysis project').isEnabled(), Boolean, 'actual save acknowledgement');
          caseReport.saved_sha256 = await sha(saved);
          caseReport.archive_preservation = JSON.parse(execFileSync(python, ['-B',
            join(dirname(fileURLToPath(import.meta.url)), 'check_stored_history_archive.py'),
            '--saved', saved, original, ...(additional ? [additional.path] : [])], { encoding: 'utf8' }));
        }
        assert.equal(await sha(original), testCase.sha256);
        if (additional) assert.equal(await sha(additional.path), additional.sha256);
        assert.equal(await sha(saved), caseReport.saved_sha256);
        await quit();
        assert.deepEqual(errors, []);
        caseReport.stages.push({ stage, products, scientificPosts, draft: draftValue });
        await writeFile(join(output, 'qualification.json'), JSON.stringify(report, null, 2));
      }
    }
  }
  assert.deepEqual(await binding(), packageBinding);
  report.status = 'passed';
} catch (error) {
  report.status = 'failed';
  report.error = String(error);
  if (page && !page.isClosed()) await page.screenshot({ path: join(output, 'failure.png') }).catch(() => {});
  throw error;
} finally {
  await writeFile(join(output, 'qualification.json'), JSON.stringify(report, null, 2));
  if (app) {
    // On a failed run an unsaved-work guard may prevent graceful quit. Clean
    // only the process tree that this private test launched.
    const child = app.process();
    try { owned = [...(owned ?? []), ...children()]; } catch { /* Root may already have exited. */ }
    execFileSync(python, ['-B', '-c', `
import json, psutil, sys
live = []
for row in json.load(sys.stdin):
    try:
        p = psutil.Process(row['pid'])
        if p.create_time() == row['created']:
            live.append(p)
    except psutil.NoSuchProcess:
        pass
for p in live:
    try: p.kill()
    except psutil.NoSuchProcess: pass
`, ], { input: JSON.stringify(owned ?? []) });
    if (child.exitCode === null && child.signalCode === null) child.kill('SIGKILL');
    await app.close().catch(() => {});
  }
}
