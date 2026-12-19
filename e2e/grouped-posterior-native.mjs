/** Source Electron acceptance for measured RXTE grouped PSD sampling. */
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { execFileSync, spawn } from 'node:child_process';
import { once } from 'node:events';
import { copyFile, mkdir, readFile, realpath, stat, writeFile } from 'node:fs/promises';
import { createRequire } from 'node:module';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { parseArgs } from 'node:util';
import { gunzipSync } from 'node:zlib';
import { nativeMacosPicker } from './native-macos-picker.mjs';
import { checkGroupedPosterior, checkGroupedPosteriorPlot } from './psd-components.mjs';

const { values } = parseArgs({ options: {
  'tools-dir': { type: 'string' }, output: { type: 'string' }, root: { type: 'string' },
  python: { type: 'string' },
} });
assert.ok(values.output, 'Pass an unused output directory');
const linux = process.platform === 'linux';
assert.ok(linux || process.platform === 'darwin', 'Native picker requires macOS or Linux');
const root = values.root ? resolve(values.root) : resolve(dirname(fileURLToPath(import.meta.url)), '..');
const output = resolve(values.output);
await mkdir(output);
const envDir = join(output, 'empty-vite-environment');
await mkdir(envDir);
const requireProject = createRequire(join(root, 'package.json'));
const requireTools = values['tools-dir'] ? createRequire(join(resolve(values['tools-dir']), 'package.json')) : requireProject;
const { _electron: electron } = requireTools('playwright');
const { createServer, preview } = await import(pathToFileURL(requireProject.resolve('vite')).href);
const python = values.python ?? join(root, '.pixi', 'envs', 'default', 'bin', 'python');
const server = linux ? await preview({
  configFile: false, envDir: false, root, build: { outDir: join(root, 'dist') },
  preview: { host: 'localhost', port: 5173, strictPort: true }, logLevel: 'warn',
}) : await createServer({
  configFile: false, envDir, root, plugins: [(await import(pathToFileURL(requireProject.resolve('@vitejs/plugin-react')).href)).default()], resolve: { alias: { '@': join(root, 'src') } },
  server: { host: 'localhost', port: 5173, strictPort: true,
    fs: { allow: [root, dirname(requireProject.resolve('vite/package.json')), dirname(requireProject.resolve('@fontsource/ibm-plex-sans/package.json')), dirname(requireProject.resolve('@fontsource/ibm-plex-mono/package.json')), dirname(requireProject.resolve('@fontsource/jetbrains-mono/package.json'))] },
    watch: { ignored: ['**/.pixi/**', '**/node_modules/**', '**/.git/**', '**/dist/**', '**/dist-electron/**'] } },
  logLevel: 'warn',
});
const project = join(output, 'grouped.srproj');
const copy = join(output, 'reopened.srproj');
const firstExport = join(output, 'reopened-first.ecsv');
const secondExport = join(output, 'reopened-second.ecsv');
const checks = [];
const rendererErrors = [];
let app;
let page;
let child;
let ownedProcesses = [];
let rendererUrl;

function record(name) { checks.push(name); console.log(`PASS ${name}`); }
async function poll(operation, predicate, description, timeout = 120_000) {
  const deadline = Date.now() + timeout;
  while (Date.now() < deadline) {
    const value = await operation();
    if (predicate(value)) return value;
    await new Promise(resolve => setTimeout(resolve, 200));
  }
  throw new Error(`Timed out waiting for ${description}`);
}

