/**
 * Native Pulsar search, candidate handoff, folding, phaseogram and persistence.
 * Only native chooser path selection is automated. Scientific workers, project
 * operations and exports are real, with an empty PATH and isolated profile.
 */
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { appendFileSync, writeFileSync } from 'node:fs';
import { mkdir, mkdtemp, readFile, readdir, realpath, writeFile } from 'node:fs/promises';
import { createRequire } from 'node:module';
import { dirname, join, resolve } from 'node:path';
import { tmpdir } from 'node:os';
import { fileURLToPath } from 'node:url';
import { parseArgs } from 'node:util';
import { startProcessMetrics } from './process_metrics.mjs';
import { recordApplicationProcesses, watchFreshOpenRequests } from './native_evidence.mjs';

const { values } = parseArgs({ options: {
  app: { type: 'string' },
  python: { type: 'string' }, 'tools-dir': { type: 'string' }, output: { type: 'string' }, root: { type: 'string' },
  'app-manifest-sha256': { type: 'string' }, 'reopen-project': { type: 'string' },
  'expected-summary': { type: 'string' }, 'expected-draft': { type: 'string' },
  'exercise-unsaved-quit': { type: 'boolean', default: false },
  'disconnect-inspector-on-quit': { type: 'boolean', default: false },
} });
assert.ok(values.app, 'Pass --app /absolute/path/Stingray Explorer.app');
assert.match(values['app-manifest-sha256'] ?? '', /^[a-f0-9]{64}$/, 'Pass --app-manifest-sha256 from the immutable-app proof');
const root = values.root ? resolve(values.root) : resolve(dirname(fileURLToPath(import.meta.url)), '..');
const bundle = await realpath(resolve(values.app));
const harnessPath = fileURLToPath(import.meta.url);
const harnessSourceSha256 = createHash('sha256').update(await readFile(harnessPath)).digest('hex');
const binaries = await readdir(join(bundle, 'Contents/MacOS'));
assert.equal(binaries.length, 1);
const executable = join(bundle, 'Contents/MacOS', binaries[0]);
const requireProject = createRequire(join(root, 'package.json'));
const requireTools = values['tools-dir'] ? createRequire(join(resolve(values['tools-dir']), 'package.json')) : requireProject;
const { _electron: electron } = requireTools('playwright');
const outputCandidate = values.output ? resolve(values.output) : await mkdtemp(join(tmpdir(), 'stingray-pulsar-workflow-'));
await mkdir(outputCandidate, { recursive: true });
const output = await realpath(outputCandidate);
assert.ok(!(await readdir(output)).includes('result.json'), 'Use a new output directory; existing acceptance evidence must remain unchanged');
const workingDirectory = join(output, 'isolated-working-directory');
const emptyToolPath = join(output, 'empty-tool-path');
const profile = join(output, 'chromium-profile');
const isolatedTemporaryDirectory = join(output, 'isolated-tmp');
await Promise.all([workingDirectory, emptyToolPath, isolatedTemporaryDirectory].map((path) => mkdir(path)));
const hostPython = values.python ? resolve(values.python) : join(root, '.pixi/envs/default/bin/python');
const fixture = join(output, 'pulsar_observation.evt');
const fixturePath = join(output, 'coherent-observation.json');
const fixtureGeneratorPath = join(root, 'e2e/create_pulsar_fixture.py');
const fixtureGeneratorSha256 = createHash('sha256').update(await readFile(fixtureGeneratorPath)).digest('hex');
const fixtureSummary = values['reopen-project'] ? null : JSON.parse(execFileSync(hostPython,
  [fixtureGeneratorPath, fixture, '--summary', fixturePath], { encoding: 'utf8' }));
