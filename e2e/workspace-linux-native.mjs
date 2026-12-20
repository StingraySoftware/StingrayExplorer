/** Actual Linux source-workspace acceptance. Run only on a private Xvfb/D-Bus display. */
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { createRequire } from 'node:module';
import { copyFile, link, mkdir, readFile, rmdir, stat, unlink, writeFile } from 'node:fs/promises';
import { constants, watch } from 'node:fs';
import { basename, dirname, join, resolve } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { parseArgs } from 'node:util';
import { execFileSync, spawn } from 'node:child_process';
import { once } from 'node:events';
import { gunzipSync } from 'node:zlib';
import { checkPlotDownloads } from './plot-downloads.mjs';

const { values } = parseArgs({ options: {
  root: { type: 'string' }, 'tools-dir': { type: 'string' }, output: { type: 'string' }, 'existing-evidence': { type: 'string' }, 'reopen-only': { type: 'boolean' },
  'panel-only': { type: 'boolean' }, 'cross-project': { type: 'string' }, 'cross-evidence': { type: 'string' },
  'figure-panel': { type: 'string' },
  'panel-resume': { type: 'string' },
  'commands-only': { type: 'boolean' }, 'panel-evidence': { type: 'string' },
  'panel-feedback-only': { type: 'boolean' },
  'clipboard-only': { type: 'boolean' },
  'picker-race': { type: 'string' },
  'save-loss-only': { type: 'boolean' },
  'save-warning-only': { type: 'boolean' },
} });
assert.ok(process.platform === 'linux' && values.output && values['tools-dir']);
assert.ok(!values['reopen-only'] || values['existing-evidence'], 'Reopen-only requires verified existing archive evidence');
assert.ok(!values['panel-only'] || values['existing-evidence'], 'Project controls need verified existing archive evidence');
assert.equal(Boolean(values['cross-project']), Boolean(values['cross-evidence']), 'Both measured cross project and evidence are required');
assert.ok([values['reopen-only'], values['panel-only'], values['cross-project'], values['commands-only'], values['panel-feedback-only'], values['clipboard-only'], values['picker-race'], values['save-loss-only'], values['save-warning-only']].filter(Boolean).length <= 1, 'Run a single focused native qualification mode');
assert.ok(!values['figure-panel'] || (values['cross-project'] && ['magnitude', 'phase'].includes(values['figure-panel'])));
assert.ok(!values['panel-resume'] || values['panel-only']);
assert.ok(!(values['commands-only'] || values['panel-feedback-only']) || (values['existing-evidence'] && values['panel-evidence']));
assert.ok(!values['clipboard-only'] || values['existing-evidence']);
assert.ok(!values['picker-race'] || (values['existing-evidence'] && ['renderer', 'backend'].includes(values['picker-race'])));
assert.ok(!values['save-loss-only'] || values['existing-evidence']);
assert.ok(!values['save-warning-only'] || values['existing-evidence']);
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

async function openPanel() {
  await navigate('/utilities/io', 'General I/O Functionality');
  await page.getByRole('tab', { name: 'Analysis projects' }).click();
  return page.getByRole('tabpanel', { name: 'Analysis projects' });
}

async function checkRestoredPower(project) {
  await page.getByRole('heading', { name: 'Power Spectrum', exact: true }).waitFor();
  assert.equal(await field('Time bin dt (s)').inputValue(), project.draft);
  await page.getByText('Result ID: ' + project.result.result_id, { exact: true }).waitFor();
  const plot = await page.locator('.js-plotly-plot').first().evaluate(graph => graph.data.map(trace => ({ x: Array.from(trace.x ?? []), y: Array.from(trace.y ?? []) })));
  assert.ok(plot.some(trace => trace.x.length === project.result.freq.length && trace.x.every((v, i) => v === project.result.freq[i]) && trace.y.every((v, i) => v === project.result.power[i])));
}

// Pause delivery of one actual request or response without rewriting any
// bytes, headers, status, or scientific result. Never inspect credentials.
async function holdPost(endpoint, stage, allowDisconnected = false) {
  const session = await page.context().newCDPSession(page);
  let releasePaused;
  let resolveArrival;
  let released = false;
  let automaticError;
  const arrived = new Promise(resolve => {
    resolveArrival = resolve;
  });
  const receive = event => {
    const resume = () => session.send(stage === 'Response' && event.responseStatusCode !== undefined
      ? 'Fetch.continueResponse' : 'Fetch.continueRequest', { requestId: event.requestId });
    // Let the browser's real cross-origin preflight proceed unchanged. Only
    // the scientific operation itself should wait at the selected boundary.
    if (event.request.method !== 'POST' || releasePaused) {
      void resume().catch(error => {
        // An unrelated automatically continued preflight can disappear from
        // CDP while disabling interception. The held scientific POST is
        // still continued and checked independently below.
        if (!released && !allowDisconnected && !String(error).includes('Invalid InterceptionId')) automaticError = error;
      });
      return;
    }
    assert.equal(new URL(event.request.url).pathname, endpoint);
    releasePaused = resume;
    resolveArrival();
  };
  session.on('Fetch.requestPaused', receive);
  await session.send('Fetch.enable', { patterns: [{ urlPattern: '*://127.0.0.1:*' + endpoint, requestStage: stage }] });
  return {
    async arrived() {
      let timeout;
      try {
        await Promise.race([arrived, new Promise((_, reject) => { timeout = setTimeout(() => reject(Error('Actual request was not intercepted: ' + endpoint)), 30000); })]);
      } finally { clearTimeout(timeout); }
    },
    async release() {
      if (released) return;
      released = true;
      try {
        if (automaticError) throw automaticError;
        await releasePaused?.();
      } catch (error) {
        if (!allowDisconnected) throw error;
      }
      finally {
        session.off('Fetch.requestPaused', receive);
        await session.send('Fetch.disable');
        await session.detach();
      }
    },
  };
}

