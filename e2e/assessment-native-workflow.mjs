/**
 * Real packaged PSD assessment, restoration and full-trial export acceptance.
 * Only the native file chooser's path selection is automated. The app receives
 * an empty PATH and unrelated cwd/profile; scientific workers and HTTP are real.
 */
import assert from 'node:assert/strict';
import { execFileSync, spawn } from 'node:child_process';
import { once } from 'node:events';
import { createHash } from 'node:crypto';
import { appendFileSync, writeFileSync } from 'node:fs';
import { mkdir, mkdtemp, readFile, readdir, realpath, writeFile } from 'node:fs/promises';
import { createRequire } from 'node:module';
import { dirname, join, resolve } from 'node:path';
import { networkInterfaces, tmpdir } from 'node:os';
import { gunzipSync } from 'node:zlib';
import { fileURLToPath } from 'node:url';
import { parseArgs } from 'node:util';
import { startProcessMetrics } from './process_metrics.mjs';
import { recordApplicationProcesses, watchFreshOpenRequests } from './native_evidence.mjs';
import { nativeMacosPicker } from './native-macos-picker.mjs';

const { values } = parseArgs({ options: {
  app: { type: 'string' },
  'app-manifest-sha256': { type: 'string' },
  'package-executable-sha256': { type: 'string' },
  'package-asar-sha256': { type: 'string' },
  'package-backend-sha256': { type: 'string' },
  'private-xvfb': { type: 'boolean' },
  python: { type: 'string' },
  'tools-dir': { type: 'string' },
  output: { type: 'string' },
  root: { type: 'string' },
  'reopen-project': { type: 'string' },
  'expected-summary': { type: 'string' },
  'expected-draft': { type: 'string' },
  'exercise-unsaved-quit': { type: 'boolean', default: false },
  'disconnect-inspector-on-quit': { type: 'boolean', default: false },
} });
assert.ok(values.app, 'Pass --app /absolute/path/to/immutable/package');
if (values['reopen-project']) {
  assert.ok(values['expected-summary'] && values['expected-draft'], 'Fresh reopen requires the expected summary and draft');
} else {
  assert.ok(!values['expected-summary'] && !values['expected-draft'], 'Expected summary/draft require --reopen-project');
  assert.ok(!values['exercise-unsaved-quit'], '--exercise-unsaved-quit requires --reopen-project');
}
const linux = process.platform === 'linux';
const windows = process.platform === 'win32';
assert.ok(linux || windows || process.platform === 'darwin', 'A real native macOS, Linux or Windows desktop is required');
if (linux) {
  assert.ok(values['private-xvfb'] && values['tools-dir'], 'Use a private Xvfb/D-Bus Linux display');
  assert.ok(Object.values(networkInterfaces()).flat().every(address => address.internal), 'Use a private offline network namespace');
}

if (windows) {
  assert.ok(values.python && values['tools-dir'] && values.output, 'Pass the pinned native Windows Python, Playwright tools and unused output');
  assert.ok(!values['private-xvfb'], 'A real Windows desktop must be used');
  for (const hash of ['package-asar-sha256', 'package-executable-sha256', 'package-backend-sha256']) {
    assert.match(values[hash] ?? '', /^[a-f0-9]{64}$/, `Pass the verified immutable package ${hash}`);
  }
}
const win32Native = windows ? await import('./native-win32-picker.mjs') : null;
const expectedWindowsMachine = windows ? win32Native.expectedWin32NativeMachine() : null;
const root = values.root ? resolve(values.root) : resolve(dirname(fileURLToPath(import.meta.url)), '..');
const win32Package = windows ? await win32Native.win32Bundle(values.app) : null;
const bundle = win32Package?.bundle ?? await realpath(resolve(values.app));
const driverPath = fileURLToPath(import.meta.url);
const harnessPath = join(dirname(driverPath), 'assessment-workflow.mjs');
const driverSourceSha256 = createHash('sha256').update(await readFile(driverPath)).digest('hex');
const harnessSourceSha256 = createHash('sha256').update(await readFile(harnessPath)).digest('hex');
const binaries = linux ? ['stingray-explorer'] : windows ? ['Stingray Explorer.exe'] : await readdir(join(bundle, 'Contents/MacOS'));
assert.equal(binaries.length, 1);
const executable = win32Package?.executable ?? join(bundle, linux ? '' : 'Contents/MacOS', binaries[0]);
const resources = join(bundle, linux || windows ? 'resources' : 'Contents/Resources');
const appAsar = win32Package?.asar ?? join(resources, 'app.asar');
const frozenBackend = win32Package?.backend ?? join(resources, 'python-backend/stingray-backend');
const assertSamePath = (actual, expected) => windows
  ? assert.ok(win32Native.sameWin32Path(actual, expected), `Native path mismatch: ${actual} != ${expected}`)
  : assert.equal(actual, expected);
const bundledWorker = child => windows
  ? win32Native.sameWin32Path(child.executable, frozenBackend)
  : child.executable.startsWith(bundle);
const sha = async path => createHash('sha256').update(await readFile(path)).digest('hex');
const windowsPickerHashes = windows ? {
  'native-win32-picker.mjs': await sha(join(dirname(driverPath), 'native-win32-picker.mjs')),
  'native-win32-picker.py': await sha(join(dirname(driverPath), 'native-win32-picker.py')),
} : null;
const windowsBackendSha = windows ? await sha(frozenBackend) : null;
const applicationBinding = {
  manifest_sha256: values['app-manifest-sha256'] ?? null,
  asar_sha256: await sha(appAsar), executable_sha256: await sha(executable),
};
if (linux || windows) {
  assert.equal(applicationBinding.asar_sha256, values['package-asar-sha256']);
  assert.equal(applicationBinding.executable_sha256, values['package-executable-sha256']);
  assert.equal(windowsBackendSha ?? await sha(frozenBackend), values['package-backend-sha256']);
}
const requireProject = createRequire(join(root, 'package.json'));
const requireTools = values['tools-dir']
  ? createRequire(join(resolve(values['tools-dir']), 'package.json')) : requireProject;
