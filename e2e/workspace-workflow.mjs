/**
 * Actual Electron + renderer + authenticated Python acceptance workflow.
 *
 * The OS dialog chooser is replaced through Electron's public dialog API so
 * the run uses only generated files. Native grant signing, IPC, HTTP routes,
 * scientific calculations, archive publication and exports remain real.
 * No environment files, credentials, request headers, or HAR traces are read.
 *
 * Run after `npm run build`:
 * node e2e/workspace-workflow.mjs --tools-dir /temporary/npm-prefix
 * Install Playwright in that prefix with npm install --prefix PREFIX playwright.
 */
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { mkdir, mkdtemp, readFile, realpath, writeFile } from 'node:fs/promises';
import { createRequire } from 'node:module';
import { dirname, join, resolve } from 'node:path';
import { tmpdir } from 'node:os';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { parseArgs } from 'node:util';
import { checkBundledExample, checkIngestion, checkRemoteIngestion } from './ingestion.mjs';
import { checkBispectrum, checkColourHandoffs, checkEventWorkers, checkDeadtimeWorkers } from './event-workers.mjs';
import { checkSpectrumWorker, cancelCurveWorker } from './spectrum-workers.mjs';
import { checkBackendRecovery } from './backend-recovery.mjs';
import { checkLegacyProject } from './legacy-project.mjs';
import { checkBusyNavigation, checkClear, checkConsole, checkKeyboard, checkPendingResult } from './navigation.mjs';
import { checkCurveLikelihood } from './curve-likelihood.mjs';
import { checkComponents, checkPrior, checkGroupedFit } from './psd-components.mjs';
import { checkCandidateHandoffs } from './candidate-handoffs.mjs';
import { verifyTable, recoverTable } from './verified-table.mjs';
import { checkDashboard } from './dashboard.mjs';
import { loadCorrectionCurves, checkCorrections } from './curve-corrections.mjs';
import { checkObservationAverage } from './observation-average.mjs';
import { checkCurveTransforms } from './curve-transforms.mjs';
import { checkResponse } from './response-lookup.mjs';
import { checkEventSplits } from './event-splits.mjs';
import { checkGtiTable } from './gti-table.mjs';
import { checkGtiMask } from './gti-mask.mjs';
import { checkSelectionRemoval } from './selection-removal.mjs';
import { checkDynamicalDiagnostics } from './dynamical-diagnostics.mjs';
import { checkCrossProducts, checkDelayFits } from './cross-products.mjs';
import { checkCrossHandoffs } from './cross-handoffs.mjs';
import { checkPlotDownloads } from './plot-downloads.mjs';
import { openCatalog, makeStoredPairs, checkStoredPairs, checkSimulationHandoff } from './stored-results.mjs';
import { replaceSpectrumWithPendingDiagnostic } from './workspace_observations.mjs';

const { values } = parseArgs({ options: {
  'tools-dir': { type: 'string' },
  navigation: { type: 'boolean' },
  'backend-recovery': { type: 'boolean' },
  'worker-recovery': { type: 'boolean' },
  'macos-project-open': { type: 'boolean' },
  'renderer-recovery': { type: 'boolean' },
  'legacy-project': { type: 'boolean' },
  ingestion: { type: 'boolean' },
  'bundled-example': { type: 'boolean' },
  'remote-ingestion': { type: 'boolean' },
  'deadtime-workers': { type: 'boolean' },
  'bispectrum': { type: 'boolean' },
  'event-workers': { type: 'boolean' },
  'correlation-workers': { type: 'boolean' },
  'colour-handoffs': { type: 'boolean' },
  'curve-segments': { type: 'boolean' },
  'response-lookup': { type: 'boolean' },
  'weighted-events': { type: 'boolean' },
  'curve-corrections': { type: 'boolean' },
  'observation-average': { type: 'boolean' },
  'curve-transforms': { type: 'boolean' },
  'event-splits': { type: 'boolean' },
  'gti-table': { type: 'boolean' },
  'gti-mask': { type: 'boolean' },
  'selection-removal': { type: 'boolean' },
  qdp: { type: 'boolean' },
  xspec: { type: 'boolean' },
  presto: { type: 'boolean' },
  'ecsv-events': { type: 'boolean' },
  'verified-table': { type: 'boolean' },
  'gti-periodogram': { type: 'boolean' },
  'curve-identity': { type: 'boolean' },
  'spectrum-workers': { type: 'boolean' },
  'stored-results': { type: 'boolean' },
  'spectrum-handoffs': { type: 'boolean' },
  'candidate-handoffs': { type: 'boolean' },
  'spin-derivatives': { type: 'boolean' },
  'search-calibration': { type: 'boolean' },
  'refine-peak': { type: 'boolean' },
  'h-test': { type: 'boolean' },
  'phase-dispersion': { type: 'boolean' },
  'spin-ephemeris': { type: 'boolean' },
  'curve-likelihood': { type: 'boolean' },
  'psd-groups': { type: 'boolean' },
  'psd-priors': { type: 'boolean' },
  'psd-components': { type: 'boolean' },
  'spacecraft': { type: 'boolean' },
  'timing-corrections': { type: 'boolean' },
  'pulsar-scan': { type: 'boolean' },
  'pulsed-fraction': { type: 'boolean' },
  'arrival-times': { type: 'boolean' },
  dashboard: { type: 'boolean' },
  'lomb-scargle': { type: 'boolean' },
  'dynamical-diagnostics': { type: 'boolean' },
  'curve-pair': { type: 'boolean' },
  'cross-delay': { type: 'boolean' },
  'cross-products': { type: 'boolean' },
  'cross-handoffs': { type: 'boolean' },
  'plot-downloads': { type: 'boolean' },
  output: { type: 'string' },
  root: { type: 'string' },
} });
const root = values.root ? resolve(values.root) : resolve(dirname(fileURLToPath(import.meta.url)), '..');
if (values['macos-project-open']) assert.equal(process.platform, 'darwin');
const requireProject = createRequire(join(root, 'package.json'));
const requireTools = values['tools-dir']
  ? createRequire(join(resolve(values['tools-dir']), 'package.json')) : requireProject;
const { _electron: electron } = requireTools('playwright');
const { createServer } = await import(pathToFileURL(requireProject.resolve('vite')).href);
const { default: react } = await import(pathToFileURL(requireProject.resolve('@vitejs/plugin-react')).href);
const output = values.output ? resolve(values.output) : await mkdtemp(join(tmpdir(), 'stingray-workspace-workflow-'));
await mkdir(output, { recursive: true });
const emptyEnvironmentDirectory = join(output, 'empty-vite-environment');
await mkdir(emptyEnvironmentDirectory);
const python = join(root, '.pixi', 'envs', 'default', process.platform === 'win32' ? 'python.exe' : 'bin/python');
const fixture = join(output, 'workspace_observation.evt');
const project = join(output, 'workspace.srproj');
const projectCopy = join(output, 'workspace-copy.srproj');
const protectedProject = join(output, 'workspace-before-restart.srproj');
const exported = join(output, 'workspace-spectrum.ecsv');
execFileSync(python, [join(root, 'e2e/create_workspace_fixture.py'), fixture,
  ...(values['weighted-events'] ? ['--weighted'] : [])], { stdio: 'pipe' });

const checks = [];
let electronApp;
let applicationProcess;
let page;
let successfulQuit = false;
let initialChildren = [];
const rendererNavigations = [];
const rendererErrors = [];
const server = await createServer({
  configFile: false,
  envDir: emptyEnvironmentDirectory,
  root,
  plugins: [react()],
  resolve: { alias: { '@': join(root, 'src') } },
  server: {
    host: 'localhost', port: 5173, strictPort: true,
    watch: { ignored: ['**/.pixi/**', '**/node_modules/**', '**/.git/**', '**/dist/**', '**/dist-electron/**'] },
  },
  logLevel: 'warn',
});

function record(name, details = {}) {
  checks.push({ name, status: 'passed', ...details });
  console.log(`PASS ${name}`);
}

async function poll(operation, predicate, description, timeout = 120_000) {
  const deadline = Date.now() + timeout;
  let last;
  do {
    last = await operation();
    if (predicate(last)) return last;
    await new Promise((resolvePromise) => setTimeout(resolvePromise, 250));
  } while (Date.now() < deadline);
  throw new Error(`Timed out waiting for ${description}`);
}

async function clickMenu(path) {
  await electronApp.evaluate(({ Menu }, labels) => {
    let items = Menu.getApplicationMenu()?.items ?? [];
    let selected;
    for (const label of labels) {
      selected = items.find((item) => item.label.replaceAll('&', '') === label);
      if (!selected) throw new Error(`Missing native menu item: ${label}`);
      items = selected.submenu?.items ?? [];
    }
    if (!selected?.enabled) throw new Error('Native menu command is disabled');
    selected.click();
  }, path);
}

async function choose(label, option) {
  await page.getByRole('combobox', { name: label, exact: true }).click();
  await page.getByRole('option', { name: option }).click();
}

async function navigate(path, heading) {
  // HashRouter handles an in-app route transition; the renderer is not reloaded.
  await page.evaluate((next) => { location.hash = next; }, path);
  await page.getByRole('heading', { name: heading, exact: true }).waitFor();
}

async function responseAfter(endpoint, action, timeout = 30_000) {
  const pending = page.waitForResponse((response) =>
    new URL(response.url()).pathname === endpoint && response.request().method() === 'POST', { timeout });
  // Observe both promises immediately. A timed-out response must not
  // become an unhandled rejection while the control is still pending.
  const [response] = await Promise.all([pending, action()]);
  const payload = await response.json();
  assert.equal(response.status(), 200, endpoint);
  assert.equal(payload.success, true, `${endpoint}: ${payload.message}`);
  return payload;
}

async function selectDialog(kind, path) {
  await electronApp.evaluate(({ dialog }, selection) => {
    if (selection.kind === 'open') {
      dialog.showOpenDialogSync = (...args) => {
        globalThis.__acceptanceOpenDialogCalls = (globalThis.__acceptanceOpenDialogCalls ?? 0) + 1;
        globalThis.__acceptanceOpenHint = args.at(-1)?.defaultPath;
        return [selection.path];
      };
      dialog.showOpenDialog = async () => {
        globalThis.__acceptanceOpenDialogCalls = (globalThis.__acceptanceOpenDialogCalls ?? 0) + 1;
        return { canceled: false, filePaths: [selection.path] };
      };
    } else {
      dialog.showSaveDialogSync = () => selection.path || undefined;
      dialog.showSaveDialog = async () => selection.path
        ? ({ canceled: false, filePath: selection.path }) : ({ canceled: true });
    }
  }, { kind, path });
}

function deliverOpenDocuments(file) {
  assert.equal(applicationProcess.exitCode, null);
  assert.equal(applicationProcess.signalCode, null);
  execFileSync('/usr/bin/swift', [
    '-module-cache-path', join(output, 'swift-modules'), join(root, 'e2e/open-project-macos.swift'),
    String(applicationProcess.pid), file,
  ], { stdio: 'pipe', timeout: 90_000 });
}

async function backendStatus() {
  return page.evaluate(() => window.electronAPI.getBackendStatus());
}

async function workspaceSettled(requireClean = false) {
  return poll(async () => page.evaluate(async () => {
    const { getWorkspaceChanges } = await import('/src/api/workspaceChanges.ts');
    return getWorkspaceChanges();
  }), (state) => !state.busy && !state.pending && (!requireClean || !state.dirty), 'completed workspace operation');
}

async function processChildren() {
  const parent = applicationProcess.pid;
  return JSON.parse(execFileSync(python, ['-c',
    'import json,psutil,sys; print(json.dumps([{ "pid":p.pid,"created":p.create_time(),"name":p.name()} for p in psutil.Process(int(sys.argv[1])).children(recursive=True)]))',
    String(parent)], { encoding: 'utf8' }));
}