const project = join(output, 'pulsar-workspace.srproj');
const projectCopy = join(output, 'pulsar-workspace-copy.srproj');
const expectedSummaryPath = join(output, 'expected-pulsar-summary.json');
const expectedDraftPath = join(output, 'expected-pulsar-drafts.json');
const readerPath = join(root, 'e2e/verify_pulsar_exports.py');
const readerSourceSha256 = createHash('sha256').update(await readFile(readerPath)).digest('hex');
const appAsarPath = join(bundle, 'Contents/Resources/app.asar');
const applicationBinding = {
  manifest_sha256: values['app-manifest-sha256'],
  asar_sha256: createHash('sha256').update(await readFile(appAsarPath)).digest('hex'),
  executable_sha256: createHash('sha256').update(await readFile(executable)).digest('hex'),
};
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
let electronApp, applicationProcess, page, metrics, memoryReport;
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

async function choose(label, option) {
  await page.getByRole('combobox', { name: label, exact: true }).click();
  await page.getByRole('option', { name: option }).click();
}

async function navigate(path, heading) {
  await page.evaluate((route) => { location.hash = route; }, path);
  await page.getByRole('heading', { name: heading, exact: true }).waitFor();
}

async function selectDialog(kind, path) {
  await electronApp.evaluate(({ dialog }, selection) => {
    if (selection.kind === 'open') {
      dialog.showOpenDialogSync = () => [selection.path];
      dialog.showOpenDialog = async () => ({ canceled: false, filePaths: [selection.path] });
    } else {
      dialog.showSaveDialogSync = () => selection.path || undefined;
      dialog.showSaveDialog = async () => selection.path
        ? ({ canceled: false, filePath: selection.path }) : ({ canceled: true });
    }
  }, { kind, path });
}

async function responseAfter(endpoint, action) {
  const pending = page.waitForResponse((response) =>
    new URL(response.url()).pathname === endpoint && response.request().method() === 'POST', { timeout: 120_000 })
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
  return JSON.parse(execFileSync(hostPython, ['-c',
    'import json,psutil,sys\nitems=[]\nfor p in psutil.Process(int(sys.argv[1])).children(recursive=True):\n try:\n  args=p.cmdline(); items.append({"pid":p.pid,"created":p.create_time(),"executable":p.exe(),"frozen_worker":"--multiprocessing-fork" in args})\n except (psutil.NoSuchProcess,psutil.AccessDenied): pass\nprint(json.dumps(items))',
    String(applicationProcess.pid)], { encoding: 'utf8' }));
}

async function liveChildren(children) {
  return JSON.parse(execFileSync(hostPython, ['-c',
    'import json,psutil,sys\nremaining=[]\nfor item in json.loads(sys.argv[1]):\n try:\n  p=psutil.Process(item["pid"])\n  if p.create_time()==item["created"] and p.is_running() and p.status()!=psutil.STATUS_ZOMBIE: remaining.append(item["pid"])\n except psutil.NoSuchProcess: pass\nprint(json.dumps(remaining))', JSON.stringify(children)], { encoding: 'utf8' }));
}