const { _electron: electron } = requireTools('playwright');
const outputCandidate = values.output ? resolve(values.output) : await mkdtemp(join(tmpdir(), 'stingray-assessment-workflow-'));
if (values.output) await mkdir(outputCandidate);
const output = await realpath(outputCandidate);
const workingDirectory = join(output, 'isolated-working-directory');
const emptyToolPath = join(output, 'empty-tool-path');
const profile = join(output, 'chromium-profile');
const isolatedTemporaryDirectory = join(output, 'isolated-tmp');
await Promise.all([workingDirectory, emptyToolPath, isolatedTemporaryDirectory].map((path) => mkdir(path)));
const hostPython = values.python ? resolve(values.python) : join(root, '.pixi/envs/default', windows ? 'python.exe' : 'bin/python');
const windowsEnvironment = windows ? await win32Native.win32Isolation(hostPython, output) : null;
const missionSource = join(root, 'files/data/xte_gx_test.evt.gz');
const fixture = join(output, 'assessment_observation.evt');
const measuredReader = join(dirname(driverPath), 'check_assessment_native_parent.py');
const trialReader = join(root, 'e2e/check_assessment_exports.py');
const readerHashes = { measured: await sha(measuredReader), trials: await sha(trialReader) };
let fixtureSummary = null;
if (!values['reopen-project']) {
  const measuredSha = await sha(missionSource);
  assert.equal(measuredSha, '34fe9cbfe71bf89b5bec24e93adc113557c3a09349e90f51476beb8a24bfbf6d');
  const bytes = gunzipSync(await readFile(missionSource));
  await writeFile(fixture, bytes, { flag: 'wx' });
  fixtureSummary = { source_sha256: measuredSha, selected_sha256: await sha(fixture), selected: fixture };
}
const parentSummaryPath = join(output, 'expected-parent.json');
const parentExport = join(output, 'measured-parent.ecsv');
const project = join(output, 'assessment-workspace.srproj');
const projectCopy = join(output, 'assessment-workspace-copy.srproj');
const expectedSummaryPath = join(output, 'expected-assessment-summary.json');
const baselineExport = join(output, 'assessment-baseline.json');
const posteriorBaselineExport = join(output, 'null-posterior-baseline.json');
const exports = {
  ecsv: join(output, 'assessment-trials.ecsv'),
  json: join(output, 'assessment-trials.json'),
  fits: join(output, 'assessment-trials.fits'),
};
const checks = [];
const timings = {};
const rendererErrors = [];
const lifecycleMarkers = [];
let debuggerDrainObserved = false;
const jobStates = new Map();
const submittedJobIds = [];
const streamConsoleEvents = [];
const jobStatusSnapshots = [];
const javascriptDialogs = [];
const javascriptDialogErrors = [];
const dialogHandlers = [];
let quitRequested = false;
let applicationExitReceipt = null;
let submittedFits = 0;
let submittedSamples = 0;
let submittedAssessments = 0;
let electronApp;
let applicationProcess;
let windowsApplicationIdentity = null;
let windowsApplicationExitReceipt = null;
let windowsExitWatcher;
let page;
let metrics;
let memoryReport;
let successfulQuit = false;
let ownedChildren = [];
const windowsNativeProcesses = [];
const windowsNativePickers = [];
const applicationPid = () => windowsApplicationIdentity?.pid ?? applicationProcess.pid;
const newFrozenWorker = child => child.frozen_worker && (!windows || !windowsNativeProcesses.some(
  item => item.role === 'worker' && item.pid === child.pid && item.created === child.created,
));

function captureLifecycle(stream) {
  let pending = '';
  stream?.setEncoding('utf8');
  stream?.on('data', (chunk) => {
    if (chunk.includes('Waiting for the debugger to disconnect')) debuggerDrainObserved = true;
    pending = (pending + chunk).slice(-8192);
    while (pending.includes('\n')) {
      const end = pending.indexOf('\n');
      const line = pending.slice(0, end);
      pending = pending.slice(end + 1);
      if (line.startsWith('ASSESSMENT_ACCEPTANCE_LIFECYCLE ')) {
        const marker = JSON.parse(line.slice('ASSESSMENT_ACCEPTANCE_LIFECYCLE '.length));
        lifecycleMarkers.push(marker);
        appendFileSync(join(output, 'application-lifecycle.jsonl'), `${JSON.stringify(marker)}\n`);
      }
    }
  });
}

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

