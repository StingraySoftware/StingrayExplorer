/**
 * Real packaged observation simulation, recovery, restoration and export acceptance.
 * Only the native file chooser's path selection is automated. The app receives
 * an empty PATH and unrelated cwd/profile; scientific workers and HTTP are real.
 */
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { appendFileSync, writeFileSync } from 'node:fs';
import { mkdir, mkdtemp, readFile, readdir, realpath, writeFile } from 'node:fs/promises';
import { createRequire } from 'node:module';
import { basename, dirname, join, resolve } from 'node:path';
import { tmpdir } from 'node:os';
import { fileURLToPath } from 'node:url';
import { parseArgs } from 'node:util';
import { startProcessMetrics } from './process_metrics.mjs';
import { recordApplicationProcesses, watchFreshOpenRequests } from './native_evidence.mjs';
import { nativeMacosPicker } from './native-macos-picker.mjs';

const { values } = parseArgs({ options: {
  app: { type: 'string' },
  python: { type: 'string' },
  'tools-dir': { type: 'string' },
  output: { type: 'string' },
  root: { type: 'string' },
  'app-manifest-sha256': { type: 'string' },
  'package-executable-sha256': { type: 'string' }, 'package-asar-sha256': { type: 'string' },
  'package-backend-sha256': { type: 'string' },
  'reopen-project': { type: 'string' },
  'expected-summary': { type: 'string' },
  'expected-draft': { type: 'string' },
  'exercise-unsaved-quit': { type: 'boolean', default: false },
  'disconnect-inspector-on-quit': { type: 'boolean', default: false },
} });
assert.ok(values.app, 'Pass --app with the actual packaged macOS application or Windows executable/package directory');
const windows = process.platform === 'win32';
assert.ok(windows || process.platform === 'darwin', 'This packaged acceptance requires the actual macOS or Win32 file chooser');
assert.match(values['app-manifest-sha256'] ?? '', /^[a-f0-9]{64}$/, 'Pass --app-manifest-sha256 from the strict immutable-app build proof');
if (windows) {
  assert.ok(values.python && values['tools-dir'], 'Pass the independently qualified native Windows Python and pinned Playwright tools');
  for (const flag of ['package-executable-sha256', 'package-asar-sha256', 'package-backend-sha256']) {
    assert.match(values[flag] ?? '', /^[a-f0-9]{64}$/, `Pass --${flag} from the exact packaged application proof`);
  }
}
const win32 = windows ? await import('./native-win32-picker.mjs') : null;
const expectedWindowsMachine = windows ? win32.expectedWin32NativeMachine() : null;
const root = values.root ? resolve(values.root) : resolve(dirname(fileURLToPath(import.meta.url)), '..');
const { bundle, executable, asar: appAsarPath, backend: frozenBackend } = windows
  ? await win32.win32Bundle(values.app)
  : await (async () => {
      const bundle = await realpath(resolve(values.app));
      const binaries = await readdir(join(bundle, 'Contents/MacOS'));
      assert.equal(binaries.length, 1);
      return { bundle, executable: join(bundle, 'Contents/MacOS', binaries[0]),
        asar: join(bundle, 'Contents/Resources/app.asar'), backend: join(bundle, 'Contents/Resources/python-backend/stingray-backend') };
    })();
const harnessPath = fileURLToPath(import.meta.url);
const harnessSourceSha256 = createHash('sha256').update(await readFile(harnessPath)).digest('hex');
async function windowsPickerBinding() {
  return Object.fromEntries(await Promise.all(['native-win32-picker.mjs', 'native-win32-picker.py'].map(async name => [name,
    createHash('sha256').update(await readFile(join(dirname(harnessPath), name))).digest('hex')])));
}
const windowsPickerSources = windows ? await windowsPickerBinding() : null;
const requireProject = createRequire(join(root, 'package.json'));
const requireTools = values['tools-dir']
  ? createRequire(join(resolve(values['tools-dir']), 'package.json')) : requireProject;
const { _electron: electron } = requireTools('playwright');
const outputCandidate = values.output ? resolve(values.output) : await mkdtemp(join(tmpdir(), 'stingray-simulator-workflow-'));
await mkdir(outputCandidate, { recursive: true });
const output = await realpath(outputCandidate);
const workingDirectory = join(output, 'isolated-working-directory');
const emptyToolPath = join(output, 'empty-tool-path');
const profile = join(output, 'chromium-profile');
const isolatedTemporaryDirectory = join(output, 'isolated-tmp');
await Promise.all([workingDirectory, emptyToolPath, ...(!windows ? [isolatedTemporaryDirectory] : [])].map((path) => mkdir(path)));
const hostPython = values.python ? resolve(values.python) : join(root, '.pixi/envs/default/bin/python');
const isolatedEnvironment = windows ? await win32.win32Isolation(hostPython, output) : { TMPDIR: isolatedTemporaryDirectory };
const project = join(output, 'simulator-workspace.srproj');
const projectCopy = join(output, 'simulator-workspace-copy.srproj');
const expectedSummaryPath = join(output, 'expected-simulator-summary.json');
const expectedDraftPath = join(output, 'expected-simulator-drafts.json');
const readerPath = join(root, 'e2e/check_simulator_exports.py');
const readerSourceSha256 = createHash('sha256').update(await readFile(readerPath)).digest('hex');
const applicationBinding = {
  manifest_sha256: values['app-manifest-sha256'] ?? null,
  asar_sha256: createHash('sha256').update(await readFile(appAsarPath)).digest('hex'),
  executable_sha256: createHash('sha256').update(await readFile(executable)).digest('hex'),
};
const backendSha256 = windows ? createHash('sha256').update(await readFile(frozenBackend)).digest('hex') : null;
if (windows) {
  assert.equal(applicationBinding.executable_sha256, values['package-executable-sha256'], 'Unexpected packaged Windows application executable');
  assert.equal(applicationBinding.asar_sha256, values['package-asar-sha256'], 'Unexpected packaged Windows ASAR');
  assert.equal(backendSha256, values['package-backend-sha256'], 'Unexpected packaged Windows backend executable');
}
const missionSource = join(root, 'files/data/xte_gx_test.evt.gz');
const missionRate = JSON.parse(execFileSync(hostPython, ['-B', '-c', `
import json, stingray
from astropy.io import fits
from tests.mission_rxte import OBSERVATION, observed_window
measured = observed_window(((.03,.035),))
assert len(measured.time) == 1
with fits.open(OBSERVATION) as hdus:
    header = hdus['XTE_SE'].header
# The declared 5 ms bin is the conditional rate anchor for the historical
# 200 counts/s stress experiment, not the mean M82 count rate.
print(json.dumps({'photons': len(measured.time), 'time_s':float(measured.time[0]),
  'interval_s':[.03,.035], 'bin_width_s':.005, 'mean_rate': len(measured.time)/.005,
  'mission':str(measured.mission),'instrument':str(measured.instr),
  'object':header['OBJECT'],'date_obs':header['DATE-OBS'],'obs_id':header.get('OBS_ID',header.get('OBSID')),
  'timesys':str(measured.timesys),'timeref':str(measured.timeref),'mjdref':str(measured.mjdref),
  'stingray':stingray.__version__}))
`], { cwd: join(root, 'python-backend'), encoding: 'utf8' }));
assert.equal(missionRate.mean_rate, 200);
const missionChecksum = createHash('sha256').update(await readFile(missionSource)).digest('hex');
assert.equal(missionChecksum, '34fe9cbfe71bf89b5bec24e93adc113557c3a09349e90f51476beb8a24bfbf6d');
const exportPaths = (name) => Object.fromEntries(['ecsv', 'json', 'fits'].map((format) => [format, join(output, `${name}.${format}`)]));
const observationExports = exportPaths('generated-observation');
const recoveryExports = exportPaths('recovery-trials');
const observationBaseline = join(output, 'generated-observation-baseline.json');
const recoveryBaseline = join(output, 'recovery-baseline.json');
const nativeRecipe = {
  duration: 128, dt: 1 / 16, mean_rate: missionRate.mean_rate, red_rms: 0.1, red_timescale: 2,
  qpo_rms: 0.15, qpo_frequency: 4, qpo_fwhm: 0.5, segment_size: 8,
  gti: null, generate_events: true,
};
const nativeRecovery = {
  calibration_trials: 64, null_trials: 160, injection_trials: 160,
  injection_rms: [0.05, 0.2], alpha: 0.05,
  min_freq: 2, max_freq: 6, seed: 2026111607, max_iterations: 200, starts: 3,
  parameters: {
    noise: { value: 2, lower: 0.001, upper: 100, fixed: false },
    continuum_amplitude: { value: 0, lower: 0, upper: 0, fixed: true },
    continuum_index: { value: 1, lower: 1, upper: 1, fixed: true },
    lorentzian_amplitude: { value: 1, lower: 0, upper: 50, fixed: false },
    lorentzian_frequency: { value: 4, lower: 2, upper: 6, fixed: false },
    lorentzian_fwhm: { value: 0.5, lower: 0.125, upper: 1.5, fixed: false },
  },
};
const nativeTrialCount = nativeRecovery.calibration_trials + nativeRecovery.null_trials
  + nativeRecovery.injection_trials * nativeRecovery.injection_rms.length;