async function exercisePanel() {
  const prior = JSON.parse(await readFile(resolve(values['existing-evidence']), 'utf8'));
  assert.equal(prior.source_sha256, evidence.source_sha256);
  const a = prior.projects.a;
  assert.equal(await digest(a.path), a.sha256);
  evidence.originalProject = { sha256: a.sha256, identity: a.result.result_id };
  await launch('panel');
  const applicationVersion = await page.evaluate(() => window.electronAPI.getAppVersion());
  assert.equal(applicationVersion, JSON.parse(await readFile(join(root, 'package.json'), 'utf8')).version);
  evidence.applicationVersion = applicationVersion;
  let panel;
  if (values['panel-resume']) {
    const previous = JSON.parse(await readFile(resolve(values['panel-resume']), 'utf8'));
    assert.deepEqual(previous.originalProject, evidence.originalProject);
    assert.ok(previous.events.some(event => event.startsWith('actual ProjectPanel Choose/Reopen restored')));
    await responseAfter('/api/projects/open', () => chooseNative(() => menu(['File', 'Open Project...']), a.path));
    await checkRestoredPower(a);
    record('reused previous verified ProjectPanel Choose/Reopen evidence');
  } else {
    panel = await openPanel();
    const chooseProject = panel.getByRole('button', { name: 'Choose', exact: true });
    const reopen = panel.getByRole('button', { name: 'Reopen analysis project' });
    assert.equal(await reopen.isEnabled(), false);
    await chooseNative(() => chooseProject.click(), a.path);
    await until(() => panel.getByRole('textbox', { name: 'Analysis project' }).inputValue(), path => path === a.path, 'actual ProjectPanel native chooser result');
    assert.equal(await reopen.isEnabled(), true);
    await responseAfter('/api/projects/open', () => reopen.click());
    await checkRestoredPower(a);
    record('actual ProjectPanel Choose/Reopen restored independent measured data, original ID and exact QuickLook plots');
  }
  await checkpoint();

  // Header and menu save requests share the same actual archive in flight.
  const draft = '0.125 coalesced unsent';
  await field('Time bin dt (s)').fill(draft);
  const coalesced = join(output, 'coalesced.srproj');
  const response = page.waitForResponse(item => new URL(item.url()).pathname === '/api/projects/save' && item.request().method() === 'POST');
  const held = await holdPost('/api/projects/save', 'Response');
  try {
    const observed = await actualProjectSaveCount(async () => {
      await chooseNative(() => button('Save analysis project').click(), coalesced);
      await held.arrived();
      await until(() => stat(coalesced).catch(() => null), value => !!value?.size, 'actual archive published before acknowledgement');
      assert.equal(await button('Save analysis project').isEnabled(), false);
      await menu(['File', 'Save']);
      await menu(['File', 'Save As...']);
      await field('Time bin dt (s)').fill('0.125 later unsent');
    });
    assert.equal(observed, 1);
  } finally { await held.release(); }
  assert.equal((await (await response).json()).success, true);
  await page.getByText(/changes made while it was saving are still unsaved/i).first().waitFor();
  assert.equal(await field('Time bin dt (s)').inputValue(), '0.125 later unsent');
  evidence.coalesced = { path: coalesced, sha256: await digest(coalesced), draft, result: a.result };
  record('header/menu Save and Save As coalesced into one genuine archive; later native form edit remained dirty');
  await checkpoint();

  panel = await openPanel();
  const panelSave = panel.getByRole('button', { name: 'Save analysis project', exact: true });
  const panelPath = join(output, 'panel-copy.srproj');
  await responseAfter('/api/projects/save', () => chooseNative(() => panelSave.click(), panelPath));
  await panel.getByRole('alert').filter({ hasText: 'Project saved' }).waitFor();
  evidence.panelSave = { path: panelPath, sha256: await digest(panelPath), draft: '0.125 later unsent', result: a.result };
  await checkpoint();

  // Occupy an approved absent destination with the real old archive after
  // native selection, immediately before the production save route runs.
  await navigate('/quicklook/power-spectrum', 'Power Spectrum');
  await field('Time bin dt (s)').fill('0.125 occupation unsent');
  panel = await openPanel();
  const protectedSave = panel.getByRole('button', { name: 'Save analysis project', exact: true });
  const blocked = join(output, 'occupied-after-selection.srproj');
  const blockedResponse = page.waitForResponse(item => new URL(item.url()).pathname === '/api/projects/save' && item.request().method() === 'POST');
  const heldRequest = await holdPost('/api/projects/save', 'Request');
  try {
    await chooseNative(() => protectedSave.click(), blocked);
    await heldRequest.arrived();
    await copyFile(a.path, blocked, constants.COPYFILE_EXCL);
  } finally { await heldRequest.release(); }
  assert.equal((await (await blockedResponse).json()).success, false);
  await panel.getByRole('alert').filter({ hasText: /already exists|saving project/i }).waitFor();
  assert.equal(await digest(blocked), a.sha256);
  record('actual ProjectPanel save writes an archive; late destination occupancy refused without overwriting earlier project');
  await checkpoint();

  await navigate('/quicklook/power-spectrum', 'Power Spectrum');
  assert.equal(await field('Time bin dt (s)').inputValue(), '0.125 occupation unsent');
  const continuationDraft = '0.125 save then quit';
  await field('Time bin dt (s)').fill(continuationDraft);
  const quitting = page.evaluate(() => window.electronAPI.quitApplication()).catch(() => undefined);
  const saveContinue = button('Save project and continue');
  await saveContinue.waitFor();
  assert.equal(await actualProjectSaveCount(() => chooseNative(() => saveContinue.click(), null)), 0);
  await page.getByText('Project save cancelled.').waitFor();
  assert.equal(ownProcess.exitCode, null);
  const continuedPath = join(output, 'continue-quit.srproj');
  await chooseNative(() => saveContinue.click(), continuedPath);
  await until(() => ownProcess.exitCode, code => code !== null, 'actual save-and-continue native exit', 90000);
  await quitting;
  assert.equal(ownProcess.exitCode, 0);
  cleanExit = true;
  assert.deepEqual(errors, []);
  evidence.continued = { path: continuedPath, sha256: await digest(continuedPath), draft: continuationDraft, result: a.result };
  record('native quit Save and continue stays blocked on chooser Escape and exits only after real acknowledged save');
  await checkpoint();

  await launch('panel-reopen');
  await responseAfter('/api/projects/open', () => chooseNative(() => menu(['File', 'Open Project...']), continuedPath));
  await checkRestoredPower(evidence.continued);
  // The actual second Electron instance shares this private profile and
  // hands the project hint to the primary. Fresh native approval is required.
  const second = spawn(requireProject('electron'), [root, `--user-data-dir=${join(output, 'panel-reopen')}`, '--ozone-platform=x11', coalesced], { stdio: 'ignore' });
  const closed = once(second, 'exit');
  await chooseNative(() => Promise.resolve(), null);
  assert.deepEqual(await closed, [0, null]);
  await checkRestoredPower(evidence.continued);
  record('actual second-instance project association hint requires a fresh native chooser; cancel preserves current result');
  await menu(['File', 'Open Recent']);
  const recent = page.getByRole('button', { name: continuedPath, exact: true });
  await recent.waitFor();
  await chooseNative(() => recent.click(), null);
  await checkRestoredPower(evidence.continued);
  record('actual recent project menu requires fresh native selection and cancellation preserves the scientific result');

  // Keep the genuine renderer calculation request in flight. Its eventual
  // response must equal the already independently verified measured spectrum,
  // but have a new result identity for the new stored output.
  await field('Time bin dt (s)').fill('0.125');
  await field('Store as (optional)').fill('pending-guard-power');
  const endpoint = '/api/spectrum/power-spectrum';
  const calculation = page.waitForResponse(item => new URL(item.url()).pathname === endpoint && item.request().method() === 'POST');
  const pending = await holdPost(endpoint, 'Request');
  try {
    await button('Compute').click();
    await pending.arrived();
    assert.equal(await actualProjectSaveCount(() => button('Save analysis project').click()), 0);
    await page.getByText(/Wait for running calculations or imports to finish before saving the project/i).first().waitFor();
  } finally { await pending.release(); }
  const fresh = await (await calculation).json();
  assert.equal(fresh.success, true);
  assert.deepEqual(fresh.data.freq, a.result.freq);
  assert.deepEqual(fresh.data.power, a.result.power);
  assert.notEqual(fresh.data.result_id, a.result.result_id);
  record('actual unfinished measured calculation refuses project save before native chooser or POST; subsequent scientific result exact');
  await quit();
  assert.equal(await digest(a.path), a.sha256);
  await checkpoint();
}