async function runScientificJob({ endpoint, button, kind, timeout = 600_000 }) {
  const started = await responseAfter(endpoint, () => page.getByRole('button', { name: button, exact: true }).click());
  assert.ok(started.data.job_id, `${kind} must use a real background worker`);
  submittedJobIds.push({ kind, id: started.data.job_id });
  const workers = await poll(async () => {
    jobRecord(started.data.job_id);
    return processChildren();
  }, (children) => children.some((child) => child.frozen_worker), `${kind} frozen scientific worker`);
  assert.ok(workers.filter((child) => child.frozen_worker).every((child) => child.executable.startsWith(bundle)));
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

async function configureSearch(name, count = 2049, method = 'Z²ₙ (unbinned)') {
  await choose('Search method', method);
  await fillFields({
    'Store result as': name, 'Reference epoch (s)': '300000000',
    'Minimum frequency (Hz)': '6.875', 'Maximum frequency (Hz)': '7.375',
    'Frequency samples': count, 'Phase bins': 64,
  });
  if (method === 'Z²ₙ (unbinned)') await page.getByLabel('Harmonics', { exact: true }).fill('1');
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
  await selectDialog('save', destination);
  await clickMenu(['File', 'Export...']);
  await page.getByRole('tab', { name: 'Export / conversion', exact: true }).waitFor();
  await page.getByRole('combobox', { name: 'Loaded object', exact: true }).click();
  assert.equal(await page.getByRole('option', { name: /^native_cancelled_pulsar_search / }).count(), 0, 'Cancellation must not publish a partial search');
  await page.getByRole('option', { name: new RegExp(`^${product.name} `) }).click();
  await choose('Format', format.toUpperCase());
  await page.getByRole('button', { name: 'Choose destination', exact: true }).click();
  const response = await responseAfter('/api/utilities/io/export', () => page.getByRole('button', { name: 'Export', exact: true }).click());
  if (eventDataset) {
    assert.equal(response.data.object_type, 'event_list');
    assert.equal(response.data.object_name, product.name);
  } else assert.equal(response.data.result_id, product.result_id);
  assert.equal(response.data.verified, true);
  return response;
}

async function independentReadback() {
  const reportPath = join(output, 'independent-export-readback.json');
  const result = JSON.parse(execFileSync(hostPython, [readerPath,
    '--fixture', fixturePath, '--search-baseline', productBaselines.search,
    '--fold-baseline', productBaselines.fold, '--phaseogram-baseline', productBaselines.phaseogram,
    '--search-summary', productSummaryPaths.search, '--fold-summary', productSummaryPaths.fold,
    '--phaseogram-summary', productSummaryPaths.phaseogram,
    '--directory', output, '--source-export', sourceExport, '--report', reportPath,
  ], { encoding: 'utf8', maxBuffer: 16 * 1024 * 1024 }));
  assert.equal(result.status, 'passed');
  return result;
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
  assert.equal(createHash('sha256').update(await readFile(appAsarPath)).digest('hex'), applicationBinding.asar_sha256, 'The packaged application changed during the run');
  assert.equal(createHash('sha256').update(await readFile(executable)).digest('hex'), applicationBinding.executable_sha256, 'The packaged executable changed during the run');
  await writeFile(join(output, 'result.json'), JSON.stringify({
    schema, status: 'passed', checks, timings_ms: timings,
    process_metrics: memoryReport, isolation: { app: bundle, cwd: workingDirectory, path: emptyToolPath, user_data: profile },
    process_exit: { code: 0, signal: null, captured_owned_children_remaining: 0 },
    process_inventory: recordApplicationProcesses(hostPython, output, applicationExitReceipt, ownedChildren),
    lifecycle_markers: lifecycleMarkers, debugger_drain_observed: debuggerDrainObserved,
    inspector_detached_in_will_quit: lifecycleMarkers.some((marker) => marker.event === 'inspector-detach-requested'),
    harness_source_sha256: harnessSourceSha256,
    reader_source_sha256: readerSourceSha256, fixture_generator_sha256: fixtureGeneratorSha256,
    application_binding: applicationBinding,
    scientific_post_snapshots: scientificPostSnapshots,
    scientific_requests: scientificRequests,
    javascript_dialogs: javascriptDialogs,
    root_exit_receipt: applicationExitReceipt,
    job_status_evidence: { submittedJobIds, streamConsoleEvents, snapshots: jobStatusSnapshots },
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
  const launchStartedAt = performance.now();
  electronApp = await electron.launch({
    executablePath: executable, cwd: workingDirectory,
    args: [`--user-data-dir=${profile}`],
    env: { PATH: emptyToolPath, TMPDIR: isolatedTemporaryDirectory, LANG: 'en_US.UTF-8', NODE_ENV: 'development', ELECTRON_RENDERER_URL: 'http://127.0.0.1:1/must-not-be-used' },
    timeout: 180_000,
  });
  applicationProcess = electronApp.process();
  applicationProcess.once('exit', (code, signal) => {
    applicationExitReceipt = { pid: applicationProcess.pid, code, signal, at_epoch_ms: Date.now() };
    writeFileSync(join(output, 'application-exit.json'), JSON.stringify(applicationExitReceipt, null, 2));
  });
  captureLifecycle(applicationProcess.stdout);
  captureLifecycle(applicationProcess.stderr);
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
  metrics = await startProcessMetrics({ pid: applicationProcess.pid, python: hostPython, intervalMs: 100 });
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
  const ready = await poll(backendStatus, (status) => status.phase === 'ready', 'packaged backend readiness', 240_000);
  timings.launch_to_authenticated_ready_ms = Math.round((performance.now() - launchStartedAt) * 100) / 100;
  const shell = await electronApp.evaluate(({ app }) => ({
    isPackaged: app.isPackaged, appPath: app.getAppPath(), cwd: process.cwd(), architecture: process.arch,
    userData: app.getPath('userData'), sessionData: app.getPath('sessionData'), executable: process.execPath,
  }));
  assert.equal(shell.isPackaged, true);
  assert.equal(shell.appPath, join(bundle, 'Contents/Resources/app.asar'));
  assert.equal(shell.executable, executable);
  assert.equal(shell.architecture, process.arch);
  assert.equal(shell.cwd, workingDirectory);
  assert.equal(shell.userData, profile);
  assert.equal(shell.sessionData, profile);
  assert.ok(page.url().startsWith('file://'));
  assert.equal(await page.evaluate(() => window.electronAPI.isDev()), false);
  ownedChildren = await processChildren();
  assert.ok(ownedChildren.some((child) => child.executable.startsWith(bundle) && child.executable.endsWith('/stingray-backend')));
  record('self-contained Pulsar beta starts with production assets and an empty tool PATH', { shell });

  if (values['reopen-project']) {
    assert.ok(values['expected-summary'] && values['expected-draft'], 'Fresh reopening requires expected views and drafts');
    const expected = JSON.parse(await readFile(resolve(values['expected-summary']), 'utf8'));
    const drafts = JSON.parse(await readFile(resolve(values['expected-draft']), 'utf8'));
    const sourceProject = await realpath(resolve(values['reopen-project']));
    const sourceProjectDigest = createHash('sha256').update(await readFile(sourceProject)).digest('hex');
    const beforeOpen = scientificPosts('fresh_ready_before_open');
    for (const key of scientificCounterKeys) assert.equal(beforeOpen[key], 0);
    await selectDialog('open', sourceProject);
    const opened = await timed('fresh_project_reopen_ms', () => responseAfter('/api/projects/open', () => clickMenu(['File', 'Open Project...'])));
    await projectFinished();
    await inspectRestoredPulsar(opened.data.renderer, expected, drafts);
    assertNoScientificPostsSince(beforeOpen, 'fresh_all_views_and_drafts_restored');
    record('a fresh-profile application restores all three exact Pulsar views and distinct unsent drafts without scientific submissions', {
      result_ids: Object.fromEntries(productKinds.map((kind) => [kind, expected[kind].result_id])), scientific_posts: scientificPostCounts(),
    });
    await quiescentScientificJobs('fresh_profile_reopened');
    record('read-only restored search, pulse profile and phaseogram render with no active jobs');
    if (values['exercise-unsaved-quit']) await page.getByLabel('Store result as', { exact: true }).fill('unsaved_fresh_pulsar_quit_probe');
    await quitNormally({ protectedDraft: values['exercise-unsaved-quit'] });
    assertNoScientificPostsSince(beforeOpen, 'fresh_actual_quit');
    assert.equal(createHash('sha256').update(await readFile(sourceProject)).digest('hex'), sourceProjectDigest);
    record('fresh-profile quit exits normally and removes every captured owned child');
    await writeReport('stingray-explorer.pulsar-fresh-reopen.v1', {
      scientific_posts: scientificPostCounts(), source_project_sha256: sourceProjectDigest, api_posts: finishFreshOpen(),
      original_project: sourceProject, expected_summary: resolve(values['expected-summary']), expected_draft: resolve(values['expected-draft']),
      protected_quit_exercised: values['exercise-unsaved-quit'],
      screenshots: Object.fromEntries(productKinds.map((kind) => [kind, join(output, `reopened-${kind}.png`)])),
    });
  } else {
    await selectDialog('open', fixture);
    await timed('native_import_ms', async () => {
      await clickMenu(['File', 'Open Data File...']);
      await page.getByRole('button', { name: 'Load Event List', exact: true }).click();
      await page.getByRole('heading', { name: 'Loaded Event Lists', exact: true }).waitFor();
      await page.getByText('pulsar_observation', { exact: true }).waitFor();
    });
    record('native import reads an independent coherent Poisson fixture with a large mission epoch and an observing gap', fixtureSummary);

    await nativeNavigate('search');
    await choose('Event list', /pulsar_observation/);
    await configureSearch('native_pulsar_epoch_folding_search', 129, 'Epoch folding');
    const epochFolding = await timed('epoch_folding_search_ms', () => runScientificJob({
      ...pageInfo.search, kind: 'pulsar_epoch_folding_search',
    }));
    await expectProduct('search', epochFolding);
    record('a real frozen worker completes an epoch-folding frequency search', { result_id: epochFolding.result_id });

    await configureSearch(productNames.search);
    const search = await timed('unbinned_z2_search_ms', () => runScientificJob({ ...pageInfo.search, kind: 'pulsar_unbinned_z2_search' }));
    await expectProduct('search', search);
    assert.equal(search.name, productNames.search);
    const sentSearches = scientificRequests.filter((item) => item.path === '/api/pulsar/search');
    const sentSearch = sentSearches.at(-1).body;
    assert.equal(sentSearch.event_list_name, 'pulsar_observation');
    assert.ok(sentSearch.expected_event_list_id);
    assert.equal(sentSearch.reference_time, '300000000');
    assert.equal(sentSearch.frequency_min, 6.875);
    assert.equal(sentSearch.frequency_max, 7.375);
    assert.equal(sentSearch.frequency_count, 2049);
    assert.equal(sentSearch.method, 'z2_n');
    assert.equal(sentSearch.nharm, 1);
    assert.equal(sentSearch.background, true);
    assert.equal(search.display.original_frequency_count, 2049);
    assert.ok(search.display.displayed_frequency_count < 2049);
    assert.equal(search.arrays.frequencies.length, search.display.displayed_frequency_count);
    assert.equal(search.display.full_record_verified, true);
    assert.equal(search.display.export_full_product_available, true);
    const candidateTable = page.getByRole('table', { name: 'Period search candidates', exact: true });
    await candidateTable.getByRole('columnheader', { name: 'Local ln(p)', exact: true }).waitFor();
    await candidateTable.getByRole('columnheader', { name: 'Reference status', exact: true }).waitFor();
    if (search.candidates[0].local_p_value === 0) {
      const previewIndex = search.display.frequency_indices.indexOf(search.candidates[0].index);
      assert.ok(previewIndex >= 0);
      assert.ok(Number.isFinite(search.inference.local_log_p_values[previewIndex]));
      await candidateTable.getByRole('row').nth(1).getByText('Underflow (stored 0)', { exact: true }).waitFor();
    }
    await screenshot('search', 'completed');
    record('the native period-search page computes an unbinned search with a bounded preview and preserves the complete declared grid', { result_id: search.result_id, frequency_samples: 2049, displayed_frequencies: search.display.displayed_frequency_count });

    const beforeFoldHandoff = scientificPosts('before_candidate_fold_handoff');
    await page.getByRole('button', { name: 'Fold candidate 1', exact: true }).click();
    await page.getByRole('heading', { name: pageInfo.fold.heading, exact: true }).waitFor();
    assertNoScientificPostsSince(beforeFoldHandoff, 'after_candidate_fold_handoff');
    const selectedFrequency = Number(await page.getByLabel('Frequency (Hz)', { exact: true }).inputValue());
    assert.ok(Math.abs(selectedFrequency - fixtureSummary.frequency) <= 1 / fixtureSummary.duration_seconds, 'The strongest candidate must recover the declared coherent frequency within one Fourier resolution');
    assert.equal(await page.getByLabel('Reference epoch (s)', { exact: true }).inputValue(), '300000000');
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
    assert.equal(await page.getByLabel('Reference epoch (s)', { exact: true }).inputValue(), '300000000');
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
    await exportProduct('json', sourceBaseline, { name: 'pulsar_observation' }, { eventDataset: true });
    record('pre-save complete JSON exports capture all three scientific products and the original native photon list');

    await nativeNavigate('search');
    await configureSearch('native_cancelled_pulsar_search');
    const cancelled = await responseAfter('/api/pulsar/search', () => page.getByRole('button', { name: 'Search periods', exact: true }).click());
    assert.ok(cancelled.data.job_id);
    submittedJobIds.push({ kind: 'cancelled_pulsar_search', id: cancelled.data.job_id });
    const cancellable = await poll(async () => jobRecord(cancelled.data.job_id)?.job?.status === 'running' ? processChildren() : [],
      (children) => children.some((child) => child.frozen_worker), 'running cancellable frozen Pulsar worker');
    ownedChildren.push(...cancellable);
    await timed('search_cancellation_ms', async () => {
      await page.getByRole('button', { name: 'Cancel search', exact: true }).click();
      await poll(() => jobStates.get(cancelled.data.job_id)?.job?.status, (status) => status === 'cancelled', 'cancelled Pulsar search receipt');
      await poll(() => liveChildren(cancellable.filter((child) => child.frozen_worker)), (remaining) => remaining.length === 0, 'cancelled Pulsar worker gone');
    });
    await expectProduct('search', search);
    await quiescentScientificJobs('cancelled_search_with_completed_products_intact');
    record('cancelling a running frozen search preserves the completed search and publishes no partial product');

    const drafts = {
      search: { 'Store result as': 'unsent_next_pulsar_search', 'Reference epoch (s)': '300000001.125', 'Minimum frequency (Hz)': '6.5', 'Maximum frequency (Hz)': '8.5', 'Frequency samples': 257 },
      fold: { 'Store result as': 'unsent_next_pulsar_fold', 'Reference epoch (s)': '300000002.25', 'Frequency (Hz)': '8.25', 'Phase bins': 32 },
      phaseogram: { 'Store result as': 'unsent_next_pulsar_phaseogram', 'Reference epoch (s)': '300000003.5', 'Frequency (Hz)': '9.5', 'Phase bins': 32, 'Time bins': 20 },
    };
    for (const kind of productKinds) {
      await nativeNavigate(kind);
      await fillFields(drafts[kind]);
      await expectProduct(kind, expected[kind]);
    }
    await writeFile(expectedDraftPath, JSON.stringify(drafts));
    record('native navigation retains all three completed products beside distinct unsent timing drafts');

    await selectDialog('save', project);
    await timed('project_save_ms', async () => {
      await responseAfter('/api/projects/save', () => clickMenu(['File', 'Save']));
      await projectFinished();
    });
    const originalDigest = createHash('sha256').update(await readFile(project)).digest('hex');
    await selectDialog('save', projectCopy);
    await responseAfter('/api/projects/save', () => clickMenu(['File', 'Save As...']));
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
    assertNoScientificPostsSince(beforeOpen, 'after_backend_restart');
    await selectDialog('open', projectCopy);
    const reopened = await timed('project_reopen_ms', () => responseAfter('/api/projects/open', () => clickMenu(['File', 'Open Project...'])));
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
    await exportProduct('json', sourceExport, { name: 'pulsar_observation' }, { eventDataset: true });
    assert.equal(await readFile(sourceExport, 'utf8'), await readFile(sourceBaseline, 'utf8'), 'The native photon list and lineage must retain exact JSON bytes');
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
      artifacts: { fixture, fixturePath, project, projectCopy, expectedSummaryPath, expectedDraftPath,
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
    inspector_detached_in_will_quit: lifecycleMarkers.some((marker) => marker.event === 'inspector-detach-requested'),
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
