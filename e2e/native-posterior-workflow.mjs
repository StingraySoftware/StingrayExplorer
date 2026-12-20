/**
 * Real packaged Bayesian PSD sampling, restoration and full-chain export acceptance.
 * Only the native file chooser's path selection is automated. The app receives
 * an empty PATH and unrelated cwd/profile; scientific workers and HTTP are real.
 */
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { mkdir, mkdtemp, readFile, readdir, realpath, writeFile } from 'node:fs/promises';
import { createRequire } from 'node:module';
import { dirname, isAbsolute, join, resolve } from 'node:path';
import { tmpdir } from 'node:os';
import { fileURLToPath } from 'node:url';
import { parseArgs } from 'node:util';
import { startProcessMetrics } from './process_metrics.mjs';
import { linux, windows, win32, nativePicker, loadMeasuredObservation, verifyNativeParent, proveWindowsModelingProcesses, sha256 } from './native-modeling-data.mjs';
import { checkGroupedPosteriorPlot } from './psd-components.mjs';
import { recordApplicationProcesses, watchApplicationExit, monitorFinalQuit, monitorQuitDialogs } from './native_evidence.mjs';

const { values } = parseArgs({ options: {
  app: { type: 'string' },
  python: { type: 'string' },
  'tools-dir': { type: 'string' },
  output: { type: 'string' },
  root: { type: 'string' },
  'disconnect-inspector-on-quit': { type: 'boolean', default: false },
  'app-manifest-sha256': { type: 'string' },
  'package-executable-sha256': { type: 'string' },
  'package-asar-sha256': { type: 'string' },
  'package-backend-sha256': { type: 'string' },
} });
assert.ok(values.app, 'Pass --app with the absolute packaged application path');
const root = values.root ? resolve(values.root) : resolve(dirname(fileURLToPath(import.meta.url)), '..');
assert.ok(linux || windows || process.platform === 'darwin', 'Packaged native desktop requires Linux, macOS or Windows');
if (windows) {
  assert.equal(process.arch, 'arm64', 'Windows qualification must run from native ARM64 Node');
  assert.ok(isAbsolute(values.app), 'Windows requires the absolute immutable packaged application path');
  assert.ok(values.output && isAbsolute(values.output), 'Windows requires a private absolute qualification output path');
}
const windowsPackage = windows ? await win32.win32Bundle(values.app) : null;
const bundle = windows ? windowsPackage.bundle : await realpath(resolve(values.app));
const binaryDirectory = join(bundle, 'Contents/MacOS');
const binaries = linux || windows ? [] : await readdir(binaryDirectory);
if (!linux && !windows) assert.equal(binaries.length, 1);
const executable = windows ? windowsPackage.executable : linux ? join(bundle, 'stingray-explorer') : join(binaryDirectory, binaries[0]);
const asar = windows ? windowsPackage.asar : join(bundle, linux ? 'resources/app.asar' : 'Contents/Resources/app.asar');
const binding = { asar_sha256: sha256(await readFile(asar)), executable_sha256: sha256(await readFile(executable)) };
if (windows) {
  assert.ok(values['app-manifest-sha256'], 'Windows requires the exact package manifest digest');
  binding.backend_sha256 = sha256(await readFile(windowsPackage.backend));
  binding.backend_receipt_sha256 = sha256(await readFile(join(dirname(windowsPackage.backend), 'build-receipt.json')));
  for (const [option, actual] of Object.entries({
    'package-executable-sha256': binding.executable_sha256,
    'package-asar-sha256': binding.asar_sha256,
    'package-backend-sha256': binding.backend_sha256,
  })) {
    assert.match(values[option] ?? '', /^[a-f0-9]{64}$/, `Windows requires the exact --${option}`);
    assert.equal(values[option], actual, `The selected native package disagrees with --${option}`);
  }
}
if (values['app-manifest-sha256']) {
  assert.match(values['app-manifest-sha256'], /^[a-f0-9]{64}$/);
  binding.manifest_sha256 = values['app-manifest-sha256'];
}
if (windows) assert.ok(values['tools-dir'] && isAbsolute(values['tools-dir']), 'Windows requires the explicit pinned Playwright tools directory');
const requireProject = createRequire(join(root, 'package.json'));
const requireTools = values['tools-dir']
  ? createRequire(join(resolve(values['tools-dir']), 'package.json')) : requireProject;