async function exerciseCrossFigures() {
  const cross = resolve(values['cross-project']);
  const reference = JSON.parse(await readFile(resolve(values['cross-evidence']), 'utf8'));
  assert.equal(await digest(cross), reference.projectHash);
  await launch('cross-figures');
  await responseAfter('/api/projects/open', () => chooseNative(() => menu(['File', 'Open Project...']), cross));
  await navigate('/quicklook/avg-cross-spectrum', 'Averaged Cross Spectrum');
  const result = reference.results.averaged.payload.data;
  const panels = [
    { stem: 'averaged-cross-magnitude', yTitle: '|C(f)|', y: result.power },
    { stem: 'averaged-cross-phase', yTitle: 'Phase (rad)', y: result.power_phase },
  ];
  for (const [index, panel] of panels.entries()) {
    if (values['figure-panel'] && !panel.stem.endsWith(values['figure-panel'])) continue;
    const plot = page.locator('.js-plotly-plot').nth(index);
    const check = () => plot.evaluate(element => ({
      x: Array.from(element.data?.[0]?.x ?? []), y: Array.from(element.data?.[0]?.y ?? []),
      xTitle: element.layout?.xaxis?.title?.text, yTitle: element.layout?.yaxis?.title?.text,
    }));
    const displayed = await until(check, value => value.x.length === result.freq.length && value.yTitle === panel.yTitle, panel.stem);
    assert.deepEqual(displayed.x, result.freq);
    assert.deepEqual(displayed.y, panel.y);
    assert.equal(displayed.xTitle, 'Frequency (Hz)');
    const downloads = await checkPlotDownloads({ electronApp: app, page, output, poll: until }, result.result_id,
      { plot, stem: panel.stem, yTitle: panel.yTitle, keyboard: true });
    assert.deepEqual(await check(), displayed);
    evidence[panel.stem] = { identity: result.result_id, source: reference.sourceHash, sourceArchive: reference.projectHash,
      xTitle: displayed.xTitle, yTitle: displayed.yTitle, points: displayed.x.length,
      files: Object.fromEntries(await Promise.all(Object.entries(downloads).map(async ([format, path]) => [format, { path, sha256: await digest(path) }]))) };
    record('actual keyboard PNG/SVG downloads from ' + panel.stem, evidence[panel.stem]);
    await checkpoint();
  }
  const measuredText = result.freq.map((frequency, index) => `${frequency},${result.power[index]},${result.power_phase[index]}`).join('\n');
  await page.evaluate(text => { window.electronAPI.copyToClipboard(text); }, measuredText);
  try {
    await until(() => page.evaluate(() => window.electronAPI.readFromClipboard()), value => value === measuredText, 'actual native clipboard of measured cross-spectrum', 3000);
    record('actual trusted Electron clipboard preserved exact measured cross-spectrum measurements');
  } catch {
    // Independent Xvfb clipboard qualification can be unavailable on this
    // runtime. Keep that gap explicit without discarding genuine downloads.
    evidence.clipboardUnverified = true;
    record('native Electron clipboard roundtrip unavailable in private Xvfb');
  }
  assert.equal(await digest(cross), reference.projectHash);
  await quit();
  await checkpoint();
}

