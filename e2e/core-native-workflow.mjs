/** Genuine native packaged Electron and frozen-backend qualification on measured RXTE M82. */
import assert from 'node:assert/strict';
import { execFile, execFileSync, spawn } from 'node:child_process';
import { createHash } from 'node:crypto';
import { once } from 'node:events';
import { createReadStream } from 'node:fs';
import { mkdir, mkdtemp, readFile, readdir, realpath, stat, writeFile } from 'node:fs/promises';
import { createRequire } from 'node:module';
import { basename, dirname, join, resolve } from 'node:path';
import { tmpdir } from 'node:os';
import { fileURLToPath } from 'node:url';
import { parseArgs, promisify } from 'node:util';
import { nativeMacosPicker } from './native-macos-picker.mjs';
import { expectedWin32NativeMachine, nativeWin32Picker, win32Bundle, win32Isolation, inspectWin32Processes, sameWin32Path, resolveWin32ApplicationIdentity, watchWin32ApplicationExit } from './native-win32-picker.mjs';
import { monitorFinalQuit, monitorQuitDialogs, recordApplicationProcesses, watchApplicationExit } from './native_evidence.mjs';
import { replaceSpectrumWithPendingDiagnostic } from './workspace_observations.mjs';
import { startProcessMetrics } from './process_metrics.mjs';

const { values } = parseArgs({ options: {
  app: { type: 'string' }, python: { type: 'string' }, 'tools-dir': { type: 'string' },
  output: { type: 'string' }, root: { type: 'string' }, 'app-manifest-sha256': { type: 'string' },
  'disconnect-inspector-on-quit': { type: 'boolean', default: false },
  'package-executable-sha256': { type: 'string' }, 'package-asar-sha256': { type: 'string' }, 'package-backend-sha256': { type: 'string' },
} });
assert.ok(values.app, 'Pass the actual packaged macOS app, Linux executable or Windows application');
if (values['app-manifest-sha256']) assert.match(values['app-manifest-sha256'], /^[a-f0-9]{64}$/);
const linux = process.platform === 'linux';
const windows = process.platform === 'win32';
assert.ok(linux || windows || process.platform === 'darwin', 'Native core acceptance requires a graphical macOS, Windows or private Linux session');
const windowsNativeMachine = windows ? expectedWin32NativeMachine() : null;
if (windows) {
  assert.ok(values.python, 'Pass the actual locked native Windows Python');
  for (const key of ['package-executable-sha256', 'package-asar-sha256', 'package-backend-sha256']) assert.match(values[key] ?? '', /^[a-f0-9]{64}$/);
}
const samePath = windows ? sameWin32Path : (left, right) => left === right;
const here = dirname(fileURLToPath(import.meta.url));
const root = values.root ? resolve(values.root) : resolve(here, '..');
const harness = join(here, 'packaged-workflow.mjs');
const driver = fileURLToPath(import.meta.url);
const reader = join(here, 'verify_core_exports.py');
const python = values.python ? resolve(values.python) : join(root, '.pixi/envs/default/bin/python');
const requireTools = createRequire(join(values['tools-dir'] ? resolve(values['tools-dir']) : root, 'package.json'));
const { _electron: electron } = requireTools('playwright');
const windowsBundle = windows ? await win32Bundle(values.app) : null;
const bundle = windows ? windowsBundle.bundle : (linux ? dirname(await realpath(resolve(values.app))) : await realpath(resolve(values.app)));
const executable = windows ? windowsBundle.executable : (linux ? await realpath(resolve(values.app)) : await (async () => {
  const names = await readdir(join(bundle, 'Contents/MacOS'));
  assert.equal(names.length, 1);
  return join(bundle, 'Contents/MacOS', names[0]);
})());
const asar = windows ? windowsBundle.asar : join(bundle, linux ? 'resources/app.asar' : 'Contents/Resources/app.asar');
const backend = windows ? windowsBundle.backend : join(bundle, linux ? 'resources/python-backend/stingray-backend' : 'Contents/Resources/python-backend/stingray-backend');
const output = await realpath(await (async () => {
  const path = values.output ? resolve(values.output) : await mkdtemp(join(tmpdir(), 'sr-core.'));
  await mkdir(path, { recursive: true });
  assert.ok(!(await readdir(path)).includes('result.json'), 'Use fresh evidence directory');
  return path;
})());
const cwd = join(output, 'isolated-working-directory');
const toolPath = join(output, 'empty-tool-path');
const profile = join(output, 'chromium-profile');
const temporary = join(output, 'isolated-tmp');
const linuxDirs = Object.fromEntries(['config', 'cache', 'data'].map(key => [key, join(output, `isolated-${key}`)]));
await Promise.all([cwd, toolPath, profile, temporary, ...(linux ? Object.values(linuxDirs) : [])].map(path => mkdir(path)));
const windowsEnv = windows ? await win32Isolation(python, output) : {};
const source = join(root, 'files/data/xte_gx_test.evt.gz');
const sourceDigest = '34fe9cbfe71bf89b5bec24e93adc113557c3a09349e90f51476beb8a24bfbf6d';
const paths = {
  project: join(output, 'packaged-workspace.srproj'), projectCopy: join(output, 'packaged-workspace-copy.srproj'),
  protectedProject: join(output, 'packaged-protected.srproj'), exported: join(output, 'packaged-spectrum.ecsv'),
  exportedDynamic: join(output, 'packaged-dynamical.ecsv'),
};
async function digest(path) {
  const hash = createHash('sha256');
  for await (const chunk of createReadStream(path)) hash.update(chunk);
  return hash.digest('hex');
}
assert.equal(await digest(source), sourceDigest);
const bindings = { asar_sha256: await digest(asar), executable_sha256: await digest(executable),
  ...(values['app-manifest-sha256'] ? { manifest_sha256: values['app-manifest-sha256'] } : {}) };