assert.equal(nativeTrialCount, 544);
assert.ok(2 * nativeTrialCount * (nativeRecipe.duration / nativeRecipe.dt) <= 4_000_000);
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
let windowsApplicationIdentity = null;
let windowsApplicationExitWatcher = null;
let windowsApplicationExitReceipt = null;
let submittedFits = 0;
let submittedSamples = 0;
let submittedAssessments = 0;
let submittedGenerations = 0;
let submittedRecoveries = 0;
let submittedOtherScience = 0;
const scientificCounterKeys = ['fits', 'samples', 'assessments', 'generations', 'recoveries', 'other_scientific'];
const scientificPostSnapshots = [];
const scientificRequests = [];
function scientificPosts(label) {
  const snapshot = { label, at_epoch_ms: Date.now(), fits: submittedFits, samples: submittedSamples, assessments: submittedAssessments, generations: submittedGenerations, recoveries: submittedRecoveries, other_scientific: submittedOtherScience };
  scientificPostSnapshots.push(snapshot);
  return snapshot;
}
function scientificPostCounts(snapshot = scientificPostSnapshots.at(-1)) {
  return Object.fromEntries(scientificCounterKeys.map((key) => [key, snapshot[key]]));
}
function assertNoScientificPostsSince(before, label) {
  const after = scientificPosts(label);
  for (const key of scientificCounterKeys) assert.equal(after[key], before[key], `${label}: unexpected ${key} POST`);
}
let electronApp;
let applicationProcess;
let page;
let metrics;
let memoryReport;
let successfulQuit = false;
let ownedChildren = [];
const windowsNativeProcesses = [];
const windowsNativePickers = [];

function samePackagedPath(actual, expected) {
  return windows ? win32.sameWin32Path(actual, expected) : actual === expected;
}

function isPackagedBackend(child) {
  return windows ? samePackagedPath(child.executable, frozenBackend)
    : child.executable.startsWith(bundle) && child.executable.endsWith('/stingray-backend');
}

async function recordWindowsNativeProcesses(role, processes) {
  if (!windows) return;
  assert.ok(processes.length > 0, `Expected observed packaged Windows ${role} process`);
  const expectedExecutable = role === 'application' ? executable : frozenBackend;
  for (const candidate of processes) assert.ok(samePackagedPath(candidate.executable, expectedExecutable));
  const inspected = await win32.inspectWin32Processes(hostPython, processes);
  assert.equal(inspected.length, processes.length);
  for (const item of inspected) {
    assert.ok(samePackagedPath(item.executable, expectedExecutable));
    assert.equal(item.process_machine, 0, `Windows ${role} process is emulated`);
    assert.equal(item.native_machine, expectedWindowsMachine, `Windows ${role} process is not native ${process.arch}`);
    if (!windowsNativeProcesses.some(previous => previous.role === role && previous.pid === item.pid && previous.created === item.created)) {
      windowsNativeProcesses.push({ role, ...item });
    }
  }
}