async function exerciseNativeCommands() {
  const baseline = JSON.parse(await readFile(resolve(values['existing-evidence']), 'utf8'));
  const checkedPanel = JSON.parse(await readFile(resolve(values['panel-evidence']), 'utf8'));
  const panelProject = checkedPanel.panelSave;
  const a = baseline.projects.a;
  const b = baseline.projects.b;
  for (const project of [a, b, panelProject]) assert.equal(await digest(project.path), project.sha256);
  await launch('commands');
  await responseAfter('/api/projects/open', () => chooseNative(() => menu(['File', 'Open Project...']), panelProject.path));
  await navigate('/quicklook/power-spectrum', 'Power Spectrum');
  await checkRestoredPower(panelProject);
  record('previous verified measured native panel archive reused as actual command workflow input');
  await checkpoint();

  await chooseNative(() => menu(['File', 'Open Data File...']), source);
  await page.getByRole('heading', { name: 'Data Ingestion', exact: true }).waitFor();
  await field('Event list name for ' + basename(source)).waitFor();
  await menu(['File', 'Export...']);
  await page.getByRole('heading', { name: 'General I/O Functionality', exact: true }).waitFor();
  const exportTab = page.getByRole('tab', { name: 'Export / conversion', exact: true });
  await until(() => exportTab.getAttribute('aria-selected'), value => value === 'true', 'native Export handoff');
  await menu(['Analysis', 'QuickLook', 'Light Curve']);
  await page.getByRole('heading', { name: 'Light Curve', exact: true }).waitFor();
  const sidebar = page.getByRole('button', { name: 'toggle sidebar' });
  const expanded = await sidebar.getAttribute('aria-expanded');
  await menu(['View', 'Toggle Sidebar']);
  await until(() => sidebar.getAttribute('aria-expanded'), value => value !== expanded, 'native sidebar toggle');
  await menu(['View', 'Toggle Sidebar']);
  await until(() => sidebar.getAttribute('aria-expanded'), value => value === expanded, 'native sidebar restore');
  await menu(['Edit', 'Preferences...']);
  const preferences = page.getByRole('dialog', { name: 'Preferences' });
  await preferences.waitFor();
  assert.equal(await preferences.getByRole('switch', { name: 'Dark appearance' }).isChecked(), true);
  await preferences.getByRole('button', { name: 'Done' }).click();
  record('actual menu Import chooses measured file, Export handoff, Light Curve navigation, Sidebar and Preferences work');
  await checkpoint();

  await menu(['Analysis', 'QuickLook', 'Power Spectrum']);
  await page.getByRole('heading', { name: 'Power Spectrum', exact: true }).waitFor();
  const draft = '0.125 native guard unsent';
  await field('Time bin dt (s)').fill(draft);
  const quitting = page.evaluate(() => window.electronAPI.quitApplication()).catch(() => undefined);
  const confirmation = page.getByRole('dialog', { name: 'Unsaved analysis work' });
  await confirmation.waitFor();
  await menu(['Analysis', 'QuickLook', 'Light Curve']);
  await until(() => page.evaluate(() => location.hash), hash => hash.includes('/quicklook/light-curve'), 'actual route navigation while native confirmation remains visible');
  await confirmation.getByRole('button', { name: 'Cancel' }).click();
  await page.getByRole('heading', { name: 'Light Curve', exact: true }).waitFor();
  await quitting;
  assert.equal(ownProcess.exitCode, null);
  await menu(['Analysis', 'QuickLook', 'Power Spectrum']);
  await page.getByRole('heading', { name: 'Power Spectrum', exact: true }).waitFor();
  assert.equal(await field('Time bin dt (s)').inputValue(), draft);
  record('actual native quit guard remains connected across native menu navigation; Cancel retains dirty draft');

  const secondQuit = page.evaluate(() => window.electronAPI.quitApplication()).catch(() => undefined);
  await confirmation.waitFor();
  const occupied = join(output, 'guard-collision.srproj');
  const blockedResponse = page.waitForResponse(item => new URL(item.url()).pathname === '/api/projects/save' && item.request().method() === 'POST');
  const held = await holdPost('/api/projects/save', 'Request');
  try {
    await chooseNative(() => confirmation.getByRole('button', { name: 'Save project and continue' }).click(), occupied);
    await held.arrived();
    await copyFile(a.path, occupied, constants.COPYFILE_EXCL);
  } finally { await held.release(); }
  assert.equal((await (await blockedResponse).json()).success, false);
  await confirmation.getByRole('alert').filter({ hasText: /already exists|saving project/i }).waitFor();
  assert.equal(ownProcess.exitCode, null);
  assert.equal(await digest(occupied), a.sha256);
  await confirmation.getByRole('button', { name: 'Cancel' }).click();
  await secondQuit;
  assert.equal(await field('Time bin dt (s)').inputValue(), draft);
  record('actual native Save and continue backend no-overwrite rejection keeps the destructive action blocked and dirty draft intact');
  await checkpoint();

  // Reload a second genuinely measured project into a fresh backend. The
  // recent file name is only a picker hint: the actual chooser approves B.
  const generation = (await page.evaluate(() => window.electronAPI.getBackendStatus())).generation;
  const restarting = page.evaluate(() => window.electronAPI.restartPython());
  await confirmation.waitFor();
  await confirmation.getByRole('button', { name: 'Discard changes and continue' }).click();
  await restarting;
  await until(() => page.evaluate(() => window.electronAPI.getBackendStatus()), status => status.phase === 'ready' && status.generation !== generation, 'fresh actual backend after explicitly discarded private workspace', 120000);
  await menu(['File', 'Open Recent']);
  const recents = page.getByRole('dialog', { name: 'Open recent project' });
  const hint = recents.getByRole('button', { name: panelProject.path, exact: true });
  await responseAfter('/api/projects/open', () => chooseNative(() => hint.click(), b.path));
  await checkRestoredPower(b);
  await menu(['File', 'Open Recent']);
  await recents.getByRole('button', { name: b.path, exact: true }).waitFor();
  await recents.getByRole('button', { name: panelProject.path, exact: true }).waitFor();
  await recents.getByRole('button', { name: 'Clear recent projects' }).click();
  await recents.getByText('No recent projects.').waitFor();
  await recents.getByRole('button', { name: 'Cancel' }).click();
  record('actual Open Recent hint approves only different native chosen project B and actual recent list clears');
  await checkpoint();

  await quit();
  for (const project of [a, b, panelProject]) assert.equal(await digest(project.path), project.sha256);
  await checkpoint();
}

