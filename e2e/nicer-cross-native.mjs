/** Actual macOS or private Linux Xvfb NICER cross-spectrum, lag and coherence acceptance. */
import assert from 'node:assert/strict';
import { execFile, execFileSync, spawn } from 'node:child_process';
import { createHash } from 'node:crypto';
import { once } from 'node:events';
import { mkdir, readFile, stat, writeFile } from 'node:fs/promises';
import { createRequire } from 'node:module';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { parseArgs } from 'node:util';
import { promisify } from 'node:util';
import { nativeMacosPicker } from './native-macos-picker.mjs';

const { values } = parseArgs({ options: {
  root: { type: 'string' }, 'tools-dir': { type: 'string' }, output: { type: 'string' },
  project: { type: 'string' }, 'project-sha256': { type: 'string' },
  'resume-project': { type: 'string' }, 'resume-evidence': { type: 'string' },
  'reopen-only': { type: 'boolean' },
} });
const linux = process.platform === 'linux';
assert.ok(linux || process.platform === 'darwin', 'Native picker requires macOS or Linux');
assert.ok(values.output && values.project && /^[a-f0-9]{64}$/.test(values['project-sha256']),
  'Pass an unused output directory and the checksummed native NICER input project');
const root = values.root ? resolve(values.root) : resolve(dirname(fileURLToPath(import.meta.url)), '..');
const source = resolve(values.project);
const output = resolve(values.output);
const project = join(output, 'nicer-cross-native.srproj');
const sourceHash = values['project-sha256'];
const sha = async path => createHash('sha256').update(await readFile(path)).digest('hex');
assert.equal(await sha(source), sourceHash);
assert.equal(Boolean(values['resume-project']), Boolean(values['resume-evidence']),
  'Timing-storage continuation requires the saved cross project and its recorded evidence');
const resume = values['resume-project'] ? resolve(values['resume-project']) : null;
const prior = resume ? JSON.parse(await readFile(resolve(values['resume-evidence']), 'utf8')) : null;
assert.ok(!values['reopen-only'] || prior, 'Reopen-only requires a saved and checksummed native result project');
if (prior) {
  assert.equal(prior.sourceHash, sourceHash);
  assert.equal(await sha(resume), prior.projectHash);
}
await mkdir(output);
const requireProject = createRequire(join(root, 'package.json'));
const requireTools = values['tools-dir'] ? createRequire(join(resolve(values['tools-dir']), 'package.json')) : requireProject;
const { _electron: electron } = requireTools('playwright');
const { preview } = await import(pathToFileURL(requireProject.resolve('vite')).href);
const server = await preview({ configFile: false, root, envDir: false, build: { outDir: join(root, 'dist') },
  preview: { host: 'localhost', port: 5173, strictPort: true }, logLevel: 'warn' });
const pause = ms => new Promise(resolve => setTimeout(resolve, ms));
const execute = promisify(execFile);
const hostPython = join(root, '.pixi/envs/default/bin/python');
const results = {};
const records = [];
const bands = [[20, 100], [100, 1500]];
let app, page, child;
let owned = [];

