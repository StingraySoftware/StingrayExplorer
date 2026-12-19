/** Actual Linux source-workspace acceptance. Run only on a private Xvfb/D-Bus display. */
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { createRequire } from 'node:module';
import { mkdir, readFile, stat, writeFile } from 'node:fs/promises';
import { basename, dirname, join, resolve } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { parseArgs } from 'node:util';
import { spawn } from 'node:child_process';
import { once } from 'node:events';
import { gunzipSync } from 'node:zlib';

const { values } = parseArgs({ options: {
  root: { type: 'string' }, 'tools-dir': { type: 'string' }, output: { type: 'string' }, 'existing-evidence': { type: 'string' }, 'reopen-only': { type: 'boolean' },
} });
assert.ok(process.platform === 'linux' && values.output && values['tools-dir']);
assert.ok(!values['reopen-only'] || values['existing-evidence'], 'Reopen-only requires verified existing archive evidence');
const root = values.root ? resolve(values.root) : resolve(dirname(fileURLToPath(import.meta.url)), '..');
const output = resolve(values.output);
await mkdir(output);
const requireProject = createRequire(join(root, 'package.json'));
const requireTools = createRequire(join(resolve(values['tools-dir']), 'package.json'));
const { _electron: electron } = requireTools('playwright');
const { preview } = await import(pathToFileURL(requireProject.resolve('vite')).href);
const server = await preview({ configFile: false, root, envDir: false, build: { outDir: join(root, 'dist') }, preview: { host: 'localhost', port: 5173, strictPort: true }, logLevel: 'warn' });
const original = join(root, 'files/data/xte_gx_test.evt.gz');
const source = join(output, 'm82.evt');
const picker = join(dirname(fileURLToPath(import.meta.url)), 'native-linux-workspace-picker.py');
const digest = async path => createHash('sha256').update(await readFile(path)).digest('hex');
assert.equal(await digest(original), '34fe9cbfe71bf89b5bec24e93adc113557c3a09349e90f51476beb8a24bfbf6d');
// The uncompressed FITS product is the same archived telemetry, not a
// generated fixture. It is selectable by all existing OGIP picker filters.
await writeFile(source, gunzipSync(await readFile(original)), { flag: 'wx' });
const evidence = { source_sha256: await digest(original), decoded_sha256: await digest(source), projects: {}, events: [] };
const pause = ms => new Promise(resolve => setTimeout(resolve, ms));
let app, page;
let ownProcess;
let cleanExit;
let errors;