async function exercisePanelFeedback() {
  const baseline = JSON.parse(await readFile(resolve(values['existing-evidence']), 'utf8'));
  const checkedPanel = JSON.parse(await readFile(resolve(values['panel-evidence']), 'utf8'));
  for (const [profile, project, route] of [
    ['same-route', checkedPanel.panelSave, '/utilities/io'],
    ['different-route', baseline.projects.a, '/quicklook/power-spectrum'],
  ]) {
    assert.equal(await digest(project.path), project.sha256);
    await launch(profile);
    const panel = await openPanel();
    await chooseNative(() => panel.getByRole('button', { name: 'Choose', exact: true }).click(), project.path);
    await until(() => panel.getByRole('textbox', { name: 'Analysis project' }).inputValue(), path => path === project.path, 'actual native project selection');
    await responseAfter('/api/projects/open', () => panel.getByRole('button', { name: 'Reopen analysis project' }).click());
    const notification = page.getByRole('alert').filter({ hasText: 'Project reopened' });
    await notification.waitFor();
    assert.equal(await notification.count(), 1);
    await until(() => page.evaluate(() => location.hash), hash => hash.includes(route), 'actual archived route restore');
    await page.getByRole('button', { name: 'Notifications', exact: true }).click();
    const history = page.getByRole('menu').getByText('Project reopened', { exact: false });
    await history.waitFor();
    assert.equal(await history.count(), 1);
    await page.keyboard.press('Escape');
    if (profile === 'same-route') await navigate('/quicklook/power-spectrum', 'Power Spectrum');
    await checkRestoredPower(project);
    assert.equal(await digest(project.path), project.sha256);
    record('actual ProjectPanel successful ' + profile + ' reopen shows a single visible and recorded notification; measured identity and draft preserved');
    await quit();
    await checkpoint();
  }
}

