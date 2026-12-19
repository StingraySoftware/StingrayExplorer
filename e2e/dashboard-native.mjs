/** Offline native dashboard acceptance through actual Electron, native choosers and backend. */
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { spawn, execFileSync } from 'node:child_process';
import { once } from 'node:events';
import { mkdir, readFile, writeFile } from 'node:fs/promises';
import { createRequire } from 'node:module';
import { basename, dirname, join, resolve } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { parseArgs } from 'node:util';
import { nativeMacosPicker } from './native-macos-picker.mjs';
import { captureProcessTree, remainingProcessTree } from './native-process-lifetime.mjs';
import { checkDashboardFigure, compareSeries, inspectCombined } from './dashboard.mjs';

const { values } = parseArgs({ options: {
  root: { type: 'string' }, 'tools-dir': { type: 'string' }, inputs: { type: 'string' }, output: { type: 'string' },
  'resume-evidence': { type: 'string' },
} });
const linux = process.platform === 'linux';
assert.ok((linux || process.platform === 'darwin') && values.inputs && values.output, 'Pass measured inputs and unused evidence directory');
const root = values.root ? resolve(values.root) : resolve(dirname(fileURLToPath(import.meta.url)), '..');
const output = resolve(values.output);
const inputs = resolve(values.inputs);
await mkdir(output, { mode: 0o700 });
const reference = JSON.parse(await readFile(join(inputs, 'reference.json'), 'utf8'));
const digest = async path => createHash('sha256').update(await readFile(path)).digest('hex');
const requireProject = createRequire(join(root, 'package.json'));
const requireTools = values['tools-dir'] ? createRequire(join(resolve(values['tools-dir']), 'package.json')) : requireProject;
const { _electron: electron } = requireTools('playwright');
const { preview } = await import(pathToFileURL(requireProject.resolve('vite')).href);
const server = await preview({ configFile: false, root, envDir: false, build: { outDir: join(root, 'dist') },
  preview: { host: 'localhost', port: 5173, strictPort: true }, logLevel: 'warn' });
const python = join(root, '.pixi/envs/default/bin/python');
const pick = join(dirname(fileURLToPath(import.meta.url)), 'native-linux-workspace-picker.py');
const config = reference.config;
const evidence = values['resume-evidence'] ? JSON.parse(await readFile(values['resume-evidence'], 'utf8'))
  : { input: reference.observations, stingray: reference.stingray, config, steps: [], images: {}, ranges: {} };