async function assertPackagedWorkers(children) {
  const workers = children.filter(child => child.frozen_worker);
  assert.ok(workers.length > 0, 'Expected observed actual frozen scientific worker');
  assert.ok(workers.every(child => windows ? isPackagedBackend(child) : child.executable.startsWith(bundle)));
  await recordWindowsNativeProcesses('worker', workers);
}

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
      if (line.startsWith('SIMULATOR_ACCEPTANCE_LIFECYCLE ')) {
        const marker = JSON.parse(line.slice('SIMULATOR_ACCEPTANCE_LIFECYCLE '.length));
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

async function selectDialog(kind, path, action) {
  if (windows) {
    const receipt = await win32.nativeWin32Picker(hostPython, windowsApplicationIdentity.pid, path, action, kind === 'save');
    const rootProcess = windowsNativeProcesses.find(item => item.role === 'application');
    assert.ok(rootProcess, 'Native Windows dialog must belong to the independently observed application');
    assert.equal(receipt.pid, rootProcess.pid);
    assert.equal(receipt.created, rootProcess.created);
    assert.ok(receipt.owner_hwnd && receipt.dialog_hwnd && receipt.closed);
    windowsNativePickers.push(receipt);
  } else {
    await nativeMacosPicker(applicationProcess.pid, path, action, kind === 'save');
  }
}

async function importMissionRateSource() {
  const name = 'measured_m82_rate_source';
  let imported;
  const observe = async response => {
    if (new URL(response.url()).pathname !== '/api/data/' || response.request().method() !== 'GET') return;
    const body = await response.json().catch(() => null);
    const candidate = Array.isArray(body?.data) && body.data.find(item => item.name === name);
    if (candidate) imported = candidate;
  };
  page.on('response', observe);
  try {
    await selectDialog('open', missionSource, () => clickMenu(['File', 'Open Data File...']));
    await page.getByLabel('Event list name for ' + basename(missionSource), { exact: true }).fill(name);
    await page.getByRole('button', { name: 'Load Event List', exact: true }).click();
    const source = await poll(() => imported, item => Boolean(item?.dataset_id), 'actual imported M82 event catalogue', 180_000);
    assert.equal(source.n_events, 3518);
    return { name, dataset_id: source.dataset_id, sha256: missionChecksum, ...missionRate };
  } finally { page.off('response', observe); }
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

async function processChildren(pid = windowsApplicationIdentity?.pid ?? applicationProcess.pid) {
  return JSON.parse(execFileSync(hostPython, ['-c',
    'import json,psutil,sys\nitems=[]\nfor p in psutil.Process(int(sys.argv[1])).children(recursive=True):\n try:\n  args=p.cmdline(); items.append({"pid":p.pid,"created":p.create_time(),"executable":p.exe(),"frozen_worker":"--multiprocessing-fork" in args})\n except (psutil.NoSuchProcess,psutil.AccessDenied): pass\nprint(json.dumps(items))',
    String(pid)], { encoding: 'utf8' }));
}

async function liveChildren(children) {
  return JSON.parse(execFileSync(hostPython, ['-c',
    'import json,psutil,sys\nremaining=[]\nfor item in json.load(sys.stdin):\n try:\n  p=psutil.Process(item["pid"])\n  if p.create_time()==item["created"] and p.is_running() and p.status()!=psutil.STATUS_ZOMBIE: remaining.append(item["pid"])\n except psutil.NoSuchProcess: pass\nprint(json.dumps(remaining))'], { input: JSON.stringify(children), encoding: 'utf8' }));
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
    (children) => children.some((child) => child.frozen_worker), 'frozen fitting worker');
  await assertPackagedWorkers(worker);
  ownedChildren.push(...worker);
  const completed = await poll(() => jobRecord(started.data.job_id), (item) => Boolean(item?.result), 'frozen fit result', 240_000);
  assert.equal(completed.result.success, true);
  const result = completed.result.data;
  await page.getByRole('region', { name: 'PSD fit result', exact: true }).getByText(`Result ID: ${result.result_id}`, { exact: true }).waitFor();
  return result;
}


async function selectSimulatorTab(name) {
  await page.getByRole('tab', { name, exact: true }).click();
}

async function configureObservation(name, recipe = nativeRecipe, seed = 2026111603) {
  await selectSimulatorTab('Generate observation');
  const fields = {
    'Store observation as': name, 'Duration (s)': recipe.duration, 'Time bin (s)': recipe.dt,
    'Mean rate (counts/s)': recipe.mean_rate, 'Red-noise fractional rms': recipe.red_rms,
    'Red-noise timescale (s)': recipe.red_timescale, 'Oscillator fractional rms': recipe.qpo_rms,
    'Oscillator centroid (Hz)': recipe.qpo_frequency, 'Latent oscillator FWHM (Hz)': recipe.qpo_fwhm,
    'PSD segment length (s)': recipe.segment_size, 'Observation seed': seed,
    'Good-time intervals (s)': recipe.gti === null ? '' : JSON.stringify(recipe.gti),
  };
  for (const [label, value] of Object.entries(fields)) await page.getByLabel(label, { exact: true }).fill(String(value));
  await page.getByRole('checkbox', { name: 'Generate event list', exact: true }).setChecked(recipe.generate_events);
}

async function configureRecovery(name, settings = nativeRecovery) {
  await selectSimulatorTab('Injection recovery');
  const fields = {
    'Store recovery as': name, 'Calibration trials': settings.calibration_trials,
    'Held-out null trials': settings.null_trials, 'Trials per injection level': settings.injection_trials,
    'Injection rms levels': settings.injection_rms.join(', '), 'Tail probability alpha': settings.alpha,
    'Recovery seed': settings.seed,
  };
  for (const [label, value] of Object.entries(fields)) await page.getByLabel(label, { exact: true }).fill(String(value));
  if (!await page.getByLabel('Minimum fit frequency (Hz)', { exact: true }).isVisible()) {
    await page.getByRole('button', { name: 'Fit and search controls', exact: true }).click();
  }
  for (const [label, value] of Object.entries({
    'Minimum fit frequency (Hz)': settings.min_freq, 'Maximum fit frequency (Hz)': settings.max_freq,
    'Maximum iterations': settings.max_iterations, 'Deterministic starts': settings.starts,
  })) await page.getByLabel(label, { exact: true }).fill(String(value));
  const labels = {
    noise: 'Noise level', continuum_amplitude: 'Continuum amplitude', continuum_index: 'Continuum index',
    lorentzian_amplitude: 'Lorentzian peak height', lorentzian_frequency: 'Lorentzian centroid (Hz)', lorentzian_fwhm: 'Lorentzian FWHM (Hz)',
  };
  for (const [key, parameter] of Object.entries(settings.parameters)) {
    await setParameter(labels[key], parameter.value, parameter.lower, parameter.upper, parameter.fixed);
  }
}

async function assertDraftInputs(fields) {
  for (const [label, value] of Object.entries(fields)) {
    if (typeof value === 'boolean') assert.equal(await page.getByRole('checkbox', { name: label, exact: true }).isChecked(), value);
    else assert.equal(await page.getByLabel(label, { exact: true }).inputValue(), String(value));
  }
}

async function inspectRestoredSimulator(renderer, expected, drafts) {
  await selectSimulatorTab('Generate observation');
  const observation = page.getByRole('region', { name: 'Simulated observation result', exact: true });
  await observation.getByText(`Result ID: ${expected.observation.result_id}`, { exact: true }).waitFor();
  await observation.getByText(/^Read-only simulated observation snapshot/).waitFor();
  assertRendererRecord(renderer, expected.observation);
  await assertDraftInputs(drafts.observation);
  for (const plot of ['Simulated light curve', 'Generated power spectrum']) {
    await page.getByRole('img', { name: plot, exact: true }).locator('.js-plotly-plot').waitFor();
  }
  await selectSimulatorTab('Injection recovery');
  const recovery = page.getByRole('region', { name: 'Injection recovery result', exact: true });
  await recovery.getByText(`Result ID: ${expected.recovery.result_id}`, { exact: true }).waitFor();
  await recovery.getByText(/^Read-only injection-recovery snapshot/).waitFor();
  assertRendererRecord(renderer, expected.recovery);
  await assertDraftInputs(drafts.recovery);
  for (const plot of ['Recovery likelihood statistics', 'Recovery fractions']) {
    await page.getByRole('img', { name: plot, exact: true }).locator('.js-plotly-plot').waitFor();
  }
}

async function runScientificJob({ endpoint, button, kind, timeout = 600_000 }) {
  const started = await responseAfter(endpoint, () => page.getByRole('button', { name: button, exact: true }).click());
  assert.ok(started.data.job_id, `${kind} must use a real background worker`);
  submittedJobIds.push({ kind, id: started.data.job_id });
  const workers = await poll(async () => {
    jobRecord(started.data.job_id);
    return processChildren();
  }, (children) => children.some((child) => child.frozen_worker), `${kind} frozen scientific worker`);
  await assertPackagedWorkers(workers);
  ownedChildren.push(...workers);
  const completed = await poll(() => jobRecord(started.data.job_id), (item) => Boolean(item?.result), `${kind} complete result`, timeout);
  assert.equal(completed.result.success, true);
  return completed.result.data;
}

async function quiescentScientificJobs(label) {
  await poll(async () => {
    const statuses = submittedJobIds.map((row) => jobStates.get(row.id)?.job?.status);
    const panelText = await page.getByText('Jobs', { exact: true }).evaluate((element) =>
      element.parentElement?.parentElement?.parentElement?.parentElement?.textContent ?? '');
    const workers = (await processChildren()).filter((child) => child.frozen_worker);
    return { statuses, panelText, workers };
  }, ({ statuses, panelText, workers }) => statuses.every((status) => ['completed', 'cancelled'].includes(status))
      && (panelText.includes('No active jobs') || (statuses.length === 0 && panelText.includes('No jobs running or completed')))
      && workers.length === 0,
  'terminal public job responses, reconciled sidebar and zero frozen workers', 60_000);
  return captureJobStatus(label);
}

function assertRendererRecord(renderer, expected) {
  const restored = Object.values(renderer).find((item) => item.result?.schema === expected.schema && item.result.result_id === expected.result_id);
  assert.ok(restored, `Missing restored ${expected.schema} ${expected.result_id}`);
  assert.deepEqual(restored.result, expected);
}

async function independentReadback({ baseline, summary, paths, related = {} }) {
  const report = JSON.parse(execFileSync(hostPython, [readerPath,
    '--baseline', baseline, '--summary', summary,
    ...Object.entries(related).flatMap(([role, path]) => ['--related', `${role}=${path}`]),
    ...Object.entries(paths).flatMap(([format, path]) => ['--export', `${format}=${path}`]),
  ], { encoding: 'utf8' }));
  assert.equal(report.status, 'passed');
  return report;
}

async function exportProduct(format, destination, product, { eventDataset = false } = {}) {
  await clickMenu(['File', 'Export...']);
  await page.getByRole('tab', { name: 'Export / conversion', exact: true }).waitFor();
  await page.getByRole('combobox', { name: 'Loaded object', exact: true }).click();
  assert.equal(await page.getByRole('option', { name: /^native_cancelled_recovery / }).count(), 0, 'A cancelled worker must not publish an exportable recovery');
  await page.getByRole('option', { name: new RegExp(`^${product.name} `) }).click();
  await choose('Format', format.toUpperCase());
  await selectDialog('save', destination, () => page.getByRole('button', { name: 'Choose destination', exact: true }).click());
  const response = await responseAfter('/api/utilities/io/export', () => page.getByRole('button', { name: 'Export', exact: true }).click());
  if (eventDataset) {
    assert.equal(response.data.object_type, 'event_list');
    assert.equal(response.data.object_name, product.name);
    // The original dataset lineage is stable, while the newest history entry
    // identifies the actual authenticated backend that performed this export.
    const native = JSON.parse(await readFile(destination, 'utf8'));
    assert.deepEqual(native.metadata.event_export_history.at(-1), response.data.result_identity);
  } else assert.equal(response.data.result_id, product.result_id);
  assert.equal(response.data.verified, true);
  return response;
}

async function screenshot(name) {
  const viewport = await page.evaluate(() => ({ width: innerWidth, height: innerHeight }));
  await page.setViewportSize({ width: 1660, height: 4200 });
  await page.getByRole('heading', { name: 'Simulator', exact: true }).scrollIntoViewIfNeeded();
  await page.screenshot({ path: join(output, name), fullPage: true });
  await page.setViewportSize(viewport);
}

async function quitNormally({ protectedDraft = false } = {}) {
  const currentChildren = await processChildren();
  ownedChildren.push(...currentChildren);
  if (windows) {
    ownedChildren.push(...await processChildren(applicationProcess.pid));
    await recordWindowsNativeProcesses('backend', currentChildren.filter(child => isPackagedBackend(child) && !child.frozen_worker));
  }
  const guard = page.getByRole('dialog', { name: 'Unsaved analysis work', exact: true });
  await timed('protected_quit_ms', async () => {
    quitRequested = true;
    await electronApp.evaluate(({ app }) => { app.quit(); });
    if (protectedDraft) await guard.getByRole('button', { name: 'Discard changes and continue', exact: true }).click();
    const exit = await poll(async () => {
      if (!protectedDraft && await guard.isVisible().catch(() => false)) throw new Error('A freshly reopened saved Simulator workspace unexpectedly requires an unsaved-work decision');
      return { code: applicationProcess.exitCode, signal: applicationProcess.signalCode };
    }, (status) => status.code !== null || status.signal !== null, 'normal Simulator application quit');
    assert.equal(exit.code, 0);
    assert.equal(exit.signal, null);
    if (windows) {
      windowsApplicationExitReceipt = await windowsApplicationExitWatcher.wait();
      assert.equal(windowsApplicationExitReceipt.pid, windowsApplicationIdentity.pid);
      assert.equal(windowsApplicationExitReceipt.created, windowsApplicationIdentity.created);
      assert.ok(samePackagedPath(windowsApplicationExitReceipt.executable, windowsApplicationIdentity.executable));
      assert.equal(windowsApplicationExitReceipt.process_machine, 0);
      assert.equal(windowsApplicationExitReceipt.native_machine, expectedWindowsMachine);
      assert.equal(windowsApplicationExitReceipt.code, 0);
      assert.equal(windowsApplicationExitReceipt.signal, null);
    }
    await poll(() => liveChildren(ownedChildren), (remaining) => remaining.length === 0, 'all captured Simulator children gone', 20_000);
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
    assert.ok(lifecycleMarkers.some((marker) => marker.event === event && marker.windows === 0), `The actual normal exit requires public ${event} with zero windows`);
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
  assert.equal(createHash('sha256').update(await readFile(harnessPath)).digest('hex'), harnessSourceSha256, 'The acceptance harness changed during the run');
  assert.equal(createHash('sha256').update(await readFile(readerPath)).digest('hex'), readerSourceSha256, 'The independent reader changed during the run');
  assert.equal(createHash('sha256').update(await readFile(appAsarPath)).digest('hex'), applicationBinding.asar_sha256, 'The packaged application changed during the run');
  assert.equal(createHash('sha256').update(await readFile(executable)).digest('hex'), applicationBinding.executable_sha256, 'The packaged executable changed during the run');
  if (windows) {
    assert.equal(createHash('sha256').update(await readFile(frozenBackend)).digest('hex'), backendSha256, 'The packaged Windows backend changed during the run');
    assert.deepEqual(await windowsPickerBinding(), windowsPickerSources, 'The actual Windows picker helpers changed during the run');
  }
  await writeFile(join(output, 'result.json'), JSON.stringify({
    schema, status: 'passed', checks, timings_ms: timings,
    process_metrics: memoryReport, isolation: { app: bundle, cwd: workingDirectory, path: emptyToolPath, user_data: profile },
    process_exit: { code: 0, signal: null, captured_owned_children_remaining: 0 },
    process_inventory: recordApplicationProcesses(hostPython, output, applicationExitReceipt, ownedChildren),
    lifecycle_markers: lifecycleMarkers, debugger_drain_observed: debuggerDrainObserved,
    inspector_detached_in_will_quit: lifecycleMarkers.some((marker) => marker.event === 'inspector-detach-requested'),
    harness_source_sha256: harnessSourceSha256,
    reader_source_sha256: readerSourceSha256,
    application_binding: applicationBinding,
    ...(windows ? { backend_sha256: backendSha256, windows_native_processes: windowsNativeProcesses, windows_application_exit: windowsApplicationExitReceipt, windows_native_pickers: windowsNativePickers, windows_picker_sources: windowsPickerSources } : {}),
    scientific_post_snapshots: scientificPostSnapshots,
    scientific_requests: scientificRequests,
    javascript_dialogs: javascriptDialogs,
    root_exit_receipt: applicationExitReceipt,
    job_status_evidence: { submittedJobIds, streamConsoleEvents, snapshots: jobStatusSnapshots },
    ...extra,
  }, null, 2));
  console.log(`Simulator acceptance report: ${join(output, 'result.json')}`);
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
    args: [`--user-data-dir=${profile}`],
    ...(windows ? { chromiumSandbox: true } : {}),
    env: { ...isolatedEnvironment, PATH: emptyToolPath, LANG: 'en_US.UTF-8', NODE_ENV: 'development', ELECTRON_RENDERER_URL: 'http://127.0.0.1:1/must-not-be-used' },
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
    // Playwright's ChildProcess may be cmd.exe. Bind the actual packaged
    // browser independently before native picker, worker and memory evidence.
    windowsApplicationIdentity = await win32.resolveWin32ApplicationIdentity(electronApp, applicationProcess.pid, hostPython, executable);
    assert.equal(windowsApplicationIdentity.process_machine, 0, 'Windows application process is emulated');
    assert.equal(windowsApplicationIdentity.native_machine, expectedWindowsMachine, `Windows application process is not native ${process.arch}`);
    windowsNativeProcesses.push({ role: 'application', ...windowsApplicationIdentity });
    if (windowsApplicationIdentity.pid !== applicationProcess.pid) {
      const { pid, created, executable } = windowsApplicationIdentity;
      ownedChildren.push({ pid, created, executable });
      ownedChildren.push(...windowsApplicationIdentity.ancestry.filter(item => item.pid !== applicationProcess.pid));
    }
    ownedChildren.push(...await processChildren(applicationProcess.pid));
    windowsApplicationExitWatcher = await win32.watchWin32ApplicationExit(windowsApplicationIdentity, hostPython, output);
  }
  await electronApp.evaluate(({ app, BrowserWindow }, disconnectInspector) => {
    const inspector = disconnectInspector ? process.getBuiltinModule('inspector') : null;
    if (disconnectInspector && typeof inspector?.close !== 'function') throw new Error('Node inspector cleanup is unavailable');
    const emit = (event) => process.stdout.write(`SIMULATOR_ACCEPTANCE_LIFECYCLE ${JSON.stringify({ event, at_epoch_ms: Date.now(), windows: BrowserWindow.getAllWindows().length })}\n`);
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
  metrics = await startProcessMetrics({ pid: windows ? windowsApplicationIdentity.pid : applicationProcess.pid, python: hostPython, intervalMs: 100 });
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
    const known = ['/api/modeling/fit', '/api/modeling/sample', '/api/modeling/assess', '/api/simulator/generate', '/api/simulator/recover'];
    if (path === '/api/modeling/fit') submittedFits += 1;
    if (path === '/api/modeling/sample') submittedSamples += 1;
    if (path === '/api/modeling/assess') submittedAssessments += 1;
    if (path === '/api/simulator/generate') submittedGenerations += 1;
    if (path === '/api/simulator/recover') submittedRecoveries += 1;
    if (known.includes(path)) scientificRequests.push({ path, at_epoch_ms: Date.now(), body: request.postDataJSON() });
    else if (['/api/lightcurve/', '/api/spectrum/', '/api/modeling/', '/api/simulator/', '/api/data/', '/api/timing/', '/api/correlation/', '/api/varenergy/', '/api/deadtime/', '/api/utilities/statistics/', '/api/utilities/gti/', '/api/utilities/misc/'].some((prefix) => path.startsWith(prefix))) {
      submittedOtherScience += 1;
      scientificRequests.push({ path, at_epoch_ms: Date.now() });
    }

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
  const ready = await poll(backendStatus, (status) => status.phase === 'ready', 'packaged backend readiness', 240_000);
  timings.launch_to_authenticated_ready_ms = Math.round((performance.now() - launchStartedAt) * 100) / 100;
  const shell = await electronApp.evaluate(({ app }) => ({
    isPackaged: app.isPackaged, appPath: app.getAppPath(), cwd: process.cwd(), architecture: process.arch,
    userData: app.getPath('userData'), sessionData: app.getPath('sessionData'), executable: process.execPath,
    ...(process.platform === 'win32' ? { noSandbox: app.commandLine.hasSwitch('no-sandbox') } : {}),
  }));
  assert.equal(shell.isPackaged, true);
  assert.ok(samePackagedPath(shell.appPath, appAsarPath), 'Actual packaged ASAR path');
  assert.ok(samePackagedPath(shell.executable, executable), 'Actual packaged application executable path');
  assert.equal(shell.architecture, process.arch);
  assert.ok(samePackagedPath(shell.cwd, workingDirectory), 'Actual isolated working directory');
  assert.ok(samePackagedPath(shell.userData, profile), 'Actual isolated user data path');
  assert.ok(samePackagedPath(shell.sessionData, profile), 'Actual isolated session data path');
  if (windows) assert.equal(shell.noSandbox, false, 'Windows Chromium sandbox must remain enabled');
  assert.ok(page.url().startsWith('file://'));
  assert.equal(await page.evaluate(() => window.electronAPI.isDev()), false);
  const children = await processChildren();
  if (windows) ownedChildren.push(...children);
  else ownedChildren = children;
  const backendProcesses = children.filter(isPackagedBackend);
  assert.ok(backendProcesses.length > 0, 'Actual packaged backend must be running');
  if (windows) await recordWindowsNativeProcesses('backend', backendProcesses.filter(child => !child.frozen_worker));
  record('self-contained assessment beta starts with production assets and an empty tool PATH', { shell });


  if (values['reopen-project']) {
    assert.ok(values['expected-summary'] && values['expected-draft'], 'Fresh reopening requires explicit expected summary and draft files');
    const expected = JSON.parse(await readFile(resolve(values['expected-summary']), 'utf8'));
    const drafts = JSON.parse(await readFile(resolve(values['expected-draft']), 'utf8'));
    const sourceProject = await realpath(resolve(values['reopen-project']));
    const sourceProjectDigest = createHash('sha256').update(await readFile(sourceProject)).digest('hex');
    const beforeOpen = scientificPosts('fresh_ready_before_open');
    for (const key of scientificCounterKeys) assert.equal(beforeOpen[key], 0);
    const opened = await timed('fresh_project_reopen_ms', () => responseAfter('/api/projects/open', () => selectDialog('open', sourceProject, () => clickMenu(['File', 'Open Project...']))));
    await page.getByRole('heading', { name: 'Simulator', exact: true }).waitFor();
    await projectFinished();
    await inspectRestoredSimulator(opened.data.renderer, expected, drafts);
    assertNoScientificPostsSince(beforeOpen, 'fresh_views_and_separate_drafts_restored');
    record('a separate fresh-profile application restores both exact Simulator results and distinct unsent drafts without scientific submissions', {
      observation_result_id: expected.observation.result_id, recovery_result_id: expected.recovery.result_id,
      scientific_posts: scientificPostCounts(),
    });
    await quiescentScientificJobs('fresh_profile_reopened');
    await screenshot('reopened-injection-recovery.png');
    await selectSimulatorTab('Generate observation');
    await screenshot('reopened-simulated-observation.png');
    await selectSimulatorTab('Injection recovery');
    record('read-only restored observations and recovery render their full scientific plots with no active jobs');
    if (values['exercise-unsaved-quit']) await page.getByLabel('Store recovery as', { exact: true }).fill('unsaved_fresh_quit_probe');
    await quitNormally({ protectedDraft: values['exercise-unsaved-quit'] });
    assertNoScientificPostsSince(beforeOpen, 'fresh_actual_quit');
    assert.equal(createHash('sha256').update(await readFile(sourceProject)).digest('hex'), sourceProjectDigest);
    record('fresh-profile quit exits normally and removes every captured owned child');
    await writeReport('stingray-explorer.simulator-fresh-reopen.v1', {
      scientific_posts: scientificPostCounts(), source_project_sha256: sourceProjectDigest, api_posts: finishFreshOpen(),
      original_project: sourceProject, expected_summary: resolve(values['expected-summary']), expected_draft: resolve(values['expected-draft']),
      protected_quit_exercised: values['exercise-unsaved-quit'],
      screenshots: { observation: join(output, 'reopened-simulated-observation.png'), recovery: join(output, 'reopened-injection-recovery.png') },
    });
  } else {
    const missionInput = await importMissionRateSource();
    record('actual checksum-verified M82 mission input and declared conditional count rate', missionInput);
    await clickMenu(['Analysis', 'Simulator']);
    await page.getByRole('heading', { name: 'Simulator', exact: true }).waitFor();
    await configureObservation('native_observation');
    const observation = await timed('observation_generation_ms', () => runScientificJob({
      endpoint: '/api/simulator/generate', button: 'Generate observation', kind: 'simulated_observation',
    }));
    assert.equal(observation.schema, 'stingray-explorer.simulated-observation-view.v1');
    assert.equal(observation.name, 'native_observation');
    const sentGeneration = scientificRequests.find((item) => item.path === '/api/simulator/generate').body;
    assert.deepEqual(sentGeneration, { output_name: 'native_observation', recipe: nativeRecipe, seed: 2026111603, background: true });
    const { background: generationBackground, ...generationRequest } = sentGeneration;
    assert.equal(generationBackground, true);
    assert.deepEqual(observation.settings.requested, generationRequest);
    assert.equal(observation.display.original_bins, 2048);
    assert.ok(observation.time.length <= 1024 && observation.time.length < observation.display.original_bins);
    assert.equal(observation.display.full_record_verified, true);
    assert.equal(observation.display.full_data_included, false);
    assert.equal(observation.display.export_full_product_available, true);
    assert.equal(observation.display.event_times_included, false);
    assert.ok(observation.display.original_events > 0 && observation.display.original_events <= 100_000);
    assert.equal(observation.display.original_events, observation.diagnostics.realized_observed_counts);
    assert.deepEqual(observation.recipe.requested, nativeRecipe);
    assert.equal(observation.psd.status, 'available');
    assert.equal(observation.psd.data.m, 16);
    assert.equal(observation.psd.data.df, 0.125);
    for (const key of ['lightcurve', 'events', 'spectrum']) assert.ok(observation.native_outputs[key]?.result_id, `Missing generated native ${key}`);
    assert.equal(new Set([observation.result_id, ...Object.values(observation.native_outputs).filter(Boolean).map((item) => item.result_id)]).size, 4);
    const observationRegion = page.getByRole('region', { name: 'Simulated observation result', exact: true });
    await observationRegion.getByText(`Result ID: ${observation.result_id}`, { exact: true }).waitFor();
    for (const name of ['Simulated light curve', 'Generated power spectrum']) await page.getByRole('img', { name, exact: true }).locator('.js-plotly-plot').waitFor();
    await quiescentScientificJobs('observation_generated');
    await screenshot('completed-simulated-observation.png');
    record('the native Simulator generates complete Poisson counts and optional events in a frozen worker with bounded rate and PSD previews', {
      result_id: observation.result_id, original_bins: observation.display.original_bins,
      displayed_bins: observation.time.length, observed_events: observation.display.original_events,
      native_outputs: observation.native_outputs, native_menu_path: ['Analysis', 'Simulator'],
    });

    await navigate('/quicklook/avg-power-spectrum', 'Averaged Power Spectrum');
    await page.getByRole('button', { name: 'Light curve', exact: true }).click();
    await choose('Light curve', new RegExp(observation.native_outputs.lightcurve.name));
    await page.getByLabel('Segment size (s)', { exact: true }).fill(String(nativeRecipe.segment_size));
    await choose('Normalization', 'leahy');
    await page.getByLabel('Store as (optional)', { exact: true }).fill('native_generated_psd');
    const spectrum = await timed('original_psd_ms', async () => (await responseAfter('/api/spectrum/averaged-power-spectrum', () => page.getByRole('button', { name: 'Compute', exact: true }).click())).data);
    assert.notEqual(spectrum.result_id, observation.native_outputs.spectrum.result_id);
    assert.deepEqual(spectrum.freq, observation.psd.data.freq);
    assert.deepEqual(spectrum.power, observation.psd.data.power);
    assert.equal(spectrum.n_segments, 16);
    await navigate('/modeling/mle', 'Maximum Likelihood Fitting');
    await choose('Stored power spectrum', /^native_generated_psd /);
    await choose('Model preset', 'Constant noise');
    await page.getByLabel('Minimum frequency (Hz)', { exact: true }).fill('2');
    await page.getByLabel('Maximum frequency (Hz)', { exact: true }).fill('6');
    await setParameter('Noise level', 2, 0.001, 100);
    const fitted = await timed('generated_psd_fit_ms', () => fit('native_generated_psd_fit'));
    assert.equal(fitted.parent.result_id, spectrum.result_id);
    assert.equal(fitted.freq.length, 33);
    const expectedNoise = fitted.power.reduce((sum, value) => sum + value, 0) / fitted.power.length;
    assert.ok(Math.abs(fitted.parameters[0].value - expectedNoise) <= 1e-6 * Math.max(1, expectedNoise));
    const fittedPath = join(output, 'expected-generated-fit.json');
    await writeFile(fittedPath, JSON.stringify(fitted));
    record('the generated native count light curve creates an identical original PSD and a real fitted spectrum with an independent analytic noise optimum', {
      lightcurve_result_id: observation.native_outputs.lightcurve.result_id, spectrum_result_id: spectrum.result_id,
      fit_result_id: fitted.result_id, fitted_bins: fitted.freq.length,
    });

    await clickMenu(['Analysis', 'Simulator']);
    await page.getByRole('heading', { name: 'Simulator', exact: true }).waitFor();
    await selectSimulatorTab('Injection recovery');
    await choose('Stored observation', /^native_observation(?: |$)/);
    await configureRecovery('native_recovery');
    assert.ok(nativeTrialCount * fitted.freq.length * nativeRecovery.starts * nativeRecovery.max_iterations * 2 <= 500_000_000);
    const recovery = await timed('injection_recovery_ms', () => runScientificJob({
      endpoint: '/api/simulator/recover', button: 'Run injection recovery', kind: 'qpo_recovery',
    }));
    assert.equal(recovery.schema, 'stingray-explorer.qpo-recovery-view.v1');
    assert.equal(recovery.parent_observation.result_id, observation.result_id);
    const sentRecovery = scientificRequests.find((item) => item.path === '/api/simulator/recover').body;
    assert.equal(sentRecovery.observation_name, observation.name);
    assert.equal(sentRecovery.expected_observation_id, observation.result_id);
    assert.equal(sentRecovery.output_name, 'native_recovery');
    assert.equal(sentRecovery.background, true);
    for (const [key, value] of Object.entries(nativeRecovery)) assert.deepEqual(sentRecovery[key], value, `Captured recovery ${key}`);
    assert.equal(sentRecovery.localization_tolerance_hz ?? null, null);
    const { background: recoveryBackground, ...recoveryRequest } = sentRecovery;
    assert.equal(recoveryBackground, true);
    assert.deepEqual(recovery.settings.requested, { ...recoveryRequest, localization_tolerance_hz: null });
    assert.equal(recovery.display.original_trials, nativeTrialCount);
    assert.equal(recovery.display.original_bins, 2048);
    assert.equal(recovery.display.original_frequency_bins, 33);
    assert.ok(recovery.axes.time.length <= 1024 && recovery.axes.time.length < 2048);
    assert.equal(recovery.display.full_data_included, false);
    assert.equal(recovery.display.trajectory_matrices_included, false);
    assert.equal('counts' in recovery.trials, false);
    assert.equal('latent_rate' in recovery.trials, false);
    assert.ok(recovery.trials.index.length <= 512 && recovery.trials.index.length < nativeTrialCount);
    assert.equal(recovery.display.full_record_verified, true);
    assert.equal(recovery.display.export_full_product_available, true);
    assert.deepEqual(recovery.effective_injection_rms, nativeRecovery.injection_rms);
    assert.equal(recovery.threshold.calibration_trials, nativeRecovery.calibration_trials);
    assert.equal(recovery.threshold.comparison, 'strict_greater_than');
    assert.equal(recovery.metrics.heldout_null.total_trials, nativeRecovery.null_trials);
    for (const metric of recovery.metrics.injected) {
      assert.equal(metric.total_trials, nativeRecovery.injection_trials);
      assert.equal(metric.localized_recovery.total_trials, nativeRecovery.injection_trials);
    }
    const recoveryRegion = page.getByRole('region', { name: 'Injection recovery result', exact: true });
    await recoveryRegion.getByText(`Result ID: ${recovery.result_id}`, { exact: true }).waitFor();
    for (const name of ['Recovery likelihood statistics', 'Recovery fractions']) await page.getByRole('img', { name, exact: true }).locator('.js-plotly-plot').waitFor();
    await quiescentScientificJobs('recovery_completed');
    await screenshot('completed-injection-recovery.png');
    record('a real frozen recovery worker retains 544 disjoint calibration, held-out null and injected trials beyond the bounded display', {
      result_id: recovery.result_id, parent_result_id: observation.result_id,
      original_trials: recovery.display.original_trials, displayed_trials: recovery.trials.index.length,
      threshold: recovery.threshold, metrics: recovery.metrics, failures: recovery.failures,
    });
    const expected = { observation, recovery };
    await writeFile(expectedSummaryPath, JSON.stringify(expected));
    const observationSummaryPath = join(output, 'expected-observation-summary.json');
    const recoverySummaryPath = join(output, 'expected-recovery-summary.json');
    await writeFile(observationSummaryPath, JSON.stringify(observation));
    await writeFile(recoverySummaryPath, JSON.stringify(recovery));
    await timed('observation_baseline_export_ms', () => exportProduct('json', observationBaseline, observation));
    await timed('recovery_baseline_export_ms', () => exportProduct('json', recoveryBaseline, recovery));
    const relatedBaseline = {
      lightcurve: join(output, 'native-lightcurve.json'), events: join(output, 'native-events.json'),
      spectrum: join(output, 'native-generated-psd.json'), analysis_spectrum: join(output, 'native-original-psd.json'), fit: fittedPath,
    };
    const related = {
      lightcurve: join(output, 'reopened-native-lightcurve.json'), events: join(output, 'reopened-native-events.json'),
      spectrum: join(output, 'reopened-native-generated-psd.json'), analysis_spectrum: join(output, 'reopened-native-original-psd.json'), fit: fittedPath,
    };
    await exportProduct('json', relatedBaseline.lightcurve, observation.native_outputs.lightcurve);
    const originalEventStatus = await backendStatus();
    assert.equal(originalEventStatus.phase, 'ready');
    const originalEventExport = await exportProduct('json', relatedBaseline.events, observation.native_outputs.events, { eventDataset: true });
    assert.deepEqual(originalEventExport.data.result_identity, observation.native_outputs.events);
    await exportProduct('json', relatedBaseline.spectrum, observation.native_outputs.spectrum);
    await exportProduct('json', relatedBaseline.analysis_spectrum, spectrum);
    record('pre-save complete JSON exports bind both Simulator products to their native counts, events, original spectrum and fitted result');

    await clickMenu(['Analysis', 'Simulator']);
    await selectSimulatorTab('Injection recovery');
    await recoveryRegion.getByText(`Result ID: ${recovery.result_id}`, { exact: true }).waitFor();
    await configureRecovery('native_cancelled_recovery', { ...nativeRecovery, calibration_trials: 128, null_trials: 128, injection_trials: 128, seed: 2026111619, max_iterations: 300 });
    const cancelled = await responseAfter('/api/simulator/recover', () => page.getByRole('button', { name: 'Run injection recovery', exact: true }).click());
    submittedJobIds.push({ kind: 'cancelled_qpo_recovery', id: cancelled.data.job_id });
    const cancellable = await poll(async () => jobRecord(cancelled.data.job_id)?.job?.status === 'running' ? processChildren() : [],
      (children) => children.some((child) => child.frozen_worker), 'running cancellable frozen recovery worker');
    if (windows) await assertPackagedWorkers(cancellable);
    ownedChildren.push(...cancellable);
    await timed('recovery_cancellation_ms', async () => {
      await page.getByRole('button', { name: 'Cancel recovery', exact: true }).click();
      await poll(() => jobStates.get(cancelled.data.job_id)?.job?.status, (status) => status === 'cancelled', 'cancelled recovery receipt');
      await poll(() => liveChildren(cancellable.filter((child) => child.frozen_worker)), (remaining) => remaining.length === 0, 'cancelled recovery worker gone');
    });
    await recoveryRegion.getByText(`Result ID: ${recovery.result_id}`, { exact: true }).waitFor();
    record('cancelling an actual frozen recovery worker leaves the completed experiment intact without publishing partial results');

    await navigate('/quicklook/light-curve', 'Light Curve');
    await clickMenu(['Analysis', 'Simulator']);
    await page.getByRole('heading', { name: 'Simulator', exact: true }).waitFor();
    const drafts = {
      observation: { 'Store observation as': 'unsent_next_observation', 'Duration (s)': 64, 'Observation seed': 2026111623, 'Generate event list': false },
      recovery: { 'Store recovery as': 'unsent_next_recovery', 'Calibration trials': 64, 'Held-out null trials': 32,
        'Trials per injection level': 32, 'Injection rms levels': '0.1, 0.25', 'Recovery seed': 2026111627 },
    };
    for (const [tab, fields] of [['Generate observation', drafts.observation], ['Injection recovery', drafts.recovery]]) {
      await selectSimulatorTab(tab);
      for (const [label, value] of Object.entries(fields)) {
        if (typeof value === 'boolean') await page.getByRole('checkbox', { name: label, exact: true }).setChecked(value);
        else await page.getByLabel(label, { exact: true }).fill(String(value));
      }
    }
    await writeFile(expectedDraftPath, JSON.stringify(drafts));
    await recoveryRegion.getByText(`Result ID: ${recovery.result_id}`, { exact: true }).waitFor();
    record('both completed results survive navigation beside distinct unsubmitted observation and recovery drafts');
    await timed('project_save_ms', async () => {
      await responseAfter('/api/projects/save', () => selectDialog('save', project, () => clickMenu(['File', 'Save'])));
      await projectFinished();
    });
    const originalDigest = createHash('sha256').update(await readFile(project)).digest('hex');
    await responseAfter('/api/projects/save', () => selectDialog('save', projectCopy, () => clickMenu(['File', 'Save As...'])));
    await projectFinished();
    assert.equal(createHash('sha256').update(await readFile(project)).digest('hex'), originalDigest);
    record('native Save and Save As preserve the original snapshot and both full products with separate drafts');

    const beforeOpen = scientificPosts('before_backend_restart');
    const guard = page.getByRole('dialog', { name: 'Unsaved analysis work', exact: true });
    await timed('clean_restart_ms', async () => {
      await page.getByRole('button', { name: 'Restart Python backend', exact: true }).click();
      await poll(async () => {
        if (await guard.isVisible()) throw new Error('A saved Simulator workspace unexpectedly needs an unsaved-work decision');
        return backendStatus();
      }, (status) => status.phase === 'ready' && status.generation > ready.generation, 'clean Simulator backend restart', 240_000);
    });
    await projectFinished();
    assertNoScientificPostsSince(beforeOpen, 'after_backend_restart');
    const reopened = await timed('project_reopen_ms', () => responseAfter('/api/projects/open', () => selectDialog('open', projectCopy, () => clickMenu(['File', 'Open Project...']))));
    await page.getByRole('heading', { name: 'Simulator', exact: true }).waitFor();
    await projectFinished();
    await inspectRestoredSimulator(reopened.data.renderer, expected, drafts);
    assertNoScientificPostsSince(beforeOpen, 'after_both_views_and_drafts_reopened');
    await captureJobStatus('same_profile_reopened_after_backend_restart');
    await screenshot('reopened-injection-recovery.png');
    await selectSimulatorTab('Generate observation');
    await screenshot('reopened-simulated-observation.png');
    record('clean restart and native reopen restore exact full-product views and distinct drafts without scientific recomputation');

    for (const [kind, paths, product] of [['observation', observationExports, observation], ['recovery', recoveryExports, recovery]]) {
      for (const [format, destination] of Object.entries(paths)) await timed(`${kind}_${format}_export_ms`, () => exportProduct(format, destination, product));
    }
    await exportProduct('json', related.lightcurve, observation.native_outputs.lightcurve);
    const restoredEventStatus = await backendStatus();
    assert.equal(restoredEventStatus.phase, 'ready');
    assert.ok(restoredEventStatus.generation > originalEventStatus.generation);
    const restoredEventExport = await exportProduct('json', related.events, observation.native_outputs.events, { eventDataset: true });
    const restoredEventIdentity = restoredEventExport.data.result_identity;
    assert.equal(restoredEventIdentity.name, observation.native_outputs.events.name);
    assert.equal(restoredEventIdentity.result_id, observation.native_outputs.events.result_id);
    assert.notEqual(restoredEventIdentity.backend_session_id, originalEventExport.data.result_identity.backend_session_id);
    await exportProduct('json', related.spectrum, observation.native_outputs.spectrum);
    await exportProduct('json', related.analysis_spectrum, spectrum);
    for (const role of ['lightcurve', 'spectrum', 'analysis_spectrum']) {
      assert.equal(await readFile(related[role], 'utf8'), await readFile(relatedBaseline[role], 'utf8'), `The restored native ${role} must preserve exact export bytes`);
    }
    const observationReadback = await independentReadback({ baseline: observationBaseline, summary: observationSummaryPath, paths: observationExports, related: { ...related, event_baseline: relatedBaseline.events } });
    const recoveryReadback = await independentReadback({ baseline: recoveryBaseline, summary: recoverySummaryPath, paths: recoveryExports, related: { observation: observationBaseline } });
    assert.equal(await readFile(observationExports.json, 'utf8'), await readFile(observationBaseline, 'utf8'));
    assert.equal(await readFile(recoveryExports.json, 'utf8'), await readFile(recoveryBaseline, 'utf8'));
    assertNoScientificPostsSince(beforeOpen, 'after_all_complete_exports_and_independent_readback');
    record('reopened ECSV, JSON and FITS preserve all observation bins, event times and full recovery trajectories with independent stochastic and FFT checks', {
      observation: observationReadback, recovery: recoveryReadback, baseline_json_byte_identical: true,
      native_event_export_receipts: {
        original: { identity: originalEventExport.data.result_identity, generation: originalEventStatus.generation },
        restored: { identity: restoredEventIdentity, generation: restoredEventStatus.generation },
      },
    });
    await clickMenu(['Analysis', 'Simulator']);
    await selectSimulatorTab('Injection recovery');
    await page.getByLabel('Store recovery as', { exact: true }).fill('unsaved_final_recovery_draft');
    await quitNormally({ protectedDraft: true });
    assertNoScientificPostsSince(beforeOpen, 'after_actual_protected_quit');
    assert.equal(createHash('sha256').update(await readFile(missionSource)).digest('hex'), missionChecksum);
    record('protected quit exits normally and removes every captured owned child');
    await writeReport('stingray-explorer.simulator-workflow.v1', {
      mission_input: missionInput, recipe: nativeRecipe, recovery_settings: nativeRecovery,
      artifacts: { project, projectCopy, expectedSummaryPath, expectedDraftPath,
        observationBaseline, recoveryBaseline, observationExports, recoveryExports, relatedBaseline, related,
        observationScreenshot: join(output, 'completed-simulated-observation.png'), recoveryScreenshot: join(output, 'completed-injection-recovery.png'),
        reopenedObservationScreenshot: join(output, 'reopened-simulated-observation.png'), reopenedRecoveryScreenshot: join(output, 'reopened-injection-recovery.png') },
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
    application_binding: applicationBinding, harness_source_sha256: harnessSourceSha256, reader_source_sha256: readerSourceSha256,
    ...(windows ? { backend_sha256: backendSha256, windows_native_processes: windowsNativeProcesses, windows_application_exit: windowsApplicationExitReceipt, windows_native_pickers: windowsNativePickers, windows_picker_sources: windowsPickerSources } : {}),
    scientific_post_snapshots: scientificPostSnapshots, scientific_requests: scientificRequests,
    lifecycle_markers: lifecycleMarkers, debugger_drain_observed: debuggerDrainObserved,
    javascript_dialogs: javascriptDialogs, javascript_dialog_errors: javascriptDialogErrors, root_exit_receipt: applicationExitReceipt,
    inspector_detached_in_will_quit: lifecycleMarkers.some((marker) => marker.event === 'inspector-detach-requested'),
  }, null, 2));
  if (page && !page.isClosed()) await page.screenshot({ path: join(output, 'failure.png'), fullPage: true }).catch(() => {});
  throw error;
} finally {
  try {
    if (electronApp && !successfulQuit) {
      ownedChildren.push(...await processChildren().catch(() => []));
      if (windows && windowsApplicationIdentity?.pid !== applicationProcess.pid) {
        ownedChildren.push(...await processChildren(applicationProcess.pid).catch(() => []));
      }
      await electronApp.evaluate(({ app }) => { app.exit(1); }).catch(() => {});
      if (ownedChildren.length) execFileSync(hostPython, ['-c',
        'import json,psutil,sys\nowned=[]\nfor item in json.load(sys.stdin):\n try:\n  p=psutil.Process(item["pid"])\n  if p.create_time()==item["created"] and p.is_running(): p.terminate(); owned.append(p)\n except psutil.NoSuchProcess: pass\n_,alive=psutil.wait_procs(owned,timeout=3)\nfor p in alive:\n try: p.kill()\n except psutil.NoSuchProcess: pass\npsutil.wait_procs(alive,timeout=3)'], { input: JSON.stringify(ownedChildren), stdio: 'pipe' });
    }
  } finally {
    try { await windowsApplicationExitWatcher?.stop(); }
    finally { await metrics?.stop().catch(() => {}); }
  }
}