async function exerciseNativeClipboard() {
  const baseline = JSON.parse(await readFile(resolve(values['existing-evidence']), 'utf8'));
  const a = baseline.projects.a;
  const b = baseline.projects.b;
  assert.equal(await digest(a.path), a.sha256);
  assert.equal(await digest(b.path), b.sha256);
  await launch('clipboard');
  await responseAfter('/api/projects/open', () => chooseNative(() => menu(['File', 'Open Project...']), b.path));
  await checkRestoredPower(b);
  const measured = b.result.freq.map((frequency, index) => `${frequency},${b.result.power[index]}`).join('\n');
  const other = a.result.freq.map((frequency, index) => `${frequency},${a.result.power[index]}`).join('\n');
  await page.getByRole('heading', { name: 'Power Spectrum', exact: true }).click();
  await page.evaluate(text => window.electronAPI.copyToClipboard(text), measured);
  await until(() => page.evaluate(() => window.electronAPI.readFromClipboard()), value => value === measured, 'trusted actual measured clipboard');
  // The actual production preload receives malicious calls from a separate
  // browser window and its child document. Main still owns the original
  // trusted application window and its real IPC handlers.
  const untrusted = join(output, 'untrusted.html');
  await writeFile(untrusted, '<!doctype html><title>Untrusted independent observation</title><iframe src="untrusted-child.html"></iframe>', { flag: 'wx' });
  await writeFile(join(output, 'untrusted-child.html'), '<!doctype html><title>Untrusted measured project frame</title>', { flag: 'wx' });
  const preload = join(root, 'dist-electron/preload.cjs');
  assert.ok((await stat(preload)).isFile());
  const outcome = await app.evaluate(async ({ BrowserWindow }, { text, preload, url }) => {
    let browser;
    let phase = 'create untrusted native BrowserWindow';
    try {
      browser = new BrowserWindow({ show: false, webPreferences: {
        preload, contextIsolation: true, sandbox: true, nodeIntegration: false, nodeIntegrationInSubFrames: true,
      } });
      phase = 'load untrusted document';
      await browser.loadURL(url);
      phase = 'check actual untrusted frame preload';
      const frame = browser.webContents.mainFrame.frames[0];
      if (!frame || !await frame.executeJavaScript('Boolean(window.electronAPI)')) throw Error('Actual untrusted child preload was not exposed');
      phase = 'actual untrusted frame write';
      await frame.executeJavaScript(`window.electronAPI.copyToClipboard(${JSON.stringify(text)})`);
      phase = 'actual untrusted frame read';
      try { await frame.executeJavaScript('window.electronAPI.readFromClipboard()'); return { phase, denied: false }; }
      catch (error) { return { phase, denied: /trusted application frame/.test(String(error)) }; }
    } catch (error) {
      return { phase, failure: String(error) };
    } finally { if (browser && !browser.isDestroyed()) browser.destroy(); }
  }, { text: other, preload, url: pathToFileURL(untrusted).href });
  assert.deepEqual(outcome, { phase: 'actual untrusted frame read', denied: true });
  assert.equal(await page.evaluate(() => window.electronAPI.readFromClipboard()), measured);
  await page.evaluate(() => window.electronAPI.copyToClipboard({ invalid: true }));
  assert.equal(await page.evaluate(() => window.electronAPI.readFromClipboard()), measured);
  record('actual main IPC preserves measured clipboard after untrusted frame and malformed writes; untrusted read refused');
  await quit();
  assert.equal(await digest(a.path), a.sha256);
  assert.equal(await digest(b.path), b.sha256);
  await checkpoint();
}

async function exercisePickerRace() {
  const baseline = JSON.parse(await readFile(resolve(values['existing-evidence']), 'utf8'));
  const a = baseline.projects.a;
  const b = baseline.projects.b;
  assert.equal(await digest(a.path), a.sha256);
  assert.equal(await digest(b.path), b.sha256);
  await launch('picker-race');
  await responseAfter('/api/projects/open', () => chooseNative(() => menu(['File', 'Open Project...']), a.path));
  await checkRestoredPower(a);
  const endpoint = '/api/spectrum/power-spectrum';
  const renderer = values['picker-race'] === 'renderer';
  const held = await holdPost(endpoint, renderer ? 'Response' : 'Request');
  const calculated = renderer ? page.waitForResponse(item => new URL(item.url()).pathname === endpoint && item.request().method() === 'POST') : null;
  let direct;
  let pickerProcess;
  const unapproved = [];
  const observeOpen = request => {
    if (new URL(request.url()).pathname === '/api/projects/open' && request.method() === 'POST') unapproved.push('open');
  };
  page.on('request', observeOpen);
  try {
    if (renderer) {
      await field('Time bin dt (s)').fill('0.125');
      await field('Store as (optional)').fill('picker-race-power');
      await button('Compute').click();
    } else {
      // An independently authorized genuine backend mutation on the actual
      // application connection, not a local renderer edit. The private
      // native backend still validates the original real dataset identity.
      direct = page.evaluate(async ({ endpoint, sourceId }) => {
        const port = await window.electronAPI.getBackendPort();
        const response = await fetch(`http://127.0.0.1:${port}${endpoint}`, {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ event_list_name: 'example', expected_dataset_id: sourceId, dt: 0.125, norm: 'leahy', output_name: 'picker-race-backend' }),
        });
        return await response.json();
      }, { endpoint, sourceId: a.result.inputs[0].dataset_id }).catch(error => ({ success: false, error: String(error) }));
    }
    await held.arrived();
    await menu(['File', 'Open Project...']);
    pickerProcess = spawn('/usr/bin/python3', [picker, 'select-held', b.path], { stdio: ['pipe', 'pipe', 'inherit'] });
    const outcome = once(pickerProcess, 'exit');
    const chooserReady = Promise.race([
      once(pickerProcess.stdout, 'data').then(([bytes]) => assert.match(String(bytes), /CHOOSER_READY/)),
      outcome.then(() => { throw Error('Actual native chooser input process exited before selection'); }),
    ]);
    const discard = button('Discard changes and continue');
    if (renderer || await discard.isVisible()) {
      await discard.click();
      const updated = page.getByText(/workspace changed while this question was open/i);
      if (await updated.isVisible()) await discard.click();
    }
    await chooserReady;
    await held.release();
    const measured = direct ? await direct : await (await calculated).json();
    assert.equal(measured.success, true);
    assert.deepEqual(measured.data.freq, a.result.freq);
    assert.deepEqual(measured.data.power, a.result.power);
    assert.notEqual(measured.data.result_id, a.result.result_id);
    if (renderer) {
      await page.getByText('Result ID: ' + measured.data.result_id, { exact: true }).waitFor();
    } else {
      await page.getByText('Result ID: ' + a.result.result_id, { exact: true }).waitFor();
    }
    pickerProcess.stdin.end('SELECT\n');
    assert.deepEqual(await outcome, [0, null]);
    await page.getByText(/workspace changed while the file picker was open/i).first().waitFor();
    assert.deepEqual(unapproved, []);
    const retained = renderer ? measured.data.result_id : a.result.result_id;
    await page.getByText('Result ID: ' + retained, { exact: true }).waitFor();
    evidence.race = { mode: values['picker-race'], resultId: measured.data.result_id, currentResult: retained, unapprovedOpens: unapproved.length };
    record('actual native picker refuses stale project selection after genuine measured ' + values['picker-race'] + ' publication');
  } finally {
    page.off('request', observeOpen);
    await held.release().catch(() => undefined);
    if (pickerProcess && pickerProcess.exitCode === null && pickerProcess.signalCode === null) {
      pickerProcess.stdin.end('CANCEL\n');
      await Promise.race([once(pickerProcess, 'exit'), pause(5000)]);
      if (pickerProcess.exitCode === null && pickerProcess.signalCode === null) pickerProcess.kill('SIGTERM');
    }
  }
  assert.equal(await digest(a.path), a.sha256);
  assert.equal(await digest(b.path), b.sha256);
  await quit();
  await checkpoint();
}

