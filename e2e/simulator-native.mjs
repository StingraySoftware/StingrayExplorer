/** Native source and packaged Linux acceptance for the measured-rate M82 Cox workflow. */
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { execFileSync, spawn } from 'node:child_process';
import { once } from 'node:events';
import { mkdir, readFile, readdir, realpath, stat, writeFile } from 'node:fs/promises';
import { createRequire } from 'node:module';
import { basename, dirname, join, resolve } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { parseArgs } from 'node:util';
import { networkInterfaces } from 'node:os';
import { gunzipSync } from 'node:zlib';
import { nativeMacosPicker } from './native-macos-picker.mjs';
import { recordApplicationProcesses, watchApplicationExit } from './native_evidence.mjs';
import { compareObservationCapture, compareRecoveryCapture } from './simulator-native-capture.mjs';

const { values } = parseArgs({ options: {
  root: { type: 'string' }, 'tools-dir': { type: 'string' }, output: { type: 'string' },
  python: { type: 'string' }, 'quit-control': { type: 'boolean', default: false },
  'package-root': { type: 'string' }, 'package-executable-sha256': { type: 'string' },
  'package-asar-sha256': { type: 'string' }, 'package-backend-sha256': { type: 'string' },
  'private-xvfb': { type: 'boolean' },
} });
assert.ok(values.output, 'Pass an unused output directory');
const packaged = Boolean(values['package-root']);
const linux = process.platform === 'linux';
assert.ok(linux || process.platform === 'darwin', 'Native picker requires macOS or Linux');
assert.ok(!packaged || linux, 'This packaged acceptance mode requires an immutable Linux application');
if (linux) {
  assert.ok(values['private-xvfb'] && values['tools-dir'], 'Run Linux native acceptance on a private Xvfb/D-Bus display');
  assert.ok(Object.values(networkInterfaces()).flat().every(address => address.internal), 'Run Linux native acceptance in the private offline network namespace');
}
const root = values.root ? resolve(values.root) : resolve(dirname(fileURLToPath(import.meta.url)), '..');
const output = resolve(values.output);
await mkdir(output);
const requireProject = createRequire(join(root, 'package.json'));
const requireTools = values['tools-dir'] ? createRequire(join(resolve(values['tools-dir']), 'package.json')) : requireProject;
const { _electron: electron } = requireTools('playwright');
const python = values.python ? resolve(values.python) : join(root, '.pixi/envs/dev/bin/python');
const source = join(root, 'files/data/xte_gx_test.evt.gz');
const importSource = linux ? join(output, 'm82.evt') : source;
const picker = join(dirname(fileURLToPath(import.meta.url)), 'native-linux-workspace-picker.py');
const reference = JSON.parse(await readFile(join(root, 'src/test/rxteSimulator.json')));
const sourceName = 'actual_m82_cox';
const project = join(output, 'measured-cox.srproj');
const observationSummary = join(output, 'observation-summary.json');
const recoverySummary = join(output, 'recovery-summary.json');
const observationJSON = join(output, 'observation.json');
const observationECSV = join(output, 'observation.ecsv');
const spectrumJSON = join(output, 'generated-psd.json');
const recoveryJSON = join(output, 'recovery.json');
const reopenedObservationECSV = join(output, 'reopened-observation.ecsv');
const reopenedSpectrumJSON = join(output, 'reopened-generated-psd.json');
const recoveryECSV = join(output, 'reopened-recovery.ecsv');
const sha = async path => createHash('sha256').update(await readFile(path)).digest('hex');
const packageRoot = packaged ? await realpath(resolve(values['package-root'])) : null;
const executable = packaged ? join(packageRoot, 'stingray-explorer') : requireProject('electron');
const appAsar = packaged ? join(packageRoot, 'resources/app.asar') : null;
const frozenBackend = packaged ? join(packageRoot, 'resources/python-backend/stingray-backend') : null;
const packageBinding = packaged ? {
  executable_sha256: await sha(executable),
  asar_sha256: await sha(appAsar),
  backend_sha256: await sha(frozenBackend),
} : null;
if (packaged) {
  assert.deepEqual(packageBinding, {
    executable_sha256: values['package-executable-sha256'],
    asar_sha256: values['package-asar-sha256'],
    backend_sha256: values['package-backend-sha256'],
  }, 'Packaged simulator input must match the verified immutable artifact');
}
if (linux) {
  assert.equal(await sha(source), '34fe9cbfe71bf89b5bec24e93adc113557c3a09349e90f51476beb8a24bfbf6d');
  await writeFile(importSource, gunzipSync(await readFile(source)), { flag: 'wx' });
}
let server;
if (!packaged) {
  const { preview } = await import(pathToFileURL(requireProject.resolve('vite')).href);
  server = await preview({
    configFile: false, envDir: false, root,
    build: { outDir: join(root, 'dist') }, preview: { host: 'localhost', port: 5173, strictPort: true }, logLevel: 'warn',
  });
}
const checks = [];
const rendererErrors = [];
let app, page, child, exitReceipt, evidenceDirectory;
let ownedProcesses = [];
let pickerBlocker;