async function until(operation, predicate, description, timeout = 30000) {
  const deadline = Date.now() + timeout;
  do {
    const value = await operation();
    if (predicate(value)) return value;
    await pause(150);
  } while (Date.now() < deadline);
  throw Error('Timed out waiting for ' + description);
}
function record(label, data) {
  evidence.events.push(label);
  console.log(label, data ?? '');
}
async function checkpoint() { await writeFile(join(output, 'evidence.json'), JSON.stringify(evidence, null, 2)); }
async function launch(profile) {
  app = await electron.launch({
    executablePath: requireProject('electron'), cwd: root,
    args: [root, `--user-data-dir=${join(output, profile)}`, '--ozone-platform=x11'],
    chromiumSandbox: true, timeout: 120000,
  });
  ownProcess = app.process();
  cleanExit = false;
  errors = [];
  page = await app.firstWindow();
  page.on('pageerror', err => errors.push(String(err)));
  page.setDefaultTimeout(45000);
  await page.waitForFunction(async () => (await window.electronAPI.getBackendStatus()).phase === 'ready', { timeout: 120000 });
  assert.equal(await app.evaluate(({ app }) => app.commandLine.hasSwitch('no-sandbox')), false);
}
const button = name => page.getByRole('button', { name, exact: true });
const field = name => page.getByRole('textbox', { name, exact: true });
async function navigate(path, heading) {
  await page.evaluate(path => { location.hash = path; }, path);
  await page.getByRole('heading', { name: heading, exact: true }).waitFor();
}
async function choose(label, option) {
  await page.getByRole('combobox', { name: label, exact: true }).click();
  await page.getByRole('option', { name: option }).click();
}
async function menu(labels) {
  await app.evaluate(({ Menu }, names) => {
    let items = Menu.getApplicationMenu()?.items ?? [];
    let item;
    for (const label of names) {
      item = items.find(entry => entry.label.replaceAll('&', '') === label);
      if (!item) throw new Error('Missing native menu ' + label);
      items = item.submenu?.items ?? [];
    }
    if (!item.enabled) throw new Error('Disabled native menu');
    item.click();
  }, labels);
}
async function chooseNative(action, path) {
  const args = [picker, path ? 'select' : 'cancel', ...(path ? [path] : [])];
  const input = spawn('/usr/bin/python3', args, { stdio: 'inherit' });
  await Promise.all([action(), once(input, 'exit').then(([code]) => assert.equal(code, 0))]);
}
async function responseAfter(endpoint, action) {
  const [response] = await Promise.all([
    page.waitForResponse(item => new URL(item.url()).pathname === endpoint && item.request().method() === 'POST', { timeout: 120000 }),
    action(),
  ]);
  assert.equal(response.status(), 200);
  const payload = await response.json();
  assert.equal(payload.success, true, payload.message);
  return payload.data;
}
async function power(dt, outputName) {
  await choose('Event list', /^example/);
  await field('Time bin dt (s)').fill(dt);
  await choose('Normalization', 'leahy');
  await field('Store as (optional)').fill(outputName);
  const response = await responseAfter('/api/spectrum/power-spectrum', () => button('Compute').click());
  await page.getByText('Result ID: ' + response.result_id, { exact: true }).waitFor();
  assert.equal(response.freq.length, dt === '0.125' ? 395 : 197);
  return response;
}
async function save(key, response, draft, action) {
  await field('Time bin dt (s)').fill(draft);
  const path = join(output, `project-${key}.srproj`);
  await responseAfter('/api/projects/save', () => chooseNative(action, path));
  await until(() => stat(path).catch(() => null), value => !!value?.size, 'actual native saved project');
  await until(() => button('Save analysis project').isEnabled(), Boolean, 'save acknowledgement');
  evidence.projects[key] = { path, sha256: await digest(path), draft, result: response };
  record('native save ' + key, evidence.projects[key].sha256);
  await checkpoint();
}
async function quit() {
  const requested = page.evaluate(() => window.electronAPI.quitApplication()).catch(() => undefined);
  await until(async () => {
    if (ownProcess.exitCode !== null) return true;
    const discard = button('Discard changes and continue');
    if (await discard.isVisible().catch(() => false) && await discard.isEnabled().catch(() => false)) {
      await discard.click({ timeout: 5000 }).catch(error => { if (ownProcess.exitCode === null && !page.isClosed()) throw error; });
    }
    return ownProcess.exitCode !== null;
  }, Boolean, 'actual clean native exit', 60000);
  await requested;
  assert.equal(ownProcess.exitCode, 0);
  cleanExit = true;
  assert.deepEqual(errors, []);
}
async function actualProjectSaveCount(action) {
  let requests = 0;
  const track = request => { if (new URL(request.url()).pathname === '/api/projects/save') requests++; };
  page.on('request', track);
  try { await action(); await pause(250); }
  finally { page.off('request', track); }
  return requests;
}
try {
  let a;
  if (values['existing-evidence']) {
    const prior = JSON.parse(await readFile(resolve(values['existing-evidence']), 'utf8'));
    assert.equal(prior.source_sha256, evidence.source_sha256);
    assert.equal(prior.decoded_sha256, evidence.decoded_sha256);
    evidence.projects = prior.projects;
    evidence.events = [...prior.events];
    for (const project of Object.values(evidence.projects)) assert.equal(await digest(project.path), project.sha256);
    a = evidence.projects.a.result;
    if (!values['reopen-only']) {
      await launch('cancel');
      await responseAfter('/api/projects/open', () => chooseNative(() => menu(['File', 'Open Project...']), evidence.projects.b.path));
    await page.getByRole('heading', { name: 'Power Spectrum', exact: true }).waitFor();
    assert.equal(await field('Time bin dt (s)').inputValue(), evidence.projects.b.draft);
    await page.getByText('Result ID: ' + evidence.projects.b.result.result_id, { exact: true }).waitFor();
      record('verified project B reused without recalculation');
    }
  } else {
    await launch('calculate');
    await navigate('/data-ingestion', 'Data Ingestion');
    await chooseNative(() => button('Browse Files').click(), source);
    await field('Event list name for ' + basename(source)).fill('example');
    await button('Load Event List').click();
    await page.getByText('example', { exact: true }).first().waitFor({ timeout: 120000 });
    await navigate('/quicklook/power-spectrum', 'Power Spectrum');
    a = await power('0.125', 'measured_a');
    await save('a', a, '0.125 unfinished', () => button('Save analysis project').click());
    await field('Time bin dt (s)').fill('0.25 unsent');
    assert.equal(await actualProjectSaveCount(() => chooseNative(() => menu(['File', 'Save']), null)), 0);
    await until(() => button('Save analysis project').isEnabled(), Boolean, 'cancelled native save');
    assert.equal(await field('Time bin dt (s)').inputValue(), '0.25 unsent');
    record('native Save picker cancellation retained the unsent draft');
    const b = await power('0.25', 'measured_b');
    assert.notEqual(a.result_id, b.result_id);
    await save('b', b, '0.25 unfinished', () => menu(['File', 'Save As...']));
  }
  await checkpoint();
  if (!values['reopen-only']) {
    await field('Time bin dt (s)').fill('latest unsent draft');
    await menu(['File', 'Open Project...']);
    await button('Cancel').click();
    assert.equal(await field('Time bin dt (s)').inputValue(), 'latest unsent draft');
    await menu(['File', 'Open Project...']);
    await chooseNative(() => button('Discard changes and continue').click(), null);
    assert.equal(await field('Time bin dt (s)').inputValue(), 'latest unsent draft');
    // Even after the user's discard choice, cancel in the real native picker
    // must leave the unsaved guard active for the next operation.
    await menu(['File', 'Open Project...']);
    await button('Cancel').click();
    record('native open confirmation and picker cancellation preserve unsent draft and current scientific result');
    await checkpoint();
    assert.equal(await digest(evidence.projects.a.path), evidence.projects.a.sha256);
    assert.equal(await digest(evidence.projects.b.path), evidence.projects.b.sha256);
    await quit();
  }

  await launch('reopen');
  await responseAfter('/api/projects/open', () => chooseNative(() => menu(['File', 'Open Project...']), evidence.projects.a.path));
  await page.getByRole('heading', { name: 'Power Spectrum', exact: true }).waitFor();
  assert.equal(await field('Time bin dt (s)').inputValue(), evidence.projects.a.draft);
  await page.getByText('Result ID: ' + a.result_id, { exact: true }).waitFor();
  const plot = await page.locator('.js-plotly-plot').first().evaluate(graph => graph.data.map(trace => ({ x: Array.from(trace.x ?? []), y: Array.from(trace.y ?? []) })));
  assert.ok(plot.some(trace => trace.x.length === a.freq.length && trace.x.every((v, i) => v === a.freq[i]) && trace.y.every((v, i) => v === a.power[i])));
  record('fresh-profile native project A reopen restores original identity, numerical plot and independent unsent draft');
  await checkpoint();
  assert.equal(await digest(original), evidence.source_sha256);
  assert.equal(await digest(source), evidence.decoded_sha256);
  await quit();
  record(values['reopen-only'] ? 'native clean quit after fresh A reopen' : 'native clean quit for both profiles');
  await checkpoint();
} finally {
  if (app && !cleanExit) {
    await page?.screenshot({ path: join(output, 'failure.png') }).catch(() => undefined);
    // Only the isolated test app is closed, with bounded cleanup if its
    // renderer is unavailable. The scientific source and saved files remain.
    await Promise.race([app.close().catch(() => undefined), pause(5000)]);
    if (ownProcess?.exitCode === null) ownProcess.kill('SIGTERM');
    if (ownProcess?.exitCode === null) await Promise.race([once(ownProcess, 'exit'), pause(5000)]);
    if (ownProcess?.exitCode === null) ownProcess.kill('SIGKILL');
  }
  await new Promise(resolve => server.httpServer.close(resolve));
}