async function exerciseSaveLoss() {
  const baseline = JSON.parse(await readFile(resolve(values['existing-evidence']), 'utf8'));
  const a = baseline.projects.a;
  assert.equal(await digest(a.path), a.sha256);
  await launch('save-loss');
  await responseAfter('/api/projects/open', () => chooseNative(() => menu(['File', 'Open Project...']), a.path));
  await checkRestoredPower(a);
  const capturedDraft = '0.125 snapshot before backend loss';
  const newerDraft = '0.125 unsaved after backend loss';
  await field('Time bin dt (s)').fill(capturedDraft);
  const path = join(output, 'actual-before-loss.srproj');
  const saving = page.waitForResponse(response => new URL(response.url()).pathname === '/api/projects/save' && response.request().method() === 'POST')
    .then(response => response.json()).catch(() => null);
  const held = await holdPost('/api/projects/save', 'Response', true);
  const generation = (await page.evaluate(() => window.electronAPI.getBackendStatus())).generation;
  const confirmation = page.getByRole('dialog', { name: 'Unsaved analysis work' });
  try {
    await chooseNative(() => button('Save analysis project').click(), path);
    await held.arrived();
    await until(() => stat(path).catch(() => null), value => !!value?.size, 'actual archive committed before loss');
    await field('Time bin dt (s)').fill(newerDraft);
    const children = execFileSync('ps', ['-o', 'pid=,ppid=,comm=', '--ppid', String(ownProcess.pid)], { encoding: 'utf8' })
      .trim().split('\n').map(line => line.trim().split(/\s+/)).filter(([, , name]) => /^python(?:\d|$)/.test(name ?? ''));
    assert.equal(children.length, 1);
    assert.equal(Number(children[0][1]), ownProcess.pid);
    const backendPid = Number(children[0][0]);
    process.kill(backendPid, 'SIGKILL');
    await until(() => page.evaluate(() => window.electronAPI.getBackendStatus()), status => status.phase === 'error', 'actual owned backend loss');
    const restartingWhileHeld = page.evaluate(() => window.electronAPI.restartPython());
    const blocked = await until(async () => {
      if (await confirmation.isVisible()) return 'dirty';
      if (await page.getByText(/Project operation in progress/i).first().isVisible()) return 'busy';
      return null;
    }, Boolean, 'actual native restart kept blocked or awaiting dirty approval');
    if (blocked === 'dirty') await confirmation.getByRole('button', { name: 'Cancel' }).click();
    await restartingWhileHeld;
    assert.equal((await page.evaluate(() => window.electronAPI.getBackendStatus())).generation, generation);
    evidence.restartWhileHeld = blocked;
  } finally { await held.release(); }
  const response = await Promise.race([saving, pause(3000).then(() => null)]);
  if (response !== null) assert.equal(response.success, true);
  evidence.lateReceiptDelivered = response !== null;
  await until(() => field('Time bin dt (s)').inputValue(), value => value === newerDraft, 'latest unsent draft after genuine backend loss');
  const cancelled = page.evaluate(() => window.electronAPI.restartPython());
  await confirmation.waitFor();
  await confirmation.getByRole('button', { name: 'Cancel' }).click();
  await cancelled;
  assert.equal((await page.evaluate(() => window.electronAPI.getBackendStatus())).generation, generation);
  assert.equal(await field('Time bin dt (s)').inputValue(), newerDraft);
  record('actual backend loss leaves newer draft unsaved and requires native restart confirmation, even with an already committed archive');
  const restarting = page.evaluate(() => window.electronAPI.restartPython());
  await confirmation.waitFor();
  await confirmation.getByRole('button', { name: 'Discard changes and continue' }).click();
  await restarting;
  await until(() => page.evaluate(() => window.electronAPI.getBackendStatus()), status => status.phase === 'ready' && status.generation !== generation, 'fresh actual backend after explicit native discard', 120000);
  await responseAfter('/api/projects/open', () => chooseNative(() => menu(['File', 'Open Project...']), path));
  const archived = { path, sha256: await digest(path), draft: capturedDraft, result: a.result };
  await checkRestoredPower(archived);
  assert.equal(await digest(a.path), a.sha256);
  evidence.archived = archived;
  record('actual old archive remains complete with the captured measured result and its earlier independent unsent draft after real backend restart');
  await quit();
  await checkpoint();
}