async function pickFile(kind, path, action) {
  if (windows) {
    const receipt = await win32Native.nativeWin32Picker(hostPython, windowsApplicationIdentity.pid, path, action, kind === 'save');
    windowsNativePickers.push(receipt);
    return receipt;
  }
  if (!linux) return nativeMacosPicker(applicationProcess.pid, path, action, kind === 'save');
  const picker = join(root, 'e2e/native-linux-workspace-picker.py');
  const input = spawn('/usr/bin/python3', [picker, 'select', path], { stdio: 'inherit' });
  try {
    await Promise.all([action(), once(input, 'exit').then(([code]) => assert.equal(code, 0, 'Actual GTK file chooser selection failed'))]);
  } finally {
    if (input.exitCode === null && input.signalCode === null) input.kill();
  }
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

async function processDescendants(pid, created) {
  return JSON.parse(execFileSync(hostPython, ['-c',
    'import json,psutil,sys\nroot=psutil.Process(int(sys.argv[1]))\nif len(sys.argv)>2 and root.create_time()!=float(sys.argv[2]): raise ValueError("Owned process creation time changed")\nitems=[]\nfor p in root.children(recursive=True):\n try:\n  args=p.cmdline(); items.append({"pid":p.pid,"created":p.create_time(),"executable":p.exe(),"frozen_worker":"--multiprocessing-fork" in args})\n except (psutil.NoSuchProcess,psutil.AccessDenied): pass\nprint(json.dumps(items))',
    String(pid), ...(created === undefined ? [] : [String(created)])], { encoding: 'utf8', windowsHide: true }));
}

async function processChildren() {
  return processDescendants(applicationPid(), windowsApplicationIdentity?.created);
}

async function launcherChildren() {
  return processDescendants(applicationProcess.pid, windowsApplicationIdentity?.launcher.created);
}

async function liveChildren(children) {
  return JSON.parse(execFileSync(hostPython, ['-c',
    'import json,psutil,sys\nremaining=[]\nfor item in json.loads(sys.argv[1]):\n try:\n  p=psutil.Process(item["pid"])\n  if p.create_time()==item["created"] and p.is_running() and p.status()!=psutil.STATUS_ZOMBIE: remaining.append(item["pid"])\n except psutil.NoSuchProcess: pass\nprint(json.dumps(remaining))', JSON.stringify(children)], { encoding: 'utf8', windowsHide: true }));
}

async function inspectNativeMachine(phase, children, role = 'worker') {
  if (!windows) return;
  assert.ok(children.length > 0);
  const receipts = await win32Native.inspectWin32Processes(hostPython, children);
  assert.equal(receipts.length, children.length);
  assert.ok(receipts.every(item => item.process_machine === 0 && item.native_machine === expectedWindowsMachine),
    'Every observed Windows scientific process must run natively on the qualified host architecture');
  windowsNativeProcesses.push(...receipts.map(receipt => ({ role, phase, ...receipt })));
}

async function verifyFrozenWorkers(children, phase) {
  const workers = children.filter(newFrozenWorker);
  assert.ok(workers.length > 0 && workers.every(bundledWorker));
  await inspectNativeMachine(phase, workers);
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
  submittedJobIds.push({ kind: 'psd_fit', id: started.data.job_id });
  const worker = await poll(async () => { jobRecord(started.data.job_id); return processChildren(); },
    (children) => children.some(newFrozenWorker), 'frozen fitting worker');
  await verifyFrozenWorkers(worker, `fit:${name}`);
  ownedChildren.push(...worker);
  const completed = await poll(() => jobRecord(started.data.job_id), (item) => Boolean(item?.result), 'frozen fit result', 240_000);
  assert.equal(completed.result.success, true);
  const result = completed.result.data;
  await page.getByRole('region', { name: 'PSD fit result', exact: true }).getByText(`Result ID: ${result.result_id}`, { exact: true }).waitFor();
  return result;
}


async function configureSampling(name, { warmup = 500, steps = 5000, seed = 2026111506, predictive = 32 } = {}) {
  await page.getByLabel('Store posterior as', { exact: true }).fill(name);
  await page.getByLabel('Walkers', { exact: true }).fill('8');
  await page.getByLabel('Warmup steps', { exact: true }).fill(String(warmup));
  await page.getByLabel('Retained steps', { exact: true }).fill(String(steps));
  await page.getByLabel('Random seed', { exact: true }).fill(String(seed));
  await page.getByLabel('Predictive draws', { exact: true }).fill(String(predictive));
}

async function sample(name, settings) {
  await configureSampling(name, settings);
  const started = await responseAfter('/api/modeling/sample', () => page.getByRole('button', { name: 'Sample posterior', exact: true }).click());
  assert.ok(started.data.job_id, 'Native sampling must use a real background worker');
  submittedJobIds.push({ kind: 'psd_posterior', id: started.data.job_id });
  const workers = await poll(async () => { jobRecord(started.data.job_id); return processChildren(); },
    (children) => children.some(newFrozenWorker), 'frozen posterior worker');
  await verifyFrozenWorkers(workers, `posterior:${name}`);
  ownedChildren.push(...workers);
  const completed = await poll(() => jobRecord(started.data.job_id), (item) => Boolean(item?.result), 'frozen posterior result', 600_000);
  assert.equal(completed.result.success, true);
  const result = completed.result.data;
  await page.getByRole('region', { name: 'PSD posterior result', exact: true }).getByText(`Result ID: ${result.result_id}`, { exact: true }).waitFor();
  return result;
}

async function exportProduct(format, destination, assessment) {
  await clickMenu(['File', 'Export...']);
  await page.getByRole('tab', { name: 'Export / conversion', exact: true }).waitFor();
  await page.getByRole('combobox', { name: 'Loaded object', exact: true }).click();
  assert.equal(await page.getByRole('option', { name: /^native_cancelled_assessment / }).count(), 0);
  await page.getByRole('option', { name: new RegExp(`^${assessment.name} `) }).click();
  await choose('Format', format.toUpperCase());
  await pickFile('save', destination, () => page.getByRole('button', { name: 'Choose destination', exact: true }).click());
  const result = await responseAfter('/api/utilities/io/export', () => page.getByRole('button', { name: 'Export', exact: true }).click());
  assert.equal(result.data.result_id, assessment.result_id);
  assert.equal(result.data.verified, true);
  return result;
}

async function configureAssessment(name, { simulations = 640, iterations = 200, starts = 3, seed = 2026111511 } = {}) {
  await page.getByLabel('Store assessment as', { exact: true }).fill(name);
  await page.getByLabel('Simulations', { exact: true }).fill(String(simulations));
  await page.getByLabel('Maximum iterations', { exact: true }).fill(String(iterations));
  await page.getByLabel('Deterministic starts', { exact: true }).fill(String(starts));
  await page.getByLabel('Random seed', { exact: true }).fill(String(seed));
}

async function assess(name, settings) {
  await configureAssessment(name, settings);
  const started = await responseAfter('/api/modeling/assess', () => page.getByRole('button', { name: 'Assess QPO candidate', exact: true }).click());
  assert.ok(started.data.job_id, 'Native assessment must use a real background worker');
  submittedJobIds.push({ kind: 'psd_assessment', id: started.data.job_id });
  const workers = await poll(async () => { jobRecord(started.data.job_id); return processChildren(); },
    (children) => children.some(newFrozenWorker), 'frozen assessment worker');
  await verifyFrozenWorkers(workers, `assessment:${name}`);
  ownedChildren.push(...workers);
  const completed = await poll(() => jobRecord(started.data.job_id), (item) => Boolean(item?.result), 'frozen assessment result', 600_000);
  assert.equal(completed.result.success, true);
  const result = completed.result.data;
  await page.getByRole('region', { name: 'PSD assessment result', exact: true }).getByText(`Result ID: ${result.result_id}`, { exact: true }).waitFor();
  return result;
}

async function screenshot(name) {
  const viewport = await page.evaluate(() => ({ width: innerWidth, height: innerHeight }));
  await page.setViewportSize({ width: 1660, height: 4200 });
  await page.getByRole('heading', { name: 'Model Comparison', exact: true }).scrollIntoViewIfNeeded();
  for (const plot of ['Compared PSD models', 'Likelihood-ratio calibration', 'Highest-outlier calibration']) {
    await page.getByRole('img', { name: plot, exact: true }).locator('.js-plotly-plot').waitFor();
  }
  await page.screenshot({ path: join(output, name), fullPage: true });
  await page.setViewportSize(viewport);
}

async function quitNormally({ protectedDraft = false } = {}) {
  ownedChildren.push(...await processChildren());
  if (windows) {
    ownedChildren.push(...await launcherChildren());
    windowsExitWatcher = await win32Native.watchWin32ApplicationExit(windowsApplicationIdentity, hostPython, output);
  }
  const guard = page.getByRole('dialog', { name: 'Unsaved analysis work', exact: true });
  await timed('protected_quit_ms', async () => {
    quitRequested = true;
    await electronApp.evaluate(({ app }) => { app.quit(); });
    if (protectedDraft) await guard.getByRole('button', { name: 'Discard changes and continue', exact: true }).click();
    const exit = await poll(async () => {
      if (!protectedDraft && await guard.isVisible().catch(() => false)) throw new Error('A freshly reopened saved assessment unexpectedly requires an unsaved-work decision');
      return { code: applicationProcess.exitCode, signal: applicationProcess.signalCode };
    }, (status) => status.code !== null || status.signal !== null, 'normal assessment application quit');
    assert.equal(exit.code, 0);
    assert.equal(exit.signal, null);
    if (windows) {
      windowsApplicationExitReceipt = await windowsExitWatcher.wait();
      assert.equal(windowsApplicationExitReceipt.pid, windowsApplicationIdentity.pid);
      assert.equal(windowsApplicationExitReceipt.created, windowsApplicationIdentity.created);
      assertSamePath(windowsApplicationExitReceipt.executable, windowsApplicationIdentity.executable);
      assert.equal(windowsApplicationExitReceipt.process_machine, windowsApplicationIdentity.process_machine);
      assert.equal(windowsApplicationExitReceipt.native_machine, windowsApplicationIdentity.native_machine);
      assert.equal(windowsApplicationExitReceipt.code, 0);
      assert.equal(windowsApplicationExitReceipt.signal, null);
    }
    await poll(() => liveChildren(ownedChildren), (remaining) => remaining.length === 0, 'all captured assessment children gone', 20_000);
  });
  successfulQuit = true;
  memoryReport = await metrics.stop();
  await Promise.all(dialogHandlers);
  assert.deepEqual(rendererErrors, []);
  assert.deepEqual(javascriptDialogErrors, []);
  assert.equal(applicationExitReceipt?.code, 0);
  assert.equal(applicationExitReceipt?.signal, null);
  assert.equal(applicationExitReceipt?.pid, applicationProcess.pid);
  for (const event of ['will-quit', 'quit']) {
    assert.ok(lifecycleMarkers.some(marker => marker.event === event && marker.windows === 0));
  }
  for (const dialog of javascriptDialogs) {
    assert.equal(dialog.type, 'beforeunload');
    assert.equal(dialog.quit_requested, true);
    assert.ok(['accepted', 'obsolete_after_public_quit', 'closed_before_acknowledgement'].includes(dialog.disposition));
    if (dialog.disposition !== 'accepted') {
      for (const event of ['will-quit', 'quit']) {
        assert.ok(lifecycleMarkers.some((marker) => marker.event === event && marker.windows === 0), 'A late browser dialog is acceptable only with both public final-close events and zero windows');
      }
    }
  }
  if (values['disconnect-inspector-on-quit']) assert.ok(lifecycleMarkers.some((marker) => marker.event === 'inspector-detach-requested'));
}

async function writeReport(schema, extra) {
  assert.equal(await sha(harnessPath), harnessSourceSha256, 'The entry point changed during the run');
  assert.equal(await sha(driverPath), driverSourceSha256, 'The native scientific driver changed during the run');
  if (windows) {
    assert.equal(await sha(frozenBackend), windowsBackendSha, 'Frozen Windows backend changed during qualification');
    assert.deepEqual({ manifest_sha256: applicationBinding.manifest_sha256, asar_sha256: await sha(appAsar), executable_sha256: await sha(executable) }, applicationBinding);
    assert.deepEqual(windowsPickerHashes, {
      'native-win32-picker.mjs': await sha(join(dirname(driverPath), 'native-win32-picker.mjs')),
      'native-win32-picker.py': await sha(join(dirname(driverPath), 'native-win32-picker.py')),
    }, 'The real Windows picker changed during qualification');
  }
  assert.deepEqual({ measured: await sha(measuredReader), trials: await sha(trialReader) }, readerHashes, 'Independent readers changed during the run');
  await writeFile(join(output, 'result.json'), JSON.stringify({
    schema, status: 'passed', checks, timings_ms: timings,
    process_metrics: memoryReport, isolation: { app: bundle, cwd: workingDirectory, path: emptyToolPath, user_data: profile },
    process_exit: { code: 0, signal: null, captured_owned_children_remaining: 0 },
    process_inventory: recordApplicationProcesses(hostPython, output, applicationExitReceipt, ownedChildren),
    lifecycle_markers: lifecycleMarkers, debugger_drain_observed: debuggerDrainObserved,
    inspector_detached_in_will_quit: lifecycleMarkers.some((marker) => marker.event === 'inspector-detach-requested'),
    harness_source_sha256: harnessSourceSha256, native_driver_sha256: driverSourceSha256,
    application_binding: applicationBinding, reader_source_sha256: readerHashes.trials, reader_sources: readerHashes,
    ...(windows ? { windows_application_identity: windowsApplicationIdentity, windows_application_exit: windowsApplicationExitReceipt, windows_native_processes: windowsNativeProcesses, windows_native_pickers: windowsNativePickers, backend_sha256: windowsBackendSha, windows_picker_sources: windowsPickerHashes, windows_isolation: windowsEnvironment } : {}),
    javascript_dialogs: javascriptDialogs,
    root_exit_receipt: applicationExitReceipt,
    job_status_evidence: { submittedJobIds, streamConsoleEvents, snapshots: jobStatusSnapshots },
    ...extra,
  }, null, 2));
  console.log(`Assessment acceptance report: ${join(output, 'result.json')}`);
}

async function captureJobStatus(label) {
  const fields = ['id', 'status', 'job_type', 'display_name', 'progress_message', 'created_at', 'updated_at', 'completed_at'];
  const observations = submittedJobIds.map((item) => {
    const state = jobStates.get(item.id);
    const job = state?.job;
    return { ...item, observed_at_epoch_ms: state?.jobObservedAt ?? null, last_public_get: job ? Object.fromEntries(fields.filter((key) => key in job).map((key) => [key, job[key]])) : null };
  });
  const panelText = await page.getByText('Jobs', { exact: true }).evaluate((element) =>
    element.parentElement?.parentElement?.parentElement?.parentElement?.textContent ?? '');
  const snapshot = { label, at_epoch_ms: Date.now(), public_job_responses: observations, panel_text: panelText };
  jobStatusSnapshots.push(snapshot);
  await writeFile(join(output, 'job-status-evidence.json'), JSON.stringify({ submittedJobIds, streamConsoleEvents, snapshots: jobStatusSnapshots }, null, 2));
  return snapshot;
}

try {
  const launchStartedAt = performance.now();
  electronApp = await electron.launch({
    executablePath: executable, cwd: workingDirectory,
    args: [`--user-data-dir=${profile}`, ...(linux ? ['--ozone-platform=x11'] : [])],
    ...(linux || windows ? { chromiumSandbox: true } : {}),
    env: { TMPDIR: isolatedTemporaryDirectory, LANG: 'en_US.UTF-8', NODE_ENV: 'development', ELECTRON_RENDERER_URL: 'http://127.0.0.1:1/must-not-be-used',
      ...(linux ? { DISPLAY: process.env.DISPLAY, XAUTHORITY: process.env.XAUTHORITY, DBUS_SESSION_BUS_ADDRESS: process.env.DBUS_SESSION_BUS_ADDRESS,
        XDG_RUNTIME_DIR: process.env.XDG_RUNTIME_DIR, XDG_CONFIG_HOME: join(output, 'config'), XDG_CACHE_HOME: join(output, 'cache'), XDG_DATA_HOME: join(output, 'data') } : {}),
      ...(windows ? windowsEnvironment : {}), PATH: emptyToolPath },
    timeout: 180_000,
  });
  applicationProcess = electronApp.process();
  applicationProcess.once('exit', (code, signal) => {
    applicationExitReceipt = { pid: applicationProcess.pid, code, signal, at_epoch_ms: Date.now() };
    writeFileSync(join(output, 'application-exit.json'), JSON.stringify(applicationExitReceipt, null, 2));
  });
  captureLifecycle(applicationProcess.stdout);
  captureLifecycle(applicationProcess.stderr);
  if (windows) {
    windowsApplicationIdentity = await win32Native.resolveWin32ApplicationIdentity(electronApp, applicationProcess.pid, hostPython, executable);
    // The launcher remains the observed Node child. Capture its entire owned
    // tree, including the verified live Electron identity and any wrappers.
    if (windowsApplicationIdentity.pid !== applicationProcess.pid) {
      const { pid, created, executable } = windowsApplicationIdentity;
      ownedChildren.push({ pid, created, executable, frozen_worker: false });
      ownedChildren.push(...windowsApplicationIdentity.ancestry.filter(item => item.pid !== applicationProcess.pid).map(item => ({ ...item, frozen_worker: false })));
    }
    ownedChildren.push(...await launcherChildren());
  }
  await electronApp.evaluate(({ app, BrowserWindow }, disconnectInspector) => {
    const inspector = disconnectInspector ? process.getBuiltinModule('inspector') : null;
    if (disconnectInspector && typeof inspector?.close !== 'function') throw new Error('Node inspector cleanup is unavailable');
    const emit = (event) => process.stdout.write(`ASSESSMENT_ACCEPTANCE_LIFECYCLE ${JSON.stringify({ event, at_epoch_ms: Date.now(), windows: BrowserWindow.getAllWindows().length })}\n`);
    app.on('before-quit', () => emit('before-quit'));
    app.once('window-all-closed', () => emit('window-all-closed'));
    app.once('will-quit', () => {
      emit('will-quit');
      // Only detach the test's debugger after the application's guards and
      // shutdown have reached the public final lifecycle event. The monitor
      // still requires a real zero exit code and every captured child gone.
      if (inspector) {
        emit('inspector-detach-requested');
        inspector.close();
      }
    });
    app.once('quit', () => emit('quit'));
  }, values['disconnect-inspector-on-quit']);
  metrics = await startProcessMetrics({ pid: applicationPid(), python: hostPython, intervalMs: 100 });
  page = await electronApp.firstWindow();
  page.setDefaultTimeout(60_000);
  const finishFreshOpen = values['reopen-project'] ? watchFreshOpenRequests(page) : null;
  // A declared listener disables Playwright's default beforeunload handler.
  // Electron can consume that dialog while completing an already approved
  // close. Record only that known race; the real root exit remains mandatory.
  page.on('dialog', (dialog) => {
    const item = { type: dialog.type(), quit_requested: quitRequested, phase: quitRequested ? 'approved_quit' : 'normal_workflow', at_epoch_ms: Date.now(), disposition: 'pending', public_final_events_at_notification: lifecycleMarkers.filter((marker) => marker.event === 'will-quit' || marker.event === 'quit') };
    javascriptDialogs.push(item);
    const expected = item.type === 'beforeunload' && item.quit_requested;
    if (!expected) javascriptDialogErrors.push(`Unexpected ${item.type} dialog outside an approved quit`);
    const handling = Promise.resolve().then(async () => {
      if (expected && lifecycleMarkers.some((marker) => (marker.event === 'will-quit' || marker.event === 'quit') && marker.windows === 0)) {
        item.disposition = 'obsolete_after_public_quit';
        return;
      }
      await (expected ? dialog.accept() : dialog.dismiss());
      item.disposition = expected ? 'accepted' : 'unexpected_dismissed';
    }).catch((error) => {
      const message = error instanceof Error ? error.message : String(error);
      if (expected && (message.endsWith('No dialog is showing') || message.endsWith('Target page, context or browser has been closed'))) {
        item.disposition = 'closed_before_acknowledgement';
        item.transport_error = message;
      } else { item.disposition = 'failed'; javascriptDialogErrors.push(String(error)); }
    });
    dialogHandlers.push(handling);
  });
  page.on('pageerror', (error) => rendererErrors.push(String(error)));
  page.on('console', (message) => {
    const text = message.text();
    if (text.startsWith('[JobStream]')) {
      streamConsoleEvents.push({ at_epoch_ms: Date.now(), type: message.type(), text });
      if (streamConsoleEvents.length > 2000) streamConsoleEvents.shift();
    }
  });
  page.on('request', (request) => {
    if (request.method() !== 'POST') return;
    const path = new URL(request.url()).pathname;
    if (path === '/api/modeling/fit') submittedFits += 1;
    if (path === '/api/modeling/sample') submittedSamples += 1;
    if (path === '/api/modeling/assess') submittedAssessments += 1;
  });
  page.on('response', async (response) => {
    const path = new URL(response.url()).pathname;
    const match = path.match(/^\/api\/jobs\/([^/]+)(?:\/(partials|result))?$/);
    if (!match || response.request().method() !== 'GET') return;
    try {
      const payload = await response.json();
      if (!payload.success || !payload.data) return;
      const item = jobStates.get(match[1]) ?? {};
      if (match[2] === 'result') item.result = payload;
      else if (match[2] === 'partials') item.partials = payload.data;
      else { item.job = payload.data; item.jobObservedAt = Date.now(); }
      jobStates.set(match[1], item);
    } catch { /* Cancelled network bodies cannot publish accepted fit records. */ }
  });
  await page.waitForURL(url => url.protocol === 'file:', { waitUntil: 'domcontentloaded', timeout: 120_000 });
  const ready = await poll(backendStatus, (status) => status.phase === 'ready', 'packaged backend readiness', 240_000);
  timings.launch_to_authenticated_ready_ms = Math.round((performance.now() - launchStartedAt) * 100) / 100;
  const shell = await electronApp.evaluate(({ app }) => ({
    isPackaged: app.isPackaged, appPath: app.getAppPath(), cwd: process.cwd(), architecture: process.arch,
    userData: app.getPath('userData'), sessionData: app.getPath('sessionData'), executable: process.execPath,
  }));
  assert.equal(shell.isPackaged, true);
  assertSamePath(shell.appPath, appAsar);
  assertSamePath(shell.executable, executable);
  assert.equal(shell.architecture, process.arch);
  if (windows) {
    assert.equal(windowsApplicationIdentity.process_machine, 0);
    assert.equal(windowsApplicationIdentity.native_machine, expectedWindowsMachine);
  }
  assertSamePath(shell.cwd, workingDirectory);
  assertSamePath(shell.userData, profile);
  assertSamePath(shell.sessionData, profile);
  if (linux || windows) assert.equal(await electronApp.evaluate(({ app }) => app.commandLine.hasSwitch('no-sandbox')), false);
  assert.ok(page.url().startsWith('file://'));
  assert.equal(await page.evaluate(() => window.electronAPI.isDev()), false);
  const startupChildren = await processChildren();
  ownedChildren.push(...startupChildren);
  if (windows) {
    const backend = startupChildren.find(child => win32Native.sameWin32Path(child.executable, frozenBackend));
    assert.ok(backend, 'Actual bundled Windows backend must be observed before scientific work');
    windowsNativeProcesses.push({ role: 'application', phase: 'startup', ...windowsApplicationIdentity });
    await inspectNativeMachine('startup', [backend], 'backend');
  } else {
    assert.ok(ownedChildren.some((child) => child.executable.startsWith(bundle) && child.executable.endsWith('/stingray-backend')));
  }
  record('self-contained assessment beta starts with production assets and an empty tool PATH', { shell });


  if (values['reopen-project']) {
    const expectedSummary = await realpath(resolve(values['expected-summary']));
    const expectedDraft = await realpath(resolve(values['expected-draft']));
    const expected = JSON.parse(await readFile(expectedSummary, 'utf8'));
    const draft = JSON.parse(await readFile(expectedDraft, 'utf8'));
    const sourceSummaryDigest = await sha(expectedSummary);
    const sourceDraftDigest = await sha(expectedDraft);
    const sourceProject = await realpath(resolve(values['reopen-project']));
    const sourceProjectDigest = createHash('sha256').update(await readFile(sourceProject)).digest('hex');
    const opened = await timed('fresh_project_reopen_ms', () => responseAfter('/api/projects/open', () => pickFile('open', sourceProject, () => clickMenu(['File', 'Open Project...']))));
    await page.getByRole('heading', { name: 'Model Comparison', exact: true }).waitFor();
    await projectFinished();
    const region = page.getByRole('region', { name: 'PSD assessment result', exact: true });
    await region.getByText(`Result ID: ${expected.result_id}`, { exact: true }).waitFor();
    await region.getByText(/Read-only assessment snapshot/).waitFor();
    const restored = Object.values(opened.data.renderer).find((item) => item.result?.schema === 'stingray-explorer.psd-assessment-view.v1' && item.result.result_id === expected.result_id);
    assert.ok(restored);
    assert.deepEqual(restored.result, expected);
    for (const [label, value] of Object.entries(draft)) assert.equal(await page.getByLabel(label, { exact: true }).inputValue(), String(value));
    assert.equal(submittedFits, 0);
    assert.equal(submittedSamples, 0);
    assert.equal(submittedAssessments, 0);
    record('a separate fresh-profile application restores the exact assessment and unsent draft without any fitting, sampling or assessment request', { fit_posts: 0, sample_posts: 0, assessment_posts: 0 });
    for (const name of ['Compared PSD models', 'Likelihood-ratio calibration', 'Highest-outlier calibration']) await page.getByRole('img', { name, exact: true }).waitFor();
    await captureJobStatus('fresh_profile_reopened');
    await screenshot('reopened-psd-assessment.png');
    record('the read-only restored assessment renders comparison and both calibration distributions');
    if (values['exercise-unsaved-quit']) await page.getByLabel('Store assessment as', { exact: true }).fill('unsaved_fresh_quit_probe');
    await quitNormally({ protectedDraft: values['exercise-unsaved-quit'] });
    assert.equal(submittedFits, 0);
    assert.equal(submittedSamples, 0);
    assert.equal(submittedAssessments, 0);
    assert.equal(await sha(sourceProject), sourceProjectDigest);
    assert.equal(await sha(expectedSummary), sourceSummaryDigest);
    assert.equal(await sha(expectedDraft), sourceDraftDigest);
    record('fresh-profile quit exits normally and removes every captured owned child');
    await writeReport('stingray-explorer.assessment-fresh-reopen.v1', {
      fit_posts: submittedFits, sample_posts: submittedSamples, assessment_posts: submittedAssessments,
      original_project: resolve(values['reopen-project']), screenshot: join(output, 'reopened-psd-assessment.png'),
      source_project_sha256: sourceProjectDigest, source_summary_sha256: sourceSummaryDigest, source_draft_sha256: sourceDraftDigest,
      api_posts: finishFreshOpen(), protected_quit_exercised: values['exercise-unsaved-quit'],
    });
  } else {
    await timed('native_import_ms', async () => {
      if (linux || windows) {
        await navigate('/data-ingestion', 'Data Ingestion');
        await pickFile('open', fixture, () => page.getByRole('button', { name: 'Browse Files', exact: true }).click());
      } else {
        await pickFile('open', fixture, () => clickMenu(['File', 'Open Data File...']));
      }
      await page.getByLabel('Event list name for assessment_observation.evt', { exact: true }).fill('assessment_observation');
      const [delivery] = await Promise.all([
        page.waitForResponse(async response => {
          if (new URL(response.url()).pathname !== '/api/data/' || response.request().method() !== 'GET' || response.status() !== 200) return false;
          const payload = await response.json();
          return payload.success && payload.data?.some(row => row.name === 'assessment_observation');
        }, { timeout: 120_000 }),
        page.getByRole('button', { name: 'Load Event List', exact: true }).click(),
      ]);
      const event = (await delivery.json()).data.find(row => row.name === 'assessment_observation');
      assert.equal(event.n_events, 3518);
      assert.ok(event.dataset_id);
      fixtureSummary.dataset_id = event.dataset_id;
    });
    record('native import reads measured RXTE M82 FITS telemetry through signed grants', fixtureSummary);
    await navigate('/quicklook/avg-power-spectrum', 'Averaged Power Spectrum');
    await page.getByRole('button', { name: 'Event list', exact: true }).click();
    await choose('Event list', /assessment_observation/);
    await page.getByLabel('Time bin dt (s)', { exact: true }).fill('0.125');
    await page.getByLabel('Segment size (s)', { exact: true }).fill('8');
    await choose('Normalization', 'leahy');
    await page.getByLabel('Store as (optional)', { exact: true }).fill('assessment_psd');
    const spectrum = await responseAfter('/api/spectrum/averaged-power-spectrum', () => page.getByRole('button', { name: 'Compute', exact: true }).click());
    assert.ok(spectrum.data.result_id);
    assert.equal(spectrum.data.inputs[0].dataset_id, fixtureSummary.dataset_id);
    assert.equal(spectrum.data.n_averaged, 12);
    await writeFile(parentSummaryPath, JSON.stringify(spectrum.data));
    await exportProduct('ecsv', parentExport, spectrum.data);
    fixtureSummary = { ...fixtureSummary, ...JSON.parse(execFileSync(hostPython,
      [measuredReader, '--root', root, '--mission-file', fixture, '--parent', parentSummaryPath, '--export', parentExport], { encoding: 'utf8', windowsHide: true })) };
    record('packaged science creates an original measured averaged PSD matching direct Stingray and independent FFT', fixtureSummary);

    await navigate('/modeling/mle', 'Maximum Likelihood Fitting');
    await choose('Stored power spectrum', /^assessment_psd /);
    await choose('Model preset', 'Power law + constant');
    await page.getByLabel('Minimum frequency (Hz)', { exact: true }).fill('0.25');
    await page.getByLabel('Maximum frequency (Hz)', { exact: true }).fill('3');
    await page.getByLabel('Maximum iterations', { exact: true }).fill('1000');
    await page.getByLabel('Optimizer starts', { exact: true }).fill('3');
    await setParameter('Noise level', 2, 0.01, 100);
    await setParameter('Continuum amplitude', 0, 0, 0, true);
    await setParameter('Continuum index', 1, 1, 1, true);
    const nullFit = await timed('null_fit_ms', () => fit('native_null_fit'));
    const expectedMean = nullFit.power.reduce((sum, value) => sum + value, 0) / nullFit.power.length;
    assert.ok(Math.abs(nullFit.parameters.find((row) => row.name === 'noise').value - expectedMean) <= 1e-6 * Math.max(1, expectedMean));
    assert.equal(nullFit.parent.result_id, spectrum.data.result_id);
    await writeFile(join(output, 'expected-null-fit.json'), JSON.stringify(nullFit));
    await choose('Model preset', 'Power law + Lorentzian + constant');
    await setParameter('Lorentzian peak height', 0.5, 0, 10);
    await setParameter('Lorentzian centroid (Hz)', 1.5, 0.5, 2.75);
    await setParameter('Lorentzian FWHM (Hz)', 0.5, 0.25, 2);
    const alternativeFit = await timed('alternative_fit_ms', () => fit('native_alternative_fit'));
    assert.equal(alternativeFit.parent.result_id, spectrum.data.result_id);
    assert.equal(alternativeFit.parameters.filter((row) => !row.fixed).length, 4);
    assert.deepEqual(alternativeFit.freq, nullFit.freq);
    assert.deepEqual(alternativeFit.power, nullFit.power);
    await writeFile(join(output, 'expected-alternative-fit.json'), JSON.stringify(alternativeFit));
    record('actual frozen continuum and four-free-parameter Lorentzian fits preserve the exact same scientific inputs', { null_fit_id: nullFit.result_id, alternative_fit_id: alternativeFit.result_id, source_result_id: spectrum.data.result_id });

    await navigate('/modeling/mcmc', 'MCMC Fitting');
    await choose('Stored fit', /^native_null_fit /);
    await page.getByRole('button', { name: 'Use fit bounds as uniform priors', exact: true }).click();
    await choose('Noise level prior', 'Log-uniform');
    await page.getByLabel('Noise level lower prior bound', { exact: true }).fill('0.5');
    await page.getByLabel('Noise level upper prior bound', { exact: true }).fill('5');
    const posterior = await timed('null_posterior_sampling_ms', () => sample('native_null_posterior'));
    assert.equal(posterior.diagnostics.status, 'adequate');
    assert.equal(posterior.diagnostics.reliable, true);
    assert.equal(posterior.display.full_chain_diagnostics_verified, true);
    assert.equal(posterior.parent_fit.result_id, nullFit.result_id);
    record('real frozen MCMC supplies an adequate verified continuum posterior', { result_id: posterior.result_id, retained_draws: posterior.display.original_draws });
    await timed('null_posterior_export_ms', () => exportProduct('json', posteriorBaselineExport, posterior));

    await clickMenu(['Analysis', 'Modeling', 'Model Comparison']);
    await page.getByRole('heading', { name: 'Model Comparison', exact: true }).waitFor();
    await choose('Null continuum fit', 'native_null_fit');
    await choose('Continuum plus Lorentzian fit', 'native_alternative_fit');
    await choose('Null posterior', 'native_null_posterior');
    assert.ok(2 * (640 + 1) * nullFit.freq.length * 3 * 200 <= 500_000_000, 'Native calibration must satisfy actual fitted-bin work admission');
    const assessment = await timed('assessment_ms', () => assess('native_psd_assessment'));
    assert.equal(assessment.schema, 'stingray-explorer.psd-assessment-view.v1');
    assert.equal(assessment.null_fit.result_id, nullFit.result_id);
    assert.equal(assessment.alternative_fit.result_id, alternativeFit.result_id);
    assert.equal(assessment.null_posterior.result_id, posterior.result_id);
    assert.equal(assessment.source_spectrum.result_id, spectrum.data.result_id);
    assert.equal(assessment.display.original_trials, 640);
    assert.ok(assessment.trials.index.length <= 512);
    assert.ok(assessment.trials.index.length < assessment.display.original_trials);
    assert.equal(assessment.display.export_full_trials_available, true);
    assert.equal(assessment.display.full_calibration_verified, true);
    assert.ok(assessment.trials.success.some(Boolean), 'Positive native acceptance requires a successful replicated fit');
    assert.equal(assessment.tail.lrt.total_trials, 640);
    assert.equal(assessment.tail.highest_outlier.total_trials, 640);
    assert.deepEqual(assessment.settings.requested, {
      null_fit_name: nullFit.name, expected_null_fit_id: nullFit.result_id,
      alternative_fit_name: alternativeFit.name, expected_alternative_fit_id: alternativeFit.result_id,
      posterior_name: posterior.name, expected_posterior_id: posterior.result_id,
      output_name: 'native_psd_assessment', simulations: 640, seed: 2026111511,
      max_iterations: 200, starts: 3,
    });
    await writeFile(expectedSummaryPath, JSON.stringify(assessment));
    const region = page.getByRole('region', { name: 'PSD assessment result', exact: true });
    await region.getByText(assessment.status === 'complete' ? 'Complete conditional calibration' : 'Qualified assessment', { exact: true }).waitFor();
    for (const name of ['Compared PSD models', 'Likelihood-ratio calibration', 'Highest-outlier calibration']) await page.getByRole('img', { name, exact: true }).waitFor();
    await captureJobStatus('assessment_completed');
    await poll(async () => {
      const allTerminal = submittedJobIds.every(({ id }) => jobStates.get(id)?.job?.status === 'completed');
      return allTerminal && (await processChildren()).every(child => !child.frozen_worker) && await page.getByText('No active jobs', { exact: true }).isVisible();
    }, Boolean, 'public completed-job reconciliation and frozen workers gone', 60_000);
    const quiescentJobs = await captureJobStatus('assessment_completed_quiescent');
    for (const observation of quiescentJobs.public_job_responses) {
      assert.equal(observation.last_public_get?.status, 'completed', `Public job ${observation.id} must be terminal before the completed view is captured`);
    }
    assert.ok(quiescentJobs.panel_text.includes('No active jobs'), 'The job sidebar must reconcile completed scientific work rather than retain stale active progress');
    assert.equal((await processChildren()).filter((child) => child.frozen_worker).length, 0, 'No scientific worker may remain active after completed assessment quiescence');
    await screenshot('completed-psd-assessment.png');
    record('native Model Comparison menu runs a frozen assessment and renders both posterior-predictive distributions', { result_id: assessment.result_id, native_menu_path: ['Analysis', 'Modeling', 'Model Comparison'], original_trials: assessment.display.original_trials, displayed_trials: assessment.trials.index.length });

    await timed('baseline_json_export_ms', () => exportProduct('json', baselineExport, assessment));
    record('full-trial JSON export establishes a pre-save independent reference');
    await navigate('/modeling/comparison', 'Model Comparison');
    await region.getByText(`Result ID: ${assessment.result_id}`, { exact: true }).waitFor();
    await configureAssessment('native_cancelled_assessment', { simulations: 256, iterations: 300, seed: 2026111519 });
    const cancelled = await responseAfter('/api/modeling/assess', () => page.getByRole('button', { name: 'Assess QPO candidate', exact: true }).click());
    submittedJobIds.push({ kind: 'cancelled_psd_assessment', id: cancelled.data.job_id });
    const cancellable = await poll(async () => {
      const job = jobRecord(cancelled.data.job_id)?.job;
      return job?.status === 'running' ? processChildren() : [];
    }, (children) => children.some(newFrozenWorker), 'running cancellable frozen assessment worker');
    await verifyFrozenWorkers(cancellable, 'cancelled-assessment');
    ownedChildren.push(...cancellable);
    await timed('assessment_cancellation_ms', async () => {
      await page.getByRole('button', { name: 'Cancel assessment', exact: true }).click();
      await poll(() => jobStates.get(cancelled.data.job_id)?.job?.status, (status) => status === 'cancelled', 'cancelled assessment receipt');
      await poll(() => liveChildren(cancellable.filter((child) => child.frozen_worker)), (remaining) => remaining.length === 0, 'cancelled assessment worker gone');
    });
    await region.getByText(`Result ID: ${assessment.result_id}`, { exact: true }).waitFor();
    record('cancelling a real frozen assessment worker preserves the completed calibration');
    await navigate('/quicklook/light-curve', 'Light Curve');
    await navigate('/modeling/comparison', 'Model Comparison');
    await region.getByText(`Result ID: ${assessment.result_id}`, { exact: true }).waitFor();
    const draft = { 'Store assessment as': 'unsent_next_assessment', Simulations: 64, 'Maximum iterations': 200, 'Deterministic starts': 3, 'Random seed': 2026111521 };
    for (const [label, value] of Object.entries(draft)) await page.getByLabel(label, { exact: true }).fill(String(value));
    const expectedDraftPath = join(output, 'expected-assessment-draft.json');
    await writeFile(expectedDraftPath, JSON.stringify(draft));
    record('completed assessment survives navigation beside a distinct unsubmitted simulation draft');

    await timed('project_save_ms', async () => {
      await responseAfter('/api/projects/save', () => pickFile('save', project, () => clickMenu(['File', 'Save'])));
      await projectFinished();
    });
    const originalDigest = createHash('sha256').update(await readFile(project)).digest('hex');
    await responseAfter('/api/projects/save', () => pickFile('save', projectCopy, () => clickMenu(['File', 'Save As...'])));
    await projectFinished();
    assert.equal(createHash('sha256').update(await readFile(project)).digest('hex'), originalDigest);
    record('native Save and Save As retain calibration products without overwriting the original snapshot');

    const beforeOpen = { fits: submittedFits, samples: submittedSamples, assessments: submittedAssessments };
    const guard = page.getByRole('dialog', { name: 'Unsaved analysis work', exact: true });
    await timed('clean_restart_ms', async () => {
      await page.getByRole('button', { name: 'Restart Python backend', exact: true }).click();
      await poll(async () => {
        if (await guard.isVisible()) throw new Error('A saved assessment unexpectedly needs an unsaved-work decision');
        return backendStatus();
      }, (status) => status.phase === 'ready' && status.generation > ready.generation, 'clean assessment restart', 240_000);
    });
    await projectFinished();
    if (windows) {
      const descendants = await processChildren();
      const restarted = descendants.find(child => win32Native.sameWin32Path(child.executable, frozenBackend));
      assert.ok(restarted, 'Actual restarted Windows backend must be observed before reopening');
      const initial = windowsNativeProcesses.find(item => item.phase === 'startup' && item.role === 'backend');
      assert.ok(initial.pid !== restarted.pid || initial.created !== restarted.created, 'Restart must replace the backend process identity');
      await inspectNativeMachine('restart', [restarted], 'backend');
      ownedChildren.push(...descendants);
    }
    assert.deepEqual({ fits: submittedFits, samples: submittedSamples, assessments: submittedAssessments }, beforeOpen);
    const reopened = await timed('project_reopen_ms', () => responseAfter('/api/projects/open', () => pickFile('open', projectCopy, () => clickMenu(['File', 'Open Project...']))));
    await page.getByRole('heading', { name: 'Model Comparison', exact: true }).waitFor();
    await projectFinished();
    await region.getByText(`Result ID: ${assessment.result_id}`, { exact: true }).waitFor();
    await region.getByText(/Read-only assessment snapshot/).waitFor();
    for (const [label, value] of Object.entries(draft)) assert.equal(await page.getByLabel(label, { exact: true }).inputValue(), String(value));
    const restored = Object.values(reopened.data.renderer).find((item) => item.result?.schema === 'stingray-explorer.psd-assessment-view.v1' && item.result.result_id === assessment.result_id);
    assert.ok(restored, 'Saved renderer records must retain the bounded assessment view');
    assert.deepEqual(restored.result, assessment);
    assert.deepEqual({ fits: submittedFits, samples: submittedSamples, assessments: submittedAssessments }, beforeOpen);
    await captureJobStatus('same_profile_reopened_after_backend_restart');
    await screenshot('reopened-psd-assessment.png');
    record('clean restart and native reopen preserve exact assessment views and drafts without recalculation');

    for (const [format, destination] of Object.entries(exports)) await timed(`${format}_export_ms`, () => exportProduct(format, destination, assessment));
    const readback = JSON.parse(execFileSync(hostPython, [trialReader,
      '--baseline', baselineExport, '--null-fit', join(output, 'expected-null-fit.json'), '--alternative-fit', join(output, 'expected-alternative-fit.json'), '--summary', expectedSummaryPath,
      '--posterior', posteriorBaselineExport,
      ...Object.entries(exports).flatMap(([format, path]) => ['--export', `${format}=${path}`])], { encoding: 'utf8', windowsHide: true }));
    assert.equal(readback.status, 'passed');
    assert.equal(readback.trials, 640);
    assert.deepEqual({ fits: submittedFits, samples: submittedSamples, assessments: submittedAssessments }, beforeOpen);
    record('reopened ECSV, JSON and FITS preserve all trial statistics, fitted parameters and metadata with independent Gamma checks', readback);
    await navigate('/modeling/comparison', 'Model Comparison');
    await page.getByLabel('Store assessment as', { exact: true }).fill('unsaved_final_assessment_draft');
    await quitNormally({ protectedDraft: true });
    assert.deepEqual({ fits: submittedFits, samples: submittedSamples, assessments: submittedAssessments }, beforeOpen);
    record('protected quit exits normally and removes every captured owned child');
    await writeReport('stingray-explorer.assessment-workflow.v1', {
      fixture: fixtureSummary, artifacts: { project, projectCopy, expectedSummaryPath, expectedDraftPath, parentSummaryPath, parentExport, baselineExport, posteriorBaselineExport, exports,
        screenshot: join(output, 'completed-psd-assessment.png'), reopenedScreenshot: join(output, 'reopened-psd-assessment.png') },
    });
  }
} catch (error) {
  memoryReport = await metrics?.stop().catch(() => null);
  const renderer = page && !page.isClosed() ? await page.evaluate(async () => ({
    url: location.href, backendStatus: await window.electronAPI.getBackendStatus(),
    dialogs: [...document.querySelectorAll('[role="dialog"]')].map((element) => element.textContent),
  })).catch(() => null) : null;
  await writeFile(join(output, 'result.json'), JSON.stringify({
    status: 'failed', checks, timings_ms: timings, process_metrics: memoryReport, renderer, rendererErrors, error: String(error),
    lifecycle_markers: lifecycleMarkers, debugger_drain_observed: debuggerDrainObserved,
    javascript_dialogs: javascriptDialogs, javascript_dialog_errors: javascriptDialogErrors, root_exit_receipt: applicationExitReceipt,
    inspector_detached_in_will_quit: lifecycleMarkers.some((marker) => marker.event === 'inspector-detach-requested'),
    ...(windows ? { windows_application_identity: windowsApplicationIdentity, windows_application_exit: windowsApplicationExitReceipt, windows_native_processes: windowsNativeProcesses, windows_native_pickers: windowsNativePickers, backend_sha256: windowsBackendSha, windows_picker_sources: windowsPickerHashes, windows_isolation: windowsEnvironment } : {}),
  }, null, 2));
  if (page && !page.isClosed()) await page.screenshot({ path: join(output, 'failure.png'), fullPage: true }).catch(() => {});
  throw error;
} finally {
  try {
    if (electronApp && !successfulQuit) {
      ownedChildren.push(...await processChildren().catch(() => []));
      if (windows) ownedChildren.push(...await launcherChildren().catch(() => []));
      await electronApp.evaluate(({ app }) => { app.exit(1); }).catch(() => {});
      if (windows && applicationProcess.exitCode === null && applicationProcess.signalCode === null) applicationProcess.kill();
      if (ownedChildren.length) execFileSync(hostPython, ['-c',
        'import json,psutil,sys\nowned=[]\nfor item in json.loads(sys.argv[1]):\n try:\n  p=psutil.Process(item["pid"])\n  if p.create_time()==item["created"] and p.is_running(): p.terminate(); owned.append(p)\n except psutil.NoSuchProcess: pass\n_,alive=psutil.wait_procs(owned,timeout=3)\nfor p in alive:\n try: p.kill()\n except psutil.NoSuchProcess: pass\npsutil.wait_procs(alive,timeout=3)', JSON.stringify(ownedChildren)], { stdio: 'pipe', windowsHide: true });
    }
  } finally {
    try { await windowsExitWatcher?.stop(); }
    finally { await metrics?.stop().catch(() => {}); }
  }
}