let app, page, child;
let processes = [];
let errors = [];
const pause = ms => new Promise(resolve => setTimeout(resolve, ms));
function remember() { if (child?.exitCode === null) processes = captureProcessTree(python, child.pid, processes); }
async function record(message, data = undefined) {
  console.log(message, data === undefined ? '' : JSON.stringify(data));
  evidence.steps.push({ message, data });
  await writeFile(join(output, 'evidence.json'), JSON.stringify(evidence, null, 2));
}
async function poll(operation, predicate, description, timeout = 60_000) {
  const deadline = Date.now()+timeout;
  do {
    const value = await operation();
    if (predicate(value)) return value;
    await pause(200);
  } while (Date.now() < deadline);
  throw Error('Timed out waiting for '+description);
}
const button = name => page.getByRole('button', { name, exact: true });
const field = name => page.getByLabel(name, { exact: true });
async function navigate(path, heading) {
  await page.evaluate(path => { location.hash = path; }, path);
  await page.getByRole('heading', { name: heading, exact: true }).waitFor();
}
async function menu(labels) {
  await app.evaluate(({ Menu }, names) => {
    let items = Menu.getApplicationMenu()?.items ?? [];
    let item;
    for (const label of names) {
      item = items.find(entry => entry.label.replaceAll('&', '') === label);
      if (!item) throw Error('Missing native menu '+label);
      items = item.submenu?.items ?? [];
    }
    if (!item.enabled) throw Error('Disabled native menu');
    item.click();
  }, labels);
}
async function selectNative(action, path, save = false) {
  if (!linux) return nativeMacosPicker(child.pid, path, action, save);
  const picker = spawn('/usr/bin/python3', [pick, 'select', path], { stdio: 'inherit' });
  await Promise.all([action(), once(picker, 'exit').then(([code]) => assert.equal(code, 0, 'Actual GTK picker failed'))]);
}
async function responseAfter(endpoint, action) {
  const [response] = await Promise.all([page.waitForResponse(item => new URL(item.url()).pathname === endpoint && item.request().method() === 'POST', { timeout: 120_000 }), action()]);
  assert.equal(response.status(), 200);
  const payload = await response.json();
  assert.equal(payload.success, true, payload.message);
  return payload.data;
}
async function launch(profile) {
  app = await electron.launch({ executablePath: requireProject('electron'), cwd: root,
    args: [root, `--user-data-dir=${join(output, profile)}`, ...(linux ? ['--ozone-platform=x11'] : [])],
    chromiumSandbox: true, timeout: 120_000 });
  child = app.process(); remember();
  page = await app.firstWindow(); errors = [];
  page.on('pageerror', err => errors.push(String(err)));
  page.setDefaultTimeout(60_000);
  await page.waitForURL(url => url.origin === 'http://localhost:5173');
  const ready = await poll(() => page.evaluate(() => window.electronAPI.getBackendStatus()), status => status.phase === 'ready', 'actual native backend', 120_000);
  assert.equal(await app.evaluate(({ app }) => app.commandLine.hasSwitch('no-sandbox')), false);
  remember();
  await record('actual Electron and authenticated backend ready', { generation: ready.generation });
}
async function quit() {
  remember();
  const request = page.evaluate(() => window.electronAPI.quitApplication()).catch(() => undefined);
  await poll(async () => {
    if (child.exitCode !== null) return true;
    if (await button('Discard changes and continue').isVisible().catch(() => false)) {
      await button('Discard changes and continue').click().catch(error => { if (child.exitCode === null && !page.isClosed()) throw error; });
    }
    return child.exitCode !== null;
  }, Boolean, 'actual native clean exit', 60_000);
  await request;
  assert.equal(child.exitCode, 0);
  assert.deepEqual(errors, []);
  assert.deepEqual(await poll(() => remainingProcessTree(python, processes), value => value.length === 0, 'owned native processes', 15_000), []);
  processes = [];
  await record('native quit', 0);
}