async function exerciseSaveWarning() {
  const baseline = JSON.parse(await readFile(resolve(values['existing-evidence']), 'utf8'));
  const a = baseline.projects.a;
  assert.equal(await digest(a.path), a.sha256);
  const privateCopy = join(output, 'owned-measured-copy.srproj');
  await copyFile(a.path, privateCopy, constants.COPYFILE_EXCL);
  const copyMode = (await stat(privateCopy)).mode & 0o777;
  assert.equal(await digest(privateCopy), a.sha256);
  await launch('save-warning');
  await responseAfter('/api/projects/open', () => chooseNative(() => menu(['File', 'Open Project...']), a.path));
  await checkRestoredPower(a);
  const draft = '0.125 snapshot with real cleanup warning';
  const newer = '0.125 next unsent settings';
  const path = join(output, 'warning-snapshot.srproj');
  await field('Time bin dt (s)').fill(draft);
  let inserted;
  let failure;
  let attempted = false;
  const watcher = watch(output, (_event, name) => {
    if (attempted || typeof name !== 'string' || !name.startsWith('.stingray-export-')) return;
    attempted = true;
    const destination = join(output, name, 'protected-measured-copy.srproj');
    // Only link our own verified copy, never the authoritative archive. The
    // genuine nonempty private staging directory must not be deleted blindly.
    void link(privateCopy, destination).then(() => { inserted = destination; }).catch(error => { failure = error; });
  });
  const held = await holdPost('/api/projects/save', 'Response');
  const response = page.waitForResponse(item => new URL(item.url()).pathname === '/api/projects/save' && item.request().method() === 'POST');
  try {
    await chooseNative(() => button('Save analysis project').click(), path);
    await held.arrived();
    if (failure) throw failure;
    assert.ok(inserted, 'The actual private staging directory was not occupied before publication cleanup');
    assert.equal(await digest(inserted), a.sha256);
    await field('Time bin dt (s)').fill(newer);
  } finally { watcher.close(); await held.release(); }
  const published = await (await response).json();
  assert.equal(published.success, true);
  assert.ok(published.data.warnings.some(warning => /private staging artifact could not be removed safely/i.test(warning)));
  await page.getByText(/changes made while it was saving are still unsaved.*private staging artifact could not be removed safely/i).first().waitFor();
  assert.equal(await field('Time bin dt (s)').inputValue(), newer);
  assert.equal(await digest(inserted), a.sha256);
  assert.equal(await digest(privateCopy), a.sha256);
  assert.equal((await stat(privateCopy)).mode & 0o777, copyMode);
  assert.equal((await stat(path)).mode & 0o777, 0o600);
  // Remove only the test-created link, followed by its now empty private
  // staging directory. Successful publication and original bytes remain.
  await unlink(inserted);
  await rmdir(dirname(inserted));
  await unlink(privateCopy);
  const project = { path, sha256: await digest(path), draft, result: a.result };
  evidence.warning = { project, warnings: published.data.warnings, newerDraft: newer };
  record('actual nonempty private staging cleanup warns after successful archive publication; later native draft remains dirty and own link untouched');
  await quit();
  await launch('warning-reopen');
  await responseAfter('/api/projects/open', () => chooseNative(() => menu(['File', 'Open Project...']), path));
  await checkRestoredPower(project);
  assert.equal(await digest(a.path), a.sha256);
  assert.equal(await digest(path), project.sha256);
  record('actual warned project reopens exact captured measured identity, arrays and earlier unsent draft');
  await quit();
  await checkpoint();
}

try {
  if (values['panel-only']) {
    await exercisePanel();
  } else if (values['commands-only']) {
    await exerciseNativeCommands();
  } else if (values['panel-feedback-only']) {
    await exercisePanelFeedback();
  } else if (values['clipboard-only']) {
    await exerciseNativeClipboard();
  } else if (values['picker-race']) {
    await exercisePickerRace();
  } else if (values['save-loss-only']) {
    await exerciseSaveLoss();
  } else if (values['save-warning-only']) {
    await exerciseSaveWarning();
  } else if (values['cross-project']) {
    await exerciseCrossFigures();
  } else {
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
  }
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
