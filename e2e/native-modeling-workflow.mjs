/**
 * Real packaged PSD fitting, project restoration and verified export acceptance.
 * Only the native file chooser's path selection is automated. The app receives
 * an empty PATH and unrelated cwd/profile; scientific workers and HTTP are real.
 */
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { mkdir, mkdtemp, readFile, readdir, realpath, writeFile } from 'node:fs/promises';
import { createRequire } from 'node:module';
import { dirname, join, resolve } from 'node:path';
import { tmpdir } from 'node:os';
import { fileURLToPath } from 'node:url';
import { parseArgs } from 'node:util';
import { startProcessMetrics } from './process_metrics.mjs';
import { linux, nativePicker, loadMeasuredObservation, verifyNativeParent, sha256 } from './native-modeling-data.mjs';
import { recordApplicationProcesses, watchApplicationExit, monitorFinalQuit, monitorQuitDialogs } from './native_evidence.mjs';

const { values } = parseArgs({ options: {
  app: { type: 'string' },
  python: { type: 'string' },
  'tools-dir': { type: 'string' },
  output: { type: 'string' },
  root: { type: 'string' },
  'disconnect-inspector-on-quit': { type: 'boolean', default: false },
  'app-manifest-sha256': { type: 'string' },
} });
assert.ok(values.app, 'Pass --app /absolute/path/Stingray Explorer.app');
const root = values.root ? resolve(values.root) : resolve(dirname(fileURLToPath(import.meta.url)), '..');
const bundle = await realpath(resolve(values.app));
assert.ok(linux || process.platform === 'darwin', 'Packaged native desktop requires Linux or macOS');
const binaryDirectory = join(bundle, 'Contents/MacOS');
const binaries = linux ? [] : await readdir(binaryDirectory);
if (!linux) assert.equal(binaries.length, 1);
const executable = linux ? join(bundle, 'stingray-explorer') : join(binaryDirectory, binaries[0]);
const asar = join(bundle, linux ? 'resources/app.asar' : 'Contents/Resources/app.asar');
const binding = { asar_sha256: sha256(await readFile(asar)), executable_sha256: sha256(await readFile(executable)) };
if (values['app-manifest-sha256']) {
  assert.match(values['app-manifest-sha256'], /^[a-f0-9]{64}$/);
  binding.manifest_sha256 = values['app-manifest-sha256'];
}
const requireProject = createRequire(join(root, 'package.json'));
const requireTools = values['tools-dir']
  ? createRequire(join(resolve(values['tools-dir']), 'package.json')) : requireProject;
const { _electron: electron } = requireTools('playwright');
const outputCandidate = values.output ? resolve(values.output) : await mkdtemp(join(tmpdir(), 'stingray-modeling-workflow-'));
await mkdir(outputCandidate, { recursive: true });
const output = await realpath(outputCandidate);
const workingDirectory = join(output, 'isolated-working-directory');
const emptyToolPath = join(output, 'empty-tool-path');
const profile = join(output, 'chromium-profile');
const isolatedTemporaryDirectory = join(output, 'isolated-tmp');
await Promise.all([workingDirectory, emptyToolPath, isolatedTemporaryDirectory].map((path) => mkdir(path)));
const hostPython = values.python ? resolve(values.python) : join(root, '.pixi/envs/default/bin/python');
let fixtureSummary;
const project = join(output, 'modeling-workspace.srproj');
const projectCopy = join(output, 'modeling-workspace-copy.srproj');
const expectedFitPath = join(output, 'expected-fit.json');
const exports = {
  ecsv: join(output, 'modeling-fit.ecsv'),
  json: join(output, 'modeling-fit.json'),
  fits: join(output, 'modeling-fit.fits'),
};
const checks = [];
const timings = {};
const rendererErrors = [];
const jobStates = new Map();
let submittedFits = 0;
let electronApp;
let applicationProcess;
let lifecycle;
let quitRequested = false;
let page;
let metrics;
let memoryReport;
let successfulQuit = false;
let ownedChildren = [];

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
  return nativePicker(applicationProcess.pid, path, action, save);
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
  if (item?.job?.status === 'failed') throw new Error(`Fit worker failed: ${item.job.error_message ?? item.job.progress_message}`);
  return item;
}

