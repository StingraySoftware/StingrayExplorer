/** Native macOS mission-I/O acceptance with the archived NICER observation. */
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { mkdir, readFile, writeFile } from 'node:fs/promises';
import { createRequire } from 'node:module';
import { basename, dirname, join, resolve } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { parseArgs } from 'node:util';
import { nativeMacosPicker } from './native-macos-picker.mjs';
import { captureProcessTree, remainingProcessTree } from './native-process-lifetime.mjs';

const { values } = parseArgs({ options: {
  root: { type: 'string' }, 'tools-dir': { type: 'string' }, output: { type: 'string' },
  project: { type: 'string' }, python: { type: 'string' },
} });
assert.ok(values.output, 'Pass an unused output directory');
const root = values.root ? resolve(values.root) : resolve(dirname(fileURLToPath(import.meta.url)), '..');
const output = resolve(values.output);
const hostPython = values.python ?? join(root, '.pixi/envs/default/bin/python');
await mkdir(output);
const requireProject = createRequire(join(root, 'package.json'));
const requireTools = values['tools-dir'] ? createRequire(join(resolve(values['tools-dir']), 'package.json')) : requireProject;
const { _electron: electron } = requireTools('playwright');
const { preview } = await import(pathToFileURL(requireProject.resolve('vite')).href);
const server = await preview({
  configFile: false, root, envDir: false, build: { outDir: join(root, 'dist') },
  preview: { host: 'localhost', port: 5173, strictPort: true }, logLevel: 'warn',
});
const source = join(root, 'python-backend/tests/fixtures/ni2300020114_0mpu7_cl.evt.gz');
const expectedSha = 'e66f8a675eccb2316c76cfa3cb8220a6d1aab23a4a959310db8271ae72ba3961';
const project = values.project ? resolve(values.project) : join(output, 'nicer-native.srproj');
const pause = ms => new Promise(resolve => setTimeout(resolve, ms));
const sha = async path => createHash('sha256').update(await readFile(path)).digest('hex');
const observations = [];
let app, page, child;
let ownedProcesses = [];
function rememberProcesses() {
  if (child && child.exitCode === null) ownedProcesses = captureProcessTree(hostPython, child.pid, ownedProcesses);
}

