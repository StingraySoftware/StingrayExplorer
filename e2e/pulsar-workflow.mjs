/**
 * Native Pulsar search, candidate handoff, folding, phaseogram and persistence.
 * Actual native choosers, scientific workers, project operations and exports.
 * Packaged runs use an empty PATH; Linux source-mode runs bind the actual
 * preview build and its locked backend in an isolated profile.
 */
import assert from 'node:assert/strict';
import { execFileSync, spawn } from 'node:child_process';
import { once } from 'node:events';
import { createHash } from 'node:crypto';
import { appendFileSync, writeFileSync, constants } from 'node:fs';
import { access, copyFile, mkdir, mkdtemp, readFile, readdir, realpath, writeFile } from 'node:fs/promises';
import { createRequire } from 'node:module';
import { dirname, isAbsolute, join, resolve } from 'node:path';
import { tmpdir } from 'node:os';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { parseArgs } from 'node:util';
import { startProcessMetrics } from './process_metrics.mjs';
import { recordApplicationProcesses, watchFreshOpenRequests } from './native_evidence.mjs';
import { nativeMacosPicker } from './native-macos-picker.mjs';
import { nativeWin32Picker, win32Isolation, win32Bundle, sameWin32Path, inspectWin32Processes, resolveWin32ApplicationIdentity, watchWin32ApplicationExit, expectedWin32NativeMachine } from './native-win32-picker.mjs';

const { values } = parseArgs({ options: {
  app: { type: 'string' },
  python: { type: 'string' }, 'tools-dir': { type: 'string' }, output: { type: 'string' }, root: { type: 'string' },
  'app-manifest-sha256': { type: 'string' }, 'reopen-project': { type: 'string' },
  'expected-summary': { type: 'string' }, 'expected-draft': { type: 'string' },
  'exercise-unsaved-quit': { type: 'boolean', default: false },
  'disconnect-inspector-on-quit': { type: 'boolean', default: false },
  'source-mode': { type: 'boolean', default: false }, 'source-revision': { type: 'string' },
  'fixture-source': { type: 'string' },
  'resume-exports': { type: 'string' },
  'package-executable-sha256': { type: 'string' },
  'package-asar-sha256': { type: 'string' },
  'package-backend-sha256': { type: 'string' },
} });
assert.ok(!values['resume-exports'] || values['reopen-project'], 'Resuming exports requires the original saved project');
const sourceMode = values['source-mode'];
const windows = process.platform === 'win32';
const windowsNativeMachine = windows ? expectedWin32NativeMachine() : null;
if (windows) {
  assert.ok(values.python && isAbsolute(values.python), 'Pass --python with the native locked Windows host interpreter');
  assert.ok(values['reopen-project'] || (values['fixture-source'] && isAbsolute(values['fixture-source'])),
    'Pass --fixture-source with the verified genuine NuSTAR archive file on Windows');
  for (const component of ['executable', 'asar', 'backend']) {
    assert.match(values[`package-${component}-sha256`] ?? '', /^[a-f0-9]{64}$/, `Bind the verified package ${component} bytes`);
  }
}
if (sourceMode) {
  assert.equal(process.platform, 'linux', 'Source acceptance requires a private Linux Xvfb/D-Bus session');
  assert.match(values['source-revision'] ?? '', /^[a-f0-9]{40}$/, 'Pass the actual source revision used for the build');
} else {
  assert.ok(values.app, 'Pass --app the absolute macOS application bundle or packaged Linux/Windows executable');
  assert.match(values['app-manifest-sha256'] ?? '', /^[a-f0-9]{64}$/, 'Pass --app-manifest-sha256 from the immutable-app proof');
}
const root = values.root ? resolve(values.root) : resolve(dirname(fileURLToPath(import.meta.url)), '..');
const harnessPath = fileURLToPath(import.meta.url);
const harnessDirectory = dirname(harnessPath);
const harnessSourceSha256 = createHash('sha256').update(await readFile(harnessPath)).digest('hex');
const requireProject = createRequire(join(root, 'package.json'));
const requireTools = values['tools-dir'] ? createRequire(join(resolve(values['tools-dir']), 'package.json')) : requireProject;
const { _electron: electron } = requireTools('playwright');
const windowsApplication = windows ? await win32Bundle(values.app) : null;
const bundle = windowsApplication ? windowsApplication.bundle
  : sourceMode ? await realpath(root) : process.platform === 'darwin' ? await realpath(resolve(values.app)) : dirname(await realpath(resolve(values.app)));
let executable;
if (windowsApplication) executable = windowsApplication.executable;
else if (sourceMode) executable = await realpath(requireProject('electron'));
else if (process.platform === 'darwin') {
  const binaries = await readdir(join(bundle, 'Contents/MacOS'));
  assert.equal(binaries.length, 1);
  executable = join(bundle, 'Contents/MacOS', binaries[0]);
} else executable = await realpath(resolve(values.app));
const outputCandidate = values.output ? resolve(values.output) : await mkdtemp(join(tmpdir(), 'stingray-pulsar-workflow-'));
await mkdir(outputCandidate, { recursive: true });
const output = await realpath(outputCandidate);
assert.ok(!(await readdir(output)).includes('result.json'), 'Use a new output directory; existing acceptance evidence must remain unchanged');
const workingDirectory = join(output, 'isolated-working-directory');
const emptyToolPath = join(output, 'empty-tool-path');
const profile = join(output, 'chromium-profile');
const isolatedTemporaryDirectory = join(output, 'isolated-tmp');
await Promise.all([workingDirectory, emptyToolPath, isolatedTemporaryDirectory].map((path) => mkdir(path)));
const hostPython = values.python ? resolve(values.python) : join(root, '.pixi', 'envs', 'default',
  ...(windows ? ['python.exe'] : ['bin', 'python']));
const windowsIsolation = windows ? await win32Isolation(hostPython, output) : null;
const fixture = join(output, 'pulsar_observation.evt');
const fixturePath = join(output, 'measured-observation.json');
const stressFixture = join(output, 'pulsar_probability_stress.evt');
const stressFixturePath = join(output, 'measured-probability-stress.json');
const fixtureGeneratorPath = join(harnessDirectory, 'create_pulsar_fixture.py');
const fixtureGeneratorSha256 = createHash('sha256').update(await readFile(fixtureGeneratorPath)).digest('hex');
const sourceArgs = values['fixture-source'] ? ['--source', resolve(values['fixture-source'])] : [];
const fixtureSummary = values['reopen-project'] ? null : JSON.parse(execFileSync(hostPython,
  [fixtureGeneratorPath, fixture, '--summary', fixturePath, ...sourceArgs], { encoding: 'utf8' }));
const stressSummary = values['reopen-project'] ? null : JSON.parse(execFileSync(hostPython,
  [fixtureGeneratorPath, stressFixture, '--summary', stressFixturePath, '--probability-stress', ...sourceArgs], { encoding: 'utf8' }));
const project = join(output, 'pulsar-workspace.srproj');
const projectCopy = join(output, 'pulsar-workspace-copy.srproj');
const expectedSummaryPath = join(output, 'expected-pulsar-summary.json');
const expectedDraftPath = join(output, 'expected-pulsar-drafts.json');
const readerPath = join(harnessDirectory, 'verify_pulsar_exports.py');
const readerSourceSha256 = createHash('sha256').update(await readFile(readerPath)).digest('hex');
const appAsarPath = windowsApplication ? windowsApplication.asar
  : sourceMode ? join(bundle, 'dist/index.html') : join(bundle, process.platform === 'darwin' ? 'Contents/Resources/app.asar' : 'resources/app.asar');