const harnessSha = await digest(harness), driverSha = await digest(driver), readerSha = await digest(reader);
const backendSha = await digest(backend);
const windows_picker_sources = windows ? Object.fromEntries(await Promise.all(['native-win32-picker.mjs', 'native-win32-picker.py'].map(async name => [name, await digest(join(here, name))]))) : {};
if (windows) {
  assert.equal(bindings.executable_sha256, values['package-executable-sha256']);
  assert.equal(bindings.asar_sha256, values['package-asar-sha256']);
  assert.equal(backendSha, values['package-backend-sha256']);
}
const windows_native_processes = [], windows_native_pickers = [];
const checks = [], timings = {}, rendererErrors = [], owned = [], requestPaths = [], saveReceipts = [];
const settings = { source, sourceDigest, source_name: 'core_m82', dynamic: { dt: 1 / 256, segment: 8, norm: 'leahy' },
  cancellation: { dt: 1 / 16384, segment: 8 }, lightcurve: { dt: .06250001, pi: [0, 64] }, averaged: { segment: 8 } };
const jobs = new Map(), diagnostics = [];
let app, page, child, metrics, memoryReport, getExit, lifecycle, finishDialogs;
let windowsApplication, windowsApplicationWatcher, windowsApplicationExit;
let quitRequested = false, succeeded = false;
const wait = ms => new Promise(resolve => setTimeout(resolve, ms));
const execute = promisify(execFile);
function record(name, details = {}) {
  checks.push({ name, status: 'passed', ...details });
  console.log(`PASS ${name}`);
}
async function poll(action, test, title, timeout = 120_000) {
  const deadline = Date.now() + timeout;
  do {
    const value = await action();
    if (test(value)) return value;
    await wait(100);
  } while (Date.now() < deadline);
  throw Error(`Timed out waiting for ${title}`);
}
async function timed(label, action) {
  const start = performance.now(); metrics?.mark(`${label}:start`);
  try { return await action(); }
  finally { timings[label] = Math.round((performance.now() - start) * 100) / 100; metrics?.mark(`${label}:end`); }
}
const button = name => page.getByRole('button', { name, exact: true });
const field = name => page.getByLabel(name, { exact: true });
const heading = name => page.getByRole('heading', { name, exact: true });
const guard = () => page.getByRole('dialog', { name: 'Unsaved analysis work', exact: true });
const status = () => page.evaluate(() => window.electronAPI.getBackendStatus());
async function menu(labels) {
  await app.evaluate(({ Menu }, path) => {
    let choices = Menu.getApplicationMenu()?.items ?? [], item;
    for (const label of path) {
      item = choices.find(candidate => candidate.label.replaceAll('&', '') === label);
      if (!item) throw Error(`Missing native menu item: ${label}`);
      choices = item.submenu?.items ?? [];
    }
    if (!item?.enabled) throw Error(`Native menu disabled: ${path.join('/')}`);
    item.click();
  }, labels);
}
async function navigate(path, title) {
  await page.evaluate(route => { location.hash = route; }, path);
  await heading(title).waitFor();
}
async function choose(label, option, whileOpen = null) {
  const control = page.getByRole('combobox', { name: label, exact: true });
  await control.click();
  if (whileOpen) await whileOpen();
  const item = page.getByRole('option', { name: option });
  await item.focus(); await item.press('Enter');
  await poll(async () => (await control.textContent())?.trim() ?? '',
    text => typeof option === 'string' ? text === option : option.test(text), `actual ${label} selection`, 30_000);
}
async function macCancel(action) {
  const script = `on run argv
set targetPid to item 1 of argv as integer
tell application "System Events"
set p to first application process whose unix id is targetPid
set frontmost of p to true
repeat 80 times
  set foundDialog to false
  repeat with w in (get windows of p)
    if (subrole of w as text) is in {"AXDialog", "AXSystemDialog"} then set foundDialog to true
    if exists sheet 1 of w then set foundDialog to true
  end repeat
  if foundDialog then
    tell p to key code 53
    return true
  end if
  delay 0.125
end repeat
error "No native chooser to cancel in the isolated process"
end tell
end run`;
  await Promise.all([action(), execute('/usr/bin/osascript', ['-e', script, String(child.pid)], { timeout: 20_000 })]);
}
async function chooser(kind, path, action) {
  if (windows) {
    const receipt = await nativeWin32Picker(python, windowsApplication.pid, path, action, kind === 'save');
    windows_native_pickers.push(receipt);
    return;
  }
  if (!linux) return path ? nativeMacosPicker(child.pid, path, action, kind === 'save') : macCancel(action);
  const input = spawn('/usr/bin/python3', [join(here, 'native-linux-workspace-picker.py'), path ? 'select' : 'cancel', ...(path ? [path] : [])], { stdio: 'inherit' });
  try { await Promise.all([action(), once(input, 'exit').then(([code]) => assert.equal(code, 0, 'Actual native GTK chooser'))]); }
  finally { if (input.exitCode === null && input.signalCode === null) input.kill(); }
}
async function responseAfter(endpoint, action) {
  const [response] = await Promise.all([page.waitForResponse(item => new URL(item.url()).pathname === endpoint && item.request().method() === 'POST', { timeout: 180_000 }), action()]);
  const payload = await response.json();
  assert.equal(response.status(), 200, endpoint);
  assert.equal(payload.success, true, `${endpoint}: ${payload.message}`);
  return payload;
}
function children(rootPid = child.pid) {
  const expectedCreated = windowsApplication && (rootPid === windowsApplication.pid
    ? windowsApplication.created : windowsApplication.launcher.created);
  return JSON.parse(execFileSync(python, ['-B', '-c', `
import json, psutil, sys
rows=[]
root = psutil.Process(int(sys.argv[1]))
if sys.argv[2]:
    assert root.create_time() == float(sys.argv[2]), 'Owned application or launcher PID was reused'
for p in root.children(recursive=True):
    try:
        rows.append(dict(pid=p.pid, created=p.create_time(), executable=p.exe(), frozen_worker="--multiprocessing-fork" in p.cmdline()))
    except (psutil.NoSuchProcess, psutil.AccessDenied): pass
print(json.dumps(rows))
`, String(rootPid), expectedCreated ? String(expectedCreated) : ''], { encoding: 'utf8', windowsHide: windows }));
}
function captureOwned() {
  owned.push(...children());
  if (windowsApplication && windowsApplication.pid !== child.pid) owned.push(...children(windowsApplication.pid));
}
function liveChildren(items) {
  return JSON.parse(execFileSync(python, ['-B', '-c', `
import json, psutil, sys
remaining=[]
for item in json.load(sys.stdin):
    try:
        p=psutil.Process(item['pid'])
        if p.create_time()==item['created'] and p.status()!=psutil.STATUS_ZOMBIE: remaining.append(item['pid'])
    except psutil.NoSuchProcess: pass
print(json.dumps(remaining))
`], { input: JSON.stringify(items), encoding: 'utf8', windowsHide: windows }));
}
function recordWindowsProcesses(role, identities) {
  if (!windows) return;
  const known = new Set(windows_native_processes.map(item => `${item.pid}:${item.created}`));
  const fresh = identities.filter(item => !known.has(`${item.pid}:${item.created}`));
  if (!fresh.length) return;
  const observation = inspectWin32Processes(python, fresh);
  assert.equal(observation.length, fresh.length);
  for (const item of observation) {
    assert.equal(item.process_machine, 0, 'Actual owned process must be native, not emulated');
    assert.equal(item.native_machine, windowsNativeMachine, 'Actual owned process must match the expected native Windows architecture');
    windows_native_processes.push({ role, ...item });
  }
}
async function recordWindowsApplication() {
  if (!windows) return;
  windowsApplication = await resolveWin32ApplicationIdentity(app, child.pid, python, executable);
  assert.equal(windowsApplication.process_machine, 0, 'Actual Electron must be native, not emulated');
  assert.equal(windowsApplication.native_machine, windowsNativeMachine, 'Actual Electron must match the expected native Windows architecture');
  windows_native_processes.push({ role: 'application', ...windowsApplication });
  // When the Playwright child is a launcher, its actual Electron and any
  // intermediate owned ancestors must also be tracked through cleanup.
  if (windowsApplication.pid !== child.pid) {
    const { pid, created, executable } = windowsApplication;
    owned.push({ pid, created, executable, frozen_worker: false });
    for (const identity of windowsApplication.ancestry) {
      if (identity.pid !== child.pid) owned.push({ ...identity, frozen_worker: false });
    }
  }
  windowsApplicationWatcher = await watchWin32ApplicationExit(windowsApplication, python, output);
}
async function recordWindowsBackend() {
  if (!windows) return;
  const observed = await poll(() => children(windowsApplication.pid).filter(item => !item.frozen_worker && samePath(item.executable, backend)),
    items => items.length > 0, 'actual native bundled backend process', 30_000);
  owned.push(...observed);
  recordWindowsProcesses('backend', observed);
}
function job(id) {
  const item = jobs.get(id);
  if (item?.job?.status === 'failed') throw Error(`Actual worker failed: ${item.job.error_message ?? item.job.progress_message}`);
  return item;
}
async function workers(id) {
  const observed = await poll(() => {
    job(id); const items = children(windowsApplication?.pid ?? child.pid);
    owned.push(...items);
    if (windowsApplication && windowsApplication.pid !== child.pid) owned.push(...children());
    return items.filter(item => item.frozen_worker && samePath(item.executable, backend));
  },
    items => items.length > 0, 'actual frozen worker', 45_000);
  recordWindowsProcesses('worker', observed);
  return observed;
}
async function projectFinished() {
  await poll(() => button('Save analysis project').isEnabled(), Boolean, 'actual project operation acknowledgement');
}
async function saveProject(path, action) {
  const payload = await responseAfter('/api/projects/save', () => chooser('save', path, action));
  await projectFinished();
  const info = await stat(path);
  assert.ok(info.size > 0);
  saveReceipts.push({ path, sha256: await digest(path), bytes: info.size, receipt: payload.data });
  return payload;
}
async function openProject(path) {
  const result = await responseAfter('/api/projects/open', () => chooser('open', path, () => menu(['File', 'Open Project...'])));
  await projectFinished();
  return result;
}
function resultRecord(renderer, expected) {
  const item = Object.values(renderer).find(record => record.result?.result_id === expected.result_id);
  assert.ok(item, `Missing restored renderer result ${expected.result_id}`);
  assert.deepEqual(item.result, expected);
}
function scientificPosts() {
  return requestPaths.filter(path => ['/api/data/load','/api/lightcurve/from-event-list','/api/spectrum/dynamical-power-spectrum','/api/spectrum/averaged-power-spectrum'].includes(path)).length;
}
async function exportProduct(path, name, identity) {
  await menu(['File', 'Export...']);
  await page.getByRole('tab', { name: 'Export / conversion', exact: true }).waitFor();
  await choose('Loaded object', new RegExp(`^${name} \\(spectrum\\)$`), async () => {
    assert.equal(await page.getByRole('option', { name: /^core_cancelled / }).count(), 0, 'Cancelled worker must not be exportable');
  });
  await choose('Format', 'ECSV');
  await chooser('save', path, () => button('Choose destination').click());
  const receipt = await responseAfter('/api/utilities/io/export', () => button('Export').click());
  assert.equal(receipt.data.result_id, identity); assert.equal(receipt.data.verified, true);
  assert.ok((await stat(path)).size > 0);
  return receipt;
}
async function verifyResult(data, { heatmap = false } = {}) {
  await page.getByText(`Result ID: ${data.result_id}`, { exact: true }).waitFor();
  await page.locator(heatmap ? '.js-plotly-plot .heatmaplayer' : '.js-plotly-plot').first().waitFor();
}
try {
  app = await electron.launch({ executablePath: executable, cwd, args: [`--user-data-dir=${profile}`, ...(linux ? ['--ozone-platform=x11'] : [])],
    ...(linux || windows ? { chromiumSandbox: true } : {}), timeout: 180_000,
    env: { ...windowsEnv, PATH: toolPath, TMPDIR: temporary, LANG: 'en_US.UTF-8', NODE_ENV: 'development', ELECTRON_RENDERER_URL: 'http://127.0.0.1:1/must-not-be-used',
      ...(linux ? { DISPLAY: process.env.DISPLAY, XAUTHORITY: process.env.XAUTHORITY, DBUS_SESSION_BUS_ADDRESS: process.env.DBUS_SESSION_BUS_ADDRESS,
        XDG_RUNTIME_DIR: process.env.XDG_RUNTIME_DIR, XDG_CONFIG_HOME: linuxDirs.config, XDG_CACHE_HOME: linuxDirs.cache, XDG_DATA_HOME: linuxDirs.data } : {}) },
  });
  child = app.process(); getExit = watchApplicationExit(child, output);
  if (windows) await recordWindowsApplication();
  lifecycle = await monitorFinalQuit(app, output, values['disconnect-inspector-on-quit']);
  metrics = await startProcessMetrics({ pid: windowsApplication?.pid ?? child.pid, python, intervalMs: 100 });
  page = await app.firstWindow(); page.setDefaultTimeout(60_000);
  finishDialogs = monitorQuitDialogs(page, lifecycle.markers, () => quitRequested);
  page.on('pageerror', error => rendererErrors.push(error.message));
  page.on('request', request => { if (request.method() === 'POST') requestPaths.push(new URL(request.url()).pathname); });
  page.on('response', async response => {
    const path = new URL(response.url()).pathname;
    if (path === '/api/spectrum/white-noise-level' && response.request().method() === 'POST') {
      try { const payload = await response.json(); if (payload.success) diagnostics.push(payload.data); } catch { /* No accepted diagnostic on aborted response. */ }
    }
    const match = path.match(/^\/api\/jobs\/([^/]+)(?:\/(partials|result))?$/);
    if (!match || response.request().method() !== 'GET') return;
    try {
      const payload = await response.json(); if (!payload.success || !payload.data) return;
      const item = jobs.get(match[1]) ?? {};
      if (match[2] === 'result') item.result = payload;
      else if (match[2] === 'partials') item.partials = payload.data;
      else item.job = payload.data;
      jobs.set(match[1], item);
    } catch { /* A cancelled response is not a successful scientific result. */ }
  });
  let generation = (await poll(status, item => item.phase === 'ready', 'actual packaged backend readiness', 240_000)).generation;
  const shell = await app.evaluate(({ app }) => ({ isPackaged: app.isPackaged, appPath: app.getAppPath(), executable: process.execPath,
    cwd: process.cwd(), userData: app.getPath('userData'), sessionData: app.getPath('sessionData'), architecture: process.arch }));
  assert.equal(shell.isPackaged, true); assert.ok(samePath(shell.appPath, asar)); assert.ok(samePath(shell.executable, executable));
  assert.ok(samePath(shell.cwd, cwd)); assert.ok(samePath(shell.userData, profile)); assert.ok(samePath(shell.sessionData, profile));
  assert.equal(shell.architecture, process.arch); assert.ok(page.url().startsWith('file://'));
  assert.equal(await page.evaluate(() => window.electronAPI.isDev()), false);
  if (windows) assert.equal(await app.evaluate(({ app }) => app.commandLine.hasSwitch('no-sandbox')), false);
  captureOwned();
  const backendChildren = windows ? children(windowsApplication.pid) : owned;
  assert.ok(backendChildren.some(item => samePath(item.executable, backend)));
  await recordWindowsBackend();
  record('self-contained packaged app starts from isolated cwd and developer-free PATH', { shell, generation, renderer_url: page.url() });

  await chooser('open', source, () => menu(['File', 'Open Data File...']));
  await heading('Data Ingestion').waitFor();
  await field('Event list name for ' + basename(source)).fill(settings.source_name);
  let imported;
  const observeImport = async response => {
    if (new URL(response.url()).pathname !== '/api/data/' || response.request().method() !== 'GET') return;
    try { const payload = await response.json(); imported = payload.data?.find(item => item.name === settings.source_name); } catch { /* Wait for the accepted measured catalogue. */ }
  };
  page.on('response', observeImport);
  await button('Load Event List').click();
  await page.getByText(settings.source_name, { exact: true }).first().waitFor();
  const sourceData = await poll(() => imported, item => Boolean(item?.dataset_id), 'actual imported M82 event catalogue', 180_000);
  page.off('response', observeImport);
  assert.equal(sourceData.n_events, 3518); assert.equal(await digest(source), sourceDigest);
  record('native import uses signed grants and bundled scientific FITS reader', { dataset_id: sourceData.dataset_id, photons: sourceData.n_events, sha256: sourceDigest });

  await navigate('/quicklook/dynamical-power-spectrum', 'Dynamical Power Spectrum');
  await choose('Event list', new RegExp(`^${settings.source_name}`));
  await field('Time bin dt (s)').fill(String(settings.dynamic.dt));
  await field('Segment size (s)').fill(String(settings.dynamic.segment));
  await choose('Normalization', settings.dynamic.norm);
  await field('Store as (optional)').fill('core_dynamic');
  await field('Run in background (cancellable)').check();
  const submission = await responseAfter('/api/spectrum/dynamical-power-spectrum', () => button('Compute').click());
  const dynamicId = submission.data.job_id;
  const observedWorker = await workers(dynamicId);
  const completed = await poll(() => job(dynamicId), item => Boolean(item?.result), 'actual frozen dynamical completion', 240_000);
  const dynamic = completed.result.data;
  assert.equal(completed.result.success, true);
  assert.deepEqual(dynamic.shape, [1023, 12]);
  assert.deepEqual(dynamic.display_projection.display_shape, [512, 12]);
  assert.equal(dynamic.display_projection.method, 'finite_mean');
  await verifyResult(dynamic, { heatmap: true });
  await poll(() => liveChildren(observedWorker), items => items.length === 0, 'completed frozen worker exit', 30_000);
  await page.screenshot({ path: join(output, 'dynamical.png') });
  record('frozen multiprocessing completes a real dynamical spectrum and renders it', { result_id: dynamic.result_id, job_id: dynamicId, worker: observedWorker, full_shape: dynamic.shape });

  await field('Time bin dt (s)').fill(String(settings.cancellation.dt));
  await field('Segment size (s)').fill(String(settings.cancellation.segment));
  await field('Store as (optional)').fill('core_cancelled');
  const cancelling = await responseAfter('/api/spectrum/dynamical-power-spectrum', () => button('Compute').click());
  const cancelId = cancelling.data.job_id;
  const cancelledWorkers = await workers(cancelId);
  await page.getByTestId('background-job').getByRole('button', { name: 'Cancel', exact: true }).click();
  await page.getByRole('main').getByText('The background analysis was cancelled', { exact: true }).waitFor();
  await poll(() => liveChildren(cancelledWorkers), items => items.length === 0, 'actual cancelled worker exit', 30_000);
  await poll(() => jobs.get(cancelId)?.job?.status, state => state === 'cancelled', 'terminal actual cancelled worker receipt', 60_000);
  await verifyResult(dynamic, { heatmap: true });
  record('cancelling a real frozen background job stops its child process', { job_id: cancelId, workers: cancelledWorkers, retained_result_id: dynamic.result_id });

  await menu(['Analysis', 'QuickLook', 'Light Curve']); await heading('Light Curve').waitFor();
  await choose('Event list', new RegExp(`^${settings.source_name}`));
  await button('PI').click();
  await field('From (PI channel)').fill(String(settings.lightcurve.pi[0]));
  await field('To (PI channel)').fill(String(settings.lightcurve.pi[1]));
  await field('Time bin dt (s)').fill(String(settings.lightcurve.dt));
  await field('Store as').fill('core_lc');
  const curve = (await responseAfter('/api/lightcurve/from-event-list', () => button('Generate').click())).data;
  assert.equal(curve.dt, .0625); assert.ok(curve.warnings.some(warning => warning.includes('time resolution')));
  assert.equal(curve.counts.length, curve.n_bins);
  record('measured PI selection and native instrument bin-adjustment warning remain attached to the stored light curve', { result_id: curve.result_id, dt: curve.dt });

  await navigate('/quicklook/avg-power-spectrum', 'Averaged Power Spectrum');
  await button('Light curve').click(); await choose('Light curve', /^core_lc/);
  await field('Segment size (s)').fill(String(settings.averaged.segment)); await choose('Normalization', 'leahy');
  await field('Store as (optional)').fill('core_original');
  const original = (await responseAfter('/api/spectrum/averaged-power-spectrum', () => button('Compute').click())).data;
  await verifyResult(original);
  const replacement = await replaceSpectrumWithPendingDiagnostic(page, original.result_id, async () => {
    await choose('Normalization', 'frac'); await field('Store as (optional)').fill('core_current');
    return responseAfter('/api/spectrum/averaged-power-spectrum', () => button('Compute').click());
  });
  const current = replacement.data;
  const oldNoise = await poll(() => diagnostics.find(item => item.result_id === original.result_id), Boolean, 'actual held original diagnostic');
  assert.equal(oldNoise.level, 2);
  record('a late diagnostic from the frozen backend cannot attach to a replacement spectrum', { old: original.result_id, replacement: current.result_id, actual_diagnostic: oldNoise });
  const newNoise = (await responseAfter('/api/spectrum/white-noise-level', () => button('Show white-noise level').click())).data;
  assert.equal(newNoise.result_id, current.result_id); await page.getByText(/^Level /).waitFor();
  await field('From (Hz)').fill('1'); await field('To (Hz)').fill('3');
  await responseAfter('/api/spectrum/band-rms', () => button('Compute rms').click());
  await responseAfter('/api/spectrum/significant-powers', () => button('Find significant powers').click());
  const rms = await field('Band rms result').innerText();
  const significance = await field('Significant powers result').innerText();
  await navigate('/quicklook/dynamical-power-spectrum', 'Dynamical Power Spectrum'); await verifyResult(dynamic, { heatmap: true });
  await navigate('/quicklook/avg-power-spectrum', 'Averaged Power Spectrum'); await verifyResult(current);
  assert.equal(await field('Band rms result').innerText(), rms);
  assert.equal(await field('Significant powers result').innerText(), significance);
  record('packaged navigation retains actual frozen-job results and parent-bound diagnostics');
  const baseline = { source: { ...sourceData, sha256: sourceDigest }, dynamic, lightcurve: curve, original, current,
    diagnostics: { old_noise: oldNoise, new_noise: newNoise, rms, significance } };
  const baselinePath = join(output, 'core-baseline.json');
  await writeFile(baselinePath, JSON.stringify(baseline, null, 2), { flag: 'wx' });

  await timed('project_save_ms', () => saveProject(paths.project, () => menu(['File', 'Save'])));
  const originalArchive = await digest(paths.project);
  await saveProject(paths.projectCopy, () => menu(['File', 'Save As...']));
  const copyArchive = await digest(paths.projectCopy);
  assert.equal(await digest(paths.project), originalArchive);
  record('packaged Save and Save As preserve an existing project byte-for-byte', { original_sha256: originalArchive, copy_sha256: copyArchive, save_receipts: saveReceipts });

  const beforeReopen = scientificPosts();
  captureOwned();
  await button('Restart Python backend').click();
  const restarted = await poll(async () => {
    if (await guard().isVisible()) throw Error('A saved workspace unexpectedly requires approval');
    return status();
  }, item => item.phase === 'ready' && item.generation > generation, 'clean saved restart', 240_000);
  generation = restarted.generation;
  await recordWindowsBackend();
  const opened = await openProject(paths.projectCopy);
  resultRecord(opened.data.renderer, dynamic); resultRecord(opened.data.renderer, current);
  await heading('Averaged Power Spectrum').waitFor(); await verifyResult(current);
  assert.equal(scientificPosts(), beforeReopen);
  record('a saved workspace restarts without a false unsaved-work prompt and reopens exact stored arrays');

  // A true unsent form edit must survive all three cancelled destructive actions.
  const draft = '24 unfinished';
  await field('Segment size (s)').fill(draft);
  await menu(['View', 'Reload']); await guard().getByRole('button', { name: 'Cancel', exact: true }).click();
  await verifyResult(current); assert.equal(await field('Segment size (s)').inputValue(), draft);
  await button('Restart Python backend').click(); await guard().getByRole('button', { name: 'Cancel', exact: true }).click();
  assert.equal((await status()).generation, generation); assert.equal(await field('Segment size (s)').inputValue(), draft);
  const savesBefore = requestPaths.filter(path => path === '/api/projects/save').length;
  await button('Restart Python backend').click();
  await chooser('save', null, () => guard().getByRole('button', { name: 'Save project and continue', exact: true }).click());
  await poll(() => guard().getByRole('button', { name: 'Save project and continue', exact: true }).isEnabled(), Boolean, 'cancelled real native save picker');
  assert.equal(requestPaths.filter(path => path === '/api/projects/save').length, savesBefore);
  assert.equal((await status()).generation, generation);
  await guard().getByRole('button', { name: 'Cancel', exact: true }).click();
  assert.equal(await field('Segment size (s)').inputValue(), draft); await verifyResult(current);
  record('packaged reload, restart and save-picker cancellation preserve unsaved work', { draft, result_id: current.result_id, generation });

  captureOwned();
  await button('Restart Python backend').click();
  const protectedSave = await responseAfter('/api/projects/save', () => chooser('save', paths.protectedProject, () => guard().getByRole('button', { name: 'Save project and continue', exact: true }).click()));
  saveReceipts.push({ path: paths.protectedProject, sha256: await digest(paths.protectedProject), receipt: protectedSave.data });
  const protectedRestart = await poll(status, item => item.phase === 'ready' && item.generation > generation, 'protected save and actual restart', 240_000);
  generation = protectedRestart.generation;
  await recordWindowsBackend();
  const reopened = await openProject(paths.protectedProject);
  resultRecord(reopened.data.renderer, current); resultRecord(reopened.data.renderer, dynamic);
  await heading('Averaged Power Spectrum').waitFor(); await verifyResult(current);
  assert.equal(await field('Segment size (s)').inputValue(), draft);
  assert.equal(await field('Band rms result').innerText(), rms);
  assert.equal(await field('Significant powers result').innerText(), significance);
  assert.equal(scientificPosts(), beforeReopen);
  assert.equal(await digest(paths.project), originalArchive); assert.equal(await digest(paths.projectCopy), copyArchive);
  record('packaged save-before-restart and reopen retain IDs, diagnostics and unsent draft without recalculation', { draft, generation, result_id: current.result_id });

  await timed('dynamic_export_ms', () => exportProduct(paths.exportedDynamic, 'core_dynamic', dynamic.result_id));
  await timed('average_export_ms', () => exportProduct(paths.exported, 'core_current', current.result_id));
  const readback = JSON.parse(execFileSync(python, ['-B', reader, '--source', source, '--baseline', baselinePath,
    '--dynamical', paths.exportedDynamic, '--averaged', paths.exported], { encoding: 'utf8', windowsHide: windows, maxBuffer: 8 * 1024 * 1024 }));
  await writeFile(join(output, 'independent-core-readback.json'), JSON.stringify(readback, null, 2), { flag: 'wx' });
  assert.equal(readback.status, 'passed'); assert.equal(readback.dynamical.exported_cells, 1023 * 12);
  record('reopened dynamical export retains every scientific cell beyond the bounded display projection', readback.dynamical);
  record('packaged scientific export passes independent Astropy, Stingray and FFT power, error, axis and identity readback', readback.averaged);
  await navigate('/quicklook/avg-power-spectrum', 'Averaged Power Spectrum'); await verifyResult(current);
  await field('Segment size (s)').fill('32 unsent quit');
  captureOwned(); quitRequested = true;
  await app.evaluate(({ app }) => app.quit());
  await guard().getByRole('button', { name: 'Discard changes and continue', exact: true }).click();
  await poll(() => ({ code: child.exitCode, signal: child.signalCode }), item => item.code !== null || item.signal !== null, 'normal packaged application exit', 60_000);
  assert.equal(child.exitCode, 0); assert.equal(child.signalCode, null);
  if (windowsApplicationWatcher) windowsApplicationExit = await windowsApplicationWatcher.wait();
  await poll(() => liveChildren(owned), remaining => remaining.length === 0, 'captured owned descendants exit', 20_000);
  const rootExit = getExit(); assert.ok(rootExit);
  const dialogs = await finishDialogs(); assert.deepEqual(rendererErrors, []);
  memoryReport = await metrics.stop();
  const inventory = recordApplicationProcesses(python, output, rootExit, owned);
  assert.equal(await digest(source), sourceDigest); assert.equal(await digest(asar), bindings.asar_sha256);
  assert.equal(await digest(executable), bindings.executable_sha256); assert.equal(await digest(backend), backendSha);
  if (windows) {
    assert.equal(windows_native_processes.filter(item => item.role === 'application').length, 1);
    assert.ok(windows_native_processes.filter(item => item.role === 'backend').length >= 3, 'Initial and both restarted actual Windows backends');
    assert.ok(windows_native_processes.filter(item => item.role === 'worker').length >= 2, 'Actual completed and cancelled Windows workers');
    assert.ok(windows_native_pickers.some(item => item.action === 'cancel'), 'Actual native Windows cancellation receipt');
    for (const [name, sha] of Object.entries(windows_picker_sources)) assert.equal(await digest(join(here, name)), sha);
  }
  assert.equal(await digest(harness), harnessSha); assert.equal(await digest(driver), driverSha); assert.equal(await digest(reader), readerSha);
  record('packaged quit exits successfully and removes every captured owned child');
  succeeded = true;
  await writeFile(join(output, 'result.json'), JSON.stringify({ schema: 'stingray-explorer.packaged-workflow.v1', status: 'passed',
    checks, timings_ms: timings, process_metrics: memoryReport, settings, save_receipts: saveReceipts,
    isolation: { app: bundle, cwd, path: toolPath, user_data: profile, path_has_no_executables: true, deliberate_development_variables_ignored: true },
    artifacts: paths, application_binding: bindings, backend_sha256: backendSha, harness_source_sha256: harnessSha,
    core_driver_sha256: driverSha, reader_source_sha256: readerSha,
    process_exit: { code: 0, signal: null, captured_owned_children_remaining: 0 }, process_inventory: inventory,
    root_exit_receipt: rootExit, javascript_dialogs: dialogs, lifecycle_markers: lifecycle.markers,
    debugger_drain_observed: lifecycle.debuggerDrainObserved, independent_readback: readback,
    ...(windows ? { windows_native_processes, windows_native_pickers, windows_picker_sources, windows_application_exit: windowsApplicationExit } : {}),
  }, null, 2), { flag: 'wx' });
} catch (error) {
  if (page && !page.isClosed()) await page.screenshot({ path: join(output, 'failure.png'), fullPage: true }).catch(() => {});
  await writeFile(join(output, 'result.json'), JSON.stringify({ schema: 'stingray-explorer.packaged-workflow.v1', status: 'failed', checks,
    error: String(error), rendererErrors, timings_ms: timings, application_binding: bindings, harness_source_sha256: harnessSha, core_driver_sha256: driverSha,
    ...(windows ? { windows_native_processes, windows_native_pickers, windows_picker_sources, windows_application_exit: windowsApplicationExit } : {}) }, null, 2), { flag: 'wx' });
  throw error;
} finally {
  await metrics?.stop().catch(() => {});
  try {
    if (app && !succeeded) {
      for (const pid of new Set([child.pid, windowsApplication?.pid ?? child.pid])) {
        try { owned.push(...children(pid)); } catch { /* This owned root may already have exited. */ }
      }
      await app.evaluate(({ app }) => app.exit(1)).catch(() => {});
      if (child.exitCode === null && child.signalCode === null) child.kill();
      if (owned.length) execFileSync(python, ['-B', '-c', `
import json, psutil, sys
owned=[]
for item in json.load(sys.stdin):
    try:
        p=psutil.Process(item['pid'])
        if p.create_time()==item['created'] and p.status()!=psutil.STATUS_ZOMBIE: p.terminate(); owned.append(p)
    except psutil.NoSuchProcess: pass
_,alive=psutil.wait_procs(owned,timeout=3)
for p in alive:
    try: p.kill()
    except psutil.NoSuchProcess: pass
psutil.wait_procs(alive,timeout=3)
`], { input: JSON.stringify(owned), windowsHide: windows, stdio: ['pipe', 'ignore', 'ignore'] });
    }
  } finally { await windowsApplicationWatcher?.stop(); }
}