function record(label, value) { checks.push({ label, value }); console.log('PASS', label, JSON.stringify(value)); }
async function until(operation, predicate, description, timeout = 120_000) {
  const deadline = Date.now() + timeout;
  do {
    const value = await operation();
    if (predicate(value)) return value;
    await new Promise(resolve => setTimeout(resolve, 200));
  } while (Date.now() < deadline);
  throw Error('Timed out waiting for ' + description);
}
const button = name => page.getByRole('button', { name, exact: true });
const tab = name => page.getByRole('tab', { name, exact: true });
const field = name => page.getByLabel(name, { exact: true });
const region = name => page.getByRole('region', { name, exact: true });
async function menu(labels) {
  await app.evaluate(({ Menu }, names) => {
    let items = Menu.getApplicationMenu()?.items ?? [];
    let item;
    for (const label of names) {
      item = items.find(entry => entry.label.replaceAll('&', '') === label);
      if (!item) throw Error('Missing native menu ' + label);
      items = item.submenu?.items ?? [];
    }
    if (!item.enabled) throw Error('Disabled native menu');
    item.click();
  }, labels);
}
async function chooseNative(path, action, save = false) {
  if (!linux) return nativeMacosPicker(child.pid, path, action, save);
  const input = spawn('/usr/bin/python3', [picker, 'select', path], { stdio: 'inherit' });
  try {
    await Promise.all([action(), once(input, 'exit').then(([code]) => assert.equal(code, 0, 'Actual GTK chooser selection'))]);
  } finally {
    if (input.exitCode === null && input.signalCode === null) input.kill();
  }
}
async function choose(label, item) {
  await page.getByRole('combobox', { name: label, exact: true }).click();
  await page.getByRole('option', { name: item }).click();
}
async function navigateSimulator() {
  await page.evaluate(() => { location.hash = '/simulator'; });
  await page.getByRole('heading', { name: 'Simulator', exact: true }).waitFor();
}
async function responseAfter(endpoint, action) {
  const [response] = await Promise.all([
    page.waitForResponse(item => new URL(item.url()).pathname === endpoint && item.request().method() === 'POST', { timeout: 120_000 }),
    action(),
  ]);
  const payload = await response.json();
  assert.equal(response.status(), 200, endpoint);
  assert.equal(payload.success, true, payload.message);
  return payload;
}
async function scientificWorker(endpoint, action) {
  const finished = page.waitForResponse(item => /^\/api\/jobs\/[^/]+\/result$/.test(new URL(item.url()).pathname) && item.request().method() === 'GET', { timeout: 240_000 });
  const started = await responseAfter(endpoint, action);
  assert.match(started.data.job_id, /^[a-f0-9-]+$/);
  if (packaged && endpoint.endsWith('/recover')) {
    const active = await until(() => children(), descendants => descendants.filter(item => item.executable === frozenBackend).length > 1,
      'actual frozen simulator recovery worker', 45_000);
    ownedProcesses.push(...active);
    record('packaged recovery worker uses bundled executable', { jobId: started.data.job_id, workers: active.filter(item => item.executable === frozenBackend).length });
  }
  const response = await finished;
  assert.equal(new URL(response.url()).pathname, `/api/jobs/${started.data.job_id}/result`);
  const payload = await response.json();
  assert.equal(response.status(), 200);
  assert.equal(payload.success, true, payload.message);
  return payload.data;
}
function children() {
  if (!child || child.exitCode !== null) return [];
  return JSON.parse(execFileSync(python, ['-B', '-c', `
import json, psutil, sys
parent = psutil.Process(int(sys.argv[1]))
descendants = []
for p in parent.children(recursive=True):
    try:
        descendants.append({'pid': p.pid, 'created': p.create_time(), 'executable': p.exe()})
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        pass
print(json.dumps(descendants))
`, String(child.pid)], { encoding: 'utf8' }));
}
function existingChildren() {
  return JSON.parse(execFileSync(python, ['-B', '-c', `
import json, psutil, sys
live = []
for item in json.load(sys.stdin):
    try:
        proc = psutil.Process(item['pid'])
        if proc.create_time() == item['created'] and proc.is_running() and proc.status() != psutil.STATUS_ZOMBIE:
            live.append(item['pid'])
    except psutil.NoSuchProcess:
        pass
print(json.dumps(live))
`], { input: JSON.stringify(ownedProcesses), encoding: 'utf8' }));
}
function terminateOwned() {
  execFileSync(python, ['-B', '-c', `
import json, psutil, sys
processes = []
for item in json.load(sys.stdin):
    try:
        proc = psutil.Process(item['pid'])
        if proc.create_time() == item['created'] and proc.is_running() and proc.status() != psutil.STATUS_ZOMBIE:
            processes.append(proc)
    except psutil.NoSuchProcess:
        pass
for proc in processes:
    try: proc.terminate()
    except psutil.NoSuchProcess: pass
_, pending = psutil.wait_procs(processes, timeout=3)
for proc in pending:
    try: proc.kill()
    except psutil.NoSuchProcess: pass
`], { input: JSON.stringify(ownedProcesses) });
}
async function launch(profile) {
  evidenceDirectory = join(output, profile + '-evidence');
  await mkdir(evidenceDirectory);
  const profilePath = join(output, profile);
  const workingDirectory = packaged ? join(output, profile + '-cwd') : root;
  const launchOptions = {
    executablePath: executable, cwd: workingDirectory,
    args: [...(packaged ? [] : [root]), `--user-data-dir=${profilePath}`, ...(linux ? ['--ozone-platform=x11'] : [])],
    ...(linux ? { chromiumSandbox: true } : {}), timeout: 120_000,
  };
  if (packaged) {
    const emptyPath = join(output, profile + '-empty-path');
    const temporaryDirectory = join(output, profile + '-tmp');
    const configDirectory = join(output, profile + '-config');
    const cacheDirectory = join(output, profile + '-cache');
    const dataDirectory = join(output, profile + '-data');
    await Promise.all([workingDirectory, emptyPath, temporaryDirectory, configDirectory, cacheDirectory, dataDirectory].map(path => mkdir(path)));
    // The isolated app must select its bundled runtime even with misleading
    // development flags. Only private display/bus addresses are forwarded.
    launchOptions.env = { PATH: emptyPath, TMPDIR: temporaryDirectory, LANG: 'en_US.UTF-8', NODE_ENV: 'development',
      ELECTRON_RENDERER_URL: 'http://127.0.0.1:1/must-not-be-used', DISPLAY: process.env.DISPLAY,
      XAUTHORITY: process.env.XAUTHORITY, DBUS_SESSION_BUS_ADDRESS: process.env.DBUS_SESSION_BUS_ADDRESS, XDG_RUNTIME_DIR: process.env.XDG_RUNTIME_DIR,
      XDG_CONFIG_HOME: configDirectory, XDG_CACHE_HOME: cacheDirectory, XDG_DATA_HOME: dataDirectory };
  }
  app = await electron.launch(launchOptions);
  child = app.process();
  exitReceipt = watchApplicationExit(child, evidenceDirectory);
  page = await app.firstWindow();
  page.setDefaultTimeout(60_000);
  page.on('pageerror', error => rendererErrors.push(String(error)));
  await page.waitForURL(url => packaged ? url.protocol === 'file:' : url.origin === 'http://localhost:5173');
  const ready = await until(() => page.evaluate(() => window.electronAPI.getBackendStatus()), status => status.phase === 'ready', 'actual authenticated backend', 240_000);
  ownedProcesses = children();
  if (packaged) {
    const shell = await app.evaluate(({ app }) => ({
      isPackaged: app.isPackaged, appPath: app.getAppPath(), executable: process.execPath, architecture: process.arch,
      cwd: process.cwd(), userData: app.getPath('userData'), sessionData: app.getPath('sessionData'), sandboxDisabled: app.commandLine.hasSwitch('no-sandbox'),
    }));
    assert.deepEqual(shell, { isPackaged: true, appPath: appAsar, executable, architecture: process.arch,
      cwd: workingDirectory, userData: profilePath, sessionData: profilePath, sandboxDisabled: false });
    assert.equal(await page.evaluate(() => window.electronAPI.isDev()), false);
    assert.ok(ownedProcesses.some(item => item.executable === frozenBackend), 'Packaged backend must run from the verified application directory');
    record('actual packaged renderer, isolated production runtime and bundled backend', { shell, packageBinding });
  }
  record('native Electron and backend ready', { generation: ready.generation });
}
async function quit() {
  ownedProcesses.push(...children());
  let requestError;
  let discardRequested = false;
  const requested = app.evaluate(({ app }) => { app.quit(); }).catch(error => { requestError = error; });
  const receipt = await until(async () => {
    if (exitReceipt()) return exitReceipt();
    if (!discardRequested && !page.isClosed()) {
      const discard = button('Discard changes and continue');
      if (await discard.isVisible().catch(() => false) && await discard.isEnabled().catch(() => false)) {
        discardRequested = true;
        if (values['quit-control']) await page.screenshot({ path: join(output, 'unsaved-quit-guard.png') });
        // The approved action can destroy the renderer before Playwright
        // receives its click acknowledgement. Wait for the process receipt
        // rather than sending another click to the now-disabled control.
        await discard.click({ timeout: 10_000 }).catch(error => {
          if (!page.isClosed() && !exitReceipt()) throw error;
        });
      }
    }
    return exitReceipt();
  }, Boolean, 'graceful native application exit', 90_000);
  await requested;
  if (requestError && receipt.code !== 0) throw requestError;
  await until(() => existingChildren(), live => live.length === 0, 'owned process cleanup', 30_000);
  recordApplicationProcesses(python, evidenceDirectory, receipt, ownedProcesses);
  record('native quit and process cleanup', { code: receipt.code, discardRequested });
  app = undefined;
  return { receipt, discardRequested };
}
async function missionProvenance() {
  const digest = await sha(source);
  assert.equal(digest, '34fe9cbfe71bf89b5bec24e93adc113557c3a09349e90f51476beb8a24bfbf6d');
  const direct = JSON.parse(execFileSync(python, ['-B', '-c', `
import json, stingray
from astropy.io import fits
from tests.mission_rxte import OBSERVATION, observed_window
measured = observed_window(((0,12),(16,32)))
with fits.open(OBSERVATION) as hdus:
    header = hdus['XTE_SE'].header
print(json.dumps({'photons':len(measured.time), 'exposure':28.0,
    'gti':[[0.0,12.0],[16.0,32.0]], 'rate':len(measured.time)/28,
    'mission':str(measured.mission), 'instrument':str(measured.instr),
    'object':header['OBJECT'], 'date_obs':header['DATE-OBS'], 'obs_id':header.get('OBS_ID',header.get('OBSID')),
    'timesys':str(measured.timesys),'timeref':str(measured.timeref),'mjdref':str(measured.mjdref),
    'stingray':stingray.__version__}))
`], { cwd: join(root, 'python-backend'), encoding: 'utf8' }));
  assert.equal(direct.photons, 951);
  assert.equal(direct.rate, reference.generation.recipe.mean_rate);
  assert.equal(direct.timesys.toLowerCase(), 'tdb');
  return { datasetId: null, sha256: digest, ...(linux ? { decodedSha256: await sha(importSource) } : {}), ...direct };
}
async function importObservation() {
  const provenance = await missionProvenance();
  let imported;
  const observeResponse = async response => {
    if (new URL(response.url()).pathname !== '/api/data/' || response.request().method() !== 'GET') return;
    const payload = await response.json().catch(() => null);
    const item = Array.isArray(payload?.data) && payload.data.find(row => row.name === sourceName);
    if (item) imported = item;
  };
  page.on('response', observeResponse);
  try {
    try { await chooseNative(importSource, () => menu(['File', 'Open Data File...'])); }
    catch (error) {
      // The helper verifies foreground ownership before invoking the action.
      // An OS focus refusal leaves the native form available independently.
      const stderr = String(error.stderr ?? '');
      if (!/isolated Electron process could not become frontmost/i.test(stderr)) throw error;
      pickerBlocker = stderr.trim();
      checks.push({ label: 'actual OS picker blocked before menu action', status: 'blocked', value: pickerBlocker });
      console.error('BLOCKED native picker', pickerBlocker);
      record('independently measured M82 rate for manual model recipe', provenance);
      return provenance;
    }
    await field('Event list name for ' + basename(importSource)).fill(sourceName);
    await button('Load Event List').click();
    const item = await until(() => imported, item => Boolean(item?.dataset_id), 'actual imported M82 event catalogue', 180_000);
    assert.equal(item.n_events, 3518);
    provenance.datasetId = item.dataset_id;
    record('actual M82 input and independent conditioned rate', provenance);
    return provenance;
  } finally { page.off('response', observeResponse); }
}
async function configureGeneration() {
  await navigateSimulator(); await tab('Generate observation').click();
  const generation = reference.generation; const recipe = generation.recipe;
  for (const [label, value] of Object.entries({
    'Store observation as': generation.output_name, 'Duration (s)': recipe.duration,
    'Time bin (s)': recipe.dt, 'Mean rate (counts/s)': recipe.mean_rate,
    'Red-noise fractional rms': recipe.red_rms, 'Red-noise timescale (s)': recipe.red_timescale,
    'Oscillator fractional rms': recipe.qpo_rms, 'Oscillator centroid (Hz)': recipe.qpo_frequency,
    'Latent oscillator FWHM (Hz)': recipe.qpo_fwhm, 'PSD segment length (s)': recipe.segment_size,
    'Good-time intervals (s)': JSON.stringify(recipe.gti), 'Observation seed': generation.seed,
  })) await field(label).fill(String(value));
  await page.getByRole('checkbox', { name: 'Generate event list', exact: true }).setChecked(recipe.generate_events);
}
async function configureRecovery() {
  await navigateSimulator(); await tab('Injection recovery').click();
  await choose('Stored observation', reference.generation.output_name);
  const settings = reference.recovery;
  for (const [label, value] of Object.entries({
    'Store recovery as': settings.output_name, 'Calibration trials': settings.calibration_trials,
    'Held-out null trials': settings.null_trials, 'Trials per injection level': settings.injection_trials,
    'Injection rms levels': settings.injection_rms.join(', '), 'Tail probability alpha': settings.alpha,
    'Localization tolerance (Hz)': settings.localization_tolerance_hz, 'Recovery seed': settings.seed,
  })) await field(label).fill(String(value));
  if (!await field('Minimum fit frequency (Hz)').isVisible()) await button('Fit and search controls').click();
  for (const [label, value] of Object.entries({
    'Minimum fit frequency (Hz)': settings.min_freq, 'Maximum fit frequency (Hz)': settings.max_freq,
    'Maximum iterations': settings.max_iterations, 'Deterministic starts': settings.starts,
  })) await field(label).fill(String(value));
  const labels = {
    noise: 'Noise level', continuum_amplitude: 'Continuum amplitude', continuum_index: 'Continuum index',
    lorentzian_amplitude: 'Lorentzian peak height', lorentzian_frequency: 'Lorentzian centroid (Hz)', lorentzian_fwhm: 'Lorentzian FWHM (Hz)',
  };
  for (const [key, label] of Object.entries(labels)) {
    const parameter = settings.parameters[key];
    for (const [suffix, property] of [[' starting value', 'value'], [' lower bound', 'lower'], [' upper bound', 'upper']]) {
      await field(label + suffix).fill(String(parameter[property]));
    }
    await page.getByRole('checkbox', { name: 'Fix ' + label, exact: true }).setChecked(parameter.fixed);
  }
}
async function plot(name) {
  const graph = page.getByRole('img', { name, exact: true }).locator('.js-plotly-plot');
  return until(() => graph.evaluate(node => ({
    traces: node.data?.map(trace => ({ x: Array.from(trace.x ?? []), y: Array.from(trace.y ?? []) })),
    xTitle: node.layout?.xaxis?.title?.text,
    yTitle: node.layout?.yaxis?.title?.text,
    y2Title: node.layout?.yaxis2?.title?.text,
  })).catch(() => null), value => Boolean(value?.traces?.length), 'actual native Plotly graph ' + name);
}
async function verifyObservationPlot(result) {
  const lightcurve = await plot('Simulated light curve');
  assert.deepEqual(lightcurve.traces[0], { x: result.time, y: result.latent_rate });
  assert.deepEqual(lightcurve.traces[1], { x: result.time, y: result.counts.map((count, i) => result.observed_mask[i] ? count : null) });
  assert.deepEqual([lightcurve.xTitle, lightcurve.yTitle, lightcurve.y2Title], ['Time (s)', 'Intrinsic rate (counts/s)', 'Observed counts/bin']);
  const psd = await plot('Generated power spectrum');
  assert.deepEqual(psd.traces[0], { x: result.psd.data.freq, y: result.psd.data.power });
  assert.deepEqual([psd.xTitle, psd.yTitle], ['Frequency (Hz)', 'Power (leahy)']);
}
async function verifyRecoveryPlot(result) {
  const scores = await plot('Recovery likelihood statistics');
  const cohorts = [[0, -1], [1, -1], ...result.effective_injection_rms.map((_, i) => [2, i])];
  assert.equal(scores.traces.length, cohorts.length);
  for (const [i, [role, injection]] of cohorts.entries()) {
    assert.deepEqual(scores.traces[i].x, result.trials.lrt.filter((_, n) => result.trials.success[n] && result.trials.role[n] === role && result.trials.injection_index[n] === injection));
  }
  assert.deepEqual([scores.xTitle, scores.yTitle], ['Likelihood improvement', 'Displayed successful trials']);
  const fractions = await plot('Recovery fractions');
  assert.equal(fractions.yTitle, 'Conditional fraction');
  assert.deepEqual(fractions.traces[1].y, [result.metrics.heldout_null.estimate, ...result.metrics.injected.map(item => item.estimate)]);
  assert.deepEqual(fractions.traces[3].y, result.metrics.injected.map(item => item.localized_recovery.estimate));
}
async function exportProduct(product, destination, format, rows) {
  await menu(['File', 'Export...']);
  await tab('Export / conversion').waitFor();
  await choose('Loaded object', new RegExp(`^${product.name}(?: |$)`));
  await choose('Format', format);
  await chooseNative(destination, () => button('Choose destination').click(), true);
  const receipt = await responseAfter('/api/utilities/io/export', () => button('Export').click());
  assert.equal(receipt.data.verified, true);
  assert.equal(receipt.data.result_id, product.result_id);
  assert.equal(receipt.data.row_count, rows);
  assert.ok((await stat(destination)).size > 0);
}
async function readback(baseline, summary, reopened, related) {
  const report = JSON.parse(execFileSync(python, ['-B', join(root, 'e2e/check_simulator_exports.py'),
    '--baseline', baseline, '--summary', summary, '--export', 'ecsv=' + reopened,
    ...Object.entries(related).flatMap(([role, file]) => ['--related', `${role}=${file}`]),
  ], { encoding: 'utf8', timeout: 180_000 }));
  assert.equal(report.status, 'passed');
  return report;
}
function directPsd(spectrumPath = spectrumJSON) {
  return JSON.parse(execFileSync(python, ['-B', '-c', `
import json, sys, numpy as np, stingray
from astropy import units as u
from stingray import Lightcurve, AveragedPowerspectrum
sys.path.insert(0,sys.argv[1])
from check_simulator_exports import read_export
observation, metadata = read_export('json',sys.argv[2])
spectrum, spectrum_metadata = read_export('json',sys.argv[3])
record = metadata['simulated_observation']; recipe = record['recipe']['effective']
mask = np.array(observation['observed_mask'], dtype=bool)
curve = Lightcurve(np.asarray(observation['time'])[mask], np.asarray(observation['counts'])[mask],
    dt=recipe['dt'], gti=np.asarray(record['gti']), input_counts=True, err_dist='poisson')
reference = AveragedPowerspectrum.from_lightcurve(curve, segment_size=recipe['segment_size'], norm='leahy', silent=True)
assert reference.m == 3
errors = {}
for name, expected in [('freq',reference.freq),('power',reference.power),('power_err',reference.power_err)]:
    actual = np.asarray(spectrum[name]); np.testing.assert_allclose(actual, expected, rtol=1e-12, atol=1e-12)
    errors[name] = float(np.max(np.abs(actual-expected)))
assert u.Unit(spectrum['freq'].unit) == u.Hz
assert u.Unit(spectrum['power'].unit or '') == u.dimensionless_unscaled
assert u.Unit(spectrum['power_err'].unit or '') == u.dimensionless_unscaled
assert spectrum_metadata['result_identity']['result_id'] == record['native_outputs']['spectrum']['result_id']
print(json.dumps({'stingray':stingray.__version__, 'normalization':'leahy', 'segments':int(reference.m), 'bins':len(reference.freq), 'max_absolute_difference':errors}))
`, join(root, 'e2e'), observationJSON, spectrumPath], { encoding: 'utf8', timeout: 120_000 }));
}
function directSummary() {
  return JSON.parse(execFileSync(python, ['-B', '-c', `
import json, sys, numpy as np, stingray
from stingray import Lightcurve, AveragedPowerspectrum
sys.path.insert(0,sys.argv[1])
from check_simulator_exports import verify_threshold, verify_metric
with open(sys.argv[2]) as handle: observation = json.load(handle)
with open(sys.argv[3]) as handle: recovery = json.load(handle)
recipe = observation['recipe']['effective']; mask = np.array(observation['observed_mask'],dtype=bool)
time = np.asarray(observation['time']); counts = np.asarray(observation['counts']);
expected_mask = np.logical_or.reduce([(time>=start)&(time<stop) for start,stop in observation['gti']])
np.testing.assert_array_equal(mask,expected_mask)
curve = Lightcurve(time[mask],counts[mask],
    dt=recipe['dt'], gti=np.asarray(observation['gti']), input_counts=True, err_dist='poisson')
reference = AveragedPowerspectrum.from_lightcurve(curve, segment_size=recipe['segment_size'], norm='leahy', silent=True)
assert reference.m == observation['psd']['data']['m'] == 3
differences = {}
for name, expected in [('freq',reference.freq),('power',reference.power)]:
    actual = np.asarray(observation['psd']['data'][name]); np.testing.assert_allclose(actual, expected, rtol=1e-12, atol=1e-12)
    differences[name] = float(np.max(np.abs(actual-expected)))
trials = {name:np.asarray(values) for name,values in recovery['trials'].items()}
assert len(trials['index']) == recovery['display']['original_trials'] == 128
calibration = trials['role']==0
threshold = verify_threshold(recovery['threshold'], trials['lrt'][calibration], trials['success'][calibration], recovery['threshold']['alpha'])
assert threshold is not None
np.testing.assert_array_equal(trials['decision_valid'],trials['success'])
expected_detected = trials['success'] & (trials['lrt']>threshold)
np.testing.assert_array_equal(trials['detected'],expected_detected)
expected_localized = (trials['role']==2)&expected_detected&(np.abs(trials['fitted_centroid_offset_hz'])<=recovery['protocol']['localization_tolerance_hz'])
np.testing.assert_array_equal(trials['localized'],expected_localized)
settings=recovery['settings']['requested']
np.testing.assert_array_equal(recovery['axes']['freq'],reference.freq[(reference.freq>=settings['min_freq'])&(reference.freq<=settings['max_freq'])])
np.testing.assert_array_equal(recovery['axes']['time'],time)
np.testing.assert_array_equal(recovery['axes']['observed_mask'],mask)
heldout = trials['role']==1
verify_metric(recovery['metrics']['heldout_null'],trials['detected'][heldout],trials['decision_valid'][heldout])
for index,metric in enumerate(recovery['metrics']['injected']):
    cohort = (trials['role']==2)&(trials['injection_index']==index)
    verify_metric(metric,trials['detected'][cohort],trials['decision_valid'][cohort])
    verify_metric(metric['localized_recovery'],trials['localized'][cohort],trials['decision_valid'][cohort])
print(json.dumps({'stingray':stingray.__version__,'normalization':'leahy','segments':int(reference.m),'bins':len(reference.freq),
    'max_absolute_difference':differences,'recovery_rows':len(trials['index']),'threshold':threshold,'metrics_verified':True}))
`, join(root, 'e2e'), observationSummary, recoverySummary], { encoding: 'utf8', timeout: 120_000 }));
}