const windowsBackend = windowsApplication?.backend ?? null;
const windowsBackendSha256 = windowsBackend ? createHash('sha256').update(await readFile(windowsBackend)).digest('hex') : null;
const windowsPickerHashes = windows ? Object.fromEntries(await Promise.all(
  ['native-win32-picker.mjs', 'native-win32-picker.py'].map(async (name) => [name, createHash('sha256').update(await readFile(join(harnessDirectory, name))).digest('hex')]),
)) : null;
const windowsNativeProcesses = [], windowsNativePickers = [];

function sameApplicationPath(actual, expected) {
  return windows ? sameWin32Path(actual, expected) : actual === expected;
}

function isPackagedBackend(child) {
  return windowsBackend ? sameApplicationPath(child.executable, windowsBackend)
    : child.executable.startsWith(bundle);
}
const applicationBinding = {
  mode: sourceMode ? 'linux-source' : 'packaged',
  ...(sourceMode ? { source_revision: values['source-revision'], renderer_index_sha256: createHash('sha256').update(await readFile(appAsarPath)).digest('hex'),
    electron_main_sha256: createHash('sha256').update(await readFile(join(bundle, 'dist-electron/main.js'))).digest('hex') }
    : { manifest_sha256: values['app-manifest-sha256'], asar_sha256: createHash('sha256').update(await readFile(appAsarPath)).digest('hex') }),
  executable_sha256: createHash('sha256').update(await readFile(executable)).digest('hex'),
};
if (windows) {
  assert.equal(applicationBinding.executable_sha256, values['package-executable-sha256']);
  assert.equal(applicationBinding.asar_sha256, values['package-asar-sha256']);
  assert.equal(windowsBackendSha256, values['package-backend-sha256']);
}
const productKinds = ['search', 'fold', 'phaseogram'];
const productNames = { search: 'native_pulsar_search', fold: 'native_pulsar_fold', phaseogram: 'native_pulsar_phaseogram' };
const productBaselines = Object.fromEntries(productKinds.map((kind) => [kind, join(output, `${kind}-baseline.json`)]));
const productSummaryPaths = Object.fromEntries(productKinds.map((kind) => [kind, join(output, `${kind}-view.json`)]));
const productExports = Object.fromEntries(productKinds.map((kind) => [kind,
  Object.fromEntries(['ecsv', 'json', 'fits'].map((format) => [format, join(output, `${kind}.${format}`)]))]));