const { _electron: electron } = requireTools('playwright');
const outputCandidate = values.output ? resolve(values.output) : await mkdtemp(join(tmpdir(), 'stingray-posterior-workflow-'));
await mkdir(outputCandidate, { recursive: true });
const output = await realpath(outputCandidate);
const workingDirectory = join(output, 'isolated-working-directory');
const emptyToolPath = join(output, 'empty-tool-path');
const profile = join(output, 'chromium-profile');
const isolatedTemporaryDirectory = join(output, 'isolated-tmp');
await Promise.all([workingDirectory, emptyToolPath, isolatedTemporaryDirectory].map((path) => mkdir(path)));
if (windows) assert.ok(values.python && isAbsolute(values.python), 'Windows requires the explicit absolute locked Python executable');
const hostPython = values.python ? resolve(values.python) : join(root, '.pixi/envs/default/bin/python');
const windowsEnvironment = windows ? await win32.win32Isolation(hostPython, output) : null;
if (windows) assert.ok(!Object.keys(windowsEnvironment).some(key => key.toUpperCase() === 'PATH'), 'Windows isolation must not supply a tool search path');
const windowsPickerSources = windows ? Object.fromEntries(await Promise.all(
  ['native-win32-picker.mjs', 'native-win32-picker.py'].map(async name =>
    [name, sha256(await readFile(join(dirname(fileURLToPath(import.meta.url)), name)))])
)) : null;
let fixtureSummary;
const project = join(output, 'posterior-workspace.srproj');
const projectCopy = join(output, 'posterior-workspace-copy.srproj');
const expectedSummaryPath = join(output, 'expected-posterior-summary.json');
const baselineExport = join(output, 'posterior-baseline.json');
const exports = {
  ecsv: join(output, 'posterior-samples.ecsv'),
  json: join(output, 'posterior-samples.json'),
  fits: join(output, 'posterior-samples.fits'),
};
const checks = [];
const timings = {};
const rendererErrors = [];
const jobStates = new Map();
let submittedFits = 0;
let submittedSamples = 0;
let electronApp;
let applicationProcess;
let windowsApplicationIdentity = null;
let windowsApplicationExitWatcher = null;
let windowsApplicationExit = null;
let lifecycle;
let quitRequested = false;
let page;
let metrics;
let memoryReport;
let successfulQuit = false;
let ownedChildren = [];
const windowsNativeProcesses = [];
const windowsNativePickers = [];

function record(name, details = {}) {
  checks.push({ name, status: 'passed', ...details });
  console.log(`PASS ${name}`);
}

async function poll(operation, predicate, description, timeout = 120_000) {
  const deadline = Date.now() + timeout;
  do {
    const value = await operation();
    if (predicate(value)) return value;
    await new Promise((resolvePromise) => setTimeout(resolvePromise, 100));
  } while (Date.now() < deadline);
  throw new Error(`Timed out waiting for ${description}`);
}

async function timed(label, operation) {
  const start = performance.now();
  metrics?.mark(`${label}:start`);
  try { return await operation(); }
  finally {
    timings[label] = Math.round((performance.now() - start) * 100) / 100;
    metrics?.mark(`${label}:end`);
  }
}

async function clickMenu(labels) {
  await electronApp.evaluate(({ Menu }, path) => {
    let items = Menu.getApplicationMenu()?.items ?? [];
    let selected;
    for (const label of path) {
      selected = items.find((item) => item.label.replaceAll('&', '') === label);
      if (!selected) throw new Error(`Missing native menu item: ${label}`);
      items = selected.submenu?.items ?? [];
    }
    if (!selected?.enabled) throw new Error('Native menu item is disabled');
    selected.click();
  }, labels);
}

async function choose(label, option) {
  await page.getByRole('combobox', { name: label, exact: true }).click();
  await page.getByRole('option', { name: option }).click();
}

async function navigate(path, heading) {
  await page.evaluate((route) => { location.hash = route; }, path);
  await page.getByRole('heading', { name: heading, exact: true }).waitFor();
}

async function picker(path, action, save = false) {
  const receipt = await nativePicker(windows ? windowsApplicationIdentity.pid : applicationProcess.pid, path, action, save, hostPython);
  if (windows) {
    const rootProof = windowsNativeProcesses.find(item => item.role === 'application');
    assert.ok(rootProof && receipt.pid === rootProof.pid && receipt.created === rootProof.created && receipt.owner_hwnd && receipt.closed,
      'Native picker receipt must refer to the independently observed packaged root');
    windowsNativePickers.push(receipt);
  }
  return receipt;
}

async function responseAfter(endpoint, action) {
  const pending = page.waitForResponse((response) =>
    new URL(response.url()).pathname === endpoint && response.request().method() === 'POST')
    .then((response) => ({ response }), (error) => ({ error }));
  await action();
  const outcome = await pending;
  if (outcome.error) throw outcome.error;
  const payload = await outcome.response.json();
  assert.equal(outcome.response.status(), 200, endpoint);
  assert.equal(payload.success, true, `${endpoint}: ${payload.message}`);
  return payload;
}

async function backendStatus() {
  return page.evaluate(() => window.electronAPI.getBackendStatus());
}

async function projectFinished() {
  await poll(() => page.getByRole('button', { name: 'Save analysis project', exact: true }).isEnabled(), Boolean, 'project operation completion');
}

function jobRecord(id) {
  const item = jobStates.get(id);
  if (item?.job?.status === 'failed') throw new Error(`Scientific worker failed: ${item.job.error_message ?? item.job.progress_message}`);
  return item;
}

function samePath(actual, expected) {
  return windows ? win32.sameWin32Path(actual, expected) : actual === expected;
}

function hasActualWorker(children) {
  return children.some(child => child.frozen_worker && (!windows || !windowsNativeProcesses.some(item => item.pid === child.pid && item.created === child.created)));
}

async function recordWindowsMachines(children) {
  if (!windows) return;
  const alreadyProven = new Set(windowsNativeProcesses.map(item => `${item.pid}:${item.created}`));
  const unseen = children.filter(child => !alreadyProven.has(`${child.pid}:${child.created}`));
  const relevant = unseen.filter(child => child.frozen_worker || samePath(child.executable, windowsPackage.backend));
  if (!relevant.length) return;
  windowsNativeProcesses.push(...await proveWindowsModelingProcesses(hostPython, windowsPackage, relevant));
}