async function quitControl() {
  await launch('quit-control-profile');
  const mission = await missionProvenance();
  const mutationPosts = [];
  const operations = new Set(['/api/simulator/generate', '/api/simulator/recover', '/api/projects/save', '/api/utilities/io/export']);
  page.on('request', request => {
    const path = new URL(request.url()).pathname;
    if (request.method() === 'POST' && operations.has(path)) mutationPosts.push(path);
  });
  await configureGeneration();
  await field('Store observation as').fill('unsent_native_cox_draft');
  assert.equal(await field('Mean rate (counts/s)').inputValue(), String(mission.rate));
  assert.equal(await field('Store observation as').inputValue(), 'unsent_native_cox_draft');
  assert.equal(await button('Generate observation').isEnabled(), true);
  await page.screenshot({ path: join(output, 'unsent-measured-draft.png') });
  const { receipt, discardRequested } = await quit();
  assert.equal(discardRequested, true);
  assert.deepEqual(mutationPosts, []);
  assert.equal(await sha(source), mission.sha256);
  assert.equal((await readdir(output)).some(name => /\.(?:srproj|ecsv|fits)$/i.test(name)), false);
  assert.deepEqual(rendererErrors, []);
    await writeFile(join(output, 'result.json'), JSON.stringify({ status: 'quit-control-passed', checks, packageBinding,
    mission, draft: { outputName: 'unsent_native_cox_draft', recipe: reference.generation.recipe },
    mutationPosts, receipt,
  }, null, 2), { flag: 'wx' });
}