async function processes() {
  if (!child || child.exitCode !== null) return [];
  return JSON.parse(execFileSync(python, ['-c', `
import json, psutil, sys
parent = psutil.Process(int(sys.argv[1]))
print(json.dumps([{'pid': p.pid, 'created': p.create_time()} for p in parent.children(recursive=True)]))
`, String(child.pid)], { encoding: 'utf8' }));
}
function remainingProcesses(terminate = false) {
  return JSON.parse(execFileSync(python, ['-c', `
import json, psutil, sys
live = []
for item in json.load(sys.stdin):
    try:
        proc = psutil.Process(item['pid'])
        if proc.create_time() == item['created'] and proc.is_running() and proc.status() != psutil.STATUS_ZOMBIE:
            live.append(proc)
    except psutil.NoSuchProcess:
        pass
if sys.argv[1] == 'true':
    for proc in live:
        try: proc.terminate()
        except psutil.NoSuchProcess: pass
    _, live = psutil.wait_procs(live, timeout=3)
    for proc in live:
        try: proc.kill()
        except psutil.NoSuchProcess: pass
    _, live = psutil.wait_procs(live, timeout=3)
print(json.dumps([p.pid for p in live]))
`, String(terminate)], { input: JSON.stringify(ownedProcesses), encoding: 'utf8' }));
}

async function launch(profile) {
  app = await electron.launch({
    executablePath: requireProject('electron'), cwd: root,
    args: [root, `--user-data-dir=${join(output, profile)}`, ...(linux ? ['--ozone-platform=x11'] : [])],
    ...(linux ? { chromiumSandbox: true } : {}), timeout: 120_000,
  });
  child = app.process();
  page = await app.firstWindow();
  page.on('pageerror', error => rendererErrors.push(String(error)));
  page.setDefaultTimeout(60_000);
  await page.waitForURL(url => url.origin === rendererUrl, { waitUntil: 'domcontentloaded', timeout: 120_000 });
  await poll(() => page.evaluate(() => window.electronAPI.getBackendStatus()), status => status.phase === 'ready', 'authenticated backend', 240_000);
  await page.getByRole('button', { name: 'toggle sidebar', exact: true }).waitFor({ timeout: 120_000 });
  if (linux) assert.equal(await app.evaluate(({ app }) => app.commandLine.hasSwitch('no-sandbox')), false);
  ownedProcesses = await processes();
}

async function clickMenu(labels) {
  await app.evaluate(({ Menu }, path) => {
    let items = Menu.getApplicationMenu()?.items ?? [];
    let current;
    for (const label of path) {
      current = items.find(item => item.label.replaceAll('&', '') === label);
      if (!current) throw new Error('Missing native command ' + label);
      items = current.submenu?.items ?? [];
    }
    if (!current.enabled) throw new Error('Disabled native command');
    current.click();
  }, labels);
}

async function picker(path, action, save = false) {
  if (linux) {
    const helper = join(dirname(fileURLToPath(import.meta.url)), 'native-linux-workspace-picker.py');
    const input = spawn('/usr/bin/python3', [helper, 'select', path], { stdio: 'inherit' });
    await Promise.all([action(), once(input, 'exit').then(([code]) => assert.equal(code, 0, 'Actual GTK picker failed'))]);
    return;
  }
  await nativeMacosPicker(child.pid, path, action, save);
}

async function importObservation() {
  const sample = 'xte_gx_test.evt.gz';
  const path = join(output, sample);
  await copyFile(join(root, 'files', 'data', sample), path);
  const sha256 = createHash('sha256').update(await readFile(path)).digest('hex');
  assert.equal(sha256, '34fe9cbfe71bf89b5bec24e93adc113557c3a09349e90f51476beb8a24bfbf6d');
  // GTK's mission-file filter accepts the exact decompressed FITS telemetry.
  const selectedSample = linux ? 'm82.evt' : sample;
  const selectedPath = join(output, selectedSample);
  const decoded = gunzipSync(await readFile(path));
  const decodedSha256 = createHash('sha256').update(decoded).digest('hex');
  if (linux) {
    await writeFile(selectedPath, decoded, { flag: 'wx' });
    await navigate('/data-ingestion', 'Data Ingestion');
    await picker(selectedPath, () => page.getByRole('button', { name: 'Browse Files', exact: true }).click());
  } else {
    await picker(path, () => clickMenu(['File', 'Open Data File...']));
  }
  const field = page.getByLabel('Event list name for ' + selectedSample, { exact: true });
  await field.fill('example');
  const [delivery] = await Promise.all([
    page.waitForResponse(async response => {
      if (new URL(response.url()).pathname !== '/api/data/' || response.request().method() !== 'GET' || response.status() !== 200) return false;
      const body = await response.json();
      return body.success && body.data?.some(row => row.name === 'example');
    }, { timeout: 120_000 }),
    page.getByRole('button', { name: 'Load Event List', exact: true }).click(),
  ]);
  const observation = (await delivery.json()).data.find(row => row.name === 'example');
  assert.equal(observation.n_events, 3518);
  assert.ok(observation.dataset_id);
  return { sample, sha256, selectedSample, decodedSha256, eventId: observation.dataset_id };
}