async function processChildren() {
  return JSON.parse(execFileSync(hostPython, ['-c',
    'import json,psutil,sys\nitems=[]\nfor p in psutil.Process(int(sys.argv[1])).children(recursive=True):\n try:\n  args=p.cmdline(); items.append({"pid":p.pid,"created":p.create_time(),"executable":p.exe(),"frozen_worker":"--multiprocessing-fork" in args})\n except (psutil.NoSuchProcess,psutil.AccessDenied): pass\nprint(json.dumps(items))',
    String(applicationProcess.pid)], { encoding: 'utf8' }));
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

async function verifyFitPlots(page, fit) {
  const model = page.getByRole('img', { name: 'PSD fit model and components', exact: true }).locator('.js-plotly-plot');
  const ratio = page.getByRole('img', { name: 'Observed to fitted model ratio', exact: true }).locator('.js-plotly-plot');
  for (const graph of [model, ratio]) await graph.locator('.xtitle').waitFor();
  const observed = await model.evaluate(graph => ({ x: graph.layout.xaxis.title.text, y: graph.layout.yaxis.title.text,
    traces: graph.data.map(trace => ({ name: trace.name, x: Array.from(trace.x), y: Array.from(trace.y) })) }));
  assert.equal(observed.x, 'Frequency (Hz)');
  assert.equal(observed.y, 'Power (leahy)');
  for (const [name, values] of Object.entries({ 'Observed powers': fit.power, 'Fitted total': fit.model_power,
    ...Object.fromEntries(Object.entries(fit.components).map(([name,value]) => [`${name} component`, value])) })) {
    const trace = observed.traces.find(item => item.name === name);
    assert.deepEqual(trace.x, fit.freq);
    assert.deepEqual(trace.y, values);
  }
  const ratios = await ratio.evaluate(graph => graph.data.map(trace => ({ name: trace.name, x: Array.from(trace.x), y: Array.from(trace.y) })));
  assert.deepEqual(ratios.find(item => item.name === 'Observed / model').x, fit.freq);
  assert.deepEqual(ratios.find(item => item.name === 'Observed / model').y, fit.ratio);
}

async function fit(name) {
  await page.getByLabel('Store fit as', { exact: true }).fill(name);
  const started = await responseAfter('/api/modeling/fit', () => page.getByRole('button', { name: 'Fit PSD', exact: true }).click());
  assert.ok(started.data.job_id, 'The native fit must use a real background worker');
  const worker = await poll(async () => { jobRecord(started.data.job_id); return processChildren(); },
    (children) => children.some((child) => child.frozen_worker), 'frozen fitting worker');
  assert.ok(worker.filter((child) => child.frozen_worker).every((child) => child.executable.startsWith(bundle)));
  ownedChildren.push(...worker);
  const completed = await poll(() => jobRecord(started.data.job_id), (item) => Boolean(item?.result), 'frozen fit result', 240_000);
  assert.equal(completed.result.success, true);
  const result = completed.result.data;
  await page.getByRole('region', { name: 'PSD fit result', exact: true }).getByText(`Result ID: ${result.result_id}`, { exact: true }).waitFor();
  return result;
}

try {
  const launchStartedAt = performance.now();
  electronApp = await electron.launch({
    executablePath: executable, cwd: workingDirectory,
    args: [`--user-data-dir=${profile}`, ...(linux ? ['--ozone-platform=x11'] : [])],
    ...(linux ? { chromiumSandbox: true } : {}),
    env: { PATH: emptyToolPath, TMPDIR: isolatedTemporaryDirectory, LANG: 'en_US.UTF-8', NODE_ENV: 'development', ELECTRON_RENDERER_URL: 'http://127.0.0.1:1/must-not-be-used',
      ...(linux ? { DISPLAY: process.env.DISPLAY, XAUTHORITY: process.env.XAUTHORITY,
        DBUS_SESSION_BUS_ADDRESS: process.env.DBUS_SESSION_BUS_ADDRESS, XDG_RUNTIME_DIR: process.env.XDG_RUNTIME_DIR,
        XDG_CONFIG_HOME: join(output, 'isolated-config'), XDG_CACHE_HOME: join(output, 'isolated-cache'),
        XDG_DATA_HOME: join(output, 'isolated-data') } : {}) },
    timeout: 180_000,
  });
  applicationProcess = electronApp.process();
  const exitReceipt = watchApplicationExit(applicationProcess, output);
  lifecycle = await monitorFinalQuit(electronApp, output, values['disconnect-inspector-on-quit']);
  metrics = await startProcessMetrics({ pid: applicationProcess.pid, python: hostPython, intervalMs: 100 });
  page = await electronApp.firstWindow();
  page.setDefaultTimeout(60_000);
  const finishQuitDialogs = monitorQuitDialogs(page, lifecycle.markers, () => quitRequested);
  page.on('pageerror', (error) => rendererErrors.push(String(error)));
  page.on('response', async (response) => {
    const path = new URL(response.url()).pathname;
    if (path === '/api/modeling/fit' && response.request().method() === 'POST') submittedFits += 1;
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
  assert.equal(shell.appPath, asar);
  assert.equal(shell.executable, executable);
  if (linux) assert.equal(await electronApp.evaluate(({ app }) => app.commandLine.hasSwitch('no-sandbox')), false);
  assert.equal(shell.architecture, process.arch);
  assert.equal(shell.cwd, workingDirectory);
  assert.equal(shell.userData, profile);
  assert.equal(shell.sessionData, profile);
  assert.ok(page.url().startsWith('file://'));
  assert.equal(await page.evaluate(() => window.electronAPI.isDev()), false);
  ownedChildren = await processChildren();
  assert.ok(ownedChildren.some((child) => child.executable.startsWith(bundle) && child.executable.endsWith('/stingray-backend')));
  record('self-contained modeling beta starts with production assets and an empty tool PATH', { shell });

  fixtureSummary = await timed('native_import_ms', () => loadMeasuredObservation({
    page, navigate, clickMenu, picker, root, output, name: 'modeling_observation',
  }));
  record('native import reads the actual RXTE M82 PCA GoodXenon observation through file grants', fixtureSummary);

  await navigate('/quicklook/avg-power-spectrum', 'Averaged Power Spectrum');
  await choose('Event list', /modeling_observation/);
  await page.getByLabel('Time bin dt (s)', { exact: true }).fill('0.0078125');
  await page.getByLabel('Segment size (s)', { exact: true }).fill('8');
  await choose('Normalization', 'leahy');
  await page.getByLabel('Store as (optional)', { exact: true }).fill('modeling_psd');
  const spectrum = await responseAfter('/api/spectrum/averaged-power-spectrum', () => page.getByRole('button', { name: 'Compute', exact: true }).click());
  assert.ok(spectrum.data.result_id);
  assert.equal(spectrum.data.inputs[0].dataset_id, fixtureSummary.eventId);
  assert.equal(spectrum.data.n_averaged, 12);
  assert.equal(spectrum.data.freq.length, 511);
  record('packaged science creates an original averaged PSD with retained binning warnings', { parent_result_id: spectrum.data.result_id });

  await navigate('/modeling/mle', 'Maximum Likelihood Fitting');
  await choose('Stored power spectrum', /^modeling_psd /);
  await choose('Model preset', 'Constant noise');
  await page.getByLabel('Minimum frequency (Hz)', { exact: true }).fill('20');
  await page.getByLabel('Maximum frequency (Hz)', { exact: true }).fill('21');
  await page.getByLabel('Optimizer starts', { exact: true }).fill('1');
  await page.getByLabel('Maximum iterations', { exact: true }).fill('1000');
  await setParameter('Noise level', 1.5, 0.001, 100);
  const constant = await timed('constant_fit_ms', () => fit('native_constant_fit'));
  const noise = constant.parameters.find((row) => row.name === 'noise');
  const expectedMean = constant.power.reduce((sum, value) => sum + value, 0) / constant.power.length;
  assert.ok(Math.abs(noise.value - expectedMean) <= 1e-6 * Math.max(1, expectedMean));
  assert.equal(constant.parent.result_id, spectrum.data.result_id);
  const measuredReference = await verifyNativeParent({ python: hostPython, root, output, spectrum: spectrum.data, fit: constant, family: 'modeling' });
  assert.equal(measuredReference.status, 'passed');
  record('a real frozen constant-noise fit matches the independent mean-power MLE', { result_id: constant.result_id, fitted_noise: noise.value, ...measuredReference });

  await choose('Model preset', 'Power law + Lorentzian + constant');
  await page.getByLabel('Minimum frequency (Hz)', { exact: true }).fill('1');
  await page.getByLabel('Maximum frequency (Hz)', { exact: true }).fill('16');
  await setParameter('Noise level', 2, 0.01, 20);
  await setParameter('Continuum amplitude', 0.1, 0.001, 10, true);
  await setParameter('Continuum index', 1, 0, 4, true);
  await setParameter('Lorentzian peak height', 0.5, 0.001, 10000);
  await setParameter('Lorentzian centroid (Hz)', 5, 4, 6, true);
  await setParameter('Lorentzian FWHM (Hz)', 0.125, 0.01, 1, true);
  const completedFit = await timed('lorentzian_fit_ms', () => fit('native_qpo_fit'));
  const fitRegion = page.getByRole('region', { name: 'PSD fit result', exact: true });
  await fitRegion.getByText('Optimizer converged', { exact: true }).waitFor();
  await fitRegion.getByText(`Parent spectrum ID: ${spectrum.data.result_id}`, { exact: true }).waitFor();
  assert.deepEqual(Object.keys(completedFit.components).sort(), ['continuum', 'lorentzian', 'noise']);
  assert.ok(completedFit.model_power.every((value) => Number.isFinite(value) && value > 0));
  assert.ok(spectrum.data.warnings.every((warning) => completedFit.warnings.includes(warning)));
  await verifyFitPlots(page, completedFit);
  const originalViewport = await page.evaluate(() => ({ width: innerWidth, height: innerHeight }));
  await page.setViewportSize({ width: 1640, height: 1600 });
  await page.getByRole('heading', { name: 'Maximum Likelihood Fitting', exact: true }).scrollIntoViewIfNeeded();
  await page.screenshot({ path: join(output, 'completed-psd-fit.png'), fullPage: true });
  await page.setViewportSize(originalViewport);
  await writeFile(expectedFitPath, JSON.stringify(completedFit));
  record('the preset fitter shows model components, ratio and qualified fit parameters', { result_id: completedFit.result_id, parent_result_id: completedFit.parent.result_id });

  await page.getByLabel('Store fit as', { exact: true }).fill('native_cancelled_fit');
  await page.getByLabel('Optimizer starts', { exact: true }).fill('5');
  await page.getByLabel('Maximum iterations', { exact: true }).fill('3000');
  const cancelled = await responseAfter('/api/modeling/fit', () => page.getByRole('button', { name: 'Fit PSD', exact: true }).click());
  const cancellable = await poll(async () => { jobRecord(cancelled.data.job_id); return processChildren(); },
    (children) => children.some((child) => child.frozen_worker), 'cancellable frozen fit worker');
  ownedChildren.push(...cancellable);
  await timed('fit_cancellation_ms', async () => {
    await page.getByRole('button', { name: 'Cancel fit', exact: true }).click();
    await poll(() => jobStates.get(cancelled.data.job_id)?.job?.status, (status) => status === 'cancelled', 'cancelled fit receipt');
    await poll(() => liveChildren(cancellable.filter((child) => child.frozen_worker)), (remaining) => remaining.length === 0, 'cancelled fit worker gone');
  });
  await fitRegion.getByText(`Result ID: ${completedFit.result_id}`, { exact: true }).waitFor();
  record('cancelling an actual frozen fit worker preserves the previous successful fit');

  await navigate('/modeling/builder', 'Model Builder');
  await page.getByRole('region', { name: 'PSD fit result', exact: true }).getByText(`Result ID: ${completedFit.result_id}`, { exact: true }).waitFor();
  await navigate('/quicklook/light-curve', 'Light Curve');
  await navigate('/modeling/mle', 'Maximum Likelihood Fitting');
  await fitRegion.getByText(`Result ID: ${completedFit.result_id}`, { exact: true }).waitFor();
  await page.getByLabel('Lorentzian FWHM (Hz) starting value', { exact: true }).fill('0.5');
  await page.getByLabel('Store fit as', { exact: true }).fill('unsent_next_fit');
  const fittedTable = await page.getByRole('table', { name: 'Fitted parameters', exact: true }).innerText();
  record('fit identity and results survive modeling and QuickLook navigation while drafts stay separate');

  await timed('project_save_ms', async () => {
    await responseAfter('/api/projects/save', () => picker(project, () => clickMenu(['File', 'Save']), true));
    await projectFinished();
  });
  const digest = createHash('sha256').update(await readFile(project)).digest('hex');
  await responseAfter('/api/projects/save', () => picker(projectCopy, () => clickMenu(['File', 'Save As...']), true));
  await projectFinished();
  assert.equal(createHash('sha256').update(await readFile(project)).digest('hex'), digest);
  record('native Save and Save As write fit records without overwriting the original snapshot');

  const guard = page.getByRole('dialog', { name: 'Unsaved analysis work', exact: true });
  await timed('clean_restart_ms', async () => {
    await page.getByRole('button', { name: 'Restart Python backend', exact: true }).click();
    await poll(async () => {
      if (await guard.isVisible()) throw new Error(`A saved fit unexpectedly needs approval: ${(await guard.innerText()).slice(0, 1000)}`);
      return backendStatus();
    }, (status) => status.phase === 'ready' && status.generation > ready.generation, 'clean modeling restart', 240_000);
  });
  await projectFinished();
  const fitSubmissionsBeforeOpen = submittedFits;
  const reopened = await timed('project_reopen_ms', () => responseAfter('/api/projects/open', () => picker(projectCopy, () => clickMenu(['File', 'Open Project...']))));
  await page.getByRole('heading', { name: 'Maximum Likelihood Fitting', exact: true }).waitFor();
  await projectFinished();
  await fitRegion.getByText(`Result ID: ${completedFit.result_id}`, { exact: true }).waitFor();
  await fitRegion.getByText(/Read-only fit snapshot/).waitFor();
  assert.equal(await page.getByLabel('Lorentzian FWHM (Hz) starting value', { exact: true }).inputValue(), '0.5');
  assert.equal(await page.getByLabel('Store fit as', { exact: true }).inputValue(), 'unsent_next_fit');
  assert.equal(await page.getByRole('table', { name: 'Fitted parameters', exact: true }).innerText(), fittedTable);
  const restored = Object.values(reopened.data.renderer).find((record) => record.result?.result_id === completedFit.result_id);
  assert.ok(restored, 'The fit must exist in the saved renderer records');
  assert.deepEqual(restored.result, completedFit);
  await verifyFitPlots(page, completedFit);
  assert.equal(submittedFits, fitSubmissionsBeforeOpen, 'Opening a saved fit must not recompute it');
  record('restart and reopen preserve exact fit IDs, arrays, parameters, warnings and unsent drafts without recalculation');

  for (const [format, destination] of Object.entries(exports)) {
    await clickMenu(['File', 'Export...']);
    await page.getByRole('tab', { name: 'Export / conversion', exact: true }).waitFor();
    await page.getByRole('combobox', { name: 'Loaded object', exact: true }).click();
    assert.equal(await page.getByRole('option', { name: /^native_cancelled_fit / }).count(), 0);
    await page.getByRole('option', { name: /^native_qpo_fit / }).click();
    await choose('Format', format.toUpperCase());
    const chooser = page.getByRole('button', { name: 'Choose destination', exact: true });
    await poll(() => chooser.isEnabled(), Boolean, 'enabled native destination');
    await picker(destination, () => chooser.click({ timeout: 10_000 }), true);
    const exported = await timed(`${format}_export_ms`, () => responseAfter('/api/utilities/io/export', () => page.getByRole('button', { name: 'Export', exact: true }).click()));
    assert.equal(exported.data.result_id, completedFit.result_id);
    assert.equal(exported.data.verified, true);
  }
  const readback = JSON.parse(execFileSync(hostPython,
    [join(root, 'e2e/check_modeling_exports.py'), '--expected', expectedFitPath,
      ...Object.entries(exports).flatMap(([format, path]) => ['--export', `${format}=${path}`])], { encoding: 'utf8' }));
  assert.equal(readback.status, 'passed');
  record('reopened ECSV, JSON and FITS fit exports pass independent numeric, identity, model and Gamma-likelihood readback', readback);

  ownedChildren.push(...await processChildren());
  await navigate('/modeling/mle', 'Maximum Likelihood Fitting');
  await page.getByLabel('Store fit as', { exact: true }).fill('unsaved_final_draft');
  await timed('protected_quit_ms', async () => {
    quitRequested = true;
    const request = electronApp.evaluate(({ app }) => { app.quit(); }).catch(error => {
      if (applicationProcess.exitCode !== 0) throw error;
    });
    await guard.getByRole('button', { name: 'Discard changes and continue', exact: true }).click();
    await request;
    const exit = await poll(async () => ({ code: applicationProcess.exitCode, signal: applicationProcess.signalCode }),
      (status) => status.code !== null || status.signal !== null, 'graceful modeling app quit');
    assert.equal(exit.code, 0);
    assert.equal(exit.signal, null);
    await poll(() => liveChildren(ownedChildren), (remaining) => remaining.length === 0, 'all captured modeling children gone', 20_000);
  });
  successfulQuit = true;
  memoryReport = await metrics.stop();
  assert.deepEqual(rendererErrors, []);
  const javascriptDialogs = await finishQuitDialogs();
  record('protected application quit exits normally and removes every captured owned child');
  await writeFile(join(output, 'result.json'), JSON.stringify({
    schema: 'stingray-explorer.modeling-workflow.v1', status: 'passed', checks, timings_ms: timings,
    fixture: fixtureSummary, process_metrics: memoryReport,
    application_binding: binding,
    harness_source_sha256: sha256(await readFile(join(root, 'e2e/native-modeling-workflow.mjs'))),
    reader_source_sha256: sha256(await readFile(join(root, 'e2e/check_modeling_exports.py'))),
    isolation: { app: bundle, cwd: workingDirectory, path: emptyToolPath, user_data: profile },
    artifacts: { project, projectCopy, expectedFitPath, exports, screenshot: join(output, 'completed-psd-fit.png') },
    process_exit: { code: 0, signal: null, captured_owned_children_remaining: 0 },
    root_exit_receipt: exitReceipt(), javascript_dialogs: javascriptDialogs,
    lifecycle_markers: lifecycle.markers, debugger_drain_observed: lifecycle.debuggerDrainObserved,
    inspector_detached_in_will_quit: lifecycle.markers.some((marker) => marker.event === 'inspector-detach-requested'),
    process_inventory: recordApplicationProcesses(hostPython, output, exitReceipt(), ownedChildren),
  }, null, 2));
  console.log(`Modeling acceptance report: ${join(output, 'result.json')}`);
} catch (error) {
  memoryReport = await metrics?.stop().catch(() => null);
  const renderer = page && !page.isClosed() ? await page.evaluate(async () => ({
    url: location.href, backendStatus: await window.electronAPI.getBackendStatus(),
    dialogs: [...document.querySelectorAll('[role="dialog"]')].map((element) => element.textContent),
  })).catch(() => null) : null;
  await writeFile(join(output, 'result.json'), JSON.stringify({
    status: 'failed', checks, timings_ms: timings, process_metrics: memoryReport, renderer, rendererErrors, error: String(error),
  }, null, 2));
  if (page && !page.isClosed()) await page.screenshot({ path: join(output, 'failure.png'), fullPage: true }).catch(() => {});
  throw error;
} finally {
  if (electronApp && !successfulQuit) {
    ownedChildren.push(...await processChildren().catch(() => []));
    await electronApp.evaluate(({ app }) => { app.exit(1); }).catch(() => {});
    if (ownedChildren.length) execFileSync(hostPython, ['-c',
      'import json,psutil,sys\nowned=[]\nfor item in json.loads(sys.argv[1]):\n try:\n  p=psutil.Process(item["pid"])\n  if p.create_time()==item["created"] and p.is_running(): p.terminate(); owned.append(p)\n except psutil.NoSuchProcess: pass\n_,alive=psutil.wait_procs(owned,timeout=3)\nfor p in alive:\n try: p.kill()\n except psutil.NoSuchProcess: pass\npsutil.wait_procs(alive,timeout=3)', JSON.stringify(ownedChildren)], { stdio: 'pipe' });
  }
  await metrics?.stop().catch(() => {});
}