try {
  if (values['quit-control']) {
    await quitControl();
  } else {
    await launch('first-profile');
    const mission = await importObservation();
    await configureGeneration();
    const observation = await scientificWorker('/api/simulator/generate', () => button('Generate observation').click());
    await region('Simulated observation result').getByText('Result ID: ' + observation.result_id, { exact: true }).waitFor();
    assert.deepEqual(observation.settings.requested, { output_name: reference.generation.output_name, recipe: reference.generation.recipe, seed: reference.generation.seed });
    assert.equal(observation.provenance.versions.stingray, mission.stingray);
    await writeFile(observationSummary, JSON.stringify(observation), { flag: 'wx' });
    const observationDifferences = compareObservationCapture(observation, reference.observation, linux);
    record('native observation reference numerical comparison', observationDifferences);
    await verifyObservationPlot(observation);
    await page.screenshot({ path: join(output, 'native-observation.png') });
    record('actual measured-rate Cox worker and native plots', { resultId: observation.result_id, counts: observation.diagnostics.realized_observed_counts, psdId: observation.native_outputs.spectrum.result_id });
    await configureRecovery();
    const recovery = await scientificWorker('/api/simulator/recover', () => button('Run injection recovery').click());
    await region('Injection recovery result').getByText('Result ID: ' + recovery.result_id, { exact: true }).waitFor();
    const { background, ...requestedRecovery } = reference.recovery;
    assert.equal(background, true);
    assert.deepEqual(recovery.settings.requested, { ...requestedRecovery, observation_name: observation.name, expected_observation_id: observation.result_id });
    assert.equal(recovery.parent_observation.result_id, observation.result_id);
    await writeFile(recoverySummary, JSON.stringify(recovery), { flag: 'wx' });
    const recoveryDifferences = compareRecoveryCapture(recovery, reference.outcome, linux);
    record('native recovery reference numerical comparison', recoveryDifferences);
    await verifyRecoveryPlot(recovery);
    await page.screenshot({ path: join(output, 'native-recovery.png') });
    record('actual native disjoint recovery and plot arrays', { resultId: recovery.result_id, threshold: recovery.threshold.value, metrics: recovery.metrics });
    const context = {
      guides: ['https://docs.stingray.science/en/stable/notebooks/Simulator/Simulator%20Tutorial.html', 'https://docs.stingray.science/en/stable/notebooks/Powerspectrum/Powerspectrum_tutorial.html'],
      interpretation: 'The measured rate conditions the declared Cox generator; recovery fractions characterize the stated model and search protocol.',
      source: mission, generation: reference.generation, recovery: reference.recovery, packageBinding,
    };
    if (pickerBlocker) {
      // Continue the science in the genuine native form. Its user-entered
      // model rate is derived from the verified mission file directly. Native
      // file admission, export and project reopen remain explicitly pending.
      assert.equal(await sha(source), mission.sha256);
      const report = directSummary();
      record('direct Stingray powers and independent native cohort arithmetic', report);
      await quit();
      assert.deepEqual(rendererErrors, []);
      await writeFile(join(output, 'result.json'), JSON.stringify({ status: 'scientific-pass-picker-blocked', checks,
        ...context, picker_blocker: pickerBlocker, pending: ['native file chooser import', 'complete export and native Spectrum errors', 'protected project save and fresh-profile reopen'],
      }, null, 2), { flag: 'wx' });
      process.exitCode = 2;
    } else {
      await exportProduct(observation, observationJSON, 'JSON', 512);
      await exportProduct(observation, observationECSV, 'ECSV', 512);
      await exportProduct(observation.native_outputs.spectrum, spectrumJSON, 'JSON', 63);
      await exportProduct(recovery, recoveryJSON, 'JSON', 128);
      await navigateSimulator(); await tab('Injection recovery').click();
      const recoveryDraft = { name: 'unsent_next_recovery', seed: String(reference.recovery.seed + 1) };
      await field('Store recovery as').fill(recoveryDraft.name);
      await field('Recovery seed').fill(recoveryDraft.seed);
      await region('Injection recovery result').getByText('Result ID: ' + recovery.result_id, { exact: true }).waitFor();
      await responseAfter('/api/projects/save', () => chooseNative(project, () => menu(['File', 'Save']), true));
      assert.ok((await stat(project)).size > 0);
      await until(() => button('Save analysis project').isEnabled(), Boolean, 'actual project save completion');
      const digest = await sha(project);
      await writeFile(join(output, 'saved-project.json'), JSON.stringify({ sha256: digest, source: mission, recoveryDraft, packageBinding,
        observationId: observation.result_id, recoveryId: recovery.result_id, spectrumId: observation.native_outputs.spectrum.result_id }, null, 2), { flag: 'wx' });
      record('actual native project saved with separate unsubmitted recovery draft', { sha256: digest, recoveryDraft });
      await quit();
      await launch('fresh-profile');
      const scientificPosts = [];
      page.on('request', request => {
        if (request.method() === 'POST' && ['/api/simulator/generate', '/api/simulator/recover'].includes(new URL(request.url()).pathname)) scientificPosts.push(new URL(request.url()).pathname);
      });
      const reopened = await responseAfter('/api/projects/open', async () => chooseNative(await realpath(project), () => menu(['File', 'Open Project...'])));
      await navigateSimulator();
      for (const [label, result, name] of [['Generate observation', observation, 'Simulated observation result'], ['Injection recovery', recovery, 'Injection recovery result']]) {
        await tab(label).click();
        await region(name).getByText('Result ID: ' + result.result_id, { exact: true }).waitFor();
        await region(name).getByText(/Read-only/).waitFor();
        const archived = Object.values(reopened.data.renderer).find(item => item.result?.result_id === result.result_id);
        assert.deepEqual(archived.result, result);
        if (result === observation) await verifyObservationPlot(result);
      }
      await verifyRecoveryPlot(recovery);
      assert.equal(await field('Store recovery as').inputValue(), recoveryDraft.name);
      assert.equal(await field('Recovery seed').inputValue(), recoveryDraft.seed);
      record('actual native fresh reopen restores observation, recovery and unsent draft without recomputation', { observationId: observation.result_id, recoveryId: recovery.result_id, recoveryDraft });
      await exportProduct(observation, reopenedObservationECSV, 'ECSV', 512);
      await exportProduct(observation.native_outputs.spectrum, reopenedSpectrumJSON, 'JSON', 63);
      await exportProduct(recovery, recoveryECSV, 'ECSV', 128);
      assert.deepEqual(scientificPosts, []);
      assert.equal(await sha(project), digest);
      assert.equal(await sha(source), mission.sha256);
      if (linux) assert.equal(await sha(importSource), mission.decodedSha256);
      await quit();
      const observationReport = await readback(observationJSON, observationSummary, observationECSV, { spectrum: spectrumJSON });
      const reopenedObservationReport = await readback(observationJSON, observationSummary, reopenedObservationECSV, { spectrum: reopenedSpectrumJSON });
      const recoveryReport = await readback(recoveryJSON, recoverySummary, recoveryECSV, { observation: observationJSON });
      const spectrumReport = directPsd();
      const reopenedSpectrumReport = directPsd(reopenedSpectrumJSON);
      record('independent original and reopened scientific readback and matching direct Stingray errors', { observationReport, reopenedObservationReport, recoveryReport, spectrumReport, reopenedSpectrumReport });
      if (packaged) assert.deepEqual(packageBinding, { executable_sha256: await sha(executable), asar_sha256: await sha(appAsar), backend_sha256: await sha(frozenBackend) });
      assert.deepEqual(rendererErrors, []);
      await writeFile(join(output, 'result.json'), JSON.stringify({ status: 'passed', checks,
        ...context, project_sha256: digest, recoveryDraft, scientificPosts,
      }, null, 2), { flag: 'wx' });
    }
  }
} catch (error) {
  if (page && !page.isClosed()) await page.screenshot({ path: join(output, 'failure.png') }).catch(() => {});
  await writeFile(join(output, 'result.json'), JSON.stringify({ status: 'failed', checks, packageBinding, error: String(error), rendererErrors }, null, 2));
  throw error;
} finally {
  if (app) {
    try { ownedProcesses.push(...children()); } catch { /* The app can already have exited. */ }
    await app.evaluate(({ app }) => { app.exit(1); }).catch(() => {});
    terminateOwned();
  }
  await server?.close();
}