async function choose(label, item) {
  await page.getByRole('combobox', { name: label, exact: true }).click();
  await page.getByRole('option', { name: item }).click();
}
async function navigate(path, heading) {
  await page.evaluate(next => { location.hash = next; }, path);
  await page.getByRole('heading', { name: heading, exact: true }).waitFor();
}
async function responseAfter(endpoint, action) {
  const [response] = await Promise.all([
    page.waitForResponse(item => new URL(item.url()).pathname === endpoint && item.request().method() === 'POST', { timeout: 120_000 }),
    action(),
  ]);
  const payload = await response.json();
  assert.equal(response.status(), 200, endpoint);
  assert.equal(payload.success, true, `${endpoint}: ${payload.message}`);
  return payload;
}
async function settled() {
  if (linux) {
    const button = page.getByRole('button', { name: 'Save analysis project', exact: true });
    await poll(() => button.isEnabled(), Boolean, 'saved workspace acknowledgement');
    return;
  }
  await poll(() => page.evaluate(async () => {
    const { getWorkspaceChanges } = await import('/src/api/workspaceChanges.ts');
    return getWorkspaceChanges();
  }), state => !state.busy && !state.pending && !state.dirty, 'saved workspace');
}
async function save(path, first = false) {
  await responseAfter('/api/projects/save', () => picker(path, () => clickMenu(['File', first ? 'Save' : 'Save As...']), true));
  await settled();
  assert.ok((await stat(path)).size > 0);
}
async function exportSamples(path, posterior) {
  await clickMenu(['File', 'Export...']);
  await page.getByRole('tab', { name: 'Export / conversion', exact: true }).waitFor();
  await choose('Loaded object', /^grouped_posterior \(/);
  await choose('Format', 'ECSV');
  await page.getByText('Source result: ' + posterior.result_id, { exact: true }).waitFor();
  const destination = page.getByRole('button', { name: 'Choose destination', exact: true });
  await poll(() => destination.isEnabled(), Boolean, 'enabled native destination');
  await picker(path, () => destination.click({ timeout: 10_000 }), true);
  const receipt = await responseAfter('/api/utilities/io/export', () => page.getByRole('button', { name: 'Export', exact: true }).click());
  assert.equal(receipt.data.result_id, posterior.result_id);
  assert.equal(receipt.data.row_count, 160);
  assert.equal(receipt.data.verified, true);
}
async function quit() {
  ownedProcesses.push(...await processes());
  let requestError;
  const requested = app.evaluate(({ app }) => { app.quit(); }).catch(error => { requestError = error; });
  const exit = await poll(async () => {
    if (child.exitCode !== null || child.signalCode !== null) return { code: child.exitCode, signal: child.signalCode };
    const discard = page.getByRole('button', { name: 'Discard changes and continue', exact: true });
    if (await discard.isVisible().catch(() => false)) {
      await discard.click({ timeout: 10_000 }).catch(error => { if (child.exitCode === null) throw error; });
    }
    return { code: child.exitCode, signal: child.signalCode };
  }, state => state.code !== null || state.signal !== null, 'graceful exit', 60_000);
  await requested;
  if (requestError && exit.code !== 0) throw requestError;
  assert.deepEqual(exit, { code: 0, signal: null });
  await poll(() => remainingProcesses(), pids => !pids.length, 'application process cleanup', 20_000);
  app = undefined;
}

try {
  if (!linux) await server.listen();
  rendererUrl = 'http://localhost:5173';
  await launch('first-profile');
  const operations = () => ({ page, choose, navigate, responseAfter });
  const example = await importObservation();
  record('actual checksum-verified M82 observation imported via native grant');
  const group = await checkGroupedPosterior(operations(), example.eventId);
  await writeFile(join(output, 'native-result-checkpoint.json'), JSON.stringify({
    status: 'native-results-captured', source: example, originalSpectrum: group.originalSpectrum,
    groupedSpectrum: group.groupedSpectrum, fit: group.fitResult, posterior: group.posterior, rendered: group.rendered,
  }, null, 2), { flag: 'wx' });
  await page.getByRole('img', { name: 'Posterior predictive spectrum', exact: true }).screenshot({ path: join(output, 'posterior-predictive.png') });
  record('real averaged spectrum, log groups, fit, sampler worker and predictive plot');
  await save(project, true);
  const recordIds = { parent: group.parent, grouped: group.grouped, fit: group.fit, posterior: group.posterior.result_id };
  await writeFile(join(output, 'saved-checkpoint.json'), JSON.stringify({ source: example, group: recordIds, posterior: group.posterior }, null, 2), { flag: 'wx' });
  record('native Save preserves measured grouped fit and posterior in a self-contained archive');
  const digest = createHash('sha256').update(await readFile(project)).digest('hex');
  await quit();
  await launch('reopened-profile');
  const newCalculations = [];
  page.on('request', request => {
    const pathname = new URL(request.url()).pathname;
    if (request.method() === 'POST' && ['/api/modeling/fit', '/api/modeling/sample'].includes(pathname)) newCalculations.push(pathname);
  });
  const projectPath = await realpath(project);
  const reopened = await responseAfter('/api/projects/open', () => picker(projectPath, () => clickMenu(['File', 'Open Project...'])));
  await page.getByRole('heading', { name: 'MCMC Fitting', exact: true }).waitFor();
  const region = page.getByRole('region', { name: 'PSD posterior result', exact: true });
  await region.getByText('Result ID: ' + group.posterior.result_id, { exact: true }).waitFor();
  await region.getByText(/Read-only posterior snapshot/).waitFor();
  const saved = Object.values(reopened.data.renderer).find(item => item.result?.result_id === group.posterior.result_id);
  assert.deepEqual(saved?.result, group.posterior);
  assert.equal(await page.getByLabel('Noise level upper prior bound', { exact: true }).inputValue(), '9');
  assert.equal(await page.getByLabel('Store posterior as', { exact: true }).inputValue(), 'unsent_grouped_posterior');
  await checkGroupedPosteriorPlot(page, group.posterior);
  assert.deepEqual(newCalculations, []);
  await save(copy);
  assert.equal(createHash('sha256').update(await readFile(project)).digest('hex'), digest);
  record('fresh profile reopens exact grouped snapshot and drafts without calculation');
  await writeFile(join(output, 'archive-result.json'), JSON.stringify({ status: 'passed', checks, source: example, group: recordIds }, null, 2), { flag: 'wx' });
  await exportSamples(firstExport, group.posterior);
  await exportSamples(secondExport, group.posterior);
  assert.deepEqual(newCalculations, []);
  record('two native ECSV exports preserve the reopened chain identity');
  await quit();
  assert.deepEqual(rendererErrors, []);
  await writeFile(join(output, 'result.json'), JSON.stringify({ status: 'passed', checks, source: example, group: recordIds }, null, 2), { flag: 'wx' });
} catch (error) {
  if (page && !page.isClosed()) await page.screenshot({ path: join(output, 'failure.png') }).catch(() => {});
  await writeFile(join(output, 'result.json'), JSON.stringify({ status: 'failed', checks, error: String(error), rendererErrors }, null, 2));
  throw error;
} finally {
  if (app) {
    ownedProcesses.push(...await processes().catch(() => []));
    await Promise.race([app.evaluate(({ app }) => { app.exit(1); }).catch(() => {}), new Promise(resolve => setTimeout(resolve, 6000))]);
    if (child.exitCode === null && child.signalCode === null) {
      child.kill('SIGTERM');
      await poll(() => child.exitCode !== null || child.signalCode !== null, Boolean, 'failed test exit', 5000).catch(() => child.kill('SIGKILL'));
    }
    remainingProcesses(true);
  }
  await server.close();
}