function record(label, value) { records.push({ label, value }); console.log(label, JSON.stringify(value)); }
async function until(operation, predicate, description, timeout = 60_000) {
  const deadline = Date.now() + timeout;
  do {
    const value = await operation();
    if (predicate(value)) return value;
    await pause(250);
  } while (Date.now() < deadline);
  throw Error('Timed out waiting for ' + description);
}
const button = name => page.getByRole('button', { name, exact: true });
const field = name => page.getByLabel(name, { exact: true });
async function menu(label, shortcut) {
  if (linux) {
    await app.evaluate(({ Menu }, name) => {
      const file = Menu.getApplicationMenu()?.items.find(item => item.label.replaceAll('&', '') === 'File');
      const item = file?.submenu?.items.find(entry => entry.label.replaceAll('&', '') === name);
      if (!item?.enabled) throw Error('Missing or disabled native File menu item: ' + name);
      item.click();
    }, label);
    record(label, 'File menu');
    return;
  }
  const script = `on run argv
set targetPid to item 1 of argv as integer
set labelName to item 2 of argv
set accelerator to item 3 of argv
tell application "System Events"
  set p to first application process whose unix id is targetPid
  set frontmost of p to true
  repeat 40 times
    if frontmost of p then exit repeat
    delay 0.125
  end repeat
  if not (frontmost of p) then error "Isolated Electron process is not in the foreground"
  repeat with w in (get windows of p)
    if (subrole of w as text) is in {"AXDialog", "AXSystemDialog"} then error "An isolated native dialog is already open"
    if exists sheet 1 of w then error "An isolated native sheet is already open"
  end repeat
  tell p
    if exists menu item labelName of menu 1 of menu bar item "File" of menu bar 1 then
      click menu item labelName of menu 1 of menu bar item "File" of menu bar 1
      return "File menu"
    end if
    keystroke accelerator using {command down, shift down}
    return "native keyboard shortcut"
  end tell
end tell
end run`;
  const { stdout } = await execute('/usr/bin/osascript', ['-e', script, String(child.pid), label, shortcut], { timeout: 45_000 });
  record(label, stdout.trim());
}
async function projectPicker(file, save = false) {
  if (linux) {
    const picker = join(dirname(fileURLToPath(import.meta.url)), 'native-linux-workspace-picker.py');
    const input = spawn('/usr/bin/python3', [picker, 'select', file], { stdio: 'inherit' });
    await Promise.all([menu(save ? 'Save As...' : 'Open Project...'),
      once(input, 'exit').then(([code]) => assert.equal(code, 0, 'Actual GTK picker failed'))]);
    return;
  }
  await menu(save ? 'Save As...' : 'Open Project...', save ? 's' : 'o');
  await nativeMacosPicker(child.pid, file, async () => {}, save);
}
function rememberProcesses() {
  if (!child || child.exitCode !== null) return;
  const captured = JSON.parse(execFileSync(hostPython, ['-c', `
import json, psutil, sys
try:
    root = psutil.Process(int(sys.argv[1]))
    processes = [root, *root.children(recursive=True)]
    print(json.dumps([{'pid': p.pid, 'created': p.create_time()} for p in processes]))
except psutil.NoSuchProcess:
    print('[]')
`, String(child.pid)], { encoding: 'utf8' }));
  owned = [...new Map([...owned, ...captured].map(item => [item.pid + ':' + item.created, item])).values()];
}
function checkProcesses(terminate = false) {
  if (!owned.length) return;
  const remaining = JSON.parse(execFileSync(hostPython, ['-c', `
import json, psutil, sys
def remaining(ids):
    live = []
    for item in ids:
        try:
            process = psutil.Process(item['pid'])
            if process.create_time() == item['created'] and process.status() != psutil.STATUS_ZOMBIE:
                live.append(process)
        except psutil.NoSuchProcess:
            pass
    return live
identities = json.load(sys.stdin)
live = remaining(identities)
if sys.argv[1] == 'terminate':
    for process in reversed(live):
        try:
            process.terminate()
        except psutil.NoSuchProcess:
            pass
    _, live = psutil.wait_procs(live, timeout=5)
    for process in live:
        try:
            process.kill()
        except psutil.NoSuchProcess:
            pass
    psutil.wait_procs(live, timeout=5)
else:
    psutil.wait_procs(live, timeout=5)
print(json.dumps([process.pid for process in remaining(identities)]))
`, terminate ? 'terminate' : 'check'], { input: JSON.stringify(owned), encoding: 'utf8' }));
  assert.deepEqual(remaining, [], 'An owned native process remained alive');
}
async function choose(label, option) {
  await page.getByRole('combobox', { name: label, exact: true }).click();
  await page.getByRole('option', { name: option }).click();
}
async function navigate(route, title) {
  await page.evaluate(path => { location.hash = path; }, route);
  await page.getByRole('heading', { name: title, exact: true }).waitFor();
}
async function post(endpoint, action) {
  const [response] = await Promise.all([
    page.waitForResponse(item => new URL(item.url()).pathname === endpoint && item.request().method() === 'POST', { timeout: 120_000 }),
    action(),
  ]);
  assert.equal(response.status(), 200);
  const payload = await response.json();
  assert.ok(payload.success, payload.message);
  if (endpoint.startsWith('/api/spectrum/') || endpoint.startsWith('/api/timing/')) {
    return { payload, request: response.request().postDataJSON() };
  }
  return { payload };
}
async function launch(profile) {
  app = await electron.launch({ executablePath: requireProject('electron'), cwd: root,
    args: [root, `--user-data-dir=${join(output, profile)}`, ...(linux ? ['--ozone-platform=x11'] : [])],
    ...(linux ? { chromiumSandbox: true } : {}), timeout: 120_000 });
  child = app.process();
  rememberProcesses();
  page = await app.firstWindow();
  page.setDefaultTimeout(60_000);
  await page.waitForURL(url => url.origin === 'http://localhost:5173');
  if (linux) assert.equal(await app.evaluate(({ app }) => app.commandLine.hasSwitch('no-sandbox')), false);
  const ready = await until(() => page.evaluate(() => window.electronAPI.getBackendStatus()),
    status => status.phase === 'ready', 'native backend', 120_000);
  record('native backend ready', { generation: ready.generation });
  await page.getByRole('heading', { name: 'Welcome to Stingray Explorer', exact: true }).waitFor({ state: 'visible', timeout: 120_000 });
  await page.getByText('Backend Ready', { exact: true }).waitFor({ state: 'visible', timeout: 120_000 });
  assert.equal(await page.getByRole('dialog').count(), 0);
  rememberProcesses();
}
async function quit() {
  rememberProcesses();
  let requestError;
  const requested = page.evaluate(() => window.electronAPI.quitApplication()).catch(error => { requestError = error; });
  await until(async () => {
    if (child.exitCode !== null) return child.exitCode;
    const discard = button('Discard changes and continue');
    if (await discard.isVisible().catch(() => false) && await discard.isEnabled().catch(() => false)) {
      await discard.click({ timeout: 10_000 }).catch(error => { if (child.exitCode === null && !page.isClosed()) throw error; });
    }
    return child.exitCode;
  }, code => code === 0, 'clean native quit');
  await requested;
  if (requestError && child.exitCode !== 0) throw requestError;
  checkProcesses();
  owned = [];
  record('native quit', child.exitCode);
}
async function graph(index, trace, x, y, axis, errors = null, container = page) {
  const actual = await until(() => container.locator('.js-plotly-plot').nth(index).evaluate((element, index) => {
    const series = element.data?.[index];
    return { x: series?.x ? Array.from(series.x) : null, y: series?.y ? Array.from(series.y) : null,
      errors: series?.error_y?.array ? Array.from(series.error_y.array) : null,
      xTitle: element.layout?.xaxis?.title?.text, yTitle: element.layout?.yaxis?.title?.text };
  }, trace).catch(() => null), candidate => candidate?.x?.length === x.length
    && candidate?.yTitle === axis, axis);
  assert.deepEqual(actual.x, x);
  assert.deepEqual(actual.y, y);
  assert.deepEqual(actual.errors, errors);
  assert.equal(actual.xTitle, 'Frequency (Hz)');
}
function checkSelections(request, data, identity) {
  assert.deepEqual(request.expected_dataset_ids, [identity, identity]);
  assert.equal(request.dt, 0.0625);
  for (const [i, band] of bands.entries()) {
    assert.deepEqual(request['selection_' + (i + 1)].pi_range, band);
    assert.deepEqual(request['selection_' + (i + 1)].time_intervals, [[187470884, 187470948]]);
  }
  if (data.inputs) {
    assert.deepEqual(data.inputs.map(item => item.dataset_id), [identity, identity]);
    assert.deepEqual(data.inputs.map(item => item.n_events), [717, 240]);
  } else assert.deepEqual(data.provenance.input_source.dataset_ids, [identity, identity]);
}
async function showCross(result) {
  const data = result.payload.data;
  await page.getByText('Result ID: ' + data.result_id, { exact: true }).waitFor();
  await graph(0, 0, data.freq, data.power, '|C(f)|');
  await graph(1, 0, data.freq, data.power_phase, 'Phase (rad)');
}
async function showLag(result) {
  const data = result.payload.data;
  await button('Time lag').click();
  await graph(0, 0, data.freq, data.time_lags, 'Time lag (s)', data.time_lags_err);
  await button('Phase lag').click();
  await graph(0, 0, data.freq, data.phase_lags, 'Phase lag (rad)', data.phase_lags_err);
}
async function showStoredResult(result, historical = false) {
  const { name, result_id } = result.payload.stored_result;
  assert.equal(name, result.request.output_name);
  await page.getByText('Result ID: ' + result_id, { exact: true }).waitFor();
  if (historical) {
    // Restored views intentionally cannot authorize new derivations.
    await page.getByRole('region', { name: 'Result identity' }).getByText(/This result belongs to a previous backend session and is read-only\./).waitFor();
  } else {
    await page.getByText(`Stored as '${name}': available in General I/O and saved with the project.`, { exact: true }).waitFor();
  }
}
async function sendTo(name) {
  await button('Send to').click();
  await page.getByRole('menuitem', { name, exact: true }).click();
  // Both route forms have identically named controls. Wait for the actual
  // destination heading before editing any fields.
  await page.getByRole('heading', { name: name === 'Time lags' ? 'Time Lags' : name, exact: true }).waitFor({ state: 'visible' });
}
async function cross(averaged) {
  const mode = averaged ? 'averaged' : 'single';
  const path = averaged ? '/quicklook/avg-cross-spectrum' : '/quicklook/cross-spectrum';
  const heading = averaged ? 'Averaged Cross Spectrum' : 'Cross Spectrum';
  await navigate(path, heading);
  record('native cross form opened', mode);
  await field('Two bands of one event list').click();
  await choose('Event list', /^nicer_native \(88,403 events\)/);
  for (const [index, [low, high]] of bands.entries()) {
    await page.getByRole('button', { name: 'PI', exact: true }).nth(index).click();
    await field('From (PI channel)').nth(index).fill(String(low));
    await field('To (PI channel)').nth(index).fill(String(high));
    await button((index === 0 ? 'Subject' : 'Reference') + ' band: more filters').click();
    await field('Time intervals (s)').nth(index).fill('187470884, 187470948');
  }
  await field('Time bin dt (s)').fill('0.0625');
  if (averaged) await field('Segment size (s)').fill('16');
  await choose('Normalization', 'leahy');
  await field('Store as (optional)').fill(`nicer_cross_${mode}_native`);
  const method = averaged ? 'averaged-cross-spectrum' : 'cross-spectrum';
  const calculated = await post('/api/spectrum/' + method, () => button('Compute').click());
  const data = calculated.payload.data;
  const identity = data.inputs[0].dataset_id;
  assert.ok(identity);
  checkSelections(calculated.request, data, identity);
  assert.equal(data.n_freq, averaged ? 127 : 511);
  assert.equal(data.norm, 'leahy');
  if (averaged) assert.equal(data.segment_size, 16);
  results[mode] = calculated;
  await showCross(calculated);
  await page.screenshot({ path: join(output, mode + '-cross.png') });
  record(mode + ' native spectrum', { source: identity, result: data.result_id, frequencies: data.n_freq });
  if (averaged) {
    const panel = page.getByRole('region', { name: 'Cross normalization' });
    await panel.getByLabel('Store conversion as (optional)').fill('nicer_cross_frac_native');
    const converted = await post('/api/spectrum/renormalize-cross', () => panel.getByRole('button', { name: 'Convert cross spectrum' }).click());
    assert.equal(converted.payload.data.provenance.parent_result.result_id, data.result_id);
    assert.equal(converted.payload.data.norm, 'frac');
    await graph(0, 0, converted.payload.data.freq, converted.payload.data.power, 'Cross magnitude (frac, 1 / Hz)', null, panel);
    results.fractional = converted;
  }
  await timingFromCross(averaged);
}
async function timingFromCross(averaged, restored = false) {
  const mode = averaged ? 'averaged' : 'single';
  const path = averaged ? '/quicklook/avg-cross-spectrum' : '/quicklook/cross-spectrum';
  const heading = averaged ? 'Averaged Cross Spectrum' : 'Cross Spectrum';
  const identity = results[mode].payload.data.inputs[0].dataset_id;
  if (restored) {
    // The earlier actual handoffs are retained in the workspace drafts.
    // Reopened spectra are historical views and cannot authorize Send to.
    await navigate('/quicklook/time-lags', 'Time Lags');
    await choose('Cross spectrum', averaged ? 'Averaged segments' : 'Single (non-averaged)');
  } else await sendTo('Time lags');
  assert.equal(await field('Time bin dt (s)').inputValue(), '0.0625');
  if (averaged) assert.equal(await field('Segment size (s)').inputValue(), '16');
  const lagName = `nicer_lags_${mode}_native`;
  await field('Store as (optional)').fill(lagName);
  assert.equal(await field('Store as (optional)').inputValue(), lagName);
  const lag = await post('/api/timing/time-lags', () => button('Compute').click());
  assert.equal(lag.request.output_name, lagName);
  assert.ok(lag.payload.stored_result?.result_id, 'Time lag was not durably stored');
  checkSelections(lag.request, lag.payload.data, identity);
  assert.equal(lag.payload.data.spectrum_type, mode);
  assert.equal(lag.payload.data.n_segments, averaged ? 4 : 1);
  results[mode + '_lag'] = lag;
  await showLag(lag);
  await showStoredResult(lag);
  await page.screenshot({ path: join(output, mode + '-lag.png') });
  record(mode + ' native lag stored', { name: lagName, result: lag.payload.stored_result.result_id });
  if (averaged) {
    if (restored) await navigate('/quicklook/coherence', 'Coherence');
    else {
      await navigate(path, heading);
      await sendTo('Coherence');
    }
    assert.equal(await field('Segment size (s)').inputValue(), '16');
    await field('Store as (optional)').fill('nicer_coherence_native');
    const coherence = await post('/api/timing/coherence', () => button('Compute').click());
    assert.equal(coherence.request.output_name, 'nicer_coherence_native');
    assert.ok(coherence.payload.stored_result?.result_id, 'Coherence was not durably stored');
    checkSelections(coherence.request, coherence.payload.data, identity);
    assert.equal(coherence.request.intrinsic_adjust_bias, false);
    const value = coherence.payload.data;
    await graph(0, 0, value.freq, value.coherence, 'Coherence γ²', value.coherence_err);
    if (value.intrinsic_coherence) await graph(0, 1, value.freq, value.intrinsic_coherence, 'Coherence γ²', value.intrinsic_coherence_err);
    await showStoredResult(coherence);
    results.coherence = coherence;
    await page.screenshot({ path: join(output, 'coherence.png') });
    record('native coherence stored', { name: 'nicer_coherence_native', result: coherence.payload.stored_result.result_id });
  }
}