async function importObservations() {
  for (const [name, observation] of Object.entries(reference.observations)) {
    const path = join(inputs, observation.file);
    assert.equal(await digest(path), observation.selected_sha256);
    await navigate('/data-ingestion', 'Data Ingestion');
    await selectNative(() => button('Browse Files').click(), path);
    await field('Event list name for '+basename(path)).fill(name);
    await button('Load Event List').click();
    await page.getByText(name, { exact: true }).first().waitFor({ timeout: 120_000 });
    await record('native imported measured observation', { name, photons: observation.n_events, sha256: observation.selected_sha256 });
  }
}
function verifyReport(report) {
  assert.equal(report.failures, 0);
  assert.deepEqual(report.config, config);
  assert.deepEqual(report.observations.map(row => row.name), Object.keys(reference.observations));
  assert.equal(new Set(report.observations.map(row => row.dataset_id)).size, 2);
  for (const row of report.observations) {
    const expected = reference.panels[row.name];
    const source = reference.observations[row.name];
    assert.deepEqual(Object.keys(row.panels), config.panels);
    for (const [key, panel] of Object.entries(row.panels)) {
      assert.ok(panel.data, panel.error);
      const data = panel.data;
      const [input] = data.inputs;
      assert.equal(input.dataset_id, row.dataset_id);
      assert.equal(input.name, row.name);
      assert.equal(input.n_events, source.n_events);
      assert.deepEqual(input.gti.map(pair => pair.map(Number)), source.gti);
      assert.equal(input.timing.timesys, source.timesys);
      assert.equal(input.timing.timeref, source.timeref);
      assert.ok(Math.abs(Number(input.timing.mjdref)-Number(source.mjdref)) <= 1e-10);
      assert.equal(input.instrument_time_resolution, source.time_resolution);
      assert.equal(data.dt, config.analysis.dt);
      if (key === 'lightcurve') {
        assert.deepEqual(data.time, expected[key].time);
        assert.deepEqual(data.counts, expected[key].counts);
      } else {
        assert.deepEqual(data.freq, expected[key].freq);
        compareSeries(data.power, expected[key].power);
        assert.deepEqual(data.metadata.units, { freq: 'Hz', power: '' });
        if (key === 'averaged_power') assert.equal(data.n_segments, expected[key].n_segments);
      }
    }
  }
}
async function verifyIndividualPlots(report) {
  const region = page.getByRole('region', { name: 'Dashboard report' });
  await region.waitFor({ timeout: 120_000 });
  assert.equal(await region.getByRole('heading', { level: 4 }).count(), 6);
  const individual = region.locator('.js-plotly-plot');
  await individual.nth(5).waitFor();
  for (const [i, row] of report.observations.entries()) {
    await region.getByText('Dataset ID: '+row.dataset_id, { exact: true }).waitFor();
    for (const [j, key] of config.panels.entries()) {
      const data = row.panels[key].data;
      await region.getByText('Result ID: '+data.result_id, { exact: true }).waitFor();
      const trace = await individual.nth(i*3+j).evaluate(graph => ({ x: graph.data[0].x, y: graph.data[0].y,
        xaxis: graph.layout.xaxis.title.text, yaxis: graph.layout.yaxis.title.text }));
      assert.deepEqual(trace.x, key === 'lightcurve' ? data.time : data.freq);
      assert.deepEqual(trace.y, key === 'lightcurve' ? data.counts : data.power);
      assert.equal(trace.xaxis, key === 'lightcurve' ? 'Time (s)' : 'Frequency (Hz)');
      assert.equal(trace.yaxis, key === 'lightcurve' ? 'Counts per bin' : 'Power (leahy)');
    }
  }
}
async function saveConfiguration() {
  const destination = join(output, 'dashboard.json');
  await responseAfter('/api/dashboard/save', () => selectNative(() => button('Save configuration').click(), destination, true));
  assert.deepEqual(JSON.parse(await readFile(destination, 'utf8')), config);
  await field('Time bin dt (s)').fill('0.25');
  await field('Power spectrum').uncheck();
  await responseAfter('/api/dashboard/open', () => selectNative(() => button('Open configuration').click(), destination));
  await page.getByText('Configuration loaded. Observation choices kept.', { exact: true }).waitFor();
  assert.equal(await field('Time bin dt (s)').inputValue(), '0.125');
  assert.ok(await field('Power spectrum').isChecked());
  for (const name of Object.keys(reference.observations)) assert.ok(await field(name).isChecked());
  await record('native reusable configuration save and load', await digest(destination));
}
async function calculate() {
  await importObservations();
  await navigate('/quicklook/dashboard', 'QuickLook dashboard');
  for (const name of Object.keys(reference.observations)) await field(name).check();
  await field('Segment size (s)').fill('8');
  await saveConfiguration();
  const started = await responseAfter('/api/dashboard/run', () => button('Run dashboard').click());
  assert.ok(started.job_id);
  await page.getByRole('region', { name: 'Dashboard report' }).waitFor({ timeout: 120_000 });
  // The pending form draft must not change the report or exported analysis choices.
  await field('Time bin dt (s)').fill('0.375');
  const reportPath = join(output, 'dashboard-report.json');
  await responseAfter('/api/dashboard/save', () => selectNative(() => button('Export report').click(), reportPath, true));
  const report = JSON.parse(await readFile(reportPath, 'utf8'));
  evidence.report = { path: reportPath, sha256: await digest(reportPath), id: report.result_id };
  verifyReport(report);
  await verifyIndividualPlots(report);
  await record('six native report arrays, source identities, clocks and axes verified against measured references', evidence.report);
  const replay = join(output, 'replay.py');
  await responseAfter('/api/dashboard/replay', () => selectNative(() => button('Export Python replay').click(), replay, true));
  evidence.replay = { path: replay, sha256: await digest(replay) };
  await record('native replay script exported', evidence.replay);
  for (const row of report.observations) {
    const figure = await checkDashboardFigure({ page, electronApp: app, output, poll }, row, reference.panels[row.name]);
    evidence.ranges[row.name] = figure.range;
    evidence.images[row.name] = figure.downloads;
    await page.screenshot({ path: join(output, row.name.toLowerCase()+'-native-screen.png') });
    await record('native zoom and keyboard/mouse SVG/PNG downloads verified', row.name);
  }
  const project = join(output, 'dashboard.srproj');
  await responseAfter('/api/projects/save', () => selectNative(() => menu(['File','Save As...']), project, true));
  evidence.project = { path: project, sha256: await digest(project) };
  await record('native project saved', evidence.project);
  const result = execFileSync(python, ['-I', '-B', replay, join(root, 'python-backend'), project], { cwd: output, encoding: 'utf8', timeout: 120_000 });
  assert.match(result, /Reproduced 6 panels\. Originally unavailable: 0/);
  await record('externally replayed all six saved panels using the exported script', result.trim());
  return report;
}
async function reopen(report) {
  assert.equal(await digest(evidence.project.path), evidence.project.sha256);
  await responseAfter('/api/projects/open', () => selectNative(() => menu(['File','Open Project...']), evidence.project.path));
  await page.getByRole('heading', { name: 'QuickLook dashboard', exact: true }).waitFor();
  await page.getByText('This report is from an earlier backend session.', { exact: true }).waitFor();
  assert.equal(await field('Time bin dt (s)').inputValue(), '0.375');
  for (const row of report.observations) {
    assert.ok(await field('Combine panels for '+row.name).isChecked());
    const plot = await inspectCombined(page, row, reference.panels[row.name]);
    const actual = await plot.evaluate(graph => graph.layout.xaxis3.range);
    compareSeries(actual, evidence.ranges[row.name]);
    for (const panel of Object.values(row.panels)) await page.getByText('Result ID: '+panel.data.result_id, { exact: true }).waitFor();
  }
  assert.equal(await digest(evidence.project.path), evidence.project.sha256);
  await page.screenshot({ path: join(output, 'historical-reopened.png') });
  await record('native fresh-profile reopen preserves historical report, unsent draft and zooms without recomputation', evidence.project.sha256);
}