function record(label, value) {
  observations.push({ label, value });
  console.log(label, JSON.stringify(value));
}
async function until(operation, predicate, description, timeout = 120_000) {
  const deadline = Date.now() + timeout;
  do {
    const value = await operation();
    if (predicate(value)) return value;
    await pause(250);
  } while (Date.now() < deadline);
  throw Error('Timed out waiting for ' + description);
}
async function menu(labels) {
  await app.evaluate(({ Menu }, names) => {
    let items = Menu.getApplicationMenu()?.items ?? [];
    let item;
    for (const label of names) {
      item = items.find(entry => entry.label.replaceAll('&', '') === label);
      if (!item) throw Error('Missing native menu ' + label);
      items = item.submenu?.items ?? [];
    }
    if (!item.enabled) throw Error('Disabled native menu');
    item.click();
  }, labels);
}
const button = name => page.getByRole('button', { name, exact: true });
async function navigate() {
  await page.evaluate(() => { location.hash = '/utilities/mission-io'; });
  await page.getByRole('heading', { name: 'Mission-Specific I/O', exact: true }).waitFor();
}
async function choose(label, option) {
  await page.getByRole('combobox', { name: label, exact: true }).click();
  await page.getByRole('option', { name: option }).click();
}
async function responseAfter(endpoint, action, success = true) {
  const [response] = await Promise.all([
    page.waitForResponse(item => new URL(item.url()).pathname === endpoint && item.request().method() === 'POST', { timeout: 120_000 }),
    action(),
  ]);
  assert.equal(response.status(), 200);
  const payload = await response.json();
  assert.equal(payload.success, success, payload.message);
  return payload;
}
async function launch(profile) {
  app = await electron.launch({
    executablePath: requireProject('electron'), cwd: root,
    args: [root, `--user-data-dir=${join(output, profile)}`], timeout: 120_000,
  });
  child = app.process();
  rememberProcesses();
  page = await app.firstWindow();
  page.setDefaultTimeout(60_000);
  await page.waitForURL(url => url.origin === 'http://localhost:5173');
  const ready = await until(() => page.evaluate(() => window.electronAPI.getBackendStatus()),
    status => status.phase === 'ready', 'native authenticated backend');
  rememberProcesses();
  record('actual Electron and backend ready', { generation: ready.generation });
}
async function quit() {
  rememberProcesses();
  let requestError;
  const requested = app.evaluate(({ app }) => app.quit()).catch(error => { requestError = error; });
  await until(async () => {
    if (child.exitCode !== null) return child.exitCode;
    const discard = button('Discard changes and continue');
    if (await discard.isVisible().catch(() => false)) {
      // A reopened project can have navigation-only unsaved changes in this
      // isolated profile. Its original archive must stay byte-for-byte intact.
      await discard.click({ timeout: 10_000 }).catch(error => { if (child.exitCode === null) throw error; });
    }
    return child.exitCode;
  }, code => code === 0, 'clean native quit', 60_000);
  await requested;
  if (requestError && child.exitCode !== 0) throw requestError;
  const remaining = await until(() => remainingProcessTree(hostPython, ownedProcesses), ids => ids.length === 0, 'owned native processes to exit', 15_000);
  assert.deepEqual(remaining, []);
  ownedProcesses = [];
  record('native quit', child.exitCode);
}
async function plotRows() {
  return until(() => page.locator('.js-plotly-plot').first().evaluate(graph => ({
    x: graph.data?.[0]?.x, y: graph.data?.[0]?.y,
    xTitle: graph.layout?.xaxis?.title?.text, yTitle: graph.layout?.yaxis?.title?.text,
  })).catch(() => null), value => value?.x?.length === 500, 'native plot 500 rows');
}
async function importConvertSave() {
  await navigate();
  await page.getByRole('tab', { name: 'Specialized interpretation' }).click();
  await page.getByText(/xte: xte pca science-event fits/i).waitFor();
  await nativeMacosPicker(child.pid, source, () => button('Choose FITS file to interpret').click());
  await page.getByLabel('Mission override (if missing)', { exact: true }).fill('nicer');
  const refused = await responseAfter('/api/utilities/mission-io/interpret', () => button('Interpret selected FITS').click(), false);
  assert.match(refused.message, /Stingray [\d.]+ has no specialized event interpretation for mission 'nicer'/i);
  await page.getByText(/no specialized event interpretation for mission 'nicer'/i).waitFor();
  assert.equal(await sha(source), expectedSha);
  record('native read-only refusal', refused.message);
  await page.screenshot({ path: join(output, 'interpretation.png') });

  await nativeMacosPicker(child.pid, source, () => menu(['File', 'Open Data File...']));
  await page.getByLabel('Event list name for ' + basename(source), { exact: true }).fill('nicer_native');
  await button('Load Event List').click();
  await page.getByText('nicer_native', { exact: true }).first().waitFor({ timeout: 180_000 });
  await navigate();
  await page.getByRole('tab', { name: 'Identify', exact: true }).click();
  await choose('EventList to identify', /^nicer_native \(88,403 events\)/);
  const identified = await responseAfter('/api/utilities/mission-io/identify', () => button('Identify mission').click());
  assert.equal(identified.data.mission.value, 'NICER');
  assert.equal(identified.data.instrument.value, 'XTI');
  assert.equal(identified.data.timing_metadata.mjdref.decimal, '56658.000777592592592593');
  record('native NICER identity', { mission: 'NICER', instrument: 'XTI', mjdref: identified.data.timing_metadata.mjdref.decimal });
  await page.getByRole('tab', { name: 'Approximate conversion' }).click();
  await page.getByRole('radio', { name: 'Loaded EventList' }).click();
  await choose('EventList with PI channels', /^nicer_native \(88,403 events\)/);
  await page.getByRole('checkbox', { name: /Save converted data/ }).check();
  await page.getByLabel('Save as EventList name', { exact: true }).fill('nicer_native_rough');
  const converted = await responseAfter('/api/utilities/mission-io/convert-pi', () => button('Run approximate conversion').click());
  assert.equal(converted.data.count, 88_403);
  assert.equal(converted.data.preview_count, 500);
  assert.deepEqual(converted.data.rows.slice(0, 3).map(row => row.pi), [72, 101, 265]);
  assert.deepEqual(converted.data.rows.slice(0, 3).map(row => row.energy_kev), [.72, 1.01, 2.65]);
  assert.equal(converted.data.energy_unit, 'keV');
  await page.getByText('Saved as nicer_native_rough', { exact: true }).waitFor();
  const plot = await plotRows();
  assert.deepEqual(plot.x, converted.data.rows.map(row => row.pi));
  assert.deepEqual(plot.y, converted.data.rows.map(row => row.energy_kev));
  assert.equal(plot.xTitle, 'PI channel');
  assert.equal(plot.yTitle, 'Approximate energy (keV)');
  record('native approximate conversion', { count: 88403, preview: 500, dataset: converted.data.saved_dataset_id, unit: 'keV' });
  await page.screenshot({ path: join(output, 'conversion.png') });
  await responseAfter('/api/projects/save', () => nativeMacosPicker(child.pid, project, () => menu(['File', 'Save As...']), true));
  record('native project saved', { sha256: await sha(project), sourceSha: await sha(source) });
  return plot;
}
async function reopen(savedPlot) {
  const before = await sha(project);
  await responseAfter('/api/projects/open', () => nativeMacosPicker(child.pid, project, () => menu(['File', 'Open Project...'])));
  record('native project opened', { sha256: before });
  await navigate();
  await page.getByRole('tab', { name: 'Identify', exact: true }).click();
  await page.getByText('Saved result. Run again to refresh for current inputs.', { exact: true }).waitFor();
  await page.getByText(/mjdref: 56658\.000777592592592593/i).waitFor();
  await page.getByRole('tab', { name: 'Approximate conversion' }).click();
  await page.getByText('Saved as nicer_native_rough', { exact: true }).waitFor();
  await page.getByText('Saved result. Run again to refresh for current inputs.', { exact: true }).waitFor();
  const plot = await plotRows();
  if (savedPlot) assert.deepEqual(plot, savedPlot);
  assert.deepEqual(plot.x.slice(0, 3), [72, 101, 265]);
  assert.deepEqual(plot.y.slice(0, 3), [.72, 1.01, 2.65]);
  assert.equal(await sha(project), before);
  record('historical results reopened', { sha256: before, preview: plot.x.length, unit: plot.yTitle });
  await page.screenshot({ path: join(output, 'reopened.png') });
}

try {
  assert.equal(await sha(source), expectedSha);
  let originalPlot;
  if (!values.project) {
    await launch('import-profile');
    originalPlot = await importConvertSave();
    await quit();
  }
  await launch('reopen-profile');
  await reopen(originalPlot);
  await quit();
  assert.equal(await sha(source), expectedSha);
  await writeFile(join(output, 'evidence.json'), JSON.stringify(observations, null, 2));
} catch (error) {
  await page?.screenshot({ path: join(output, 'failure.png') }).catch(() => {});
  throw error;
} finally {
  rememberProcesses();
  if (child && child.exitCode === null) {
    await Promise.race([app?.close().catch(() => {}), pause(5_000)]);
  }
  const remaining = remainingProcessTree(hostPython, ownedProcesses, true);
  await new Promise(resolve => server.httpServer.close(resolve));
  assert.deepEqual(remaining, [], 'isolated native test descendants');
}