try {
  if (prior) {
    Object.assign(results, prior.results);
    records.push(...prior.records);
  }
  const reopenProject = values['reopen-only'] ? resume : project;
  if (!values['reopen-only']) {
    await launch('first-profile');
    await post('/api/projects/open', () => projectPicker(resume ?? source));
    if (prior) {
      record('checksummed prior cross project opened for timing storage', prior.projectHash);
      for (const averaged of [false, true]) {
        const mode = averaged ? 'averaged' : 'single';
        await navigate(averaged ? '/quicklook/avg-cross-spectrum' : '/quicklook/cross-spectrum',
          averaged ? 'Averaged Cross Spectrum' : 'Cross Spectrum');
        await showCross(results[mode]);
        // Restore the original stored cross name if the earlier navigation
        // test edited the source draft before its destination appeared.
        await field('Store as (optional)').fill(results[mode].request.output_name);
        await timingFromCross(averaged, true);
      }
      assert.equal(await sha(resume), prior.projectHash);
    } else {
      record('checksummed native input opened', sourceHash);
      await cross(false);
      await cross(true);
    }
    await post('/api/projects/save', () => projectPicker(project, true));
    assert.equal((await stat(project)).mode & 0o777, 0o600);
    const projectHash = await sha(project);
    assert.equal(await sha(source), sourceHash);
    await writeFile(join(output, 'evidence.json'), JSON.stringify({ results, records, projectHash, sourceHash }, null, 2));
    await quit();
  }
  const projectHash = await sha(reopenProject);
  await launch('reopen-profile');
  await post('/api/projects/open', () => projectPicker(reopenProject));
  record('checksummed native result project reopened', projectHash);
  await navigate('/quicklook/cross-spectrum', 'Cross Spectrum');
  await showCross(results.single);
  await navigate('/quicklook/avg-cross-spectrum', 'Averaged Cross Spectrum');
  await showCross(results.averaged);
  const convertedPanel = page.getByRole('region', { name: 'Cross normalization' });
  const converted = results.fractional.payload.data;
  await graph(0, 0, converted.freq, converted.power, 'Cross magnitude (frac, 1 / Hz)', null, convertedPanel);
  await navigate('/quicklook/time-lags', 'Time Lags');
  await showLag(results.averaged_lag);
  await showStoredResult(results.averaged_lag, true);
  await navigate('/quicklook/coherence', 'Coherence');
  const coherence = results.coherence.payload.data;
  await graph(0, 0, coherence.freq, coherence.coherence, 'Coherence γ²', coherence.coherence_err);
  if (coherence.intrinsic_coherence) await graph(0, 1, coherence.freq, coherence.intrinsic_coherence, 'Coherence γ²', coherence.intrinsic_coherence_err);
  await showStoredResult(results.coherence, true);
  await page.screenshot({ path: join(output, 'coherence-reopened.png') });
  await quit();
  assert.equal(await sha(reopenProject), projectHash);
  assert.equal(await sha(source), sourceHash);
  if (prior) assert.equal(await sha(resume), prior.projectHash);
  await writeFile(join(output, 'evidence.json'), JSON.stringify({ results, records, projectHash, sourceHash }, null, 2));
} catch (error) {
  await writeFile(join(output, 'partial-evidence.json'), JSON.stringify({ results, records, sourceHash }, null, 2));
  await page?.screenshot({ path: join(output, 'failure.png'), timeout: 5_000 }).catch(() => {});
  throw error;
} finally {
  try {
    rememberProcesses();
    if (child && child.exitCode === null) {
      await Promise.race([app?.close().catch(() => {}), pause(5_000)]);
      if (child.exitCode === null) child.kill('SIGTERM');
    }
    checkProcesses(true);
  } finally {
    await new Promise(resolve => server.httpServer.close(resolve));
  }
}
