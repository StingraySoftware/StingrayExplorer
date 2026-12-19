/**
 * Real production Electron/frozen-Python acceptance, without a source server.
 * Only the OS chooser selection is automated. The launched app receives an
 * explicit minimal environment, no developer tools in PATH, and a fresh cwd.
 * Host Python is used only to create fixtures and independently inspect files
 * and task-owned processes; it is never passed to the application.
 * Optional --disconnect-inspector-on-quit detaches only the test's inspector
 * during public will-quit, after app guards and shutdown; actual code-zero
 * exit and complete captured-child cleanup remain required.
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
import { replaceSpectrumWithPendingDiagnostic } from './workspace_observations.mjs';
import { startProcessMetrics } from './process_metrics.mjs';
import { recordApplicationProcesses } from './native_evidence.mjs';

const { values } = parseArgs({ options: {
  app: { type: 'string' },
  python: { type: 'string' },
  'tools-dir': { type: 'string' },
  output: { type: 'string' },
  root: { type: 'string' },
  'disconnect-inspector-on-quit': { type: 'boolean', default: false },
} });
assert.ok(values.app, 'Pass --app /absolute/path/Stingray Explorer.app');
const root = values.root ? resolve(values.root) : resolve(dirname(fileURLToPath(import.meta.url)), '..');
const harnessSourceSha256 = createHash('sha256').update(await readFile(fileURLToPath(import.meta.url))).digest('hex');
const bundle = await realpath(resolve(values.app));
const binaries = await readdir(join(bundle, 'Contents/MacOS'));
assert.equal(binaries.length, 1, 'The bundle must have one main executable');
const executable = join(bundle, 'Contents/MacOS', binaries[0]);
const requireProject = createRequire(join(root, 'package.json'));
const requireTools = values['tools-dir']
  ? createRequire(join(resolve(values['tools-dir']), 'package.json')) : requireProject;
const { _electron: electron } = requireTools('playwright');
const outputCandidate = values.output ? resolve(values.output) : await mkdtemp(join(tmpdir(), 'stingray-packaged-workflow-'));
await mkdir(outputCandidate, { recursive: true });
const output = await realpath(outputCandidate);
const workingDirectory = join(output, 'isolated-working-directory');
const emptyToolPath = join(output, 'empty-tool-path');
const isolatedProfile = join(output, 'chromium-profile');
const isolatedTemporaryDirectory = join(output, 'isolated-tmp');
await Promise.all([workingDirectory, emptyToolPath, isolatedTemporaryDirectory].map((path) => mkdir(path)));
const hostPython = values.python ? resolve(values.python) : join(root, '.pixi/envs/default/bin/python');
const fixture = join(output, 'workspace_observation.evt');
const project = join(output, 'packaged-workspace.srproj');
const projectCopy = join(output, 'packaged-workspace-copy.srproj');
const protectedProject = join(output, 'packaged-before-restart.srproj');
const exported = join(output, 'packaged-spectrum.ecsv');
const exportedDynamic = join(output, 'packaged-dynamical-spectrum.ecsv');
execFileSync(hostPython, [join(root, 'e2e/create_workspace_fixture.py'), fixture, '--duration', '2048'], { stdio: 'pipe' });
const fixtureSummary = JSON.parse(execFileSync(hostPython, ['-c',
  'import json,sys,numpy as np\nfrom astropy.io import fits\nwith fits.open(sys.argv[1],memmap=False) as h:\n p=h["EVENTS"].data["PI"]; print(json.dumps({"photons":len(p),"selected_photons":int(np.count_nonzero((p>=200)&(p<600))),"duration_seconds":2048}))', fixture], { encoding: 'utf8' }));

const checks = [];
const timings = {};
const jobStates = new Map();
const saveReceipts = [];
const rendererErrors = [];
const lifecycleMarkers = [];
const javascriptDialogs = [];
const javascriptDialogErrors = [];
const dialogHandlers = [];
let quitRequested = false;
let applicationExitReceipt = null;
let debuggerDrainObserved = false;
let electronApp;
let applicationProcess;
let page;
let successfulQuit = false;
let ownedChildren = [];
let metrics;
let memoryReport;

function captureLifecycle(stream) {
  let pending = '';
  stream?.setEncoding('utf8');
  stream?.on('data', (chunk) => {
    // Retain only our markers and the debugger-drain flag, never application
    // output, credentials or request data.
    if (chunk.includes('Waiting for the debugger to disconnect')) debuggerDrainObserved = true;
    pending = (pending + chunk).slice(-8192);
    while (pending.includes('\n')) {
      const end = pending.indexOf('\n');
      const line = pending.slice(0, end);
      pending = pending.slice(end + 1);
      if (line.startsWith('CORE_ACCEPTANCE_LIFECYCLE ')) {
        const marker = JSON.parse(line.slice('CORE_ACCEPTANCE_LIFECYCLE '.length));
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

async function timed(label, operation) {
  const start = performance.now();
  metrics?.mark(`${label}:start`);
  try { return await operation(); }
  finally {
    timings[label] = Math.round((performance.now() - start) * 100) / 100;
    metrics?.mark(`${label}:end`);
  }
}

async function poll(operation, predicate, description, timeout = 120_000) {
  const deadline = Date.now() + timeout;
  do {
    const result = await operation();
    if (predicate(result)) return result;
    await new Promise((resolvePromise) => setTimeout(resolvePromise, 100));
  } while (Date.now() < deadline);
  throw new Error(`Timed out waiting for ${description}`);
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
    new URL(response.url()).pathname === endpoint && response.request().method() === 'POST')
    .then((response) => ({ response }), (error) => ({ error }));
  await action();
  const outcome = await pending;
  if (outcome.error) throw outcome.error;
  const response = outcome.response;
  const payload = await response.json();
  assert.equal(response.status(), 200, endpoint);
  assert.equal(payload.success, true, `${endpoint}: ${payload.message}`);
  return payload;
}

async function projectOperationFinished() {
  await poll(() => page.getByRole('button', { name: 'Save analysis project', exact: true }).isEnabled(), Boolean, 'project operation completion');
}

async function backendStatus() {
  return page.evaluate(() => window.electronAPI.getBackendStatus());
}

function jobRecord(id) {
  const record = jobStates.get(id);
  if (record?.job?.status === 'failed') {
    throw new Error(`Frozen background job failed: ${record.job.error_message ?? record.job.progress_message}`);
  }
  return record;
}

async function processChildren() {
  return JSON.parse(execFileSync(hostPython, ['-c',
    'import json,psutil,sys\nitems=[]\nfor p in psutil.Process(int(sys.argv[1])).children(recursive=True):\n try:\n  args=p.cmdline()\n  items.append({"pid":p.pid,"created":p.create_time(),"name":p.name(),"executable":p.exe(),"frozen_worker":"--multiprocessing-fork" in args})\n except (psutil.NoSuchProcess,psutil.AccessDenied): pass\nprint(json.dumps(items))',
    String(applicationProcess.pid)], { encoding: 'utf8' }));
}

async function liveChildren(children) {
  return JSON.parse(execFileSync(hostPython, ['-c',
    'import json,psutil,sys\nremaining=[]\nfor item in json.loads(sys.argv[1]):\n try:\n  p=psutil.Process(item["pid"])\n  if p.create_time()==item["created"] and p.is_running() and p.status()!=psutil.STATUS_ZOMBIE: remaining.append(item["pid"])\n except psutil.NoSuchProcess: pass\nprint(json.dumps(remaining))',
    JSON.stringify(children)], { encoding: 'utf8' }));
}

try {
  const launchedAt = performance.now();
  electronApp = await electron.launch({
    executablePath: executable,
    cwd: workingDirectory,
    args: [`--user-data-dir=${isolatedProfile}`],
    env: {
      PATH: emptyToolPath,
      TMPDIR: isolatedTemporaryDirectory,
      LANG: 'en_US.UTF-8',
      NODE_ENV: 'development',
      ELECTRON_RENDERER_URL: 'http://127.0.0.1:1/must-not-be-used',
    },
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
    const emit = (event) => process.stdout.write(`CORE_ACCEPTANCE_LIFECYCLE ${JSON.stringify({ event, at_epoch_ms: Date.now(), windows: BrowserWindow.getAllWindows().length })}\n`);
    app.on('before-quit', () => emit('before-quit'));
    app.once('window-all-closed', () => emit('window-all-closed'));
    app.once('will-quit', () => {
      emit('will-quit');
      // Detach the automation debugger only after public final shutdown.
      // The host still requires actual root code 0 and all owned children gone.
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
  // A public listener avoids Playwright's unhandled default-close race after
  // Electron has consumed a beforeunload dialog during an approved quit.
  // Late transport errors qualify only with the actual final lifecycle,
  // root code zero and complete captured-child cleanup checked below.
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
  page.on('response', async (response) => {
    const pathname = new URL(response.url()).pathname;
    if (pathname === '/api/projects/save' && response.request().method() === 'POST') {
      try {
        const payload = await response.json();
        saveReceipts.push({ success: payload.success, bytes: payload.data?.bytes, backend_session_id: payload.data?.backend_session_id, state_revision: payload.data?.state_revision });
      } catch { /* Failed response bodies do not acknowledge a save. */ }
    }
    const match = pathname.match(/^\/api\/jobs\/([^/]+)(?:\/(partials|result))?$/);
    if (!match || response.request().method() !== 'GET') return;
    try {
      const payload = await response.json();
      if (!payload.success || !payload.data) return;
      const record = jobStates.get(match[1]) ?? {};
      if (match[2] === 'result') record.result = payload;
      else if (match[2] === 'partials') {
        record.partials = payload.data;
        if (!record.firstPartialAt && Array.isArray(payload.data) && payload.data.some((item) => item.n_segments > 0)) {
          record.firstPartialAt = performance.now();
        }
      } else record.job = payload.data;
      jobStates.set(match[1], record);
    } catch { /* A cancelled response body has no accepted result. */ }
  });
  const ready = await poll(backendStatus, (status) => status.phase === 'ready', 'packaged frozen backend readiness', 240_000);
  let currentGeneration = ready.generation;
  timings.launch_to_authenticated_ready_ms = Math.round((performance.now() - launchedAt) * 100) / 100;
  const shell = await electronApp.evaluate(({ app }) => ({
    isPackaged: app.isPackaged, appPath: app.getAppPath(), executable: process.execPath, cwd: process.cwd(),
    userData: app.getPath('userData'), sessionData: app.getPath('sessionData'), architecture: process.arch,
  }));
  assert.equal(shell.isPackaged, true);
  assert.equal(await page.evaluate(() => window.electronAPI.isDev()), false);
  assert.ok(shell.appPath.startsWith(bundle));
  assert.equal(shell.cwd, workingDirectory);
  assert.equal(shell.architecture, process.arch);
  assert.ok(shell.userData === isolatedProfile || shell.userData.startsWith(`${isolatedProfile}/`));
  assert.ok(shell.sessionData === isolatedProfile || shell.sessionData.startsWith(`${isolatedProfile}/`));
  assert.ok(page.url().startsWith('file://'));
  ownedChildren = await processChildren();
  assert.ok(ownedChildren.some((child) => child.executable.startsWith(bundle) && child.executable.endsWith('/stingray-backend')));
  assert.ok(ownedChildren.every((child) => !child.executable.includes('/.pixi/')));
  record('self-contained packaged app starts from isolated cwd and developer-free PATH', { shell, renderer_url: page.url(), generation: ready.generation });

  const applicationMenu = await electronApp.evaluate(({ app }) => app.name);
  await clickMenu([process.platform === 'darwin' ? applicationMenu : 'Edit', 'Preferences...']);
  const preferences = page.getByRole('dialog', { name: 'Preferences', exact: true });
  await preferences.getByRole('switch', { name: 'Dark appearance', exact: true }).waitFor();
  await preferences.getByRole('button', { name: 'Done', exact: true }).click();
  await preferences.waitFor({ state: 'hidden' });
  const mainLeft = () => page.getByRole('main').evaluate((element) => Number.parseFloat(getComputedStyle(element).marginLeft));
  const originalLeft = await mainLeft();
  await clickMenu(['View', 'Toggle Sidebar']);
  await poll(mainLeft, (left) => originalLeft > 0 ? left < 0.1 : left > 100, 'visible sidebar collapse or expansion');
  await clickMenu(['View', 'Toggle Sidebar']);
  await poll(mainLeft, (left) => Math.abs(left - originalLeft) < 0.1, 'restored sidebar layout');
  record('packaged Preferences and sidebar native commands work');

  await selectDialog('open', fixture);
  await timed('native_import_ms', async () => {
    await clickMenu(['File', 'Open Data File...']);
    await page.getByRole('heading', { name: 'Data Ingestion', exact: true }).waitFor();
    await page.getByRole('button', { name: 'Load Event List', exact: true }).click();
    await page.getByRole('heading', { name: 'Loaded Event Lists', exact: true }).waitFor();
    await page.getByText('workspace_observation', { exact: true }).waitFor();
  });
  record('native import uses signed grants and bundled scientific FITS reader', { photons: fixtureSummary.photons });

  await navigate('/quicklook/dynamical-power-spectrum', 'Dynamical Power Spectrum');
  await choose('Event list', /workspace_observation/);
  await page.getByLabel('Time bin dt (s)', { exact: true }).fill('0.0078125');
  await page.getByLabel('Segment size (s)', { exact: true }).fill('16');
  await page.getByLabel('Store as (optional)', { exact: true }).fill('packaged_dynamic');
  await page.getByLabel('Run in background (cancellable)', { exact: true }).check();
  const dynamicStartedAt = performance.now();
  const dynamicSubmission = await responseAfter('/api/spectrum/dynamical-power-spectrum', () => page.getByRole('button', { name: 'Compute', exact: true }).click());
  const dynamicId = dynamicSubmission.data.job_id;
  const worker = await poll(async () => { jobRecord(dynamicId); return processChildren(); }, (children) => children.some((child) => child.frozen_worker), 'real frozen multiprocessing child');
  assert.ok(worker.filter((child) => child.frozen_worker).every((child) => child.executable.startsWith(bundle)));
  ownedChildren.push(...worker);
  const dynamicRecord = await poll(() => jobRecord(dynamicId), (item) => Boolean(item?.result), 'frozen background result', 240_000);
  assert.equal(dynamicRecord.result.success, true);
  assert.ok(dynamicRecord.result.data.dyn_ps.length > 0);
  assert.ok(dynamicRecord.result.data.time.length > 0);
  assert.ok(dynamicRecord.result.data.display_projection);
  assert.ok(dynamicRecord.result.data.display_projection.display_shape.every((size) => size <= 512));
  assert.equal(dynamicRecord.result.data.display_projection.method, 'finite_mean');
  assert.ok(dynamicRecord.result.data.shape[0] > dynamicRecord.result.data.dyn_ps.length);
  await page.getByText(`Result ID: ${dynamicRecord.result.data.result_id}`, { exact: true }).waitFor();
  await page.locator('.js-plotly-plot .heatmaplayer').waitFor();
  timings.background_result_rendered_ms = Math.round((performance.now() - dynamicStartedAt) * 100) / 100;
  timings.background_first_partial_ms = dynamicRecord.firstPartialAt ? Math.round((dynamicRecord.firstPartialAt - dynamicStartedAt) * 100) / 100 : null;
  await page.screenshot({ path: join(output, 'packaged-dynamical-spectrum.png') });
  record('frozen multiprocessing completes a real dynamical spectrum and renders it', { result_id: dynamicRecord.result.data.result_id, job_id: dynamicId });

  await page.getByLabel('Store as (optional)', { exact: true }).fill('packaged_cancelled');
  const cancelSubmission = await responseAfter('/api/spectrum/dynamical-power-spectrum', () => page.getByRole('button', { name: 'Compute', exact: true }).click());
  const cancelId = cancelSubmission.data.job_id;
  const cancellableChildren = await poll(async () => { jobRecord(cancelId); return processChildren(); }, (children) => children.some((child) => child.frozen_worker), 'second frozen multiprocessing child');
  assert.ok(cancellableChildren.filter((child) => child.frozen_worker).every((child) => child.executable.startsWith(bundle)));
  ownedChildren.push(...cancellableChildren);
  await timed('background_cancel_ms', async () => {
    await page.getByTestId('background-job').getByRole('button', { name: 'Cancel', exact: true }).click();
    await page.getByRole('main').getByText('The background analysis was cancelled', { exact: true }).waitFor();
    await poll(() => liveChildren(cancellableChildren.filter((child) => child.frozen_worker)), (children) => children.length === 0, 'cancelled worker exit');
  });
  await poll(() => jobStates.get(cancelId)?.job?.status, (status) => status === 'cancelled', 'terminal cancelled job receipt');
  record('cancelling a real frozen background job stops its child process');


  await clickMenu(['Analysis', 'QuickLook', 'Light Curve']);
  await page.getByRole('heading', { name: 'Light Curve', exact: true }).waitFor();
  await choose('Event list', /workspace_observation/);
  await page.getByRole('button', { name: 'PI', exact: true }).click();
  await page.getByRole('textbox', { name: 'From (PI channel)', exact: true }).fill('200');
  await page.getByRole('textbox', { name: 'To (PI channel)', exact: true }).fill('600');
  await page.getByLabel('Time bin dt (s)', { exact: true }).fill('0.06');
  await page.getByLabel('Store as', { exact: true }).fill('packaged_lc');
  const lightcurve = await timed('lightcurve_ms', () => responseAfter('/api/lightcurve/from-event-list', () => page.getByRole('button', { name: 'Generate', exact: true }).click()));
  assert.equal(lightcurve.data.dt, 0.0625);
  assert.ok(lightcurve.data.warnings.length > 0);
  assert.equal(lightcurve.data.counts.length, lightcurve.data.n_bins);
  assert.equal(lightcurve.data.counts.reduce((sum, value) => sum + value, 0), fixtureSummary.selected_photons);
  record('bundled scientific calculation preserves independently counted selected photons and instrument warnings', { selected_photons: fixtureSummary.selected_photons });

  await navigate('/quicklook/avg-power-spectrum', 'Averaged Power Spectrum');
  await page.getByRole('button', { name: 'Light curve', exact: true }).click();
  await choose('Light curve', /packaged_lc/);
  await page.getByLabel('Segment size (s)', { exact: true }).fill('16');
  await choose('Normalization', 'leahy');
  await page.getByLabel('Store as (optional)', { exact: true }).fill('packaged_original');
  const original = await responseAfter('/api/spectrum/averaged-power-spectrum', () => page.getByRole('button', { name: 'Compute', exact: true }).click());
  const current = await replaceSpectrumWithPendingDiagnostic(page, original.data.result_id, async () => {
    await choose('Normalization', 'frac');
    await page.getByLabel('Store as (optional)', { exact: true }).fill('packaged_current');
    return timed('averaged_spectrum_ms', () => responseAfter('/api/spectrum/averaged-power-spectrum', () => page.getByRole('button', { name: 'Compute', exact: true }).click()));
  });
  record('a late diagnostic from the frozen backend cannot attach to a replacement spectrum');
  await page.getByRole('button', { name: 'Show white-noise level', exact: true }).click();
  await page.getByText(/^Level /).waitFor();
  await page.getByLabel('From (Hz)', { exact: true }).fill('4');
  await page.getByLabel('To (Hz)', { exact: true }).fill('6');
  await responseAfter('/api/spectrum/band-rms', () => page.getByRole('button', { name: 'Compute rms', exact: true }).click());
  await responseAfter('/api/spectrum/significant-powers', () => page.getByRole('button', { name: 'Find significant powers', exact: true }).click());
  const rmsText = await page.getByLabel('Band rms result').innerText();
  const significanceText = await page.getByLabel('Significant powers result').innerText();
  await navigate('/quicklook/dynamical-power-spectrum', 'Dynamical Power Spectrum');
  await page.getByText(`Result ID: ${dynamicRecord.result.data.result_id}`, { exact: true }).waitFor();
  await navigate('/quicklook/avg-power-spectrum', 'Averaged Power Spectrum');
  assert.equal(await page.getByLabel('Band rms result').innerText(), rmsText);
  record('packaged navigation retains frozen-job results and parent-bound diagnostics');

  await selectDialog('save', project);
  await timed('project_save_ms', async () => {
    await responseAfter('/api/projects/save', () => clickMenu(['File', 'Save']));
    await projectOperationFinished();
  });
  const projectDigest = createHash('sha256').update(await readFile(project)).digest('hex');
  await selectDialog('save', projectCopy);
  await responseAfter('/api/projects/save', () => clickMenu(['File', 'Save As...']));
  await projectOperationFinished();
  assert.ok((await readFile(projectCopy)).length > 0);
  assert.equal(createHash('sha256').update(await readFile(project)).digest('hex'), projectDigest);
  record('packaged Save and Save As preserve an existing project byte-for-byte');

  const guard = page.getByRole('dialog', { name: 'Unsaved analysis work', exact: true });
  await timed('clean_saved_restart_ms', async () => {
    await page.getByRole('button', { name: 'Restart Python backend', exact: true }).click();
    const cleanRestart = await poll(async () => {
      if (await guard.isVisible()) throw new Error(`A saved workspace unexpectedly requires approval: ${(await guard.innerText()).slice(0, 1000)}`);
      return backendStatus();
    }, (status) => status.phase === 'ready' && status.generation > currentGeneration, 'clean saved-workspace restart', 240_000);
    currentGeneration = cleanRestart.generation;
  });
  await projectOperationFinished();
  await selectDialog('open', projectCopy);
  await responseAfter('/api/projects/open', () => clickMenu(['File', 'Open Project...']));
  await page.getByText(`Result ID: ${current.data.result_id}`, { exact: true }).waitFor();
  await projectOperationFinished();
  record('a saved workspace restarts without a false unsaved-work prompt and reopens');

  await page.getByLabel('Segment size (s)', { exact: true }).fill('24');
  await clickMenu(['View', 'Reload']);
  await guard.getByRole('button', { name: 'Cancel', exact: true }).click();
  await page.getByText(`Result ID: ${current.data.result_id}`, { exact: true }).waitFor();
  await page.getByRole('button', { name: 'Restart Python backend', exact: true }).click();
  await guard.getByRole('button', { name: 'Cancel', exact: true }).click();
  assert.equal((await backendStatus()).generation, currentGeneration);
  await selectDialog('save', null);
  await page.getByRole('button', { name: 'Restart Python backend', exact: true }).click();
  await guard.getByRole('button', { name: 'Save project and continue', exact: true }).click();
  await poll(() => guard.getByRole('button', { name: 'Save project and continue', exact: true }).isEnabled(), Boolean, 'cancelled save guard');
  assert.equal((await backendStatus()).generation, currentGeneration);
  await guard.getByRole('button', { name: 'Cancel', exact: true }).click();
  record('packaged reload, restart and save-picker cancellation preserve unsaved work');

  await selectDialog('save', protectedProject);
  await timed('protected_save_restart_ms', async () => {
    await page.getByRole('button', { name: 'Restart Python backend', exact: true }).click();
    await responseAfter('/api/projects/save', () => guard.getByRole('button', { name: 'Save project and continue', exact: true }).click());
    const restarted = await poll(async () => {
      const errors = await guard.getByRole('alert').allTextContents();
      if (errors.length && await guard.getByRole('button', { name: 'Save project and continue', exact: true }).isEnabled()) {
        throw new Error(`The protected save did not authorize restart: ${errors.join('; ')}`);
      }
      return backendStatus();
    }, (status) => status.phase === 'ready' && status.generation > currentGeneration, 'packaged backend restart', 240_000);
    currentGeneration = restarted.generation;
  });
  assert.equal(createHash('sha256').update(await readFile(project)).digest('hex'), projectDigest);
  await projectOperationFinished();
  await selectDialog('open', protectedProject);
  await timed('project_reopen_rendered_ms', async () => {
    await responseAfter('/api/projects/open', () => clickMenu(['File', 'Open Project...']));
    await page.getByRole('heading', { name: 'Averaged Power Spectrum', exact: true }).waitFor();
    await page.getByText(`Result ID: ${current.data.result_id}`, { exact: true }).waitFor();
    await projectOperationFinished();
    await page.locator('.js-plotly-plot').first().waitFor();
  });
  assert.equal(await page.getByLabel('Segment size (s)', { exact: true }).inputValue(), '24');
  assert.equal(await page.getByLabel('Band rms result').innerText(), rmsText);
  assert.equal(await page.getByLabel('Significant powers result').innerText(), significanceText);
  record('packaged save-before-restart and reopen retain IDs, diagnostics and unsent draft');

  await selectDialog('save', exportedDynamic);
  await clickMenu(['File', 'Export...']);
  await page.getByRole('tab', { name: 'Export / conversion', exact: true }).waitFor();
  await page.getByRole('combobox', { name: 'Loaded object', exact: true }).click();
  assert.equal(await page.getByRole('option', { name: /packaged_cancelled/ }).count(), 0);
  await page.getByRole('option', { name: /packaged_dynamic \(spectrum\)/ }).click();
  await choose('Format', 'ECSV');
  await page.getByRole('button', { name: 'Choose destination', exact: true }).click();
  const dynamicExport = await timed('full_dynamical_export_ms', () => responseAfter('/api/utilities/io/export', () => page.getByRole('button', { name: 'Export', exact: true }).click()));
  assert.equal(dynamicExport.data.result_id, dynamicRecord.result.data.result_id);
  assert.equal(dynamicExport.data.verified, true);
  execFileSync(hostPython, ['-c',
    'import sys,numpy as np\nfrom astropy.table import Table\nfrom stingray import EventList,DynamicalPowerspectrum\nt=Table.read(sys.argv[1],format="ascii.ecsv"); ev=EventList.read(sys.argv[2],fmt="ogip")\nexpected=DynamicalPowerspectrum(ev,segment_size=16,sample_time=1/128,norm="leahy")\nassert len(t)==expected.dyn_ps.size\nassert t.meta["dynamical_layout"]["full_shape"]==list(expected.dyn_ps.shape)\nassert t.meta["result_identity"]["result_id"]==sys.argv[3]\nnp.testing.assert_allclose(t["power"],expected.dyn_ps.ravel(order="C"),rtol=1e-13,atol=1e-13)\nnp.testing.assert_array_equal(t["frequency_index"],np.repeat(np.arange(expected.freq.size),expected.time.size))\nnp.testing.assert_array_equal(t["time_index"],np.tile(np.arange(expected.time.size),expected.freq.size))',
    exportedDynamic, fixture, dynamicRecord.result.data.result_id], { stdio: 'pipe' });
  record('reopened dynamical export retains every scientific cell beyond the bounded display projection');


  await selectDialog('save', exported);
  await clickMenu(['File', 'Export...']);
  await page.getByRole('tab', { name: 'Export / conversion', exact: true }).waitFor();
  await choose('Loaded object', /packaged_current \(spectrum\)/);
  await choose('Format', 'ECSV');
  await page.getByRole('button', { name: 'Choose destination', exact: true }).click();
  const exportReceipt = await timed('scientific_export_ms', () => responseAfter('/api/utilities/io/export', () => page.getByRole('button', { name: 'Export', exact: true }).click()));
  assert.equal(exportReceipt.data.result_id, current.data.result_id);
  assert.equal(exportReceipt.data.verified, true);
  const expected = join(output, 'expected-spectrum.json');
  await writeFile(expected, JSON.stringify(current.data));
  execFileSync(hostPython, ['-c',
    'import json,sys,numpy as np\nfrom astropy.table import Table\na=json.load(open(sys.argv[2])); t=Table.read(sys.argv[1],format="ascii.ecsv")\nnp.testing.assert_array_equal(t["freq"],a["freq"]); np.testing.assert_array_equal(t["power"],a["power"])\nassert t.meta["result_identity"]["result_id"]==a["result_id"]', exported, expected], { stdio: 'pipe' });
  record('packaged scientific export passes independent Astropy numeric and identity readback');

  ownedChildren.push(...await processChildren());
  await navigate('/quicklook/avg-power-spectrum', 'Averaged Power Spectrum');
  await page.getByLabel('Segment size (s)', { exact: true }).fill('32');
  await timed('protected_quit_ms', async () => {
    quitRequested = true;
    await electronApp.evaluate(({ app }) => { app.quit(); });
    await guard.getByRole('button', { name: 'Discard changes and continue', exact: true }).click();
    const exit = await poll(async () => ({ code: applicationProcess.exitCode, signal: applicationProcess.signalCode }),
      (status) => status.code !== null || status.signal !== null, 'packaged graceful quit');
    assert.equal(exit.code, 0);
    assert.equal(exit.signal, null);
    await poll(() => liveChildren(ownedChildren), (remaining) => remaining.length === 0, 'all packaged child processes gone', 20_000);
  });
  successfulQuit = true;
  memoryReport = await metrics.stop();
  await Promise.all(dialogHandlers);
  assert.deepEqual(rendererErrors, [], 'The production renderer must not emit page errors');
  assert.deepEqual(javascriptDialogErrors, []);
  assert.equal(applicationExitReceipt?.code, 0);
  assert.equal(applicationExitReceipt?.signal, null);
  assert.equal(applicationExitReceipt?.pid, applicationProcess.pid);
  assert.ok(lifecycleMarkers.some((marker) => marker.event === 'will-quit'));
  for (const dialog of javascriptDialogs) {
    assert.equal(dialog.type, 'beforeunload');
    assert.equal(dialog.quit_requested, true);
    assert.ok(['accepted', 'obsolete_after_public_quit', 'closed_before_acknowledgement'].includes(dialog.disposition));
    if (dialog.disposition !== 'accepted') {
      for (const event of ['will-quit', 'quit']) {
        assert.ok(lifecycleMarkers.some((marker) => marker.event === event && marker.windows === 0), 'A late browser dialog requires both public final-close events and zero windows');
      }
    }
  }
  if (values['disconnect-inspector-on-quit']) assert.ok(lifecycleMarkers.some((marker) => marker.event === 'inspector-detach-requested'));
  assert.equal(createHash('sha256').update(await readFile(fileURLToPath(import.meta.url))).digest('hex'), harnessSourceSha256, 'The acceptance harness must remain unchanged throughout the run');
  record('packaged quit exits successfully and removes every captured owned child');
  await writeFile(join(output, 'result.json'), JSON.stringify({
    schema: 'stingray-explorer.packaged-workflow.v1', status: 'passed', checks, timings_ms: timings, process_metrics: memoryReport, fixture: fixtureSummary, save_receipts: saveReceipts,
    isolation: { app: bundle, cwd: workingDirectory, path: emptyToolPath, user_data: isolatedProfile, path_has_no_executables: true, deliberate_development_variables_ignored: true },
    artifacts: { project, projectCopy, protectedProject, exported, exportedDynamic },
    process_exit: { code: 0, signal: null, captured_owned_children_remaining: 0 },
    process_inventory: recordApplicationProcesses(hostPython, output, applicationExitReceipt, ownedChildren),
    harness_source_sha256: harnessSourceSha256,
    javascript_dialogs: javascriptDialogs, root_exit_receipt: applicationExitReceipt,
    lifecycle_markers: lifecycleMarkers, debugger_drain_observed: debuggerDrainObserved,
    inspector_detached_in_will_quit: lifecycleMarkers.some((marker) => marker.event === 'inspector-detach-requested'),
  }, null, 2));
  console.log(`Packaged acceptance report: ${join(output, 'result.json')}`);
} catch (error) {
  memoryReport = await metrics?.stop().catch(() => null);
  const renderer = page && !page.isClosed() ? await page.evaluate(async () => ({
    url: location.href,
    backendStatus: await window.electronAPI.getBackendStatus(),
    dialogs: [...document.querySelectorAll('[role="dialog"]')].map((element) => element.textContent),
    visibleForm: [...document.querySelectorAll('main input')].filter((element) => !['hidden', 'password'].includes(element.type)).map((element) => ({
      label: element.getAttribute('aria-label') ?? (element.id ? document.querySelector(`label[for="${CSS.escape(element.id)}"]`)?.textContent : null),
      value: element.value,
      disabled: element.disabled,
    })),
  })).catch(() => null) : null;
  await writeFile(join(output, 'result.json'), JSON.stringify({ status: 'failed', checks, timings_ms: timings, process_metrics: memoryReport, renderer, rendererErrors, save_receipts: saveReceipts, error: String(error),
    harness_source_sha256: harnessSourceSha256,
    javascript_dialogs: javascriptDialogs, javascript_dialog_errors: javascriptDialogErrors, root_exit_receipt: applicationExitReceipt,
    lifecycle_markers: lifecycleMarkers, debugger_drain_observed: debuggerDrainObserved,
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