async function processChildren(pid = windowsApplicationIdentity?.pid ?? applicationProcess.pid) {
  return JSON.parse(execFileSync(hostPython, ['-c',
    'import json,psutil,sys\nitems=[]\nfor p in psutil.Process(int(sys.argv[1])).children(recursive=True):\n try:\n  args=p.cmdline(); items.append({"pid":p.pid,"created":p.create_time(),"executable":p.exe(),"frozen_worker":"--multiprocessing-fork" in args})\n except (psutil.NoSuchProcess,psutil.AccessDenied): pass\nprint(json.dumps(items))',
    String(pid)], { encoding: 'utf8' }));
}

async function liveChildren(children) {
  return JSON.parse(execFileSync(hostPython, ['-c',
    'import json,psutil,sys\nremaining=[]\nfor item in json.loads(sys.argv[1]):\n try:\n  p=psutil.Process(item["pid"])\n  if p.create_time()==item["created"] and p.is_running() and p.status()!=psutil.STATUS_ZOMBIE: remaining.append(item["pid"])\n except psutil.NoSuchProcess: pass\nprint(json.dumps(remaining))', JSON.stringify(children)], { encoding: 'utf8' }));
}

async function setParameter(label, value, lower, upper, fixed = false) {
  await page.getByLabel(`${label} starting value`, { exact: true }).fill(String(value));
  await page.getByLabel(`${label} lower bound`, { exact: true }).fill(String(lower));
  await page.getByLabel(`${label} upper bound`, { exact: true }).fill(String(upper));
  await page.getByLabel(`Fix ${label}`, { exact: true }).setChecked(fixed);
}

async function fit(name) {
  await page.getByLabel('Store fit as', { exact: true }).fill(name);
  const started = await responseAfter('/api/modeling/fit', () => page.getByRole('button', { name: 'Fit PSD', exact: true }).click());
  assert.ok(started.data.job_id, 'The native fit must use a real background worker');
  const worker = await poll(async () => { jobRecord(started.data.job_id); return processChildren(); },
    hasActualWorker, 'frozen fitting worker');
  assert.ok(worker.filter((child) => child.frozen_worker).every((child) => windows ? samePath(child.executable, windowsPackage.backend) : child.executable.startsWith(bundle)));
  await recordWindowsMachines(worker);
  ownedChildren.push(...worker);
  const completed = await poll(() => jobRecord(started.data.job_id), (item) => Boolean(item?.result), 'frozen fit result', 240_000);
  assert.equal(completed.result.success, true);
  const result = completed.result.data;
  await page.getByRole('region', { name: 'PSD fit result', exact: true }).getByText(`Result ID: ${result.result_id}`, { exact: true }).waitFor();
  return result;
}


async function configureSampling(name, { warmup = 500, steps = 5000, seed = 2026111305, predictive = 256 } = {}) {
  await page.getByLabel('Store posterior as', { exact: true }).fill(name);
  await page.getByLabel('Walkers', { exact: true }).fill('16');
  await page.getByLabel('Warmup steps', { exact: true }).fill(String(warmup));
  await page.getByLabel('Retained steps', { exact: true }).fill(String(steps));
  await page.getByLabel('Random seed', { exact: true }).fill(String(seed));
  await page.getByLabel('Predictive draws', { exact: true }).fill(String(predictive));
}

async function sample(name, settings) {
  await configureSampling(name, settings);
  const started = await responseAfter('/api/modeling/sample', () => page.getByRole('button', { name: 'Sample posterior', exact: true }).click());
  assert.ok(started.data.job_id, 'Native sampling must use a real background worker');
  const workers = await poll(async () => { jobRecord(started.data.job_id); return processChildren(); },
    hasActualWorker, 'frozen posterior worker');
  assert.ok(workers.filter((child) => child.frozen_worker).every((child) => windows ? samePath(child.executable, windowsPackage.backend) : child.executable.startsWith(bundle)));
  await recordWindowsMachines(workers);
  ownedChildren.push(...workers);
  const completed = await poll(() => jobRecord(started.data.job_id), (item) => Boolean(item?.result), 'frozen posterior result', 600_000);
  assert.equal(completed.result.success, true);
  const result = completed.result.data;
  await page.getByRole('region', { name: 'PSD posterior result', exact: true }).getByText(`Result ID: ${result.result_id}`, { exact: true }).waitFor();
  return result;
}

async function verifyPosteriorPlots(page, posterior) {
  await checkGroupedPosteriorPlot(page, posterior);
  const traces = page.getByRole('img', { name: 'Posterior traces', exact: true }).locator('.js-plotly-plot');
  const marginals = page.getByRole('img', { name: 'Posterior marginals', exact: true }).locator('.js-plotly-plot');
  for (const plot of [traces, marginals]) await plot.locator('.xtitle').waitFor();
  const drawn = await traces.evaluate(graph => graph.data.map(trace => ({ name: trace.name, x: Array.from(trace.x), y: Array.from(trace.y) })));
  assert.deepEqual(drawn.map(trace => trace.name), posterior.traces.walker_indices.map(index => `Walker ${index}`));
  for (let index = 0; index < drawn.length; index++) {
    assert.deepEqual(drawn[index].x, posterior.traces.steps);
    assert.deepEqual(drawn[index].y, posterior.traces.values.map(step => step[index][0]));
  }
  const marginal = await marginals.evaluate(graph => Array.from(graph.data[0].x));
  assert.deepEqual(marginal, posterior.posterior_samples.map(row => row[0]));
}