async function liveChildren(children) {
  return JSON.parse(execFileSync(python, ['-c',
    'import json,psutil,sys\nremaining=[]\nfor entry in json.loads(sys.argv[1]):\n try:\n  p=psutil.Process(entry["pid"])\n  if p.create_time()==entry["created"] and p.is_running() and p.status()!=psutil.STATUS_ZOMBIE: remaining.append(entry["pid"])\n except psutil.NoSuchProcess: pass\nprint(json.dumps(remaining))',
    JSON.stringify(children)], { encoding: 'utf8' }));
}

try {
  await server.listen();
  electronApp = await electron.launch({
    executablePath: requireProject('electron'),
    cwd: root,
    args: [root, `--user-data-dir=${join(output, 'chromium-profile')}`],
    timeout: 120_000,
  });
  // Keep the real ChildProcess handle: Playwright disposes its application
  // dispatcher after graceful quit, so process() cannot be called afterward.
  applicationProcess = electronApp.process();
  page = await electronApp.firstWindow();
  page.on('framenavigated', (frame) => {
    if (frame === page.mainFrame()) rendererNavigations.push(frame.url());
  });
  page.on('pageerror', (error) => rendererErrors.push(String(error)));
  page.on('console', message => {
    if (values['colour-handoffs'] && message.text().includes('out-of-range value `workspace_observation`')) {
      rendererErrors.push('Restored event selection was rendered before its catalogue entry');
    }
  });
  page.setDefaultTimeout(30_000);
  // firstWindow can point at the hidden about:blank before Vite has
  // loaded the renderer. Only probe the preload on the application page.
  await page.waitForURL(url => url.origin === 'http://localhost:5173', {
    waitUntil: 'domcontentloaded', timeout: 120_000,
  });
  assert.equal(await page.evaluate(() => typeof window.electronAPI?.getBackendStatus), 'function');
  const ready = await poll(backendStatus, (status) => status.phase === 'ready', 'authenticated backend readiness', 240_000);
  initialChildren = await processChildren();
  await page.evaluate(() => {
    window.__acceptanceMenuCommands = [];
    window.electronAPI.onMenuCommand((command) => window.__acceptanceMenuCommands.push(command));
  });
  record('real Electron and authenticated backend start', { generation: ready.generation, renderer_url: page.url() });

  const applicationMenu = await electronApp.evaluate(({ app }) => app.name);
  await clickMenu([process.platform === 'darwin' ? applicationMenu : 'Edit', 'Preferences...']);
  const preferences = page.getByRole('dialog', { name: 'Preferences', exact: true });
  await preferences.waitFor();
  await preferences.getByRole('switch', { name: 'Dark appearance', exact: true }).waitFor();
  await preferences.getByRole('button', { name: 'Done', exact: true }).click();
  await clickMenu(['View', 'Toggle Sidebar']);
  await page.getByRole('button', { name: 'toggle sidebar', exact: true }).getByTestId('MenuIcon').waitFor();
  await clickMenu(['View', 'Toggle Sidebar']);
  await page.getByRole('button', { name: 'toggle sidebar', exact: true }).getByTestId('MenuOpenIcon').waitFor();
  record('native Preferences and sidebar commands reach renderer controls');

  if (values.navigation) {
    await checkConsole({ page, clickMenu, applicationMenu });
    record('Preferences and the console share one keyboard-accessible visibility state');
  }

  const example = values['bundled-example'] && await checkBundledExample({
    page, selectDialog, clickMenu, choose, navigate, responseAfter, output, poll,
  });
  if (example) record('bundled RXTE example produces 792 bins and 395 Leahy powers', { example });

  await selectDialog('open', fixture);
  await clickMenu(['File', 'Open Data File...']);
  await page.getByRole('heading', { name: 'Data Ingestion', exact: true }).waitFor();
  if (values['weighted-events']) {
    await page.getByRole('button', { name: 'Advanced Options', exact: true }).click();
    await page.getByPlaceholder(/PI, ENERGY, DET_ID/).fill('WEIGHT');
  }
  await page.getByRole('button', { name: 'Load Event List', exact: true }).click();
  await poll(async () => page.evaluate(async () => {
    const { dataApi } = await import('/src/api/dataApi.ts');
    return dataApi.listEventLists();
  }), (payload) => payload.success && payload.data?.some((item) => item.name === 'workspace_observation'), 'native-granted event ingestion');
  record('native import menu loads synthetic FITS through signed grants');
  if (values['remote-ingestion']) {
    await checkRemoteIngestion({ page, responseAfter, poll, selectDialog, output });
    record('URL job refusal preserves newer edits and HEASARC rejects stale searches');
  }
  let corrections;
  if (values['curve-corrections']) {
    execFileSync(python, [join(root, 'e2e/create_workspace_fixture.py'), output, '--corrections']);
    corrections = await loadCorrectionCurves({ page, selectDialog, output, responseAfter });
  }
  if (values.ingestion) {
    execFileSync(python, [join(root, 'e2e/create_workspace_fixture.py'), output, '--rates']);
    const ingestion = await checkIngestion({ page, selectDialog, responseAfter, fixture, output, poll });
    record('light curve, batch and partial event ingestion preserve the selected files', { ingestion });
  }

  await clickMenu(['Analysis', 'QuickLook', 'Light Curve']);
  await page.getByRole('heading', { name: 'Light Curve', exact: true }).waitFor();
  await choose('Event list', /workspace_observation/);
  await page.getByRole('button', { name: 'PI', exact: true }).click();
  await page.getByRole('textbox', { name: 'From (PI channel)', exact: true }).fill('200');
  await page.getByRole('textbox', { name: 'To (PI channel)', exact: true }).fill('600');
  await page.getByLabel('Time bin dt (s)', { exact: true }).fill('0.06');
  let weighted;
  const weightColumn = page.getByLabel('Event weight column (optional)', { exact: true });
  if (values['weighted-events']) {
    await page.getByLabel('Store as', { exact: true }).fill('weighted_signal');
    const generate = page.getByRole('button', { name: 'Generate', exact: true });
    await weightColumn.fill('PI');
    assert.ok(await generate.isDisabled());
    await weightColumn.fill('WEIGHT');
    const [submission, response] = await Promise.all([
      responseAfter('/api/lightcurve/weighted', () => generate.click()),
      page.waitForResponse(item => /^\/api\/jobs\/[^/]+\/result$/.test(new URL(item.url()).pathname)),
    ]);
    assert.equal(new URL(response.url()).pathname, '/api/jobs/' + submission.data.job_id + '/result');
    const result = await response.json();
    assert.ok(result.success, result.message);
    weighted = result.data.result_id;
    assert.equal(result.data.n_bins, 2048);
    await page.getByText('Weights from weight', { exact: true }).waitFor();
    await weightColumn.fill('');
    record('weighted event worker uses the selected source and actual FITS weight column', { weighted });
  }
  await page.getByLabel('Store as', { exact: true }).fill('workflow_lc');
  const [curveRequest, lightcurve] = await Promise.all([
    page.waitForRequest(item => item.method() === 'POST' && new URL(item.url()).pathname === '/api/lightcurve/from-event-list'),
    responseAfter('/api/lightcurve/from-event-list', () => page.getByRole('button', { name: 'Generate', exact: true }).click()),
  ]);
  assert.ok(lightcurve.data.inputs[0].dataset_id);
  assert.equal(curveRequest.postDataJSON().expected_dataset_id, lightcurve.data.inputs[0].dataset_id);
  assert.equal(lightcurve.data.dt, 0.0625);
  assert.ok(lightcurve.data.warnings.length > 0);
  record('selected photons create a warning-preserving light curve', { result_id: lightcurve.data.result_id });

  if (values['response-lookup']) {
    execFileSync(python, [join(root, 'e2e/create_workspace_fixture.py'), output, '--responses']);
    const calibration = await checkResponse({ page, navigate, choose, responseAfter, selectDialog, output },
      lightcurve.data.inputs[0].dataset_id);
    record('exact response lookup and calibration compare normalized mappings', { calibration });
  }
  if (corrections) {
    await checkCorrections({ page, choose, responseAfter }, corrections);
    record('FITS exposure, separate background and baseline corrections preserve source IDs', { corrections });
  }
  if (values['event-splits']) {
    const partitions = await checkEventSplits({ page, navigate, choose, responseAfter },
      lightcurve.data.inputs[0].dataset_id);
    record('four exposure-aware event windows and a reverse-order join retain each source ID', { partitions });
  }

  if (values['gti-table']) {
    const gtiTable = await checkGtiTable({ page, navigate, choose, selectDialog, responseAfter, output },
      lightcurve.data.result_id);
    record('curve thresholds produce verified GTIs that reopen from CSV', { gtiTable });
  }

  if (values['gti-mask']) {
    const gtiMask = await checkGtiMask({ page, navigate, choose }, lightcurve.data.inputs[0].dataset_id);
    record('GTI masks reject replaced sources and save only the inspected selection', { gtiMask });
  }

  if (values['selection-removal']) {
    await checkSelectionRemoval({ page, navigate, choose }, lightcurve.data.result_id);
    record('stale event deletion is refused and curve view and deletion use selected IDs');
  }

  let lombId;
  if (values['lomb-scargle']) {
    await page.getByRole('button', { name: 'Send to', exact: true }).click();
    await page.getByRole('menuitem', { name: 'Lomb–Scargle', exact: true }).click();
    await page.getByRole('heading', { name: 'Lomb–Scargle', exact: true }).waitFor();
    const count = page.getByLabel('Frequency samples', { exact: true });
    const compute = page.getByRole('button', { name: 'Compute', exact: true });
    await count.fill('8193');
    assert.ok(await compute.isDisabled());
    await count.fill('257');
    await page.getByLabel('Store as (optional)', { exact: true }).fill('irregular_power');
    const endpoint = '/api/spectrum/lomb-scargle';
    const [submitted, started, completed] = await Promise.all([
      page.waitForRequest(item => item.method() === 'POST' && new URL(item.url()).pathname === endpoint),
      responseAfter(endpoint, () => compute.click()),
      page.waitForResponse(item => /^\/api\/jobs\/[^/]+\/result$/.test(new URL(item.url()).pathname), { timeout: 90000 }),
    ]);
    assert.equal(submitted.postDataJSON().expected_lightcurve_id, lightcurve.data.result_id);
    assert.equal(new URL(completed.url()).pathname, '/api/jobs/' + started.data.job_id + '/result');
    const result = await completed.json();
    assert.ok(result.success, result.message);
    assert.equal(result.data.lightcurve_id, lightcurve.data.result_id);
    assert.equal(result.data.power.length, 257);
    assert.ok(lightcurve.data.warnings.every(warning => result.data.warnings.includes(warning)));
    lombId = result.stored_result.result_id;
    await page.getByText('Result ID: ' + lombId, { exact: true }).waitFor();
    await page.getByRole('button', { name: 'Export result for irregular_power (analysis result)', exact: true }).waitFor();
    await count.fill('123');
    record('Lomb–Scargle job preserves curve identity, binning warnings and the stored result', {
      lomb: { id: lombId, curve: lightcurve.data.result_id },
    });
    await navigate('/quicklook/light-curve', 'Light Curve');
  }

  let segments;
  if (values['curve-segments']) {
    const panel = page.getByRole('region', { name: 'Segment variability' });
    const length = panel.getByLabel('Variability segment (s)');
    const measure = panel.getByRole('button', { name: 'Measure segments' });
    await length.fill('0.075');
    assert.ok(await measure.isDisabled());
    await length.fill('8');
    await panel.getByLabel('Store segment table as (optional)').fill('native_variability');
    const [submission, response] = await Promise.all([
      responseAfter('/api/lightcurve/segments', () => measure.click()),
      page.waitForResponse(item => /^\/api\/jobs\/[^/]+\/result$/.test(new URL(item.url()).pathname)),
    ]);
    assert.equal(new URL(response.url()).pathname, '/api/jobs/' + submission.data.job_id + '/result');
    const table = await response.json();
    assert.ok(table.success, table.message);
    assert.equal(table.data.lightcurve_id, lightcurve.data.result_id);
    assert.equal(table.data.n_segments, 16);
    segments = { id: table.stored_result.result_id, source: table.data.lightcurve_id };
    await panel.getByText('Result ID: ' + segments.id, { exact: true }).waitFor();
    await panel.getByRole('button', { name: 'Export result' }).waitFor();
    await choose('Segment quantity', 'Fractional variability');
    await length.fill('4');
    record('segment worker retains the selected light curve and signed variance table', { segments });
  }

  let observations;
  if (values['observation-average']) {
    observations = await checkObservationAverage({ page, navigate, choose, responseAfter }, lightcurve.data.result_id);
    record('pooled spectrum preserves observation order, complete segments and tails', { observations });
  }
  let transformed;
  if (values['curve-transforms']) {
    transformed = await checkCurveTransforms({ page, choose, responseAfter }, lightcurve.data.result_id);
    record('light curve transformations preserve independent source and output IDs', { transformed });
  }

  const workers = values['spectrum-workers'];
  const computeSelectedCurve = async method => {
    const path = '/api/spectrum/' + method;
    const [request, result] = await Promise.all([
      page.waitForRequest(item => item.method() === 'POST' && new URL(item.url()).pathname === path),
      responseAfter(path, () => page.getByRole('button', { name: 'Compute', exact: true }).click()),
    ]);
    assert.ok(lightcurve.data.result_id);
    assert.equal(request.postDataJSON().lightcurve_name, 'workflow_lc');
    assert.equal(request.postDataJSON().expected_lightcurve_id, lightcurve.data.result_id);
    assert.equal(result.data.inputs[0].result_id, lightcurve.data.result_id);
    return result;
  };
  let gtiPower;
  if (values['gti-periodogram']) {
    const curve = await page.evaluate(async source => {
      const { apiClient } = await import('/src/api/client.ts');
      async function transform(input) {
        const response = await apiClient.post('/api/lightcurve/transform', input);
        if (!response.success) throw new Error(response.error || response.message);
        return response.data.products[0].result_id;
      }
      const trim = { name: 'workflow_lc', expected_result_id: source, method: 'trim' };
      const first = await transform({ ...trim, start: 0, stop: 37, output_name: 'gti_first' });
      const second = await transform({ ...trim, start: 50, stop: 127, output_name: 'gti_second' });
      return transform({ method: 'join', name: 'gti_first', expected_result_id: first,
        second_name: 'gti_second', second_result_id: second, output_name: 'gti_joined' });
    }, lightcurve.data.result_id);
    await navigate('/quicklook/power-spectrum', 'Power Spectrum');
    await page.getByRole('button', { name: 'Light curve', exact: true }).click();
    await choose('Light curve', /gti_joined/);
    const panel = page.getByRole('region', { name: 'GTI-corrected periodogram' });
    const level = panel.getByLabel('Window threshold (σ)');
    const submit = panel.getByRole('button', { name: 'Compute GTI periodogram' });
    await level.fill('13');
    assert.ok(await submit.isDisabled());
    await level.fill('2.5');
    await panel.getByLabel('Store periodogram as (optional)').fill('window_corrected');
    const [submission, response] = await Promise.all([
      responseAfter('/api/spectrum/gti-periodogram', () => submit.click()),
      page.waitForResponse(item => /^\/api\/jobs\/[^/]+\/result$/.test(new URL(item.url()).pathname)),
    ]);
    assert.equal(new URL(response.url()).pathname, '/api/jobs/' + submission.data.job_id + '/result');
    const product = await response.json();
    assert.ok(product.success, product.message);
    assert.equal(product.data.lightcurve_id, curve);
    assert.equal(product.data.n_observed, 1824);
    assert.ok(product.data.n_flagged > 0);
    gtiPower = { curve, id: product.stored_result.result_id };
    await panel.getByText('Result ID: ' + gtiPower.id, { exact: true }).waitFor();
    await panel.getByRole('button', { name: 'Export result' }).waitFor();
    await level.fill('4');
    await page.getByRole('button', { name: 'Event list', exact: true }).click();
    record('periodogram fills only the missing 13 seconds and retains window flags', { gtiPower });
  }
  if (values['curve-identity']) {
    await navigate('/quicklook/power-spectrum', 'Power Spectrum');
    await page.getByRole('button', { name: 'Light curve', exact: true }).click();
    await choose('Light curve', /workflow_lc/);
    await page.getByLabel('Store as (optional)', { exact: true }).fill('manual_curve_periodogram');
    const single = await computeSelectedCurve('power-spectrum');
    assert.equal(single.data.dt, lightcurve.data.dt);
    assert.equal(single.data.freq.length, 1023);
    await page.getByLabel('Store as (optional)', { exact: true }).fill('');
    await page.getByRole('button', { name: 'Event list', exact: true }).click();
    record('manual light curve selection preserves the exact result and bin width for a single spectrum', {
      curveSelection: { curve: lightcurve.data.result_id, single: single.data.result_id },
    });
  }
  const computeCurveSpectrum = async (name) => {
    await navigate('/quicklook/avg-power-spectrum', 'Averaged Power Spectrum');
    await page.getByRole('button', { name: 'Light curve', exact: true }).click();
    await choose('Light curve', /workflow_lc/);
    await page.getByLabel('Segment size (s)', { exact: true }).fill('16');
    await page.getByLabel('Store as (optional)', { exact: true }).fill(name);
    return computeSelectedCurve('averaged-power-spectrum');
  };
  if (workers) {
    // Exercise cancellation before the many large result views are mounted.
    // With all suites enabled, navigation later can outlast this small job.
    const control = await computeCurveSpectrum('workflow_cancel_control');
    await cancelCurveWorker({ page, navigate, responseAfter }, control.data);
    record('light curve worker remains cancellable after navigation and keeps the previous spectrum');
    await page.getByLabel('Store as (optional)', { exact: true }).fill('');
    await page.getByRole('button', { name: 'Event list', exact: true }).click();
  }

  if (values['phase-dispersion']) {
    await navigate('/pulsar/search', 'Period Search');
    const panel = page.getByRole('region', { name: 'Phase dispersion minimization' });
    await panel.getByRole('button', { name: /Phase dispersion minimization/ }).click();
    await choose('Light curve', /workflow_lc/);
    const field = name => panel.getByLabel(name, { exact: true });
    await field('Lower frequency (Hz)').fill('4.875');
    const submit = panel.getByRole('button', { name: 'Search dispersion' });
    assert.ok(await submit.isDisabled());
    await field('Upper frequency (Hz)').fill('5.125');
    await field('Dispersion trials').fill('65');
    await field('Store as (optional)').fill('fold_variance');
    const [submission, delivered] = await Promise.all([
      responseAfter('/api/pulsar/phase-dispersion', () => submit.click()),
      page.waitForResponse(item => /^\/api\/jobs\/[^/]+\/result$/.test(new URL(item.url()).pathname)),
    ]);
    assert.equal(new URL(delivered.url()).pathname, '/api/jobs/' + submission.data.job_id + '/result');
    const response = await delivered.json();
    assert.ok(response.success, response.message);
    assert.equal(response.data.lightcurve_id, lightcurve.data.result_id);
    assert.equal(response.data.best_frequency, 5);
    await panel.getByText('Result ID: ' + response.stored_result.result_id, { exact: true }).waitFor();
    await panel.getByRole('button', { name: 'Export result' }).waitFor();
    await field('Dispersion trials').fill('135');
    record('light curve phase dispersion retains original bins, grid and curve identity', { dispersion: response.stored_result.result_id });
  }
  if (values['search-calibration'] || values['h-test'] || values['refine-peak'] || values['arrival-times'] || values['pulsed-fraction'] || values['pulsar-scan']) {
    const path = join(output, 'pulsar_observation.evt');
    execFileSync(python, [join(root, 'e2e/create_pulsar_fixture.py'), path]);
    await selectDialog('open', path);
    await clickMenu(['File', 'Open Data File...']);
    await page.getByRole('heading', { name: 'Data Ingestion', exact: true }).waitFor();
    await page.getByRole('button', { name: 'Load Event List', exact: true }).click();
    await page.getByText('pulsar_observation', { exact: true }).first().waitFor();
  }
  if (values.spacecraft) {
    const path = join(output, 'gcrs_observer.csv');
    const rows = ['MJDREF_TT,TIME_S,GCRS_X_KM,GCRS_Y_KM,GCRS_Z_KM'];
    for (let t = 0; t <= 128; t += 2) rows.push([58000, t, 7000 - .004*t*t, 7*t, 140].join(','));
    const bytes = rows.join('\n');
    const digest = createHash('sha256').update(bytes).digest('hex');
    await writeFile(path, bytes, { flag: 'wx' });
    await navigate('/pulsar/search', 'Period Search');
    await choose('Event list', /workspace_observation/);
    const panel = page.getByRole('region', { name: 'Timing corrections' });
    await panel.getByRole('button', { name: 'Timing corrections' }).click();
    await choose('Timing correction', /Spacecraft TT to barycentric/);
    const fill = (name, value) => panel.getByLabel(name, { exact: true }).fill(value);
    const submit = panel.getByRole('button', { name: 'Choose orbit and correct times' });
    await fill('Right ascension (°)', '84.3');
    await fill('Declination (°)', '-27.8');
    await fill('Corrected event list name', 'spacecraft_tdb');
    await fill('Maximum orbit gap (s)', '0');
    assert.ok(await submit.isDisabled());
    await fill('Maximum orbit gap (s)', '1');
    await selectDialog('open', path);
    await submit.click();
    await panel.getByText(/Orbit sampling exceeds/).first().waitFor();
    await fill('Maximum orbit gap (s)', '2');
    await selectDialog('open', path);
    const [submission, delivered] = await Promise.all([
      responseAfter('/api/pulsar/correct-times', () => submit.click()),
      page.waitForResponse(item => /^\/api\/jobs\/[^/]+\/result$/.test(new URL(item.url()).pathname)),
    ]);
    assert.equal(new URL(delivered.url()).pathname, '/api/jobs/' + submission.data.job_id + '/result');
    const product = await delivered.json();
    assert.ok(product.success, product.message);
    assert.equal(product.data.orbit_summary.sha256, digest);
    assert.equal(product.data.timeref, 'solarsystem');
    assert.ok(!JSON.stringify(product.data).includes('gcrs_observer.csv'));
    await panel.getByText(new RegExp(digest)).first().waitFor();
    await panel.getByRole('button', { name: 'Use corrected event list' }).click();
    record('granted spacecraft positions correct local TT after explicit cadence check', {
      spacecraft: [product.data.source_dataset_id, product.data.dataset_id, digest],
    });
  }
  if (values['timing-corrections'] || values['spin-ephemeris']) {
    const path = join(output, 'geocentric_input.evt');
    execFileSync(python, [join(root, 'e2e/create_geocentric_fixture.py'), path]);
    await selectDialog('open', path);
    await clickMenu(['File', 'Open Data File...']);
    await page.getByRole('heading', { name: 'Data Ingestion', exact: true }).waitFor();
    await page.getByRole('button', { name: 'Load Event List', exact: true }).click();
    await page.getByText('geocentric_input', { exact: true }).first().waitFor();
    await navigate('/pulsar/search', 'Period Search');
    await choose('Event list', /workspace_observation/);
    const panel = page.getByRole('region', { name: 'Timing corrections' });
    await panel.getByRole('button', { name: 'Timing corrections' }).click();
    const fill = (name, value) => panel.getByLabel(name, { exact: true }).fill(value);
    const submit = panel.getByRole('button', { name: 'Correct photon times' });
    const outputField = 'Corrected event list name';
    await fill('Right ascension (°)', '84.3');
    await fill(outputField, 'solar_tdb');
    assert.ok(await submit.isDisabled());
    await fill('Declination (°)', '-27.8');
    await submit.click();
    await panel.getByText(/requires geocentric TT/).first().waitFor();
    await choose('Event list', /geocentric_input/);
    async function correct(frame) {
      const [submission, delivered] = await Promise.all([
        responseAfter('/api/pulsar/correct-times', () => submit.click()),
        page.waitForResponse(item => /^\/api\/jobs\/[^/]+\/result$/.test(new URL(item.url()).pathname)),
      ]);
      assert.equal(new URL(delivered.url()).pathname, '/api/jobs/' + submission.data.job_id + '/result');
      const product = await delivered.json();
      assert.ok(product.success, product.message);
      assert.equal(product.data.n_events, 1000);
      assert.equal(product.data.timeref, frame);
      await panel.getByRole('button', { name: 'Use corrected event list' }).click();
      assert.ok(await submit.isDisabled());
      return product.data;
    }
    const solar = await correct('solarsystem');
    await choose('Timing correction', /Binary emission times/);
    await fill('Projected semimajor axis (light seconds)', '2.5');
    await fill('Orbital period (s)', '670');
    await fill('Periastron since MJDREF (TDB s)', '24.12345678901234567');
    await fill('Eccentricity', '.42');
    await fill('Argument of periastron (°)', '45');
    await fill(outputField, 'emission_tdb');
    const emission = await correct('source');
    assert.equal(emission.source_dataset_id, solar.dataset_id);
    await page.getByText(/TIMEREF indicates source emission/).first().waitFor();
    await fill(outputField, 'unsubmitted');
    record('corrected photons and GTIs retain separate clocks and identities', {
      timingCorrections: [solar.source_dataset_id, solar.dataset_id, emission.dataset_id],
    });
  }
  if (values['spin-ephemeris']) {
    await navigate('/pulsar/folding', 'Phase Folding');
    await choose('Event list', /emission_tdb/);
    const panel = page.getByRole('region', { name: 'Spin ephemeris' });
    await panel.getByRole('button', { name: 'Spin ephemeris' }).click();
    const text = 'UNITS TDB\nTIMEREF SOURCE\nEPHEM ERFA-EPV00\nPEPOCH 58000.125000000000001\nF0 1.75\nF1 -4D-6\nF2 1.7e-10';
    const input = panel.getByLabel('Spin parameters', { exact: true });
    const check = panel.getByRole('button', { name: 'Check ephemeris' });
    const apply = panel.getByRole('button', { name: 'Apply spin solution' });
    await input.fill(text.replace('SOURCE', 'SOLARSYSTEM'));
    await check.click();
    await panel.getByText(/TIMEREF must match/).first().waitFor();
    await input.fill(text);
    await check.click();
    await apply.waitFor();
    await input.fill(text + '\nF3 0');
    assert.equal(await apply.count(), 0);
    await input.fill(text);
    await check.click();
    await apply.click();
    assert.equal(await page.getByLabel('Reference epoch (s)', { exact: true }).inputValue(), '0.0000000000864');
    const ids = [];
    for (const [endpoint, button] of [['fold', 'Fold events'], ['phaseogram', 'Create phaseogram']]) {
      if (endpoint === 'phaseogram') {
        await page.getByRole('button', { name: 'Open phaseogram' }).click();
        await page.getByRole('heading', { name: 'Phaseogram', exact: true }).waitFor();
      }
      const [submission, delivered] = await Promise.all([
        responseAfter('/api/pulsar/' + endpoint, () => page.getByRole('button', { name: button, exact: true }).click()),
        page.waitForResponse(item => /^\/api\/jobs\/[^/]+\/result$/.test(new URL(item.url()).pathname)),
      ]);
      assert.equal(new URL(delivered.url()).pathname, '/api/jobs/' + submission.data.job_id + '/result');
      const product = await delivered.json();
      assert.ok(product.success, product.message);
      assert.equal(product.data.settings.requested.spin_ephemeris, text);
      await page.getByText('Applied spin ephemeris', { exact: true }).waitFor();
      ids.push(product.data.result_id);
    }
    await page.getByLabel('Frequency (Hz)', { exact: true }).fill('1.77');
    assert.equal(await page.getByText(/A spin ephemeris is attached/).count(), 0);
    record('clock-bound ephemeris survives folding and phaseogram handoff', { spinEphemeris: ids });
  }
  if (values['pulsar-scan']) {
    await navigate('/pulsar/search', 'Period Search');
    await choose('Event list', /pulsar_observation/);
    const field = name => page.getByLabel(name, { exact: true });
    const panel = page.getByRole('region', { name: 'Acceleration and transient searches' });
    await field('Minimum frequency (Hz)').fill('7.12');
    await field('Maximum frequency (Hz)').fill('7.13');
    await field('Frequency samples').fill('5');
    await field('Harmonics').fill('2');
    await field('Reference epoch (s)').fill('300000000.000000001');
    await panel.getByRole('button', { name: 'Acceleration and transient searches' }).click();
    const ids = [];
    async function grid(name) {
      await panel.getByLabel('Store as (optional)', { exact: true }).fill(name);
      const [submission, delivered] = await Promise.all([
        responseAfter('/api/pulsar/scan', () => panel.getByRole('button', { name: 'Search pulsation grid' }).click()),
        page.waitForResponse(item => /^\/api\/jobs\/[^/]+\/result$/.test(new URL(item.url()).pathname)),
      ]);
      assert.equal(new URL(delivered.url()).pathname, '/api/jobs/' + submission.data.job_id + '/result');
      const product = await delivered.json();
      assert.ok(product.success, product.message);
      await panel.getByText('Result ID: ' + product.stored_result.result_id, { exact: true }).waitFor();
      await panel.getByRole('img', { name: 'Harmonic power grid' }).waitFor();
      ids.push(product.stored_result.result_id);
      return product.data;
    }
    await choose('Grid type', /Transient pulsations/);
    await field('Transient window (s)').fill('16');
    const transient = await grid('local_pulses');
    assert.equal(transient.windows.length, 15);
    assert.equal(transient.statistic.length, 75);
    await choose('Grid type', /Constant acceleration/);
    await field('Minimum acceleration (m/s²)').fill('6');
    await field('Maximum acceleration (m/s²)').fill('54');
    await field('Acceleration trials').fill('5');
    const drift = await grid('pulse_drift');
    assert.equal(drift.statistic.length, 25);
    await field('Acceleration trials').fill('7');
    await panel.getByRole('button', { name: 'Fold acceleration candidate' }).click();
    await page.getByRole('heading', { name: 'Phase Folding', exact: true }).waitFor();
    assert.equal(Number(await field('Frequency (Hz)').inputValue()), drift.freq[drift.best_index]);
    assert.equal(Number(await field('Frequency derivative (Hz/s)').inputValue()), drift.fdot[drift.best_index]);
    assert.equal(await field('Reference epoch (s)').inputValue(), '300000000.000000001');
    record('transient and acceleration scans retain window edges and transfer the captured drift candidate', { pulsarScan: ids });
  }
  if (values['pulsed-fraction']) {
    await navigate('/pulsar/folding', 'Phase Folding');
    await choose('Event list', /pulsar_observation/);
    await page.getByLabel('Frequency (Hz)', { exact: true }).fill('7.125');
    await page.getByLabel('Phase bins', { exact: true }).fill('16');
    const panel = page.getByRole('region', { name: 'Pulsed fraction by band' });
    await panel.getByRole('button', { name: 'Pulsed fraction by band' }).click();
    await choose('Band coordinate', /PI channel/);
    const edges = panel.getByLabel('PI channel edges', { exact: true });
    const check = panel.getByRole('checkbox', { name: /chose the timing solution/ });
    const submit = panel.getByRole('button', { name: 'Measure pulsed fractions' });
    await edges.fill('100, 300.5, 800');
    assert.ok(await submit.isDisabled());
    await edges.fill('100, 300, 600, 900');
    await check.check();
    await panel.getByLabel('Store as (optional)', { exact: true }).fill('pi_pulses');
    const [submission, delivered] = await Promise.all([
      responseAfter('/api/pulsar/pulsed-fraction', () => submit.click()),
      page.waitForResponse(item => /^\/api\/jobs\/[^/]+\/result$/.test(new URL(item.url()).pathname)),
    ]);
    assert.equal(new URL(delivered.url()).pathname, '/api/jobs/' + submission.data.job_id + '/result');
    const product = await delivered.json();
    assert.ok(product.success, product.message);
    const table = panel.getByRole('table', { name: 'Pulsed fraction measurements' });
    await table.waitFor();
    assert.equal(await table.getByRole('row').count(), 4);
    assert.ok(product.data.upper_bound.every((p, i) => p > product.data.pulsed_fraction[i] && p < 1));
    await panel.getByRole('button', { name: 'Export result' }).waitFor();
    await edges.fill('100, 250, 600, 900');
    assert.ok(!await check.isChecked());
    record('band fractions, exposure and simultaneous limits computed for the declared model', {
      pulseBands: product.stored_result.result_id,
    });
  }
  if (values['arrival-times']) {
    await navigate('/pulsar/phaseogram', 'Phaseogram');
    await choose('Event list', /pulsar_observation/);
    await page.getByLabel('Frequency (Hz)', { exact: true }).fill('7.125');
    await page.getByLabel('Time bins', { exact: true }).fill('16');
    await page.getByRole('checkbox', { name: 'Measure pulse arrival times' }).check();
    const [submission, delivered] = await Promise.all([
      responseAfter('/api/pulsar/phaseogram', () => page.getByRole('button', { name: 'Create phaseogram', exact: true }).click()),
      page.waitForResponse(item => /^\/api\/jobs\/[^/]+\/result$/.test(new URL(item.url()).pathname), { timeout: 90000 }),
    ]);
    assert.equal(new URL(delivered.url()).pathname, '/api/jobs/' + submission.data.job_id + '/result');
    const product = await delivered.json();
    assert.ok(product.success, product.message);
    const table = page.getByRole('table', { name: 'Pulse arrival times' });
    await table.getByText('No exposure', { exact: true }).waitFor();
    assert.equal(await table.getByRole('row').count(), 17);
    assert.equal(product.data.arrival_times.filter(row => row.status === 'measured').length, 15);
    record('pulse arrivals and missing exposure remain distinct', { arrivalTimes: product.data.result_id });
  }
  if (values['search-calibration'] || values['h-test'] || values['refine-peak']) {
    await navigate('/pulsar/search', 'Period Search');
    await choose('Event list', /pulsar_observation/);
    const field = name => page.getByLabel(name, { exact: true });
    await field('Minimum frequency (Hz)').fill('7.12');
    await field('Maximum frequency (Hz)').fill('7.13');
    if (values['refine-peak']) {
      await choose('Search method', /unbinned/);
      await field('Harmonics').fill('1');
      await page.getByRole('checkbox', { name: 'Refine strongest peak' }).check();
    }
    if (values['h-test']) {
      await choose('Search method', /H-test/);
      await field('Harmonics').fill('4');
    }
    await field('Frequency samples').fill(values['refine-peak'] ? '9' : '5');
    await choose('Search-wide calibration', 'Conditional Poisson');
    await field('Simulation seed').fill('186');
    const run = page.getByRole('button', { name: 'Search periods', exact: true });
    await field('Null simulations').fill('4095');
    assert.ok(await run.isDisabled());
    await field('Null simulations').fill('99');
    const [submission, delivered] = await Promise.all([
      responseAfter('/api/pulsar/search', () => run.click()),
      page.waitForResponse(item => /^\/api\/jobs\/[^/]+\/result$/.test(new URL(item.url()).pathname), { timeout: 90000 }),
    ]);
    assert.ok(submission.success, submission.message);
    assert.equal(new URL(delivered.url()).pathname, '/api/jobs/' + submission.data.job_id + '/result');
    const response = await delivered.json();
    assert.ok(response.success, response.message);
    assert.equal(response.data.inference.global_p_value, 0.01);
    await page.getByText(/Search-wide false-alarm probability 0.010/).waitFor();
    if (values['h-test']) {
      await page.getByRole('columnheader', { name: 'Selected harmonics' }).waitFor();
      assert.equal(response.data.arrays.selected_harmonics.length, 5);
      assert.ok(response.data.inference.local_p_values.every(probability => probability === null));
    }
    await field('Simulation seed').fill('42');
    if (values['refine-peak']) {
      const fit = response.data.refinement;
      assert.equal(fit.status, 'fitted');
      assert.ok(fit.frequency_error > 0);
      await page.getByRole('button', { name: 'Fold refined peak' }).click();
      await page.getByRole('heading', { name: 'Phase Folding', exact: true }).waitFor();
      assert.equal(Number(await field('Frequency (Hz)').inputValue()), fit.frequency);
    }
    record('calibrated search preserves the complete conditional null distribution', { searchCalibration: response.data.result_id });
  }
  if (values['candidate-handoffs'] || values['spin-derivatives']) {
    const candidate = await checkCandidateHandoffs({ page, navigate, choose, responseAfter, spin: values['spin-derivatives'] });
    record('spectrum to fit and peak to pulsar handoffs preserve source, epoch and units', { candidate });
  }

  if (values.dashboard) {
    const path = join(output, 'dashboard_counter.evt');
    execFileSync(python, [join(root, 'e2e/create_workspace_fixture.py'), path, '--detector', '1']);
    await selectDialog('open', path);
    await clickMenu(['File', 'Open Data File...']);
    await page.getByRole('heading', { name: 'Data Ingestion', exact: true }).waitFor();
    await page.getByRole('button', { name: 'Load Event List', exact: true }).click();
    await poll(async () => page.evaluate(async () => {
      const { dataApi } = await import('/src/api/dataApi.ts');
      return dataApi.listEventLists();
    }), result => result.data?.some(item => item.name === 'dashboard_counter'), 'dashboard observation');
    const dashboard = await checkDashboard({ page, selectDialog, clickMenu, responseAfter, output, electronApp, poll });
    record('one dashboard configuration produces six panels for two files', { dashboard });
  }

  if (values.bispectrum) {
    const bispectrum = await checkBispectrum({ page, navigate, choose, responseAfter });
    record('bispectrum keeps the manually selected photon source', { bispectrum });
  }

  if (values['deadtime-workers']) {
    for (const index of [1, 2]) {
      const name = 'counter_' + index;
      const path = join(output, name + '.evt');
      execFileSync(python, [join(root, 'e2e/create_workspace_fixture.py'), path, '--detector', String(index)]);
      await navigate('/quicklook/light-curve', 'Light Curve');
      await selectDialog('open', path);
      await clickMenu(['File', 'Open Data File...']);
      await page.getByRole('heading', { name: 'Data Ingestion', exact: true }).waitFor();
      await page.getByRole('button', { name: 'Load Event List', exact: true }).click();
      await poll(async () => page.evaluate(async () => {
        const { dataApi } = await import('/src/api/dataApi.ts');
        return dataApi.listEventLists();
      }), (payload) => payload.success && payload.data?.some((item) => item.name === name), 'counter ' + index);
    }
    const deadtimeJobs = await checkDeadtimeWorkers({ page, navigate, choose, responseAfter });
    record('model and FAD dead-time workers preserve results from independent counters', { deadtimeJobs });
  }

  if (values['event-workers'] || values['correlation-workers']) {
    const correlationsOnly = !values['event-workers'];
    const eventJobs = await checkEventWorkers({ page, navigate, choose, responseAfter }, correlationsOnly);
    record(correlationsOnly ? 'correlation workers match the direct analyses'
      : 'correlation, energy and colour workers match the direct analyses', { eventJobs, correlationsOnly });
  }

  let crossProducts, delays;
  if (values['cross-handoffs'] || values['cross-products'] || values['cross-delay'] || workers) {
    const transfers = await checkCrossHandoffs({ page, navigate, choose, responseAfter }, workers, values.ingestion);
    record('cross-spectrum handoffs retain both bands, source IDs, frequency grid and phase', {
      transfers, editedTimingPair: Boolean(values.ingestion),
    });
    if (values['cross-delay']) {
      delays = await checkDelayFits({ page, navigate, responseAfter }, transfers);
      record('both spectra retain delay fits bound to the selected complex powers', { delays });
    }
    if (values['cross-products']) {
      crossProducts = await checkCrossProducts({ page, navigate, responseAfter }, transfers);
      record('both cross spectra keep separate normalization and probability results', { crossProducts });
    }
  }

  if (values['curve-pair']) {
    const curvePair = await page.evaluate(async datasetId => {
      const { lightcurveApi } = await import('/src/api/lightcurveApi.ts');
      const ids = [];
      for (const [i, name] of ['curve_soft', 'curve_hard'].entries()) {
        const response = await lightcurveApi.createFromEventList({
          event_list_name: 'workspace_observation', expected_dataset_id: datasetId,
          dt: 0.125, output_name: name, selection: { pi_range: [200 + i * 200, 400 + i * 200] },
        });
        if (!response.success || !response.data?.result_id) throw new Error(response.error || response.message);
        ids.push(response.data.result_id);
      }
      return ids;
    }, lightcurve.data.inputs[0].dataset_id);
    assert.notEqual(curvePair[0], curvePair[1]);
    await checkCrossHandoffs({ page, navigate, choose, responseAfter }, false, false, curvePair);
    record('stored light curves keep both IDs through cross spectra, lags and coherence', { curvePair });
  }

  let diagnostics;
  if (values['spectrum-handoffs'] || values['dynamical-diagnostics'] || workers) {
    const compute = (name) => responseAfter('/api/spectrum/' + name,
      () => page.getByRole('button', { name: 'Compute', exact: true }).click());
    await navigate('/quicklook/power-spectrum', 'Power Spectrum');
    await choose('Event list', /workspace_observation/);
    await page.getByRole('button', { name: 'PI', exact: true }).click();
    await page.getByLabel('From (PI channel)', { exact: true }).fill('200');
    await page.getByLabel('To (PI channel)', { exact: true }).fill('600');
    await page.getByLabel('Time bin dt (s)', { exact: true }).fill('0.125');
    const [singleRequest, single] = await Promise.all([
      page.waitForRequest(item => item.method() === 'POST' && new URL(item.url()).pathname === '/api/spectrum/power-spectrum'),
      compute('power-spectrum'),
    ]);
    assert.equal(singleRequest.postDataJSON().expected_dataset_id, lightcurve.data.inputs[0].dataset_id);
    if (workers) {
      const run = () => checkSpectrumWorker({ page, responseAfter }, 'power-spectrum', single.data);
      if (values.navigation) {
        await checkPendingResult({ page, run, poll });
        record('clearing finished jobs preserves a completed worker with an unread result');
      } else {
        await run();
      }
      const peaks = await responseAfter('/api/spectrum/significant-powers', () =>
        page.getByRole('button', { name: 'Find significant powers', exact: true }).click());
      // Sampling at 8 Hz aliases the injected 5 Hz signal to 3 Hz.
      assert.equal(peaks.data.rows[0].frequency, 3);
      await page.getByText(/Requires an unfiltered event list/).first().waitFor();
      assert.equal(await page.getByRole('button', { name: /Search around/ }).count(), 0);
      record('period search refuses a filtered peak instead of dropping the PI selection');
    }
    const datasetId = single.data.inputs[0].dataset_id;
    assert.ok(datasetId);
    // Send the submitted input, including its identity, even after editing.
    await page.getByLabel('Time bin dt (s)', { exact: true }).fill('0.25');
    for (const [label, operation] of [
      ['Averaged power spectrum', 'averaged-power-spectrum'],
      ['Dynamical power spectrum', 'dynamical-power-spectrum'],
    ]) {
      await page.getByRole('button', { name: 'Send to', exact: true }).click();
      await page.getByRole('menuitem', { name: label, exact: true }).click();
      await page.getByRole('heading', { name: new RegExp('^' + label + '$', 'i') }).waitFor();
      const segment = page.getByLabel('Segment size (s)', { exact: true });
      if (operation === 'averaged-power-spectrum') await segment.fill('32');
      assert.equal(await segment.inputValue(), '32');
      const submitted = page.waitForRequest((request) =>
        request.method() === 'POST' && new URL(request.url()).pathname === '/api/spectrum/' + operation);
      const product = await compute(operation);
      const params = (await submitted).postDataJSON();
      assert.equal(params.expected_dataset_id, datasetId);
      assert.deepEqual(params.selection.pi_range, [200, 600]);
      assert.equal(params.dt, 0.125);
      assert.equal(params.segment_size, 32);
      assert.equal(params.norm, single.data.norm);
      assert.deepEqual(product.data.inputs, single.data.inputs);
      if (operation === 'averaged-power-spectrum') {
        if (workers) {
          const stream = page.getByLabel('Stream segments', { exact: true });
          assert.equal(await stream.isChecked(), false);
          await stream.check();
          const streamed = await checkSpectrumWorker({ page, responseAfter }, operation, product.data);
          assert.equal(streamed.parameters.stream_segments, true);
          assert.equal(product.data.parameters.stream_segments, undefined);
          await stream.uncheck();
          record('segment streaming matches the full binned spectrum', { streamedId: streamed.result_id });
        }
        await segment.fill('8');
      } else {
        await page.getByLabel('Store as (optional)', { exact: true }).fill('workflow_dynamic_worker');
        await page.getByLabel('Run in background (cancellable)').click();
        const [response, submission] = await Promise.all([
          page.waitForResponse((item) => /^\/api\/jobs\/[^/]+\/result$/.test(
            new URL(item.url()).pathname), { timeout: 180_000 }),
          compute(operation),
        ]);
        assert.ok(submission.data.job_id);
        const resultPath = '/api/jobs/' + submission.data.job_id + '/result';
        assert.equal(new URL(response.url()).pathname, resultPath);
        const worker = await response.json();
        assert.equal(worker.success, true);
        assert.equal(worker.data.name, 'workflow_dynamic_worker');
        assert.notEqual(worker.data.result_id, product.data.result_id);
        for (const field of ['inputs', 'freq', 'time', 'dyn_ps', 'warnings', 'backend_session_id']) {
          assert.deepEqual(worker.data[field], product.data[field], 'Worker mismatch for ' + field);
        }
        await page.getByText('Result ID: ' + worker.data.result_id, { exact: true }).waitFor();
        record('dynamical worker matches the direct spectrum and retains a distinct result ID');
        if (values['dynamical-diagnostics']) {
          diagnostics = await checkDynamicalDiagnostics({ page, choose, responseAfter }, worker.data.result_id);
          record('four dynamical diagnostics retain the full spectrum ID', { diagnostics });
        }
      }
    }
    record('spectrum handoffs retain the original photons, bin width and segment size', { datasetId });
  }

  const original = await computeCurveSpectrum('workflow_original');

  if (workers) {
    record('all four 1D spectrum workers preserve values, warnings and source identities');
  }
  const current = await replaceSpectrumWithPendingDiagnostic(page, original.data.result_id, async () => {
    await choose('Normalization', 'frac');
    await page.getByLabel('Store as (optional)', { exact: true }).fill('workflow_current');
    return responseAfter('/api/spectrum/averaged-power-spectrum', () => page.getByRole('button', { name: 'Compute', exact: true }).click());
  });
  record('late diagnostic response cannot attach to a replacement spectrum');

  await page.getByRole('button', { name: 'Show white-noise level', exact: true }).click();
  await page.getByText(/^Level /).waitFor();
  await page.getByLabel('From (Hz)', { exact: true }).fill('4');
  await page.getByLabel('To (Hz)', { exact: true }).fill('6');
  const rms = await responseAfter('/api/spectrum/band-rms', () => page.getByRole('button', { name: 'Compute rms', exact: true }).click());
  await responseAfter('/api/spectrum/significant-powers', () => page.getByRole('button', { name: 'Find significant powers', exact: true }).click());
  const rmsText = await page.getByLabel('Band rms result').innerText();
  const significanceText = await page.getByLabel('Significant powers result').innerText();
  await navigate('/quicklook/light-curve', 'Light Curve');
  await page.getByText(`Result ID: ${lightcurve.data.result_id}`, { exact: true }).waitFor();
  await navigate('/quicklook/avg-power-spectrum', 'Averaged Power Spectrum');
  assert.equal(await page.getByLabel('Band rms result').innerText(), rmsText);
  assert.equal(await page.getByLabel('Significant powers result').innerText(), significanceText);
  await page.getByText(`Result ID: ${current.data.result_id}`, { exact: true }).waitFor();
  record('results and diagnostics survive route navigation', { parent_result_id: current.data.result_id, rms: rms.data.rms });

  if (values['curve-likelihood']) {
    assert.ok(weighted, 'Use --weighted-events to create the Gaussian measurement fixture');
    const curveFits = await checkCurveLikelihood({ page, navigate, choose, responseAfter }, lightcurve.data.result_id, weighted);
    record('Poisson and Gaussian likelihood workers preserve both light curve identities', { curveFits });
    await navigate('/quicklook/avg-power-spectrum', 'Averaged Power Spectrum');
  }

  if (values['psd-groups']) {
    const psdGroups = await checkGroupedFit({ page, navigate, choose, responseAfter });
    record('grouped fit requires explicit choice and both original and grouped IDs', { psdGroups });
    await navigate('/quicklook/avg-power-spectrum', 'Averaged Power Spectrum');
  }

  if (values['psd-priors']) {
    const psdPrior = await checkPrior({ page, navigate, choose, responseAfter }, current.data.result_id);
    record('Cauchy posterior has separate recorded priors and pending edits', { psdPrior });
    await navigate('/quicklook/avg-power-spectrum', 'Averaged Power Spectrum');
  }

  if (values['psd-components']) {
    const psdComponents = await checkComponents({ page, navigate, choose, responseAfter }, current.data.result_id);
    record('two component fits share the original bins and preserve inactive drafts', { psdComponents });
    await navigate('/quicklook/avg-power-spectrum', 'Averaged Power Spectrum');
  }

  if (values.navigation) {
    const metrics = await checkBusyNavigation({ page, navigate, poll,
      curveId: lightcurve.data.result_id, spectrumId: current.data.result_id });
    assert.equal(await page.getByLabel('Band rms result').innerText(), rmsText);
    assert.equal(await page.getByLabel('Significant powers result').innerText(), significanceText);
    record('navigation keeps both results with one hundred completed jobs', metrics);
    await checkKeyboard({ page, clickMenu, spectrumId: current.data.result_id });
    record('keyboard access to collapsed jobs, search dismissal and route selection');
    if (workers) {
      await cancelCurveWorker({ page, navigate, responseAfter }, current.data);
      assert.equal(await page.getByLabel('Band rms result').innerText(), rmsText);
      assert.equal(await page.getByLabel('Significant powers result').innerText(), significanceText);
      record('cancellation after a full job history keeps the current spectrum and diagnostics');
    }
  }

  if (values['plot-downloads']) {
    const figures = await checkPlotDownloads({ electronApp, page, output, poll }, current.data.result_id);
    record('PNG and SVG downloads preserve the selected spectrum and displayed axes', { figures });
  }

  if (values['colour-handoffs']) {
    const colours = await checkColourHandoffs({ page, navigate, choose, responseAfter }, values['event-workers']);
    record('colour diagram destinations preserve the observation, bands and original segment length', { colours });
    await navigate('/quicklook/avg-power-spectrum', 'Averaged Power Spectrum');
    await page.getByText(`Result ID: ${current.data.result_id}`, { exact: true }).waitFor();
  }

  const historyTools = { page, navigate, choose, responseAfter, selectDialog, output,
    currentId: current.data.result_id, workspaceSettled };
  let verifiedTable;
  if (values['verified-table']) {
    verifiedTable = await verifyTable({ ...historyTools, clickMenu }, current.data.result_id);
    record('verified import refuses a different digest and preserves the original spectral receipt', { verifiedTable });
    await navigate('/quicklook/avg-power-spectrum', 'Averaged Power Spectrum');
  }
  const pairs = values['stored-results'] ? await makeStoredPairs(page, original.data) : null;
  if (pairs) {
    await checkStoredPairs(historyTools, pairs, 'original');
    await navigate('/quicklook/avg-power-spectrum', 'Averaged Power Spectrum');
    await page.getByText(`Result ID: ${current.data.result_id}`, { exact: true }).waitFor();
    assert.equal(await page.getByLabel('Significant powers result').innerText(), significanceText);
    record('eight stored product pairs reopen and export the earlier record without recomputation', { pairs });
  }

  await selectDialog('save', project);
  await responseAfter('/api/projects/save', () => clickMenu(['File', 'Save']));
  await workspaceSettled(true);
  const initialProjectDigest = createHash('sha256').update(await readFile(project)).digest('hex');
  record('native Save writes a real self-contained project');
  if (values.navigation) {
    await checkClear({ page, workspaceSettled });
    record('clearing job history preserves the saved workspace revision');
  }
  await selectDialog('save', projectCopy);
  await responseAfter('/api/projects/save', () => clickMenu(['File', 'Save As...']));
  await workspaceSettled(true);
  assert.ok((await readFile(projectCopy)).length > 0);
  assert.equal(createHash('sha256').update(await readFile(project)).digest('hex'), initialProjectDigest);
  record('native Save As writes a fresh snapshot without overwriting the original');

  await page.getByLabel('Segment size (s)', { exact: true }).fill('24');
  const guard = page.getByRole('dialog', { name: 'Unsaved analysis work', exact: true });
  await clickMenu(['View', 'Reload']);
  await guard.waitFor();
  await guard.getByRole('button', { name: 'Cancel', exact: true }).click();
  await page.getByText(`Result ID: ${current.data.result_id}`, { exact: true }).waitFor();
  assert.equal(await page.getByLabel('Segment size (s)', { exact: true }).inputValue(), '24');
  record('Cancel protects the current result and unsaved draft from native reload');

  if (values['macos-project-open']) {
    const calls = () => electronApp.evaluate(() => globalThis.__acceptanceOpenDialogCalls);
    const before = await calls();
    const cancelOpen = async () => {
      await guard.getByRole('button', { name: 'Cancel', exact: true }).click();
      await guard.waitFor({ state: 'hidden' });
      assert.equal(await calls(), before);
      assert.equal(await page.getByLabel('Segment size (s)', { exact: true }).inputValue(), '24');
      assert.equal((await workspaceSettled()).dirty, true);
      await page.getByText(`Result ID: ${current.data.result_id}`, { exact: true }).waitFor();
    };
    deliverOpenDocuments(project);
    await cancelOpen();
    await clickMenu(['File', 'Open Recent']);
    const recent = page.getByRole('dialog', { name: 'Open recent project' });
    await recent.getByRole('button', { name: await realpath(projectCopy), exact: true }).click();
    await cancelOpen();
    record('Open Documents and Open Recent protect unsaved edits before issuing any new file grant');
  }

  await page.getByRole('button', { name: 'Restart Python backend', exact: true }).click();
  await guard.waitFor();
  await guard.getByRole('button', { name: 'Cancel', exact: true }).click();
  assert.equal((await backendStatus()).generation, ready.generation);
  await page.getByText(`Result ID: ${current.data.result_id}`, { exact: true }).waitFor();
  record('Cancel protects unsaved work from backend restart');

  await selectDialog('save', null);
  await page.getByRole('button', { name: 'Restart Python backend', exact: true }).click();
  await guard.getByRole('button', { name: 'Save project and continue', exact: true }).click();
  await poll(async () => guard.getByRole('button', { name: 'Save project and continue', exact: true }).isEnabled(), Boolean, 'cancelled save guard');
  assert.equal((await backendStatus()).generation, ready.generation);
  await guard.getByRole('button', { name: 'Cancel', exact: true }).click();
  record('cancelled native Save does not discard work or restart');

  await selectDialog('save', protectedProject);
  await page.getByRole('button', { name: 'Restart Python backend', exact: true }).click();
  await responseAfter('/api/projects/save', () => guard.getByRole('button', { name: 'Save project and continue', exact: true }).click());
  const restarted = await poll(backendStatus, (status) => status.phase === 'ready' && status.generation > ready.generation, 'saved restart', 240_000);
  assert.equal(createHash('sha256').update(await readFile(project)).digest('hex'), initialProjectDigest);
  record('successful protected Save completes before restart and preserves the prior snapshot', { generation: restarted.generation });

  if (values['legacy-project']) {
    const legacy = await checkLegacyProject({
      page, root, output, selectDialog, responseAfter, clickMenu, navigate, choose, workspaceSettled,
    });
    record('an older project displays and exports its saved spectrum without changing the source', { legacy });
    initialChildren = [...initialChildren, ...await processChildren()];
    await page.getByRole('button', { name: 'Restart Python backend', exact: true }).click();
    await poll(backendStatus, status => status.phase === 'ready' && status.generation > restarted.generation,
      'restart after opening the prior project', 240_000);
  }

  await selectDialog('open', protectedProject);
  const reopened = await responseAfter('/api/projects/open', () =>
    values['macos-project-open'] ? deliverOpenDocuments(project) : clickMenu(['File', 'Open Project...']));
  if (values['macos-project-open']) {
    // The association points at the earlier snapshot. The picker chose the
    // protected copy, the only one with a 24-second draft.
    const hint = await electronApp.evaluate(() => globalThis.__acceptanceOpenHint);
    assert.equal(await realpath(hint), await realpath(project));
  }
  await page.getByRole('heading', { name: 'Averaged Power Spectrum', exact: true }).waitFor();
  await page.getByText(`Result ID: ${current.data.result_id}`, { exact: true }).waitFor();
  assert.equal(await page.getByLabel('Segment size (s)', { exact: true }).inputValue(), '24');
  assert.equal(await page.getByLabel('Band rms result').innerText(), rmsText);
  assert.equal(await page.getByLabel('Significant powers result').innerText(), significanceText);
  assert.ok(reopened.data);
  record('native Open restores original result identities, diagnostic outputs and unsent drafts');
  if (segments) {
    await navigate('/quicklook/light-curve', 'Light Curve');
    await page.getByText('Result ID: ' + segments.id, { exact: true }).waitFor();
    assert.equal(await page.getByLabel('Variability segment (s)').inputValue(), '4');
    assert.match(await page.getByRole('combobox', { name: 'Segment quantity' }).innerText(), /Fractional variability/);
    record('segment table reopens alongside independent length and plot selection');
    await navigate('/quicklook/avg-power-spectrum', 'Averaged Power Spectrum');
  }
  if (transformed) {
    await navigate('/quicklook/light-curve', 'Light Curve');
    await page.getByText('Result ID: ' + transformed.run_01, { exact: true }).waitFor();
    assert.equal(await page.getByLabel('Output curve name').inputValue(), 'unsubmitted_split');
    record('reopened split retains output identity and separate draft');
    await navigate('/quicklook/avg-power-spectrum', 'Averaged Power Spectrum');
  }
  if (diagnostics) {
    await navigate('/quicklook/dynamical-power-spectrum', 'Dynamical Power Spectrum');
    await page.getByText('Result ID: ' + diagnostics.band_rms, { exact: true }).waitFor();
    assert.equal(await page.getByLabel('Band end (Hz)', { exact: true }).inputValue(), '3.25');
    record('restored dynamical diagnostic keeps its draft band separate from the result');
    await navigate('/quicklook/avg-power-spectrum', 'Averaged Power Spectrum');
  }
  if (values['event-splits']) {
    await checkEventSplits({ page, navigate, choose, responseAfter });
    record('event partition results reopen with the separate output prefix draft');
  }
  if (values['gti-table']) {
    await checkGtiTable({ page, navigate, choose, selectDialog, responseAfter, output });
    record('GTI results export identically after project reopen with the separate draft');
  }
  if (corrections) {
    await navigate('/quicklook/light-curve', 'Light Curve');
    await page.getByText('Result ID: ' + corrections.residual, { exact: true }).waitFor();
    assert.equal(await page.getByLabel('Iterations', { exact: true }).inputValue(), '8');
    record('baseline result reopens alongside independent iteration draft');
    await navigate('/quicklook/avg-power-spectrum', 'Averaged Power Spectrum');
  }
  if (values['response-lookup']) {
    await checkResponse({ page, navigate, choose, responseAfter, selectDialog, output });
    record('event details display the recorded response after reopen');
  }
  if (weighted) {
    await navigate('/quicklook/light-curve', 'Light Curve');
    assert.equal(await weightColumn.inputValue(), '');
    await choose('Light curve', /weighted_signal/);
    await page.getByRole('button', { name: 'View', exact: true }).click();
    await page.getByText('Result ID: ' + weighted, { exact: true }).waitFor();
    await page.getByText('Weights from weight', { exact: true }).waitFor();
    record('reopened weighted curve keeps the source label and separate unweighted draft');
    await navigate('/quicklook/avg-power-spectrum', 'Averaged Power Spectrum');
  }
  if (gtiPower) {
    await navigate('/quicklook/power-spectrum', 'Power Spectrum');
    await page.getByRole('button', { name: 'Light curve', exact: true }).click();
    const panel = page.getByRole('region', { name: 'GTI-corrected periodogram' });
    await panel.getByText('Result ID: ' + gtiPower.id, { exact: true }).waitFor();
    assert.equal(await panel.getByLabel('Window threshold (σ)').inputValue(), '4');
    await page.getByRole('button', { name: 'Event list', exact: true }).click();
    record('corrected periodogram and its unsent threshold reopen together');
    await navigate('/quicklook/avg-power-spectrum', 'Averaged Power Spectrum');
  }
  if (values['curve-pair']) {
    await navigate('/quicklook/avg-cross-spectrum', 'Averaged Cross Spectrum');
    const map = page.getByRole('region', { name: 'Dynamical cross spectrum' });
    assert.equal(await map.getByLabel('Store cross map as (optional)').inputValue(), 'pending_map');
    await map.getByText(/^Result ID: /).waitFor();
    assert.match(await map.getByRole('combobox', { name: 'Cross component' }).innerText(), /Phase/);
    record('dynamical cross spectrum reopens with its phase view and independent draft');
    await navigate('/quicklook/avg-power-spectrum', 'Averaged Power Spectrum');
  }
  if (delays) {
    await navigate('/quicklook/avg-cross-spectrum', 'Averaged Cross Spectrum');
    const panel = page.getByRole('region', { name: 'Cross-spectrum delay fit' });
    await panel.getByText('Result ID: ' + delays[1].id, { exact: true }).waitFor();
    assert.equal(await panel.getByLabel('Delay limit (s)').inputValue(), '0.37');
    record('averaged delay fit and edited limit reopen separately');
    await navigate('/quicklook/avg-power-spectrum', 'Averaged Power Spectrum');
  }
  if (crossProducts) {
    await navigate('/quicklook/avg-cross-spectrum', 'Averaged Cross Spectrum');
    for (const id of [crossProducts[1].source, crossProducts[1].copy, crossProducts[1].peaks, crossProducts[1].covariance]) {
      await page.getByText('Result ID: ' + id, { exact: true }).waitFor();
    }
    assert.equal(await page.getByLabel('Reference noise').inputValue(), '0');
    assert.equal(await page.getByLabel('Family-wise probability').inputValue(), '0.025');
    assert.ok(!await page.getByLabel('Both channels have independent white Poisson noise').isChecked());
    record('cross-spectrum IDs and distinct probability draft reopen without silently affirming independence');
    await navigate('/quicklook/avg-power-spectrum', 'Averaged Power Spectrum');
  }
  if (observations) {
    const saved = await page.evaluate(async () => {
      const { spectrumApi } = await import('/src/api/spectrumApi.ts');
      const { readWorkspaceField } = await import('/src/api/workspaceSession.ts');
      return {
        item: (await spectrumApi.listSpectra()).data.find(item => item.name === 'obs_pool'),
        selected: readWorkspaceField('QuickLook/AvgPowerSpectrum:selected:observations'),
      };
    });
    assert.equal(saved.item.result_id, observations.pool);
    assert.deepEqual(saved.selected, [
      { name: 'obs_later', id: observations.obs_later }, { name: 'obs_early', id: observations.obs_early },
    ]);
    record('reopened catalogue retains the pooled result and observation selections');
  }
  if (lombId) {
    await navigate('/quicklook/lomb-scargle', 'Lomb–Scargle');
    assert.equal(await page.getByLabel('Frequency samples', { exact: true }).inputValue(), '123');
    await page.getByText('Result ID: ' + lombId, { exact: true }).waitFor();
    await page.getByRole('heading', { name: /^Peak at/ }).waitFor();
    record('Lomb–Scargle result reopens alongside the separate grid draft');
    await navigate('/quicklook/avg-power-spectrum', 'Averaged Power Spectrum');
  }

  if (values.dashboard) {
    await navigate('/quicklook/dashboard', 'QuickLook dashboard');
    assert.equal(await page.getByLabel('Time bin dt (s)', { exact: true }).inputValue(), '0.375');
    const combined = page.getByRole('region', { name: 'Combined figure for workspace_observation' });
    await combined.locator('.x3title').waitFor();
    assert.ok(await page.getByLabel('Approximate averaged power errors (±1 SE)').isChecked());
    await poll(() => combined.locator('.js-plotly-plot').evaluate(plot => plot.layout.xaxis3.range),
      range => range && range[0] > 0.1 && range[1] < 3.9, 'restored third panel zoom', 10000);
    record('combined figure restores the third panel zoom and uncertainty choice');
    const target = join(output, 'dashboard-reopened.json');
    await selectDialog('save', target);
    await responseAfter('/api/dashboard/save', () => page.getByRole('button', { name: 'Export report' }).click());
    assert.deepEqual(JSON.parse(await readFile(target, 'utf8')),
      JSON.parse(await readFile(join(output, 'dashboard-report.json'), 'utf8')));
    const script = join(output, 'dashboard-replay.py');
    await selectDialog('save', script);
    await responseAfter('/api/dashboard/replay', () => page.getByRole('button', { name: 'Export Python replay' }).click());
    const source = await readFile(script, 'utf8');
    assert.match(source, /replay\(args\.project, "[0-9a-f]{64}"\)/);
    assert.ok(!source.includes('workspace_observation') && !source.includes('dashboard_counter'));
    record('dashboard report and independent draft survive project reopen and replay export');
    await navigate('/quicklook/avg-power-spectrum', 'Averaged Power Spectrum');
  }

  if (values['colour-handoffs']) {
    await navigate('/quicklook/color-diagrams', 'Colour Diagrams');
    await page.getByText('segments: 8', { exact: true }).waitFor();
    assert.equal(await page.getByLabel('Segment size (s)', { exact: true }).inputValue(), '32');
    assert.equal(await page.getByRole('button', { name: 'Send to', exact: true }).count(), 0);
    record('historical colour diagram and edited draft reopen without authorizing stale handoffs');
    await navigate('/quicklook/avg-power-spectrum', 'Averaged Power Spectrum');
  }

  for (const mode of ['backend-recovery', 'worker-recovery']) {
    if (!values[mode]) continue;
    initialChildren = [...initialChildren, ...await processChildren()];
    const inFlight = mode === 'worker-recovery';
    await checkBackendRecovery({ page, python, root, applicationProcess, backendStatus, guard, poll, choose, inFlight,
      workspaceSettled, clickMenu, selectDialog, responseAfter, project: protectedProject, productId: current.data.result_id });
    assert.equal(await page.getByLabel('Band rms result').innerText(), rmsText);
    assert.equal(await page.getByLabel('Significant powers result').innerText(), significanceText);
    record(inFlight
      ? 'backend loss during a spectrum job stops workers and preserves the previous result and diagnostics'
      : 'unexpected backend exit keeps draft protection and restores the saved diagnostics');
  }

  if (pairs) {
    await checkStoredPairs(historyTools, pairs, 'reopened');
    await navigate('/quicklook/avg-power-spectrum', 'Averaged Power Spectrum');
    assert.equal(await page.getByLabel('Segment size (s)', { exact: true }).inputValue(), '24');
    record('reopened workspace preserves stored product pairs and unsent edits');
  }

  await selectDialog('save', exported);
  await openCatalog(page, current.data.result_id, () => clickMenu(['File', 'Export...']));
  await page.getByRole('tab', { name: 'Export / conversion', exact: true }).waitFor();
  await choose('Loaded object', /workflow_current \(spectrum\)/);
  await choose('Format', 'ECSV');
  await page.getByRole('button', { name: 'Choose destination', exact: true }).click();
  const exportReceipt = await responseAfter('/api/utilities/io/export', () => page.getByRole('button', { name: 'Export', exact: true }).click());
  assert.equal(exportReceipt.data.result_id, current.data.result_id);
  assert.equal(exportReceipt.data.verified, true);
  const exportedText = await readFile(exported, 'utf8');
  assert.ok(exportedText.includes(current.data.result_id));
  record('native Export reaches verified scientific export with original result identity');
  await workspaceSettled();

  if (example) {
    await choose('Loaded object', /demo_power \(spectrum\)/);
    await choose('Format', 'ECSV');
    await selectDialog('save', join(output, 'demo_power.ecsv'));
    await page.getByRole('button', { name: 'Choose destination', exact: true }).click();
    const receipt = await responseAfter('/api/utilities/io/export', () =>
      page.getByRole('button', { name: 'Export', exact: true }).click());
    assert.equal(receipt.data.result_id, example.powerId);
    assert.equal(receipt.data.row_count, 395);
    assert.equal(receipt.data.verified, true);
    record('bundled spectrum exports by its original ID after reopening');
    await workspaceSettled();
  }

  if (values.ingestion) {
    const { eventId, count } = checks.find(item => item.ingestion).ingestion;
    const [restored, converted] = await page.evaluate(async () => {
      const { dataApi } = await import('/src/api/dataApi.ts');
      const lists = await dataApi.listEventLists();
      return ['by_independent', 'by_units'].map(name => lists.data.find(item => item.name === name));
    });
    assert.equal(restored.gti_count, 1);
    assert.match(restored.gti_warnings[0], /GTI table's own time offset/);
    record('independently timed GTIs retain their import warning after reopening');
    assert.equal(converted.gti_count, 1);
    assert.match(converted.gti_warnings[0], /GTI table's own time offset/);
    assert.match(converted.gti_warnings[1], /Converted photon times/);
    record('mixed photon and header units retain both warnings after reopening');
    await choose('Loaded object', /by_index \(event list\)/);
    await choose('Format', 'ECSV');
    const exportButton = page.getByRole('button', { name: 'Export', exact: true });
    assert.equal(await exportButton.isDisabled(), true, 'An event list retained the spectrum grant');
    await selectDialog('save', join(output, 'reopened-events.ecsv'));
    await page.getByRole('button', { name: 'Choose destination', exact: true }).click();
    const receipt = await responseAfter('/api/utilities/io/export', () => exportButton.click());
    assert.equal(receipt.data.result_id, eventId);
    assert.equal(receipt.data.row_count, count);
    assert.equal(receipt.data.verified, true);
    record('reopened event export requires a fresh grant and preserves the dataset ID', { reopenedEventId: eventId });
    await workspaceSettled();
  }

  if (values['ecsv-events']) {
    const source = lightcurve.data.inputs[0].dataset_id;
    const write = async (choice, name, id) => {
      await choose('Loaded object', choice);
      await choose('Format', 'ECSV');
      assert.equal(await page.getByLabel('Destination', { exact: true }).inputValue(), '');
      await selectDialog('save', join(output, name + '.ecsv'));
      await page.getByRole('button', { name: 'Choose destination', exact: true }).click();
      const receipt = await responseAfter('/api/utilities/io/export', () =>
        page.getByRole('button', { name: 'Export', exact: true }).click());
      assert.equal(receipt.data.result_id, id);
      return receipt.data.row_count;
    };
    assert.equal(await write(/workflow_lc \(lightcurve\)/, 'timed_curve', lightcurve.data.result_id), 2048);
    const count = await write(/workspace_observation \(event list\)/, 'photons', source);
    await selectDialog('open', join(output, 'photons.ecsv'));
    await clickMenu(['File', 'Open Data File...']);
    await page.getByRole('heading', { name: 'Data Ingestion', exact: true }).waitFor();
    await page.getByRole('button', { name: 'Load Event List', exact: true }).click();
    const loaded = await poll(async () => page.evaluate(async () => {
      const { dataApi } = await import('/src/api/dataApi.ts');
      const lists = await dataApi.listEventLists();
      return lists.data?.find(item => item.name === 'photons');
    }), row => !!row?.dataset_id, 're-imported ECSV photons');
    assert.equal(loaded.n_events, count);
    assert.notEqual(loaded.dataset_id, source);
    await openCatalog(page, loaded.dataset_id, () => clickMenu(['File', 'Export...']));
    assert.equal(await write(/photons \(event list\)/, 'photons_again', loaded.dataset_id), count);
    record('ECSV observation re-import uses a fresh ID with the original history', {
      eventExchange: { source, copy: loaded.dataset_id, curve: lightcurve.data.result_id },
    });
  }
  if (values.presto) {
    await choose('Loaded object', /workflow_lc \(lightcurve\)/);
    await choose('Format', 'PRESTO');
    const form = page.getByRole('region', { name: 'PRESTO observation' });
    const destination = page.getByRole('button', { name: 'Choose destination', exact: true });
    const save = page.getByRole('button', { name: 'Export', exact: true });
    assert.ok(await destination.isDisabled());
    for (const [label, value] of [
      ['Target name', 'Synthetic A'], ['J2000 right ascension (deg)', '195.375'],
      ['J2000 declination (deg)', '-0.25'], ['Lower energy (keV)', '2'],
      ['Upper energy (keV)', '6'], ['Field diameter (arcsec)', '100'],
    ]) await form.getByLabel(label, { exact: true }).fill(value);
    await selectDialog('save', join(output, 'abandoned.zip'));
    await destination.click();
    await form.getByLabel('Target name', { exact: true }).fill('Synthetic B');
    assert.ok(await save.isDisabled());
    assert.equal(await page.getByLabel('Destination', { exact: true }).inputValue(), '');
    await choose('Format', 'JSON');
    await choose('Format', 'PRESTO');
    assert.equal(await form.getByLabel('Target name', { exact: true }).inputValue(), 'Synthetic B');
    await selectDialog('save', join(output, 'selected-curve.zip'));
    await destination.click();
    const receipt = await responseAfter('/api/utilities/io/export', () => save.click());
    assert.equal(receipt.data.result_id, lightcurve.data.result_id);
    assert.equal(receipt.data.verification.schema, 'stingray-explorer.presto.v1');
    assert.equal(receipt.data.row_count, 2048);
    assert.equal(receipt.data.observation.barycentered, false);
    record('PRESTO pins the restored curve and invalidates a prior destination on edits', {
      presto: { id: lightcurve.data.result_id, digest: receipt.data.source_sha256 },
    });
  }
  if (values.xspec) {
    await choose('Loaded object', /workflow_current \(spectrum\)/);
    await choose('Format', 'XSPEC');
    assert.equal(await page.getByLabel('Destination', { exact: true }).inputValue(), '');
    await selectDialog('save', join(output, 'selected-power.zip'));
    await page.getByRole('button', { name: 'Choose destination', exact: true }).click();
    const receipt = await responseAfter('/api/utilities/io/export', () =>
      page.getByRole('button', { name: 'Export', exact: true }).click());
    assert.equal(receipt.data.result_id, current.data.result_id);
    assert.equal(receipt.data.verification.schema, 'stingray-explorer.xspec.v1');
    assert.equal(receipt.data.row_count, 127);
    assert.match(receipt.data.source_sha256, /^[0-9a-f]{64}$/);
    await page.getByText('source.json SHA-256 ' + receipt.data.source_sha256, { exact: true }).waitFor();
    await choose('Loaded object', /workflow_lc \(lightcurve\)/);
    await page.getByRole('combobox', { name: 'Format', exact: true }).click();
    assert.equal(await page.getByRole('option', { name: 'XSPEC', exact: true }).count(), 0);
    await page.keyboard.press('Escape');
    record('XSPEC bundle exports the selected reopened spectrum with a fresh grant', {
      xspec: { id: current.data.result_id, digest: receipt.data.source_sha256 },
    });
  }
  if (values.qdp) {
    await choose('Loaded object', /workflow_current \(spectrum\)/);
    await choose('Format', 'QDP');
    assert.equal(await page.getByLabel('Destination', { exact: true }).inputValue(), '');
    await selectDialog('save', join(output, 'selected-power.qdp'));
    await page.getByRole('button', { name: 'Choose destination', exact: true }).click();
    const receipt = await responseAfter('/api/utilities/io/export', () =>
      page.getByRole('button', { name: 'Export', exact: true }).click());
    assert.equal(receipt.data.result_id, current.data.result_id);
    assert.equal(receipt.data.verification.schema, 'stingray-explorer.qdp.v1');
    assert.equal(receipt.data.row_count, 127);
    await choose('Loaded object', /workflow_lc \(lightcurve\)/);
    await page.getByRole('combobox', { name: 'Format', exact: true }).click();
    assert.equal(await page.getByRole('option', { name: 'QDP', exact: true }).count(), 0);
    await page.keyboard.press('Escape');
    record('verified QDP uses only eligible restored spectra with fresh destinations', { qdp: current.data.result_id });
  }
  if (verifiedTable) {
    await recoverTable(historyTools, verifiedTable);
    record('read-only table reopens by ID and exports identical bytes with a fresh grant');
  }

  if (pairs) {
    const simulatedPSD = await checkSimulationHandoff(historyTools, pairs);
    record('earlier simulation supplies its native light curve, segment and normalization', { simulatedPSD });
  }

  initialChildren = [...initialChildren, ...await processChildren()];
  let quitFetchErrors = 0;
  page.on('console', message => {
    if (message.type() === 'error' && message.text().startsWith('[ApiClient] Fetch error:')) {
      quitFetchErrors++;
    }
  });
  if (values['renderer-recovery']) {
    if ((await workspaceSettled()).dirty) {
      await selectDialog('save', join(output, 'before-renderer-reload.srproj'));
      await responseAfter('/api/projects/save', () => clickMenu(['File', 'Save As...']));
      await workspaceSettled(true);
    }
    // A Playwright page remains marked as crashed after Chromium has
    // replaced the process. Inspect the new document via its Electron owner.
    const evaluate = fn => electronApp.evaluate(({ BrowserWindow }, source) => {
      const [window] = BrowserWindow.getAllWindows();
      if (new URL(window.webContents.getURL()).origin !== 'http://localhost:5173') {
        throw new Error('Expected the local test renderer');
      }
      return window.webContents.executeJavaScript(source);
    }, '(' + fn.toString() + ')()');
    const snapshot = () => evaluate(async () => {
      const { refreshWorkspaceBackendState } = await import('/src/api/workspaceBackendState.ts');
      const { spectrumApi } = await import('/src/api/spectrumApi.ts');
      const state = await refreshWorkspaceBackendState();
      const results = await spectrumApi.listSpectra();
      if (!results.success) throw new Error('Unable to verify the retained spectra');
      return { session: state.backend_session_id, revision: state.state_revision,
        ids: results.data.map(item => item.result_id).sort() };
    });
    const before = await snapshot();
    assert.ok(before.ids.includes(current.data.result_id));
    const generation = (await backendStatus()).generation;
    await electronApp.evaluate(async ({ BrowserWindow }) => {
      const windows = BrowserWindow.getAllWindows();
      if (windows.length !== 1 || new URL(windows[0].webContents.getURL()).origin !== 'http://localhost:5173') {
        throw new Error('Expected only the isolated test renderer');
      }
      const contents = windows[0].webContents;
      const gone = new Promise((resolve, reject) => {
        const timer = setTimeout(() => reject(new Error('Renderer did not exit')), 20_000);
        contents.once('render-process-gone', () => { clearTimeout(timer); resolve(); });
      });
      contents.forcefullyCrashRenderer();
      await gone;
    });
    await clickMenu(['View', 'Reload']);
    await poll(() => electronApp.evaluate(({ BrowserWindow }) => {
      const contents = BrowserWindow.getAllWindows()[0].webContents;
      return !contents.isCrashed() && !contents.isLoadingMainFrame();
    }), Boolean, 'renderer recovery');
    await poll(() => evaluate(() => document.body?.innerText.includes('Backend Ready')),
      Boolean, 'backend in replacement renderer');
    const status = () => evaluate(() => window.electronAPI.getBackendStatus());
    assert.equal((await status()).generation, generation);
    assert.deepEqual(await snapshot(), before);
    record('renderer reload after a crash retains the backend revision and all spectrum identities');
    await electronApp.evaluate(({ app }) => { app.quit(); });
    await poll(() => evaluate(() =>
      document.querySelector('[role="dialog"]')?.innerText.includes('Unsaved analysis work')),
    Boolean, 'reloaded workspace quit guard');
    assert.equal((await status()).phase, 'ready');
    await evaluate(() => {
      const buttons = document.querySelectorAll('[role="dialog"] button');
      const discard = [...buttons].find(button => button.textContent === 'Discard changes and continue');
      if (!discard || discard.disabled) throw new Error('Expected the discard control after reload');
      discard.click();
    });
  } else {
    // Exercise explicit discard on application quit after one final unsaved edit.
    await navigate('/quicklook/avg-power-spectrum', 'Averaged Power Spectrum');
    await page.getByLabel('Segment size (s)', { exact: true }).fill('32');
    await electronApp.evaluate(({ app }) => { app.quit(); });
    assert.equal((await backendStatus()).phase, 'ready');
    await guard.getByRole('button', { name: 'Discard changes and continue', exact: true }).click();
  }
  const exit = await poll(async () => ({
    code: applicationProcess.exitCode, signal: applicationProcess.signalCode,
  }), (status) => status.code !== null || status.signal !== null, 'graceful application exit');
  assert.equal(exit.code, 0, 'The desktop must quit successfully rather than crash or be killed');
  assert.equal(exit.signal, null);
  await poll(() => liveChildren(initialChildren), (remaining) => remaining.length === 0, 'child process shutdown', 20_000);
  successfulQuit = true;
  assert.equal(quitFetchErrors, 0, 'Workspace checks continued after the backend closed');
  record('protected quit waits for backend and child process shutdown');
  assert.deepEqual(rendererErrors, [], 'Uncaught renderer errors during the desktop workflow');
  await writeFile(join(output, 'result.json'), JSON.stringify({ status: 'passed', checks, artifacts: { project, projectCopy, protectedProject, exported } }, null, 2));
  console.log(`Acceptance report: ${join(output, 'result.json')}`);
} catch (error) {
  const boundary = electronApp ? await electronApp.evaluate(() => ({
    openDialogCalls: globalThis.__acceptanceOpenDialogCalls ?? 0,
  })).catch(() => null) : null;
  const renderer = page && !page.isClosed() ? await page.evaluate(() => ({
    url: location.href, hasBridge: !!window.electronAPI, routerState: history.state, menuCommands: window.__acceptanceMenuCommands,
  })).catch(() => null) : null;
  await writeFile(join(output, 'result.json'), JSON.stringify({ status: 'failed', checks, boundary, renderer, rendererNavigations, rendererErrors, error: String(error) }, null, 2));
  if (page && !page.isClosed()) await page.screenshot({ path: join(output, 'failure.png'), fullPage: true }).catch(() => {});
  throw error;
} finally {
  if (electronApp && !successfulQuit) {
    // Cleanup belongs only to this generated test session. Never leave a real
    // scientific worker running after a failed acceptance assertion.
    initialChildren = [...initialChildren, ...await processChildren().catch(() => [])];
    await electronApp.evaluate(({ app }) => { app.exit(1); }).catch(() => {});
    if (initialChildren.length) {
      execFileSync(python, ['-c',
        'import json,psutil,sys\nowned=[]\nfor entry in json.loads(sys.argv[1]):\n try:\n  p=psutil.Process(entry["pid"])\n  if p.create_time()==entry["created"] and p.is_running():\n   p.terminate()\n   owned.append(p)\n except psutil.NoSuchProcess: pass\n_,alive=psutil.wait_procs(owned,timeout=3)\nfor p in alive:\n try: p.kill()\n except psutil.NoSuchProcess: pass\npsutil.wait_procs(alive,timeout=3)',
        JSON.stringify(initialChildren)], { stdio: 'pipe' });
    }
  }
  await server.close();
}