try {
  let report;
  if (values['resume-evidence']) {
    assert.equal(await digest(evidence.report.path), evidence.report.sha256);
    report = JSON.parse(await readFile(evidence.report.path, 'utf8'));
    verifyReport(report);
    assert.ok(evidence.project && evidence.replay && Object.keys(evidence.ranges).length === 2);
  } else {
    await launch('calculate');
    report = await calculate();
    await quit();
  }
  await launch('reopened');
  let unexpectedRuns = 0;
  page.on('request', request => { if (new URL(request.url()).pathname === '/api/dashboard/run') unexpectedRuns++; });
  await reopen(report);
  assert.equal(unexpectedRuns, 0);
  await quit();
  for (const observation of Object.values(reference.observations)) assert.equal(await digest(join(inputs, observation.file)), observation.selected_sha256);
  await record('verified dashboard native qualification complete');
} catch (error) {
  await page?.screenshot({ path: join(output, 'failure.png') }).catch(() => undefined);
  throw error;
} finally {
  remember();
  if (child?.exitCode === null) await Promise.race([app?.close().catch(() => undefined), pause(5_000)]);
  const remaining = remainingProcessTree(python, processes, true);
  await new Promise(resolve => server.httpServer.close(resolve));
  assert.deepEqual(remaining, [], 'isolated native process cleanup');
}