async function exportSamples(format, destination, posterior) {
  await clickMenu(['File', 'Export...']);
  await page.getByRole('tab', { name: 'Export / conversion', exact: true }).waitFor();
  await page.getByRole('combobox', { name: 'Loaded object', exact: true }).click();
  assert.equal(await page.getByRole('option', { name: /^native_cancelled_posterior / }).count(), 0);
  await page.getByRole('option', { name: new RegExp(`^${posterior.name} `) }).click();
  await choose('Format', format.toUpperCase());
  const chooser = page.getByRole('button', { name: 'Choose destination', exact: true });
  await poll(() => chooser.isEnabled(), Boolean, 'enabled native destination');
  await picker(destination, () => chooser.click({ timeout: 10_000 }), true);
  const result = await responseAfter('/api/utilities/io/export', () => page.getByRole('button', { name: 'Export', exact: true }).click());
  assert.equal(result.data.result_id, posterior.result_id);
  assert.equal(result.data.verified, true);
  return result;
}

try {
  const launchStartedAt = performance.now();
  electronApp = await electron.launch({
    executablePath: executable, cwd: workingDirectory,
    args: [`--user-data-dir=${profile}`, ...(linux ? ['--ozone-platform=x11'] : [])],
    ...(linux ? { chromiumSandbox: true } : {}),
    env: { PATH: emptyToolPath, TMPDIR: isolatedTemporaryDirectory, LANG: 'en_US.UTF-8', NODE_ENV: 'development', ELECTRON_RENDERER_URL: 'http://127.0.0.1:1/must-not-be-used',
      ...(windows ? windowsEnvironment : {}),
      ...(linux ? { DISPLAY: process.env.DISPLAY, XAUTHORITY: process.env.XAUTHORITY,
        DBUS_SESSION_BUS_ADDRESS: process.env.DBUS_SESSION_BUS_ADDRESS, XDG_RUNTIME_DIR: process.env.XDG_RUNTIME_DIR,
        XDG_CONFIG_HOME: join(output, 'isolated-config'), XDG_CACHE_HOME: join(output, 'isolated-cache'),
        XDG_DATA_HOME: join(output, 'isolated-data') } : {}) },
    timeout: 180_000,
  });
  applicationProcess = electronApp.process();
  const exitReceipt = watchApplicationExit(applicationProcess, output);
  lifecycle = await monitorFinalQuit(electronApp, output, values['disconnect-inspector-on-quit']);
  if (windows) {
    // Playwright may return a cmd.exe launcher rather than the live Electron
    // browser process. Independently prove the actual app and its ancestry.
    windowsApplicationIdentity = await win32.resolveWin32ApplicationIdentity(
      electronApp, applicationProcess.pid, hostPython, executable,
    );
    const { launcher, ancestry, ...application } = windowsApplicationIdentity;
    assert.equal(launcher.pid, applicationProcess.pid);
    windowsNativeProcesses.push({ ...application, role: 'application' });
    // The launcher retains its own exit receipt. Include the real Electron
    // and any intervening owned ancestors in the wrapper cleanup inventory.
    if (application.pid !== launcher.pid) {
      ownedChildren.push(...ancestry.filter(item => item.pid !== launcher.pid), application);
    }
    windowsApplicationExitWatcher = await win32.watchWin32ApplicationExit(windowsApplicationIdentity, hostPython, output);
  }
  metrics = await startProcessMetrics({ pid: windows ? windowsApplicationIdentity.pid : applicationProcess.pid, python: hostPython, intervalMs: 100 });
  page = await electronApp.firstWindow();
  page.setDefaultTimeout(60_000);
  const finishQuitDialogs = monitorQuitDialogs(page, lifecycle.markers, () => quitRequested);
  page.on('pageerror', (error) => rendererErrors.push(String(error)));
  page.on('response', async (response) => {
    const path = new URL(response.url()).pathname;
    if (path === '/api/modeling/fit' && response.request().method() === 'POST') submittedFits += 1;
    if (path === '/api/modeling/sample' && response.request().method() === 'POST') submittedSamples += 1;
    const match = path.match(/^\/api\/jobs\/([^/]+)(?:\/(partials|result))?$/);
    if (!match || response.request().method() !== 'GET') return;
    try {
      const payload = await response.json();
      if (!payload.success || !payload.data) return;
      const item = jobStates.get(match[1]) ?? {};
      if (match[2] === 'result') item.result = payload;
      else if (match[2] === 'partials') item.partials = payload.data;
      else item.job = payload.data;
      jobStates.set(match[1], item);
    } catch { /* Cancelled network bodies cannot publish accepted fit records. */ }
  });
  const ready = await poll(backendStatus, (status) => status.phase === 'ready', 'packaged backend readiness', 240_000);
  timings.launch_to_authenticated_ready_ms = Math.round((performance.now() - launchStartedAt) * 100) / 100;
  const shell = await electronApp.evaluate(({ app }) => ({
    isPackaged: app.isPackaged, appPath: app.getAppPath(), cwd: process.cwd(), architecture: process.arch,
    userData: app.getPath('userData'), sessionData: app.getPath('sessionData'), executable: process.execPath,
  }));
  assert.equal(shell.isPackaged, true);
  assert.ok(samePath(shell.appPath, asar), 'Packaged ASAR identity mismatch');
  assert.ok(samePath(shell.executable, executable), 'Packaged executable identity mismatch');
  if (linux) assert.equal(await electronApp.evaluate(({ app }) => app.commandLine.hasSwitch('no-sandbox')), false);
  assert.equal(shell.architecture, process.arch);
  if (windows) assert.equal(shell.architecture, 'arm64', 'Windows native qualification requires ARM64 Electron and Node');
  assert.ok(samePath(shell.cwd, workingDirectory), 'Packaged working directory isolation mismatch');
  assert.ok(samePath(shell.userData, profile), 'Packaged user-data isolation mismatch');
  assert.ok(samePath(shell.sessionData, profile), 'Packaged session-data isolation mismatch');
  assert.ok(page.url().startsWith('file://'));
  assert.equal(await page.evaluate(() => window.electronAPI.isDev()), false);
  const startupChildren = await processChildren();
  ownedChildren.push(...startupChildren);
  assert.ok(startupChildren.some((child) => windows ? samePath(child.executable, windowsPackage.backend) : child.executable.startsWith(bundle) && child.executable.endsWith('/stingray-backend')));
  await recordWindowsMachines(startupChildren);
  if (windows) assert.ok(windowsNativeProcesses.some(item => item.role === 'backend'), 'Missing native packaged backend machine proof');
  record('self-contained posterior beta starts with production assets and an empty tool PATH', { shell });

  fixtureSummary = await timed('native_import_ms', () => loadMeasuredObservation({
    page, navigate, clickMenu, picker, root, output, name: 'posterior_observation',
  }));
  record('native import reads the actual RXTE M82 PCA GoodXenon observation through file grants', fixtureSummary);

  await navigate('/quicklook/avg-power-spectrum', 'Averaged Power Spectrum');
  await choose('Event list', /posterior_observation/);
  await page.getByLabel('Time bin dt (s)', { exact: true }).fill('0.0078125');
  await page.getByLabel('Segment size (s)', { exact: true }).fill('8');
  await choose('Normalization', 'leahy');
  await page.getByLabel('Store as (optional)', { exact: true }).fill('posterior_psd');
  const spectrum = await responseAfter('/api/spectrum/averaged-power-spectrum', () => page.getByRole('button', { name: 'Compute', exact: true }).click());
  assert.ok(spectrum.data.result_id);
  assert.equal(spectrum.data.inputs[0].dataset_id, fixtureSummary.eventId);
  assert.equal(spectrum.data.n_averaged, 12);
  assert.equal(spectrum.data.freq.length, 511);
  record('packaged science creates an original averaged PSD with retained binning warnings', { parent_result_id: spectrum.data.result_id });


  await navigate('/modeling/mle', 'Maximum Likelihood Fitting');
  await choose('Stored power spectrum', /^posterior_psd /);
  await choose('Model preset', 'Constant noise');
  await page.getByLabel('Minimum frequency (Hz)', { exact: true }).fill('20');
  await page.getByLabel('Maximum frequency (Hz)', { exact: true }).fill('21');
  await page.getByLabel('Optimizer starts', { exact: true }).fill('1');
  await page.getByLabel('Maximum iterations', { exact: true }).fill('1000');
  await setParameter('Noise level', 1.5, 0.001, 100);
  const constantFit = await timed('constant_fit_ms', () => fit('native_constant_fit'));
  const expectedMean = constantFit.power.reduce((sum, value) => sum + value, 0) / constantFit.power.length;
  const noise = constantFit.parameters.find((row) => row.name === 'noise');
  assert.ok(Math.abs(noise.value - expectedMean) <= 1e-6 * Math.max(1, expectedMean));
  assert.equal(constantFit.parent.result_id, spectrum.data.result_id);
  await writeFile(join(output, 'expected-source-fit.json'), JSON.stringify(constantFit));
  const measuredReference = await verifyNativeParent({ python: hostPython, root, output, spectrum: spectrum.data, fit: constantFit, family: 'posterior' });
  assert.equal(measuredReference.status, 'passed');
  record('actual frozen maximum-likelihood fit supplies an immutable posterior parent', { result_id: constantFit.result_id, source_result_id: spectrum.data.result_id, fitted_noise: noise.value, ...measuredReference });

  await navigate('/modeling/mcmc', 'MCMC Fitting');
  await choose('Stored fit', /^native_constant_fit /);
  await page.getByRole('button', { name: 'Use fit bounds as uniform priors', exact: true }).click();
  await choose('Noise level prior', 'Log-uniform');
  await page.getByLabel('Noise level lower prior bound', { exact: true }).fill('0.5');
  await page.getByLabel('Noise level upper prior bound', { exact: true }).fill('5');
  const qualified = await timed('qualified_sampling_ms', () => sample('native_qualified_posterior', { warmup: 20, steps: 20, predictive: 32, seed: 2026111301 }));
  assert.equal(qualified.diagnostics.status, 'insufficient');
  assert.equal(qualified.diagnostics.reliable, false);
  const region = page.getByRole('region', { name: 'PSD posterior result', exact: true });
  await region.getByText('Qualified sampling result', { exact: true }).waitFor();
  record('a completed short chain is visibly qualified rather than presented as reliable inference', { result_id: qualified.result_id });

  const posterior = await timed('posterior_sampling_ms', () => sample('native_constant_posterior'));
  assert.deepEqual(posterior.priors, { noise: { kind: 'log_uniform', lower: 0.5, upper: 5 } });
  assert.deepEqual(posterior.settings.requested, {
    fit_name: constantFit.name, expected_fit_id: constantFit.result_id,
    output_name: 'native_constant_posterior', priors: posterior.priors,
    walkers: 16, warmup_steps: 500, sample_steps: 5000,
    seed: 2026111305, predictive_draws: 256,
  });
  assert.equal(posterior.display.original_draws, 80000);
  assert.equal(posterior.display.full_chain_diagnostics_verified, true);
  assert.equal(posterior.diagnostics.status, 'adequate');
  assert.equal(posterior.diagnostics.reliable, true);
  await region.getByText('Adequate sampling diagnostics', { exact: true }).waitFor();
  await region.getByText(`Parent fit ID: ${constantFit.result_id}`, { exact: true }).waitFor();
  await region.getByText(`Source spectrum ID: ${spectrum.data.result_id}`, { exact: true }).waitFor();
  await page.getByRole('img', { name: 'Posterior traces', exact: true }).waitFor();
  await page.getByRole('img', { name: 'Posterior marginals', exact: true }).waitFor();
  await page.getByRole('img', { name: 'Posterior predictive spectrum', exact: true }).waitFor();
  await verifyPosteriorPlots(page, posterior);
  await writeFile(expectedSummaryPath, JSON.stringify(posterior));
  const originalViewport = await page.evaluate(() => ({ width: innerWidth, height: innerHeight }));
  await page.setViewportSize({ width: 1660, height: 1600 });
  await page.getByRole('heading', { name: 'MCMC Fitting', exact: true }).scrollIntoViewIfNeeded();
  await page.screenshot({ path: join(output, 'completed-psd-posterior.png'), fullPage: true });
  await page.setViewportSize(originalViewport);
  record('frozen MCMC renders posterior traces, marginals, predictive bands and qualified diagnostics', { result_id: posterior.result_id, parent_fit_id: constantFit.result_id, source_result_id: spectrum.data.result_id });

  await timed('baseline_json_export_ms', () => exportSamples('json', baselineExport, posterior));
  record('full-chain JSON export establishes a pre-save independent round-trip reference');
  await navigate('/modeling/mcmc', 'MCMC Fitting');
  await region.getByText(`Result ID: ${posterior.result_id}`, { exact: true }).waitFor();
  await configureSampling('native_cancelled_posterior', { warmup: 1000, steps: 10000, seed: 2026111309 });
  const cancelled = await responseAfter('/api/modeling/sample', () => page.getByRole('button', { name: 'Sample posterior', exact: true }).click());
  const cancellable = await poll(async () => { jobRecord(cancelled.data.job_id); return processChildren(); },
    hasActualWorker, 'cancellable frozen posterior worker');
  await recordWindowsMachines(cancellable);
  ownedChildren.push(...cancellable);
  await timed('posterior_cancellation_ms', async () => {
    await page.getByRole('button', { name: 'Cancel sampling', exact: true }).click();
    await poll(() => jobStates.get(cancelled.data.job_id)?.job?.status, (status) => status === 'cancelled', 'cancelled posterior receipt');
    await poll(() => liveChildren(cancellable.filter((child) => child.frozen_worker)), (remaining) => remaining.length === 0, 'cancelled posterior worker gone');
  });
  await region.getByText(`Result ID: ${posterior.result_id}`, { exact: true }).waitFor();
  record('cancelling a real frozen sampler stops the worker and preserves the prior posterior');

  await navigate('/quicklook/light-curve', 'Light Curve');
  await navigate('/modeling/mle', 'Maximum Likelihood Fitting');
  await page.getByRole('region', { name: 'PSD fit result', exact: true }).getByText(`Result ID: ${constantFit.result_id}`, { exact: true }).waitFor();
  await navigate('/modeling/mcmc', 'MCMC Fitting');
  await region.getByText(`Result ID: ${posterior.result_id}`, { exact: true }).waitFor();
  await page.getByLabel('Noise level upper prior bound', { exact: true }).fill('6');
  await page.getByLabel('Store posterior as', { exact: true }).fill('unsent_next_posterior');
  record('fit and posterior identities survive navigation while a different prior draft remains separate');

  await timed('project_save_ms', async () => {
    await responseAfter('/api/projects/save', () => picker(project, () => clickMenu(['File', 'Save']), true));
    await projectFinished();
  });
  const digest = createHash('sha256').update(await readFile(project)).digest('hex');
  await responseAfter('/api/projects/save', () => picker(projectCopy, () => clickMenu(['File', 'Save As...']), true));
  await projectFinished();
  assert.equal(createHash('sha256').update(await readFile(project)).digest('hex'), digest);
  record('native Save and Save As retain posterior products without overwriting the first snapshot');

  const guard = page.getByRole('dialog', { name: 'Unsaved analysis work', exact: true });
  await timed('clean_restart_ms', async () => {
    await page.getByRole('button', { name: 'Restart Python backend', exact: true }).click();
    await poll(async () => {
      if (await guard.isVisible()) throw new Error(`A saved posterior unexpectedly needs approval: ${(await guard.innerText()).slice(0, 1000)}`);
      return backendStatus();
    }, (status) => status.phase === 'ready' && status.generation > ready.generation, 'clean posterior restart', 240_000);
  });
  await projectFinished();
  if (windows) {
    const knownBackends = new Set(windowsNativeProcesses.filter(item => item.role === 'backend').map(item => `${item.pid}:${item.created}`));
    const restartedChildren = await processChildren();
    await recordWindowsMachines(restartedChildren);
    ownedChildren.push(...restartedChildren);
    assert.ok(windowsNativeProcesses.some(item => item.role === 'backend' && !knownBackends.has(`${item.pid}:${item.created}`)),
      'The clean backend restart must create a distinct native ARM64 frozen process');
  }
  const samplesBeforeOpen = submittedSamples;
  const fitsBeforeOpen = submittedFits;
  const reopened = await timed('project_reopen_ms', () => responseAfter('/api/projects/open', () => picker(projectCopy, () => clickMenu(['File', 'Open Project...']))));
  await page.getByRole('heading', { name: 'MCMC Fitting', exact: true }).waitFor();
  await projectFinished();
  await region.getByText(`Result ID: ${posterior.result_id}`, { exact: true }).waitFor();
  await region.getByText(/Read-only posterior snapshot/).waitFor();
  assert.equal(await page.getByLabel('Noise level upper prior bound', { exact: true }).inputValue(), '6');
  assert.equal(await page.getByLabel('Store posterior as', { exact: true }).inputValue(), 'unsent_next_posterior');
  assert.equal(await page.getByLabel('Warmup steps', { exact: true }).inputValue(), '1000');
  assert.equal(await page.getByLabel('Retained steps', { exact: true }).inputValue(), '10000');
  assert.equal(await page.getByLabel('Random seed', { exact: true }).inputValue(), '2026111309');
  const restored = Object.values(reopened.data.renderer).find((record) => record.result?.result_id === posterior.result_id);
  assert.ok(restored, 'The bounded posterior view must exist in the saved renderer records');
  assert.deepEqual(restored.result, posterior);
  await verifyPosteriorPlots(page, posterior);
  assert.equal(submittedSamples, samplesBeforeOpen, 'Opening a saved posterior must not sample again');
  assert.equal(submittedFits, fitsBeforeOpen, 'Opening a saved posterior must not refit its source');
  await page.setViewportSize({ width: 1660, height: 1600 });
  await page.getByRole('heading', { name: 'MCMC Fitting', exact: true }).scrollIntoViewIfNeeded();
  await page.getByRole('img', { name: 'Posterior traces', exact: true }).locator('.js-plotly-plot').waitFor();
  await page.screenshot({ path: join(output, 'reopened-psd-posterior.png'), fullPage: true });
  await page.setViewportSize(originalViewport);
  record('clean restart and read-only reopen preserve exact posterior views, source IDs and a separate unsent prior draft without recalculation');

  for (const [format, destination] of Object.entries(exports)) {
    await timed(`${format}_export_ms`, () => exportSamples(format, destination, posterior));
  }
  const readback = JSON.parse(execFileSync(hostPython,
    [join(root, 'e2e/check_posterior_exports.py'), '--baseline', baselineExport, '--fit', join(output, 'expected-source-fit.json'), '--summary', expectedSummaryPath,
      ...Object.entries(exports).flatMap(([format, path]) => ['--export', `${format}=${path}`])], { encoding: 'utf8' }));
  assert.equal(readback.status, 'passed');
  record('reopened ECSV, JSON and FITS exports preserve full chains and metadata with independent posterior and Gamma-density checks', readback);

  const finalChildren = await processChildren();
  await recordWindowsMachines(finalChildren);
  ownedChildren.push(...finalChildren);
  if (windows) {
    if (windowsApplicationIdentity.pid !== applicationProcess.pid) {
      ownedChildren.push(...await processChildren(applicationProcess.pid));
    }
    assert.ok(windowsNativeProcesses.filter(item => item.role === 'backend').length >= 2, 'Missing initial/restarted native backend proof');
    assert.ok(windowsNativeProcesses.some(item => item.role === 'worker'), 'Missing actual native scientific worker proof');
  }
  await navigate('/modeling/mcmc', 'MCMC Fitting');
  await page.getByLabel('Store posterior as', { exact: true }).fill('unsaved_final_posterior_draft');
  await timed('protected_quit_ms', async () => {
    quitRequested = true;
    const request = electronApp.evaluate(({ app }) => { app.quit(); }).catch(error => {
      if (applicationProcess.exitCode !== 0) throw error;
    });
    await guard.getByRole('button', { name: 'Discard changes and continue', exact: true }).click();
    await request;
    const exit = await poll(async () => ({ code: applicationProcess.exitCode, signal: applicationProcess.signalCode }),
      (status) => status.code !== null || status.signal !== null, 'graceful posterior app quit');
    assert.equal(exit.code, 0);
    assert.equal(exit.signal, null);
    if (windows) {
      windowsApplicationExit = await windowsApplicationExitWatcher.wait();
      assert.equal(windowsApplicationExit.pid, windowsApplicationIdentity.pid);
      assert.equal(windowsApplicationExit.created, windowsApplicationIdentity.created);
      assert.ok(samePath(windowsApplicationExit.executable, windowsApplicationIdentity.executable));
      assert.equal(windowsApplicationExit.process_machine, windowsApplicationIdentity.process_machine);
      assert.equal(windowsApplicationExit.native_machine, windowsApplicationIdentity.native_machine);
      assert.equal(windowsApplicationExit.code, 0);
      assert.equal(windowsApplicationExit.signal, null);
    }
    await poll(() => liveChildren(ownedChildren), (remaining) => remaining.length === 0, 'all captured posterior children gone', 20_000);
  });
  successfulQuit = true;
  if (windows) {
    assert.equal(windowsNativePickers.length, 8, 'Expected every actual native import, Save, Save As, Open and export picker');
    assert.ok(windowsNativePickers.every(receipt => receipt.closed === true && receipt.action === 'select'));
  }
  memoryReport = await metrics.stop();
  assert.deepEqual(rendererErrors, []);
  const javascriptDialogs = await finishQuitDialogs();
  if (values['disconnect-inspector-on-quit']) assert.ok(lifecycle?.markers.some((marker) => marker.event === 'inspector-detach-requested'));
  record('protected quit exits normally and removes every captured owned child');
  await writeFile(join(output, 'result.json'), JSON.stringify({
    schema: 'stingray-explorer.posterior-workflow.v1', status: 'passed', checks, timings_ms: timings,
    fixture: fixtureSummary, process_metrics: memoryReport,
    application_binding: binding,
    ...(windows ? { windows_application_identity: windowsApplicationIdentity, windows_application_exit: windowsApplicationExit,
      windows_native_processes: windowsNativeProcesses, windows_native_pickers: windowsNativePickers, windows_picker_sources: windowsPickerSources } : {}),
    harness_source_sha256: sha256(await readFile(join(root, 'e2e/native-posterior-workflow.mjs'))),
    reader_source_sha256: sha256(await readFile(join(root, 'e2e/check_posterior_exports.py'))),
    isolation: { app: bundle, cwd: workingDirectory, path: emptyToolPath, user_data: profile },
    artifacts: { project, projectCopy, expectedSummaryPath, baselineExport, exports, screenshot: join(output, 'completed-psd-posterior.png'), reopenedScreenshot: join(output, 'reopened-psd-posterior.png') },
    process_exit: { code: 0, signal: null, captured_owned_children_remaining: 0 },
    root_exit_receipt: exitReceipt(), javascript_dialogs: javascriptDialogs,
    process_inventory: recordApplicationProcesses(hostPython, output, exitReceipt(), ownedChildren),
    lifecycle_markers: lifecycle?.markers, debugger_drain_observed: lifecycle?.debuggerDrainObserved,
    inspector_detached_in_will_quit: lifecycle?.markers.some((marker) => marker.event === 'inspector-detach-requested'),
  }, null, 2));
  console.log(`Posterior acceptance report: ${join(output, 'result.json')}`);
} catch (error) {
  memoryReport = await metrics?.stop().catch(() => null);
  const renderer = page && !page.isClosed() ? await page.evaluate(async () => ({
    url: location.href, backendStatus: await window.electronAPI.getBackendStatus(),
    dialogs: [...document.querySelectorAll('[role="dialog"]')].map((element) => element.textContent),
  })).catch(() => null) : null;
  await writeFile(join(output, 'result.json'), JSON.stringify({
    status: 'failed', checks, timings_ms: timings, process_metrics: memoryReport, renderer, rendererErrors, error: String(error),
    ...(windows ? { application_binding: binding, windows_application_identity: windowsApplicationIdentity, windows_application_exit: windowsApplicationExit,
      windows_native_processes: windowsNativeProcesses, windows_native_pickers: windowsNativePickers, windows_picker_sources: windowsPickerSources } : {}),
    lifecycle_markers: lifecycle?.markers, debugger_drain_observed: lifecycle?.debuggerDrainObserved,
    inspector_detached_in_will_quit: lifecycle?.markers.some((marker) => marker.event === 'inspector-detach-requested'),
  }, null, 2));
  if (page && !page.isClosed()) await page.screenshot({ path: join(output, 'failure.png'), fullPage: true }).catch(() => {});
  throw error;
} finally {
  try {
    if (electronApp && !successfulQuit) {
      ownedChildren.push(...await processChildren().catch(() => []));
      if (windowsApplicationIdentity && windowsApplicationIdentity.pid !== applicationProcess.pid) {
        ownedChildren.push(...await processChildren(applicationProcess.pid).catch(() => []));
      }
      await electronApp.evaluate(({ app }) => { app.exit(1); }).catch(() => {});
      if (ownedChildren.length) execFileSync(hostPython, ['-c',
        'import json,psutil,sys\nowned=[]\nfor item in json.loads(sys.argv[1]):\n try:\n  p=psutil.Process(item["pid"])\n  if p.create_time()==item["created"] and p.is_running(): p.terminate(); owned.append(p)\n except psutil.NoSuchProcess: pass\n_,alive=psutil.wait_procs(owned,timeout=3)\nfor p in alive:\n try: p.kill()\n except psutil.NoSuchProcess: pass\npsutil.wait_procs(alive,timeout=3)', JSON.stringify(ownedChildren)], { stdio: 'pipe' });
    }
  } finally {
    await metrics?.stop().catch(() => {});
    await windowsApplicationExitWatcher?.stop().catch(() => {});
  }
}