const sourceBaseline = join(output, 'native-events-baseline.json');
const sourceExport = join(output, 'native-events-reopened.json');
const checks = [], timings = {}, rendererErrors = [], lifecycleMarkers = [];
const jobStates = new Map(), submittedJobIds = [], streamConsoleEvents = [], jobStatusSnapshots = [];
const javascriptDialogs = [], javascriptDialogErrors = [], dialogHandlers = [];
const scientificCounterKeys = ['searches', 'folds', 'phaseograms', 'other_scientific'];
const scientificCounts = Object.fromEntries(scientificCounterKeys.map((key) => [key, 0]));
const scientificPostSnapshots = [], scientificRequests = [];
let debuggerDrainObserved = false, quitRequested = false, applicationExitReceipt = null;
let electronApp, applicationProcess, page, metrics, memoryReport, previewServer;
let windowsApplicationIdentity, windowsApplicationExitWatcher, windowsApplicationExit;
let successfulQuit = false, ownedChildren = [];
function scientificPosts(label) {
  const snapshot = { label, at_epoch_ms: Date.now(), ...scientificCounts };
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
      if (line.startsWith('PULSAR_ACCEPTANCE_LIFECYCLE ')) {
        const marker = JSON.parse(line.slice('PULSAR_ACCEPTANCE_LIFECYCLE '.length));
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

async function choose(label, option, whileOpen = null) {
  await page.getByRole('combobox', { name: label, exact: true }).click();
  if (whileOpen) await whileOpen();
  const item = page.getByRole('option', { name: option });
  // The dialog/menu transition may reposition the option after it becomes
  // visible. Select the actual focused option by keyboard, then verify that
  // the controlled value changed and the popup closed before advancing.
  await item.focus();
  await item.press('Enter');
  await poll(async () => {
    const control = page.getByRole('combobox', { name: label, exact: true });
    if (!await control.isVisible()) return false;
    const text = (await control.textContent())?.trim() ?? '';
    return typeof option === 'string' ? text === option : option.test(text);
  }, Boolean, `selected actual ${label}: ${option}`, 30_000);
}

async function navigate(path, heading) {
  await page.evaluate((route) => { location.hash = route; }, path);
  await page.getByRole('heading', { name: heading, exact: true }).waitFor();
}

async function selectDialog(kind, path, action, title) {
  if (process.platform === 'darwin') {
    await nativeMacosPicker(applicationProcess.pid, path, action, kind === 'save');
  } else if (windows) {
    const receipt = await nativeWin32Picker(hostPython, windowsApplicationIdentity.pid, path, action, kind === 'save', { title });
    windowsNativePickers.push(receipt);
  } else {
    // The XTest helper targets a viewable genuine GTK chooser on the
    // caller's private Xvfb display. No Electron dialog methods are replaced.
    const picker = join(harnessDirectory, 'native-linux-workspace-picker.py');
    const input = spawn('/usr/bin/python3', [picker, 'select', path], { stdio: 'inherit' });
    await Promise.all([action(), once(input, 'exit').then(([code]) => assert.equal(code, 0, 'Actual native GTK chooser selection'))]);
  }
}

async function responseAfter(endpoint, action) {
  // Opening large full scientific records on a fresh backend includes their
  // exact numerical integrity checks. Permit the same bounded wait as a
  // scientific worker without weakening any acceptance assertion.
  const timeout = endpoint.startsWith('/api/projects/') ? 600_000 : 120_000;
  const pending = page.waitForResponse((response) =>
    new URL(response.url()).pathname === endpoint && response.request().method() === 'POST', { timeout })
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

async function processChildren() {
  // Playwright may own a cmd.exe launcher on Windows. Track the actual
  // Electron tree as well as the entire launcher tree for final cleanup.
  const roots = [...new Set([windowsApplicationIdentity?.pid ?? applicationProcess.pid, applicationProcess.pid])];
  return JSON.parse(execFileSync(hostPython, ['-c',
    'import json,psutil,sys\nitems={}\nfor pid in sys.argv[1:]:\n try: children=psutil.Process(int(pid)).children(recursive=True)\n except psutil.NoSuchProcess:\n  if len(sys.argv)==2: raise\n  continue\n for p in children:\n  try:\n   args=p.cmdline(); created=p.create_time(); items[(p.pid,created)]={"pid":p.pid,"created":created,"executable":p.exe(),"scientific_worker":"--multiprocessing-fork" in args}\n  except (psutil.NoSuchProcess,psutil.AccessDenied): pass\nprint(json.dumps(list(items.values())))',
    ...roots.map(String)], { encoding: 'utf8' }));
}

function recordWindowsProcesses(role, children, phase) {
  assert.ok(children.length > 0, `Expected actual owned Windows ${role} processes`);
  const receipts = inspectWin32Processes(hostPython, children);
  assert.equal(receipts.length, children.length);
  for (const receipt of receipts) {
    assert.equal(receipt.process_machine, 0, `${role} must execute natively`);
    assert.equal(receipt.native_machine, windowsNativeMachine, `${role} must execute on the native Windows host architecture`);
  }
  windowsNativeProcesses.push(...receipts.map((receipt) => ({ role, phase, ...receipt })));
}

async function liveChildren(children) {
  return JSON.parse(execFileSync(hostPython, ['-c',
    'import json,psutil,sys\nremaining=[]\nfor item in json.load(sys.stdin):\n try:\n  p=psutil.Process(item["pid"])\n  if p.create_time()==item["created"] and p.is_running() and p.status()!=psutil.STATUS_ZOMBIE: remaining.append(item["pid"])\n except psutil.NoSuchProcess: pass\nprint(json.dumps(remaining))'], { input: JSON.stringify(children), encoding: 'utf8' }));
}

async function runScientificJob({ endpoint, button, kind, timeout = 600_000 }) {
  const started = await responseAfter(endpoint, () => page.getByRole('button', { name: button, exact: true }).click());
  assert.ok(started.data.job_id, `${kind} must use a real background worker`);
  submittedJobIds.push({ kind, id: started.data.job_id });
  const workers = await poll(async () => {
    jobRecord(started.data.job_id);
    return processChildren();
  }, (children) => children.some((child) => child.scientific_worker), `${kind} actual scientific worker`);
  if (sourceMode) {
    const backendExecutable = await realpath(join(root, '.pixi/envs/default/bin/python'));
    assert.ok(workers.filter((child) => child.scientific_worker).every((child) => child.executable === backendExecutable));
  } else assert.ok(workers.filter((child) => child.scientific_worker).every(isPackagedBackend));
  ownedChildren.push(...workers);
  // The actual long-running Z² search gives time to verify the observed
  // frozen worker through the independent native OS architecture query.
  // All jobs, including the shorter folding jobs, retain exact worker-path proof.
  if (windows && kind === 'pulsar_unbinned_z2_search') {
    recordWindowsProcesses('worker', workers.filter((child) => child.scientific_worker), kind);
  }
  const completed = await poll(() => jobRecord(started.data.job_id), (item) => Boolean(item?.result), `${kind} complete result`, timeout);
  assert.equal(completed.result.success, true);
  return completed.result.data;
}

async function quiescentScientificJobs(label) {
  await poll(async () => {
    const statuses = submittedJobIds.map((row) => jobStates.get(row.id)?.job?.status);
    const panelText = await page.getByText('Jobs', { exact: true }).evaluate((element) =>
      element.parentElement?.parentElement?.parentElement?.parentElement?.textContent ?? '');
    const workers = (await processChildren()).filter((child) => child.scientific_worker);
    return { statuses, panelText, workers };
  }, ({ statuses, panelText, workers }) => statuses.every((status) => ['completed', 'cancelled'].includes(status))
      && (panelText.includes('No active jobs') || (statuses.length === 0 && panelText.includes('No jobs running or completed')))
      && workers.length === 0,
  'terminal public job responses, reconciled sidebar and zero worker processes', 60_000);
  return captureJobStatus(label);
}

function assertRendererRecord(renderer, expected) {
  const restored = Object.values(renderer).find((item) => item.result?.schema === expected.schema && item.result.result_id === expected.result_id);
  assert.ok(restored, `Missing restored ${expected.schema} ${expected.result_id}`);
  assert.deepEqual(restored.result, expected);
}


const pageInfo = {
  search: { heading: 'Period Search', route: '/pulsar/search', menu: 'Period Search', region: 'Pulsar search result', plot: 'Pulsar search statistic', button: 'Search periods', endpoint: '/api/pulsar/search' },
  fold: { heading: 'Phase Folding', route: '/pulsar/folding', menu: 'Phase Folding', region: 'Pulsar folding result', plot: 'Folded pulse profile', button: 'Fold events', endpoint: '/api/pulsar/fold' },
  phaseogram: { heading: 'Phaseogram', route: '/pulsar/phaseogram', menu: 'Phaseogram', region: 'Pulsar phaseogram result', plot: 'Pulse phaseogram', button: 'Create phaseogram', endpoint: '/api/pulsar/phaseogram' },
};

async function nativeNavigate(kind) {
  await clickMenu(['Analysis', 'Pulsar', pageInfo[kind].menu]);
  await page.getByRole('heading', { name: pageInfo[kind].heading, exact: true }).waitFor();
}

async function fillFields(fields) {
  for (const [label, value] of Object.entries(fields)) {
    await page.getByLabel(label, { exact: true }).fill(String(value));
  }
}

async function assertDraftInputs(fields) {
  for (const [label, value] of Object.entries(fields)) {
    assert.equal(await page.getByLabel(label, { exact: true }).inputValue(), String(value), label);
  }
}

async function configureSearch(name, count = 2049, method = 'Z²ₙ (unbinned)', summary = fixtureSummary) {
  await choose('Search method', method);
  const stress = summary.probability_stress;
  const low = summary.frequency - (stress ? 1024e-5 : 60e-6);
  const high = summary.frequency + (stress ? 1024e-5 : 60e-6);
  await fillFields({
    'Store result as': name, 'Reference epoch (s)': summary.reference_time,
    'Minimum frequency (Hz)': low, 'Maximum frequency (Hz)': high,
    'Frequency samples': count, 'Phase bins': stress ? 4 : 64,
  });
  if (method === 'Z²ₙ (unbinned)') await page.getByLabel('Harmonics', { exact: true }).fill('2');
}

async function expectProduct(kind, product, { readOnly = false } = {}) {
  const region = page.getByRole('region', { name: pageInfo[kind].region, exact: true });
  await region.getByText(`Result ID: ${product.result_id}`, { exact: true }).waitFor();
  await page.getByRole('img', { name: pageInfo[kind].plot, exact: true }).locator('.js-plotly-plot').waitFor();
  if (readOnly) await region.getByText(/^Read-only /).waitFor();
  return region;
}

async function screenshot(kind, prefix) {
  const viewport = await page.evaluate(() => ({ width: innerWidth, height: innerHeight }));
  await page.setViewportSize({ width: 1660, height: 4200 });
  await page.getByRole('heading', { name: pageInfo[kind].heading, exact: true }).scrollIntoViewIfNeeded();
  await page.screenshot({ path: join(output, `${prefix}-${kind}.png`), fullPage: true });
  await page.setViewportSize(viewport);
}

async function inspectRestoredPulsar(renderer, expected, drafts) {
  for (const kind of productKinds) {
    await nativeNavigate(kind);
    await expectProduct(kind, expected[kind], { readOnly: true });
    assertRendererRecord(renderer, expected[kind]);
    await assertDraftInputs(drafts[kind]);
    await screenshot(kind, 'reopened');
  }
}

async function exportProduct(format, destination, product, { eventDataset = false } = {}) {
  await clickMenu(['File', 'Export...']);
  await page.getByRole('tab', { name: 'Export / conversion', exact: true }).waitFor();
  await choose('Loaded object', new RegExp(`^${product.name} `), async () => {
    assert.equal(await page.getByRole('option', { name: /^native_cancelled_pulsar_search / }).count(), 0, 'Cancellation must not publish a partial search');
  });
  await choose('Format', format.toUpperCase());
  await selectDialog('save', destination, () => page.getByRole('button', { name: 'Choose destination', exact: true }).click(), `Export ${product.name}`);
  const response = await responseAfter('/api/utilities/io/export', () => page.getByRole('button', { name: 'Export', exact: true }).click());
  if (eventDataset) {
    assert.equal(response.data.object_type, 'event_list');
    assert.equal(response.data.object_name, product.name);
  } else assert.equal(response.data.result_id, product.result_id);
  assert.equal(response.data.verified, true);
  return response;
}

async function independentReadback(referenceDirectory = output) {
  const reportPath = join(output, 'independent-export-readback.json');
  const result = JSON.parse(execFileSync(hostPython, [readerPath,
    '--fixture', join(referenceDirectory, 'measured-observation.json'), '--search-baseline', join(referenceDirectory, 'search-baseline.json'),
    '--fold-baseline', join(referenceDirectory, 'fold-baseline.json'), '--phaseogram-baseline', join(referenceDirectory, 'phaseogram-baseline.json'),
    '--search-summary', join(referenceDirectory, 'search-view.json'), '--fold-summary', join(referenceDirectory, 'fold-view.json'),
    '--phaseogram-summary', join(referenceDirectory, 'phaseogram-view.json'),
    '--directory', output, '--source-export', sourceExport,
    '--source-baseline', join(referenceDirectory, 'native-events-baseline.json'), '--report', reportPath,
  ], { encoding: 'utf8', maxBuffer: 16 * 1024 * 1024 }));
  assert.equal(result.status, 'passed');
  return result;
}

async function verifyEventExportReceipt(path, response) {
  const native = JSON.parse(await readFile(path, 'utf8'));
  const history = native.metadata.event_export_history;
  if (history) {
    // The exporting backend session is provenance of this new export, while
    // the original project and source dataset identity remain unchanged.
    assert.deepEqual(history.at(-1), response.data.result_identity);
  }
}

function independentSearchReadback(fixtureMetadata, exported, summaryPath) {
  return JSON.parse(execFileSync(hostPython, ['-B', '-c',
    'import importlib.util,json,sys\nspec=importlib.util.spec_from_file_location("reader",sys.argv[1]); reader=importlib.util.module_from_spec(spec); spec.loader.exec_module(reader)\nfixture=json.load(open(sys.argv[2])); table,metadata=reader.read_export("json",sys.argv[3]); record,report=reader.verify_product("search",table,metadata,fixture); reader.verify_summary(json.load(open(sys.argv[4])),record); print(json.dumps(report))',
    readerPath, fixtureMetadata, exported, summaryPath], { encoding: 'utf8', maxBuffer: 16*1024*1024 }));
}

async function resumeExports(previous, expected) {
  const carried = [];
  for (const kind of productKinds) {
    for (const [format, destination] of Object.entries(productExports[kind])) {
      const completed = join(previous, `${kind}.${format}`);
      if (await access(completed).then(() => true, () => false)) {
        await copyFile(completed, destination, constants.COPYFILE_EXCL);
        assert.deepEqual(await readFile(destination), await readFile(completed));
        carried.push({ kind, format });
      } else {
        await timed(`${kind}_${format}_export_ms`, () => exportProduct(format, destination, expected[kind]));
      }
    }
    assert.deepEqual(await readFile(productExports[kind].json), await readFile(join(previous, `${kind}-baseline.json`)));
  }
  const exportedSource = await exportProduct('json', sourceExport, { name: 'pulsar_observation' }, { eventDataset: true });
  await verifyEventExportReceipt(sourceExport, exportedSource);
  for (const [base, measured] of [['probability-stress', 'measured-probability-stress.json'], ['epoch-search', 'measured-observation.json']]) {
    const summaryPath = join(previous, `${base}-view.json`);
    const summary = JSON.parse(await readFile(summaryPath, 'utf8'));
    const destination = join(output, `${base}-reopened.json`);
    await exportProduct('json', destination, summary);
    assert.deepEqual(await readFile(destination), await readFile(join(previous, `${base}-baseline.json`)));
    record(`verified resumed measured ${base} full search rows`, independentSearchReadback(join(previous, measured), destination, summaryPath));
  }
  const readback = await independentReadback(previous);
  record('resumed actual native exports verify complete measured products and views from the original saved project', { reused_completed_exports: carried, independent_readback: readback });
  return productKinds.length * 3 - carried.length + 3;
}
async function quitNormally({ protectedDraft = false } = {}) {
  ownedChildren.push(...await processChildren());
  const guard = page.getByRole('dialog', { name: 'Unsaved analysis work', exact: true });
  await timed('protected_quit_ms', async () => {
    quitRequested = true;
    await electronApp.evaluate(({ app }) => { app.quit(); });
    if (protectedDraft) await guard.getByRole('button', { name: 'Discard changes and continue', exact: true }).click();
    const exit = await poll(async () => {
      if (!protectedDraft && await guard.isVisible().catch(() => false)) throw new Error('A freshly reopened saved Pulsar workspace unexpectedly requires an unsaved-work decision');
      return { code: applicationProcess.exitCode, signal: applicationProcess.signalCode };
    }, (status) => status.code !== null || status.signal !== null, 'normal Pulsar application quit');
    assert.equal(exit.code, 0);
    assert.equal(exit.signal, null);
    if (windows) {
      windowsApplicationExit = await windowsApplicationExitWatcher.wait();
      assert.equal(windowsApplicationExit.pid, windowsApplicationIdentity.pid);
      assert.equal(windowsApplicationExit.created, windowsApplicationIdentity.created);
      assert.ok(sameWin32Path(windowsApplicationExit.executable, windowsApplicationIdentity.executable));
      assert.equal(windowsApplicationExit.process_machine, 0);
      assert.equal(windowsApplicationExit.native_machine, windowsNativeMachine);
      assert.equal(windowsApplicationExit.code, 0);
      assert.equal(windowsApplicationExit.signal, null);
    }
    await poll(() => liveChildren(ownedChildren), (remaining) => remaining.length === 0, 'all captured Pulsar children gone', 20_000);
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
  assert.equal(createHash('sha256').update(await readFile(fixtureGeneratorPath)).digest('hex'), fixtureGeneratorSha256, 'The independent fixture generator changed during the run');
  assert.equal(createHash('sha256').update(await readFile(appAsarPath)).digest('hex'), sourceMode ? applicationBinding.renderer_index_sha256 : applicationBinding.asar_sha256, 'The application changed during the run');
  if (sourceMode) assert.equal(createHash('sha256').update(await readFile(join(bundle, 'dist-electron/main.js'))).digest('hex'), applicationBinding.electron_main_sha256);
  assert.equal(createHash('sha256').update(await readFile(executable)).digest('hex'), applicationBinding.executable_sha256, 'The application executable changed during the run');
  if (windows) {
    assert.equal(createHash('sha256').update(await readFile(windowsBackend)).digest('hex'), windowsBackendSha256, 'The bundled Windows backend changed during the run');
    for (const [name, digest] of Object.entries(windowsPickerHashes)) {
      assert.equal(createHash('sha256').update(await readFile(join(harnessDirectory, name))).digest('hex'), digest, `Native Windows helper changed: ${name}`);
    }
    assert.ok(windowsNativePickers.length > 0, 'Actual owned Windows native chooser receipts are required');
    assert.equal(windowsApplicationExit.pid, windowsApplicationIdentity.pid);
    assert.equal(windowsApplicationIdentity.launcher.pid, applicationExitReceipt.pid);
    if (windowsApplicationIdentity.pid !== applicationExitReceipt.pid) {
      assert.ok(ownedChildren.some((child) => child.pid === windowsApplicationIdentity.pid
        && child.created === windowsApplicationIdentity.created && sameWin32Path(child.executable, windowsApplicationIdentity.executable)),
      'The actual Electron process must be accounted for as a captured launcher descendant');
    }
    for (const role of ['application', 'backend', ...(!values['reopen-project'] ? ['worker'] : [])]) {
      assert.ok(windowsNativeProcesses.some((receipt) => receipt.role === role), `Missing actual native Windows ${role} architecture receipt`);
    }
  }
  await writeFile(join(output, 'result.json'), JSON.stringify({
    schema, status: 'passed', checks, timings_ms: timings,
    process_metrics: memoryReport, isolation: { app: bundle, cwd: sourceMode ? root : workingDirectory, ...(sourceMode ? {} : { path: emptyToolPath }), user_data: profile },
    process_exit: { code: 0, signal: null, captured_owned_children_remaining: 0 },
    process_inventory: recordApplicationProcesses(hostPython, output, applicationExitReceipt, ownedChildren),
    lifecycle_markers: lifecycleMarkers, debugger_drain_observed: debuggerDrainObserved,
    inspector_detached_in_will_quit: lifecycleMarkers.some((marker) => marker.event === 'inspector-detach-requested'),
    harness_source_sha256: harnessSourceSha256,
    reader_source_sha256: readerSourceSha256, fixture_generator_sha256: fixtureGeneratorSha256,
    application_binding: applicationBinding,
    ...(windows ? { windows_native_processes: windowsNativeProcesses, windows_native_pickers: windowsNativePickers,
      windows_backend_sha256: windowsBackendSha256, windows_picker_sources: windowsPickerHashes,
      windows_application_exit: windowsApplicationExit ?? null } : {}),
    scientific_post_snapshots: scientificPostSnapshots,
    scientific_requests: scientificRequests,
    javascript_dialogs: javascriptDialogs,
    root_exit_receipt: applicationExitReceipt,
    job_status_evidence: { submittedJobIds, streamConsoleEvents, snapshots: jobStatusSnapshots },
    ...(windows ? { windows_private_locations: {
      user_profile: windowsIsolation.USERPROFILE, app_data: windowsIsolation.APPDATA,
      local_app_data: windowsIsolation.LOCALAPPDATA, temporary: windowsIsolation.TEMP,
    } } : {}),
    ...extra,
  }, null, 2));
  console.log(`Pulsar acceptance report: ${join(output, 'result.json')}`);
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
  if (sourceMode) {
    const { preview } = await import(pathToFileURL(requireProject.resolve('vite')).href);
    previewServer = await preview({ configFile: false, envDir: false, root,
      build: { outDir: join(root, 'dist') }, preview: { host: 'localhost', port: 5173, strictPort: true }, logLevel: 'warn' });
  }
  const launchStartedAt = performance.now();
  const launch = { executablePath: executable, cwd: sourceMode ? root : workingDirectory,
    args: [...(sourceMode ? [root] : []), `--user-data-dir=${profile}`, ...(process.platform === 'linux' ? ['--ozone-platform=x11'] : [])],
    timeout: 180_000, chromiumSandbox: true };
  if (!sourceMode) launch.env = { PATH: emptyToolPath, TMPDIR: isolatedTemporaryDirectory, LANG: 'en_US.UTF-8', NODE_ENV: 'development', ELECTRON_RENDERER_URL: 'http://127.0.0.1:1/must-not-be-used',
    // Both are addresses required to reach the caller's private Linux display
    // and message bus. No authentication or backend variables are read.
    ...(process.platform === 'linux' ? { DISPLAY: process.env.DISPLAY, DBUS_SESSION_BUS_ADDRESS: process.env.DBUS_SESSION_BUS_ADDRESS } : {}),
    ...(windowsIsolation ?? {}) };
  electronApp = await electron.launch(launch);
  applicationProcess = electronApp.process();
  applicationProcess.once('exit', (code, signal) => {
    applicationExitReceipt = { pid: applicationProcess.pid, code, signal, at_epoch_ms: Date.now() };
    writeFileSync(join(output, 'application-exit.json'), JSON.stringify(applicationExitReceipt, null, 2));
  });
  captureLifecycle(applicationProcess.stdout);
  captureLifecycle(applicationProcess.stderr);
  if (windows) {
    windowsApplicationIdentity = await resolveWin32ApplicationIdentity(electronApp, applicationProcess.pid, hostPython, executable);
    assert.equal(windowsApplicationIdentity.launcher.pid, applicationProcess.pid);
    if (windowsApplicationIdentity.pid !== applicationProcess.pid) {
      const { pid, created, executable } = windowsApplicationIdentity;
      ownedChildren.push({ pid, created, executable, scientific_worker: false });
    }
    // Open the actual native Electron process wait handle while it is alive.
    windowsApplicationExitWatcher = await watchWin32ApplicationExit(windowsApplicationIdentity, hostPython, output);
  }
  await electronApp.evaluate(({ app, BrowserWindow }, disconnectInspector) => {
    const inspector = disconnectInspector ? process.getBuiltinModule('inspector') : null;
    if (disconnectInspector && typeof inspector?.close !== 'function') throw new Error('Node inspector cleanup is unavailable');
    const emit = (event) => process.stdout.write(`PULSAR_ACCEPTANCE_LIFECYCLE ${JSON.stringify({ event, at_epoch_ms: Date.now(), windows: BrowserWindow.getAllWindows().length })}\n`);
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
  metrics = await startProcessMetrics({ pid: windowsApplicationIdentity?.pid ?? applicationProcess.pid, python: hostPython, intervalMs: 100 });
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
    const known = { '/api/pulsar/search': 'searches', '/api/pulsar/fold': 'folds', '/api/pulsar/phaseogram': 'phaseograms' };
    if (known[path]) {
      scientificCounts[known[path]] += 1;
      scientificRequests.push({ path, at_epoch_ms: Date.now(), body: request.postDataJSON() });
    } else if (['/api/lightcurve/', '/api/spectrum/', '/api/modeling/', '/api/simulator/', '/api/pulsar/', '/api/data/', '/api/timing/', '/api/correlation/', '/api/varenergy/', '/api/deadtime/', '/api/utilities/statistics/', '/api/utilities/gti/', '/api/utilities/misc/'].some((prefix) => path.startsWith(prefix))) {
      scientificCounts.other_scientific += 1;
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
  const ready = await poll(backendStatus, (status) => status.phase === 'ready', 'authenticated backend readiness', 240_000);
  timings.launch_to_authenticated_ready_ms = Math.round((performance.now() - launchStartedAt) * 100) / 100;
  const shell = await electronApp.evaluate(({ app }) => ({
    isPackaged: app.isPackaged, appPath: app.getAppPath(), cwd: process.cwd(), architecture: process.arch,
    userData: app.getPath('userData'), sessionData: app.getPath('sessionData'), executable: process.execPath,
  }));
  assert.equal(shell.isPackaged, !sourceMode);
  assert.ok(sameApplicationPath(shell.appPath, sourceMode ? root : appAsarPath), 'Actual application path');
  assert.ok(sameApplicationPath(shell.executable, executable), 'Actual application executable');
  assert.equal(shell.architecture, process.arch);
  assert.ok(sameApplicationPath(shell.cwd, sourceMode ? root : workingDirectory), 'Actual working directory');
  assert.ok(sameApplicationPath(shell.userData, profile), 'Actual isolated user data path');
  assert.ok(sameApplicationPath(shell.sessionData, profile), 'Actual isolated session data path');
  assert.ok(page.url().startsWith(sourceMode ? 'http://localhost:5173' : 'file://'));
  assert.equal(await page.evaluate(() => window.electronAPI.isDev()), sourceMode);
  ownedChildren.push(...await processChildren());
  if (sourceMode) {
    const backendExecutable = await realpath(join(root, '.pixi/envs/default/bin/python'));
    assert.ok(ownedChildren.some((child) => child.executable === backendExecutable));
  } else assert.ok(ownedChildren.some((child) => isPackagedBackend(child)
    && (windowsBackend || child.executable.endsWith('/stingray-backend'))));
  if (windows) {
    assert.ok(sameWin32Path(windowsApplicationIdentity.executable, executable));
    assert.equal(windowsApplicationIdentity.process_machine, 0);
    assert.equal(windowsApplicationIdentity.native_machine, windowsNativeMachine);
    windowsNativeProcesses.push({ role: 'application', phase: 'initial_app_ready', ...windowsApplicationIdentity });
    recordWindowsProcesses('backend', ownedChildren.filter(isPackagedBackend), 'initial_app_ready');
  }
  record(sourceMode ? 'Linux source Electron starts with the production preview and locked backend' : 'self-contained Pulsar beta starts with production assets and an empty tool PATH', { shell });

  if (values['reopen-project']) {
    assert.ok(values['expected-summary'] && values['expected-draft'], 'Fresh reopening requires expected views and drafts');
    const expected = JSON.parse(await readFile(resolve(values['expected-summary']), 'utf8'));
    const drafts = JSON.parse(await readFile(resolve(values['expected-draft']), 'utf8'));
    const sourceProject = await realpath(resolve(values['reopen-project']));
    const sourceProjectDigest = createHash('sha256').update(await readFile(sourceProject)).digest('hex');
    const beforeOpen = scientificPosts('fresh_ready_before_open');
    for (const key of scientificCounterKeys) assert.equal(beforeOpen[key], 0);
    const opened = await timed('fresh_project_reopen_ms', () => responseAfter('/api/projects/open', () => selectDialog('open', sourceProject, () => clickMenu(['File', 'Open Project...']), 'Open analysis project')));
    await projectFinished();
    await inspectRestoredPulsar(opened.data.renderer, expected, drafts);
    assertNoScientificPostsSince(beforeOpen, 'fresh_all_views_and_drafts_restored');
    record('a fresh-profile application restores all three exact Pulsar views and distinct unsent drafts without scientific submissions', {
      result_ids: Object.fromEntries(productKinds.map((kind) => [kind, expected[kind].result_id])), scientific_posts: scientificPostCounts(),
    });
    await quiescentScientificJobs('fresh_profile_reopened');
    record('read-only restored search, pulse profile and phaseogram render with no active jobs');
    let openOnlyPosts;
    const resumedPosts = [];
    let expectedExportPosts = 0;
    if (values['resume-exports']) {
      // The fresh-open observer must finish before the explicitly authorized
      // export-only continuation. Capture those real requests independently.
      openOnlyPosts = [...finishFreshOpen()];
      page.on('request', (request) => {
        const path = new URL(request.url()).pathname;
        if (request.method() === 'POST' && path.startsWith('/api/')) resumedPosts.push(path);
      });
      const previous = await realpath(resolve(values['resume-exports']));
      assert.equal(createHash('sha256').update(await readFile(join(previous, 'pulsar-workspace-copy.srproj'))).digest('hex'), sourceProjectDigest);
      expectedExportPosts = await resumeExports(previous, expected);
      assertNoScientificPostsSince(beforeOpen, 'resumed_exports_readback');
      await nativeNavigate('phaseogram');
    }
    if (values['exercise-unsaved-quit']) await page.getByLabel('Store result as', { exact: true }).fill('unsaved_fresh_pulsar_quit_probe');
    await quitNormally({ protectedDraft: values['exercise-unsaved-quit'] });
    assertNoScientificPostsSince(beforeOpen, 'fresh_actual_quit');
    assert.equal(createHash('sha256').update(await readFile(sourceProject)).digest('hex'), sourceProjectDigest);
    record('fresh-profile quit exits normally and removes every captured owned child');
    let apiPosts;
    if (openOnlyPosts) {
      assert.deepEqual(resumedPosts, Array(expectedExportPosts).fill('/api/utilities/io/export'));
      apiPosts = [...openOnlyPosts, ...resumedPosts];
    } else apiPosts = finishFreshOpen();
    await writeReport('stingray-explorer.pulsar-fresh-reopen.v1', {
      scientific_posts: scientificPostCounts(), source_project_sha256: sourceProjectDigest, api_posts: apiPosts,
      original_project: sourceProject, expected_summary: resolve(values['expected-summary']), expected_draft: resolve(values['expected-draft']),
      protected_quit_exercised: values['exercise-unsaved-quit'],
      resumed_exports_from: values['resume-exports'] ? resolve(values['resume-exports']) : null,
      screenshots: Object.fromEntries(productKinds.map((kind) => [kind, join(output, `reopened-${kind}.png`)])),
    });
  } else {
    await timed('measured_underflow_stress_import_ms', async () => {
      await selectDialog('open', stressFixture, () => clickMenu(['File', 'Open Data File...']), 'Select Event List Files');
      await page.getByRole('button', { name: 'Load Event List', exact: true }).click();
      await page.getByRole('heading', { name: 'Loaded Event Lists', exact: true }).waitFor();
      await page.getByText('pulsar_probability_stress', { exact: true }).waitFor();
    });
    await nativeNavigate('search');
    await choose('Event list', /pulsar_probability_stress/);
    await configureSearch('native_measured_probability_stress', 2049, 'Z²ₙ (unbinned)', stressSummary);
    const stressProduct = await timed('measured_underflow_stress_search_ms', () => runScientificJob({ ...pageInfo.search, kind: 'measured_probability_stress_search' }));
    await expectProduct('search', stressProduct);
    const stressCandidate = stressProduct.candidates[0];
    assert.equal(stressCandidate.frequency, .125);
    assert.equal(stressCandidate.local_p_value, 0);
    const stressIndex = stressProduct.display.frequency_indices.indexOf(stressCandidate.index);
    assert.ok(stressIndex >= 0);
    const stressLog = stressProduct.inference.local_log_p_values[stressIndex];
    const half = stressCandidate.statistic / 2;
    assert.ok(Math.abs(stressLog - (-half + Math.log1p(half))) < 1e-10);
    const stressTable = page.getByRole('table', { name: 'Period search candidates', exact: true });
    await stressTable.getByRole('row').nth(1).getByText('Underflow (stored 0)', { exact: true }).waitFor();
    await screenshot('search', 'measured-underflow-stress');
    record('measured phase-selection stress retains the finite underflow tail in the actual native candidate table; this is not a detection claim', { log_probability: stressLog, result_id: stressProduct.result_id });
    const stressBaseline = join(output, 'probability-stress-baseline.json');
    const stressRestored = join(output, 'probability-stress-reopened.json');
    const stressView = join(output, 'probability-stress-view.json');
    await writeFile(stressView, JSON.stringify(stressProduct));
    await exportProduct('json', stressBaseline, stressProduct);

    await timed('native_import_ms', async () => {
      await selectDialog('open', fixture, () => clickMenu(['File', 'Open Data File...']), 'Select Event List Files');
      await page.getByRole('button', { name: 'Load Event List', exact: true }).click();
      await page.getByRole('heading', { name: 'Loaded Event Lists', exact: true }).waitFor();
      await page.getByText('pulsar_observation', { exact: true }).waitFor();
    });
    record('native import reads the checked measured NuSTAR FPMA data with its original large mission epoch and observing gaps', fixtureSummary);

    await nativeNavigate('search');
    await choose('Event list', /pulsar_observation/);
    await configureSearch('native_pulsar_epoch_folding_search', 129, 'Epoch folding');
    const epochFolding = await timed('epoch_folding_search_ms', () => runScientificJob({
      ...pageInfo.search, kind: 'pulsar_epoch_folding_search',
    }));
    await expectProduct('search', epochFolding);
    record('a real background worker completes an epoch-folding frequency search', { result_id: epochFolding.result_id });
    const epochBaseline = join(output, 'epoch-search-baseline.json');
    const epochRestored = join(output, 'epoch-search-reopened.json');
    const epochView = join(output, 'epoch-search-view.json');
    await writeFile(epochView, JSON.stringify(epochFolding));
    await exportProduct('json', epochBaseline, epochFolding);
    await nativeNavigate('search');

    await configureSearch(productNames.search);
    const search = await timed('unbinned_z2_search_ms', () => runScientificJob({ ...pageInfo.search, kind: 'pulsar_unbinned_z2_search' }));
    await expectProduct('search', search);
    assert.equal(search.name, productNames.search);
    const sentSearches = scientificRequests.filter((item) => item.path === '/api/pulsar/search');
    const sentSearch = sentSearches.at(-1).body;
    assert.equal(sentSearch.event_list_name, 'pulsar_observation');
    assert.ok(sentSearch.expected_event_list_id);
    assert.equal(sentSearch.reference_time, fixtureSummary.reference_time);
    assert.equal(sentSearch.frequency_min, fixtureSummary.frequency - 60e-6);
    assert.equal(sentSearch.frequency_max, fixtureSummary.frequency + 60e-6);
    assert.equal(sentSearch.frequency_count, 2049);
    assert.equal(sentSearch.method, 'z2_n');
    assert.equal(sentSearch.nharm, 2);
    assert.equal(sentSearch.background, true);
    assert.equal(search.display.original_frequency_count, 2049);
    assert.ok(search.display.displayed_frequency_count < 2049);
    assert.equal(search.arrays.frequencies.length, search.display.displayed_frequency_count);
    assert.equal(search.display.full_record_verified, true);
    assert.equal(search.display.export_full_product_available, true);
    const candidateTable = page.getByRole('table', { name: 'Period search candidates', exact: true });
    await candidateTable.getByRole('columnheader', { name: 'Local ln(p)', exact: true }).waitFor();
    await candidateTable.getByRole('columnheader', { name: 'Reference status', exact: true }).waitFor();
    assert.equal(search.candidates[0].local_p_value, null);
    assert.equal(search.candidates[0].local_probability_status, 'unavailable_nonuniform_phase_exposure');
    await candidateTable.getByRole('row').nth(1).getByText('unavailable_nonuniform_phase_exposure', { exact: true }).waitFor();
    await screenshot('search', 'completed');
    record('the native period-search page computes an unbinned search with a bounded preview and preserves the complete declared grid', { result_id: search.result_id, frequency_samples: 2049, displayed_frequencies: search.display.displayed_frequency_count });

    const beforeFoldHandoff = scientificPosts('before_candidate_fold_handoff');
    await page.getByRole('button', { name: 'Fold candidate 1', exact: true }).click();
    await page.getByRole('heading', { name: pageInfo.fold.heading, exact: true }).waitFor();
    assertNoScientificPostsSince(beforeFoldHandoff, 'after_candidate_fold_handoff');
    const selectedFrequency = Number(await page.getByLabel('Frequency (Hz)', { exact: true }).inputValue());
    assert.ok(Math.abs(selectedFrequency - fixtureSummary.frequency) <= 1 / fixtureSummary.duration_seconds, 'The local reference pulsation must be recovered within one Fourier resolution');
    assert.equal(await page.getByLabel('Reference epoch (s)', { exact: true }).inputValue(), fixtureSummary.reference_time);
    await fillFields({ 'Store result as': productNames.fold, 'Phase bins': 64 });
    const fold = await timed('candidate_folding_ms', () => runScientificJob({ ...pageInfo.fold, kind: 'pulsar_fold' }));
    await expectProduct('fold', fold);
    const sentFold = scientificRequests.filter((item) => item.path === '/api/pulsar/fold').at(-1).body;
    assert.equal(sentFold.expected_event_list_id, sentSearch.expected_event_list_id);
    assert.equal(sentFold.reference_time, sentSearch.reference_time);
    assert.equal(sentFold.frequency, selectedFrequency);
    await screenshot('fold', 'completed');
    record('candidate handoff preserves the exact source and epoch without running analysis until requested, then computes the native pulse profile', { result_id: fold.result_id, selected_frequency_hz: selectedFrequency });

    const beforePhaseogramHandoff = scientificPosts('before_fold_phaseogram_handoff');
    await page.getByRole('button', { name: 'Open phaseogram', exact: true }).click();
    await page.getByRole('heading', { name: pageInfo.phaseogram.heading, exact: true }).waitFor();
    assertNoScientificPostsSince(beforePhaseogramHandoff, 'after_fold_phaseogram_handoff');
    assert.equal(Number(await page.getByLabel('Frequency (Hz)', { exact: true }).inputValue()), selectedFrequency);
    assert.equal(await page.getByLabel('Reference epoch (s)', { exact: true }).inputValue(), fixtureSummary.reference_time);
    await fillFields({ 'Store result as': productNames.phaseogram, 'Phase bins': 64, 'Time bins': 64 });
    const phaseogram = await timed('candidate_phaseogram_ms', () => runScientificJob({ ...pageInfo.phaseogram, kind: 'pulsar_phaseogram' }));
    await expectProduct('phaseogram', phaseogram);
    const sentPhaseogram = scientificRequests.filter((item) => item.path === '/api/pulsar/phaseogram').at(-1).body;
    assert.equal(sentPhaseogram.expected_event_list_id, sentSearch.expected_event_list_id);
    assert.equal(sentPhaseogram.reference_time, sentSearch.reference_time);
    assert.equal(sentPhaseogram.frequency, selectedFrequency);
    await screenshot('phaseogram', 'completed');
    await quiescentScientificJobs('all_three_pulsar_products_completed');
    record('the native Phaseogram menu and folded-profile handoff share one source and timing solution while preserving the observing gap', { result_id: phaseogram.result_id });

    const expected = { search, fold, phaseogram };
    await writeFile(expectedSummaryPath, JSON.stringify(expected));
    for (const kind of productKinds) await writeFile(productSummaryPaths[kind], JSON.stringify(expected[kind]));
    for (const kind of productKinds) await exportProduct('json', productBaselines[kind], expected[kind]);
    const originalSourceExport = await exportProduct('json', sourceBaseline, { name: 'pulsar_observation' }, { eventDataset: true });
    await verifyEventExportReceipt(sourceBaseline, originalSourceExport);
    record('pre-save complete JSON exports capture all three scientific products and the original native photon list');

    await nativeNavigate('search');
    await configureSearch('native_cancelled_pulsar_search', 3001);
    const cancelled = await responseAfter('/api/pulsar/search', () => page.getByRole('button', { name: 'Search periods', exact: true }).click());
    assert.ok(cancelled.data.job_id);
    submittedJobIds.push({ kind: 'cancelled_pulsar_search', id: cancelled.data.job_id });
    const cancellable = await poll(async () => jobRecord(cancelled.data.job_id)?.job?.status === 'running' ? processChildren() : [],
      (children) => children.some((child) => child.scientific_worker), 'running cancellable actual Pulsar worker');
    ownedChildren.push(...cancellable);
    if (windows) {
      const workers = cancellable.filter((child) => child.scientific_worker);
      assert.ok(workers.every(isPackagedBackend));
      recordWindowsProcesses('worker', workers, 'cancelled_pulsar_search');
    }
    await timed('search_cancellation_ms', async () => {
      await page.getByRole('button', { name: 'Cancel search', exact: true }).click();
      await poll(() => jobStates.get(cancelled.data.job_id)?.job?.status, (status) => status === 'cancelled', 'cancelled Pulsar search receipt');
      await poll(() => liveChildren(cancellable.filter((child) => child.scientific_worker)), (remaining) => remaining.length === 0, 'cancelled Pulsar worker gone');
    });
    await expectProduct('search', search);
    await quiescentScientificJobs('cancelled_search_with_completed_products_intact');
    record('cancelling an actual running search preserves the completed search and publishes no partial product');

    const drafts = {
      search: { 'Store result as': 'unsent_next_pulsar_search', 'Reference epoch (s)': '133623622.125', 'Minimum frequency (Hz)': '0.11', 'Maximum frequency (Hz)': '0.12', 'Frequency samples': 257 },
      fold: { 'Store result as': 'unsent_next_pulsar_fold', 'Reference epoch (s)': '133623623.25', 'Frequency (Hz)': '0.116', 'Phase bins': 32 },
      phaseogram: { 'Store result as': 'unsent_next_pulsar_phaseogram', 'Reference epoch (s)': '133623624.5', 'Frequency (Hz)': '0.114', 'Phase bins': 32, 'Time bins': 20 },
    };
    for (const kind of productKinds) {
      await nativeNavigate(kind);
      await fillFields(drafts[kind]);
      await expectProduct(kind, expected[kind]);
    }
    await writeFile(expectedDraftPath, JSON.stringify(drafts));
    record('native navigation retains all three completed products beside distinct unsent timing drafts');

    await timed('project_save_ms', async () => {
      await responseAfter('/api/projects/save', () => selectDialog('save', project, () => clickMenu(['File', 'Save']), 'Save analysis project'));
      await projectFinished();
    });
    const originalDigest = createHash('sha256').update(await readFile(project)).digest('hex');
    await responseAfter('/api/projects/save', () => selectDialog('save', projectCopy, () => clickMenu(['File', 'Save As...']), 'Save analysis project'));
    await projectFinished();
    assert.equal(createHash('sha256').update(await readFile(project)).digest('hex'), originalDigest);
    record('native Save and Save As preserve the original checkpoint, all full Pulsar products and three separate drafts');

    const beforeOpen = scientificPosts('before_backend_restart');
    const guard = page.getByRole('dialog', { name: 'Unsaved analysis work', exact: true });
    await timed('clean_restart_ms', async () => {
      await page.getByRole('button', { name: 'Restart Python backend', exact: true }).click();
      await poll(async () => {
        if (await guard.isVisible()) throw new Error('A saved Pulsar workspace unexpectedly needs an unsaved-work decision');
        return backendStatus();
      }, (status) => status.phase === 'ready' && status.generation > ready.generation, 'clean Pulsar backend restart', 240_000);
    });
    await projectFinished();
    if (windows) {
      const restarted = await processChildren();
      ownedChildren.push(...restarted);
      recordWindowsProcesses('backend', restarted.filter(isPackagedBackend), 'after_backend_restart');
    }
    assertNoScientificPostsSince(beforeOpen, 'after_backend_restart');
    const reopened = await timed('project_reopen_ms', () => responseAfter('/api/projects/open', () => selectDialog('open', projectCopy, () => clickMenu(['File', 'Open Project...']), 'Open analysis project')));
    await projectFinished();
    await inspectRestoredPulsar(reopened.data.renderer, expected, drafts);
    assertNoScientificPostsSince(beforeOpen, 'after_all_views_and_drafts_reopened');
    await captureJobStatus('same_profile_reopened_after_backend_restart');
    record('clean backend restart and native reopen restore exact read-only results and drafts without scientific recomputation');

    for (const kind of productKinds) {
      for (const [format, destination] of Object.entries(productExports[kind])) {
        await timed(`${kind}_${format}_export_ms`, () => exportProduct(format, destination, expected[kind]));
      }
      assert.equal(await readFile(productExports[kind].json, 'utf8'), await readFile(productBaselines[kind], 'utf8'), `Restored ${kind} JSON must retain exact complete-product bytes`);
    }
    const restoredSourceExport = await exportProduct('json', sourceExport, { name: 'pulsar_observation' }, { eventDataset: true });
    await verifyEventExportReceipt(sourceExport, restoredSourceExport);
    await exportProduct('json', stressRestored, stressProduct);
    assert.equal(await readFile(stressBaseline, 'utf8'), await readFile(stressRestored, 'utf8'));
    const stressReadback = independentSearchReadback(stressFixturePath, stressRestored, stressView);
    record('the separately selected measured probability-stress search survives project round-trip with all full numerical rows independently verified', stressReadback);
    await exportProduct('json', epochRestored, epochFolding);
    assert.equal(await readFile(epochBaseline, 'utf8'), await readFile(epochRestored, 'utf8'));
    record('the measured epoch-folding search independently verifies all grid statistics after project round-trip', independentSearchReadback(fixturePath, epochRestored, epochView));
    const readback = await independentReadback();
    assertNoScientificPostsSince(beforeOpen, 'after_complete_exports_and_independent_readback');
    record('independent ECSV, JSON and FITS readers verify complete search statistics, phase counts and exposure matrices against original photon times', { independent_readback: readback, all_json_baselines_byte_identical: true });

    await nativeNavigate('phaseogram');
    await page.getByLabel('Store result as', { exact: true }).fill('unsaved_final_pulsar_draft');
    await quitNormally({ protectedDraft: true });
    assertNoScientificPostsSince(beforeOpen, 'after_actual_protected_quit');
    record('protected quit exits normally with every captured owned child removed');
    await writeReport('stingray-explorer.pulsar-workflow.v1', {
      fixture: fixtureSummary, selected_frequency_hz: selectedFrequency,
      artifacts: { fixture, fixturePath, stressFixture, stressFixturePath, stressBaseline, stressRestored, stressView, epochBaseline, epochRestored, epochView, project, projectCopy, expectedSummaryPath, expectedDraftPath,
        productBaselines, productSummaryPaths, productExports, sourceBaseline, sourceExport,
        screenshots: Object.fromEntries(productKinds.flatMap((kind) => [['completed_' + kind, join(output, `completed-${kind}.png`)], ['reopened_' + kind, join(output, `reopened-${kind}.png`)]])),
        independentReadback: join(output, 'independent-export-readback.json') },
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
    scientific_post_snapshots: scientificPostSnapshots, scientific_requests: scientificRequests,
    lifecycle_markers: lifecycleMarkers, debugger_drain_observed: debuggerDrainObserved,
    javascript_dialogs: javascriptDialogs, javascript_dialog_errors: javascriptDialogErrors, root_exit_receipt: applicationExitReceipt,
    ...(windows ? { windows_native_processes: windowsNativeProcesses, windows_native_pickers: windowsNativePickers,
      windows_backend_sha256: windowsBackendSha256, windows_picker_sources: windowsPickerHashes,
      windows_application_exit: windowsApplicationExit ?? null } : {}),
    inspector_detached_in_will_quit: lifecycleMarkers.some((marker) => marker.event === 'inspector-detach-requested'),
  }, null, 2));
  if (page && !page.isClosed()) await page.screenshot({ path: join(output, 'failure.png'), fullPage: true }).catch(() => {});
  throw error;
} finally {
  try {
    if (electronApp && !successfulQuit) {
      ownedChildren.push(...await processChildren().catch(() => []));
      await electronApp.evaluate(({ app }) => { app.exit(1); }).catch(() => {});
      if (ownedChildren.length) execFileSync(hostPython, ['-c',
        'import json,psutil,sys\nowned=[]\nfor item in json.load(sys.stdin):\n try:\n  p=psutil.Process(item["pid"])\n  if p.create_time()==item["created"] and p.is_running(): p.terminate(); owned.append(p)\n except psutil.NoSuchProcess: pass\n_,alive=psutil.wait_procs(owned,timeout=3)\nfor p in alive:\n try: p.kill()\n except psutil.NoSuchProcess: pass\npsutil.wait_procs(alive,timeout=3)'], { input: JSON.stringify(ownedChildren), stdio: 'pipe' });
    }
  } finally {
    await windowsApplicationExitWatcher?.stop().catch(() => {});
    await metrics?.stop().catch(() => {});
    await previewServer?.close().catch(() => {});
  }
}
