/** Actual native Windows packaged NICER cross-spectrum, lag and coherence acceptance. */
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { execFileSync } from 'node:child_process';
import { mkdir, readFile, stat, writeFile } from 'node:fs/promises';
import { createRequire } from 'node:module';
import { basename, dirname, isAbsolute, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { parseArgs } from 'node:util';
import { nativeWindowsOptions, win32MissionSession, fileDigest } from './win32-mission-native.mjs';
import { expectedWin32NativeMachine, sameWin32Path } from './native-win32-picker.mjs';

const { values } = parseArgs({ options: {
  ...nativeWindowsOptions, root: { type: 'string' }, 'package-version': { type: 'string' },
  project: { type: 'string' }, 'project-sha256': { type: 'string' },
  'resume-project': { type: 'string' }, 'resume-evidence': { type: 'string' },
  'resume-project-sha256': { type: 'string' }, 'resume-evidence-sha256': { type: 'string' },
  'backend-source-sha256': { type: 'string' }, 'backend-receipt-sha256': { type: 'string' },
  'reopen-only': { type: 'boolean' },
} });
assert.equal(process.platform, 'win32');
const nativeMachine = expectedWin32NativeMachine();
const expectedArchitecture = { arm64: 'ARM64', x64: 'AMD64' }[process.arch];
assert.ok(expectedArchitecture, 'Require native Windows x64 or ARM64');
assert.ok(values['package-root'] && values['tools-dir'] && values.python);
assert.ok(values.output && values.project && isAbsolute(values.project) && /^[a-f0-9]{64}$/.test(values['project-sha256']),
  'Pass an unused output directory and the checksummed native NICER input project');
const root = values.root ? resolve(values.root) : resolve(dirname(fileURLToPath(import.meta.url)), '..');
const source = resolve(values.project);
const output = resolve(values.output);
const project = join(output, 'nicer-cross-native.srproj');
const sourceHash = values['project-sha256'];
assert.equal(sourceHash, '2935c0964b12c9ef7af4432e45c63e264b2a66490ff40cd38da173ff75666ff4');
const sha = async path => createHash('sha256').update(await readFile(path)).digest('hex');
assert.equal(await sha(source), sourceHash);
for (const key of ['backend-source-sha256', 'backend-receipt-sha256']) {
  assert.match(values[key] ?? '', /^[a-f0-9]{64}$/, `Bind exact final --${key}`);
}
assert.ok(values['app-manifest'] && isAbsolute(values['app-manifest']), 'Pass the actual final application manifest');
const resumeArguments = ['resume-project', 'resume-evidence', 'resume-project-sha256', 'resume-evidence-sha256'];
assert.ok(resumeArguments.every(key => Boolean(values[key]) === Boolean(values['resume-project'])),
  'Continuation requires explicit project and evidence files and their SHA256 values');
const resume = values['resume-project'] ? resolve(values['resume-project']) : null;
const resumeEvidence = resume ? resolve(values['resume-evidence']) : null;
let prior = null;
if (resume) {
  assert.ok(isAbsolute(values['resume-project']) && isAbsolute(values['resume-evidence']));
  assert.equal(basename(resume), 'nicer-cross-native.srproj');
  assert.equal(basename(resumeEvidence), 'evidence.json');
  assert.ok(sameWin32Path(dirname(resume), dirname(resumeEvidence)), 'The independent checker must read the exact predecessor pair');
  assert.match(values['resume-project-sha256'], /^[a-f0-9]{64}$/);
  assert.match(values['resume-evidence-sha256'], /^[a-f0-9]{64}$/);
  assert.equal(await sha(resume), values['resume-project-sha256']);
  assert.equal(await sha(resumeEvidence), values['resume-evidence-sha256']);
  prior = JSON.parse(await readFile(resumeEvidence, 'utf8'));
  assert.equal(prior.sourceHash, sourceHash);
  assert.equal(prior.projectHash, values['resume-project-sha256']);
}
assert.ok(!values['reopen-only'] || prior, 'Reopen-only requires a saved and checksummed native result project');
await mkdir(output);
const requireProject = createRequire(join(root, 'package.json'));
const requireTools = values['tools-dir'] ? createRequire(join(resolve(values['tools-dir']), 'package.json')) : requireProject;
const { _electron: electron } = requireTools('playwright');
const pause = ms => new Promise(resolve => setTimeout(resolve, ms));
const windowsEvidence = { renderer_errors: [], complete: false, driver_sha256: await fileDigest(fileURLToPath(import.meta.url)), exports: [] };
const native = await win32MissionSession(values, windowsEvidence);
const checkerRoot = join(root, 'python-backend');
const receiptPath = join(dirname(native.bundle.backend), 'build-receipt.json');
assert.equal(await sha(receiptPath), values['backend-receipt-sha256']);
const backendReceipt = JSON.parse(await readFile(receiptPath, 'utf8'));
assert.equal(backendReceipt.source_sha256, values['backend-source-sha256']);
assert.equal(backendReceipt.executable_sha256, values['package-backend-sha256']);
assert.equal(backendReceipt.schema, 'stingray-explorer.frozen-backend.v1');
assert.equal(backendReceipt.platform, 'win32');
assert.equal(backendReceipt.architecture, expectedArchitecture);
assert.equal(backendReceipt.host_architecture.toUpperCase(), expectedArchitecture);
if (process.arch === 'arm64') assert.match(backendReceipt.windows_arm64_runtime_sha256, /^[a-f0-9]{64}$/);
else assert.ok(!Object.hasOwn(backendReceipt, 'windows_arm64_runtime_sha256'), 'AMD64 uses the ordinary native frozen receipt');
assert.match(backendReceipt.bundle_sha256, /^[a-f0-9]{64}$/);
const nativeABI = JSON.parse(execFileSync(resolve(values.python), ['-B', '-c', `
import json
from tests.check_nicer_cross_win32_exports import native_host_abi
print(json.dumps(native_host_abi()))
`], { cwd: checkerRoot, encoding: 'utf8', windowsHide: true }));
assert.equal(nativeABI.platform, backendReceipt.platform);
assert.equal(nativeABI.architecture, expectedArchitecture);
assert.equal(nativeABI.process_machine, 0);
assert.equal(nativeABI.native_machine, nativeMachine);
assert.equal(nativeABI.python, backendReceipt.python);
assert.equal(nativeABI.numpy, backendReceipt.versions.numpy);
assert.equal(nativeABI.stingray, backendReceipt.versions.stingray);
assert.deepEqual([nativeABI.longdouble_mantissa, nativeABI.longdouble_maxexp, nativeABI.longdouble_bytes], [52, 1024, 8]);
assert.equal(nativeABI.python_executable_sha256, await fileDigest(resolve(values.python)));
const observation = join(checkerRoot, 'tests', 'fixtures', 'ni2300020114_0mpu7_cl.evt.gz');
const observationHash = await sha(observation);
assert.equal(observationHash, 'e66f8a675eccb2316c76cfa3cb8220a6d1aab23a4a959310db8271ae72ba3961');
windowsEvidence.candidate_binding = {
  backend_receipt_sha256: values['backend-receipt-sha256'],
  backend_source_sha256: backendReceipt.source_sha256,
  backend_bundle_sha256: backendReceipt.bundle_sha256,
  backend_architecture: expectedArchitecture,
  node_architecture: process.arch,
  native_machine: nativeMachine,
  windows_arm64_runtime_sha256: process.arch === 'arm64' ? backendReceipt.windows_arm64_runtime_sha256 : null,
  abi: nativeABI,
  abi_helpers_sha256: {
    'build_backend.py': await sha(join(root, 'scripts', 'build_backend.py')),
    'qualification_evidence.py': await sha(join(root, 'scripts', 'qualification_evidence.py')),
  },
  driver_sha256: windowsEvidence.driver_sha256,
  native_helper_sha256: await sha(join(dirname(fileURLToPath(import.meta.url)), 'win32-mission-native.mjs')),
  archive_checker_sha256: await sha(join(checkerRoot, 'tests', 'check_nicer_cross_native.py')),
  cross_reference_sha256: await sha(join(checkerRoot, 'tests', 'test_mission_cross_reference.py')),
  mission_reference_sha256: await sha(join(checkerRoot, 'tests', 'mission_nicer.py')),
  mission_observation_sha256: observationHash,
  export_checker_sha256: await sha(join(checkerRoot, 'tests', 'check_nicer_cross_win32_exports.py')),
};
if (prior) {
  assert.deepEqual(prior.application_binding, windowsEvidence.application_binding);
  assert.equal(prior.backend_sha256, windowsEvidence.backend_sha256);
  assert.deepEqual(prior.candidate_binding, windowsEvidence.candidate_binding);
  assert.deepEqual(prior.windows_picker_sources, windowsEvidence.windows_picker_sources);
  assert.deepEqual(prior.renderer_errors, []);
}
const results = {};
const records = [];
const bands = [[20, 100], [100, 1500]];
let app, page, child;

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
async function menu(label) {
  await app.evaluate(({ Menu }, name) => {
    const file = Menu.getApplicationMenu()?.items.find(item => item.label.replaceAll('&', '') === 'File');
    const item = file?.submenu?.items.find(entry => entry.label.replaceAll('&', '') === name);
    if (!item?.enabled) throw Error('Missing or disabled native File menu item: ' + name);
    item.click();
  }, label);
  record(label, 'File menu');
}
async function projectPicker(file, save = false) {
  await native.picker(() => menu(save ? 'Save As...' : 'Open Project...'), file, save);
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
  ({ app, page, child } = await native.launch(electron, profile));
  page.on('pageerror', error => windowsEvidence.renderer_errors.push(String(error)));
  page.setDefaultTimeout(60_000);
  const version = await page.evaluate(() => window.electronAPI.getAppVersion());
  assert.equal(version, values['package-version'] ?? '2.0.0-alpha.1');
  windowsEvidence.application_version = version;
  const ready = await until(() => page.evaluate(() => window.electronAPI.getBackendStatus()),
    status => status.phase === 'ready', 'native backend', 120_000);
  await native.ready();
  record('native backend ready', { generation: ready.generation });
  await page.getByRole('heading', { name: 'Welcome to Stingray Explorer', exact: true }).waitFor({ state: 'visible', timeout: 120_000 });
  await page.getByText('Backend Ready', { exact: true }).waitFor({ state: 'visible', timeout: 120_000 });
  assert.equal(await page.getByRole('dialog').count(), 0);
}
async function quit() {
  native.capture();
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
  await native.finish();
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
  const unit = data.metadata.units.power;
  assert.equal(unit, '', 'Leahy cross power is dimensionless in the stored metadata');
  await graph(0, 0, data.freq, data.power, unit ? `|C(f)| (${unit})` : '|C(f)|');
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
  assert.equal(identity, '20193b10-2879-4303-b5f6-dd9331cd426c');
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

function processIdentity(item) {
  assert.ok(Number.isSafeInteger(item.pid) && item.pid > 0);
  assert.ok(Number.isFinite(item.created) && item.created > 0 && isAbsolute(item.executable));
  return { pid: item.pid, created: item.created, executable: item.executable };
}
function nativeProcessIdentity(item) {
  assert.equal(item.process_machine, 0);
  assert.equal(item.native_machine, nativeMachine);
  return { ...processIdentity(item), process_machine: item.process_machine, native_machine: item.native_machine };
}
async function profileProof(directory, evidence, profile) {
  const runtime = join(directory, `${profile}-runtime`);
  const exitPath = join(runtime, 'application-exit.json');
  const processPath = join(runtime, 'application-processes.json');
  const nativeExitPath = join(runtime, 'windows-application-exit.json');
  const exit = JSON.parse(await readFile(exitPath, 'utf8'));
  const inventory = JSON.parse(await readFile(processPath, 'utf8'));
  const nativeExit = JSON.parse(await readFile(nativeExitPath, 'utf8'));
  assert.equal(exit.code, 0);
  assert.equal(exit.signal, null);
  assert.deepEqual(inventory.root, exit);
  assert.deepEqual(inventory.remaining, []);
  const applications = evidence.windows_native_processes.filter(item => item.profile === profile && item.role === 'application');
  assert.equal(applications.length, 1);
  const application = applications[0];
  const actual = nativeProcessIdentity(application);
  assert.ok(sameWin32Path(actual.executable, native.bundle.executable));
  const shells = evidence.windows_profiles.filter(item => item.profile === profile);
  assert.equal(shells.length, 1);
  assert.equal(shells[0].shell.architecture, process.arch);
  assert.ok(sameWin32Path(shells[0].shell.executable, actual.executable));
  assert.deepEqual(nativeProcessIdentity(nativeExit), actual);
  assert.equal(nativeExit.code, 0);
  assert.equal(nativeExit.signal, null);
  assert.ok(Number.isFinite(nativeExit.at_epoch_ms) && nativeExit.at_epoch_ms > 0);
  const nativeReceipts = evidence.windows_application_exit_receipts.filter(item => item.profile === profile);
  assert.deepEqual(nativeReceipts, [{ profile, ...nativeExit }]);
  const pickers = evidence.windows_native_pickers.filter(item => item.profile === profile);
  assert.equal(pickers.length, profile === 'first-profile' ? 2 : 7);
  assert.ok(pickers.every(item => item.pid === actual.pid && item.closed));
  const launcher = processIdentity(application.launcher);
  const ancestry = application.ancestry.map(processIdentity);
  assert.equal(exit.pid, launcher.pid);
  if (actual.pid === launcher.pid) {
    assert.deepEqual(processIdentity(actual), launcher);
    assert.deepEqual(ancestry, []);
  } else {
    assert.deepEqual(ancestry.at(-1), launcher);
    assert.ok(ancestry.every(item => item.pid !== actual.pid));
  }
  const captured = identity => inventory.captured.some(item => item.pid === identity.pid
    && item.created === identity.created && sameWin32Path(item.executable, identity.executable));
  assert.ok(captured(actual) && captured(launcher));
  const backends = evidence.windows_native_processes.filter(item => item.profile === profile && item.role === 'backend').map(nativeProcessIdentity);
  assert.ok(backends.length && backends.every(item => captured(item) && sameWin32Path(item.executable, native.bundle.backend)));
  return { profile, exit_sha256: await sha(exitPath), processes_sha256: await sha(processPath),
    native_exit_sha256: await sha(nativeExitPath), native_application: actual, launcher, ancestry, backend_processes: backends,
    native_picker_count: pickers.length };
}
async function verifyArchive(directory, archive, evidencePath, label) {
  const archiveHash = await sha(archive), evidenceHash = await sha(evidencePath);
  if (values['reopen-only']) {
    assert.equal(archiveHash, values['resume-project-sha256']);
    assert.equal(evidenceHash, values['resume-evidence-sha256']);
  }
  // Preserve exactly what the independent reader consumed, including the
  // archive identity and actual live responses. Its original mission source
  // is independently read from the same checksummed input project.
  const inputCopy = join(output, `${label}-archive-check-input.json`);
  await writeFile(inputCopy, await readFile(evidencePath), { flag: 'wx' });
  assert.equal(await sha(inputCopy), evidenceHash);
  const log = execFileSync(resolve(values.python), ['-B', '-m', 'tests.check_nicer_cross_native', directory,
    '--input-project', source], { cwd: checkerRoot, encoding: 'utf8', windowsHide: true, maxBuffer: 8 * 1024 * 1024 });
  const logPath = join(output, `${label}-archive-check.log`);
  await writeFile(logPath, log, { flag: 'wx' });
  assert.equal(await sha(archive), archiveHash);
  assert.equal(await sha(evidencePath), evidenceHash);
  assert.equal(await sha(source), sourceHash);
  return { project_sha256: archiveHash, evidence_sha256: evidenceHash, input_project_sha256: sourceHash,
    checker_sha256: windowsEvidence.candidate_binding.archive_checker_sha256, log_sha256: await sha(logPath), exit_code: 0 };
}
async function exportReopenedProducts() {
  await navigate('/utilities/io', 'General I/O Functionality');
  await page.getByRole('tab', { name: 'Export / conversion', exact: true }).click();
  const products = [
    ['single', 'nicer_cross_single_native', 'spectrum', 511],
    ['averaged', 'nicer_cross_averaged_native', 'spectrum', 127],
    ['fractional', 'nicer_cross_frac_native', 'spectrum', 127],
    ['single_lag', 'nicer_lags_single_native', 'analysis_result', 511],
    ['averaged_lag', 'nicer_lags_averaged_native', 'analysis_result', 127],
    ['coherence', 'nicer_coherence_native', 'analysis_result', 127],
  ];
  for (const [key, name, kind, rows] of products) {
    const result = results[key].payload;
    const identity = result.stored_result?.result_id ?? result.data.result_id;
    assert.ok(identity);
    assert.equal(result.stored_result?.name ?? result.data.name, name);
    const selected = page.getByRole('combobox', { name: 'Loaded object', exact: true });
    await until(() => selected.isEnabled(), Boolean, 'actual loaded-object catalogue');
    await selected.click();
    await page.getByRole('option', { name: `${name} (${kind.replaceAll('_', ' ')})`, exact: true }).click();
    await page.getByText(`${kind === 'spectrum' ? 'Spectrum' : 'Source'} result: ${identity}`, { exact: true }).waitFor();
    await page.getByRole('combobox', { name: 'Format', exact: true }).click();
    await page.getByRole('option', { name: 'ECSV', exact: true }).click();
    const destination = join(output, `${name}.ecsv`);
    // These are actual fresh grants from the normal native picker. Do not
    // inspect or retain its capability token from the export request.
    await native.picker(() => button('Choose destination').click(), destination, true);
    await until(() => field('Destination').inputValue(), path => path && sameWin32Path(path, destination), 'fresh native destination grant');
    const exported = (await post('/api/utilities/io/export', () => button('Export').click())).payload.data;
    assert.equal(exported.object_name, name);
    assert.equal(exported.object_type, kind);
    assert.equal(exported.result_id, identity);
    assert.equal(exported.format, 'ecsv');
    assert.equal(exported.row_count, rows);
    assert.equal(exported.verified, true);
    assert.ok(sameWin32Path(exported.path, destination));
    const digest = await sha(destination);
    assert.equal(exported.bytes, (await stat(destination)).size);
    assert.equal(exported.provenance.parameters.exclusive_non_overwrite, true);
    assert.equal(exported.provenance.parameters.reopen_verified, true);
    native.privateFile(destination);
    await page.getByRole('alert').filter({ hasText: /^Exported to/ }).waitFor();
    windowsEvidence.exports.push({ key, file: basename(destination), sha256: digest, receipt: exported });
    record('native reopened ECSV export', { name, identity, rows, sha256: digest });
  }
}

try {
  if (prior) {
    Object.assign(results, prior.results);
    records.push(...prior.records);
  }
  const reopenProject = values['reopen-only'] ? resume : project;
  if (values['reopen-only']) {
    assert.equal(prior.saved_checkpoint, true, 'A saved first-profile predecessor is required');
    assert.deepEqual(prior.first_profile_proof, await profileProof(dirname(resume), prior, 'first-profile'));
    windowsEvidence.predecessor = {
      project_sha256: values['resume-project-sha256'], evidence_sha256: values['resume-evidence-sha256'],
      first_profile_proof: prior.first_profile_proof,
      independent: await verifyArchive(dirname(resume), resume, resumeEvidence, 'predecessor'),
    };
  }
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
    native.privateFile(project);
    const projectHash = await sha(project);
    assert.equal(await sha(source), sourceHash);
    const evidencePath = join(output, 'evidence.json');
    await writeFile(evidencePath, JSON.stringify({ results, records, projectHash, sourceHash, ...windowsEvidence }, null, 2));
    await quit();
    windowsEvidence.first_profile_proof = await profileProof(output, windowsEvidence, 'first-profile');
    windowsEvidence.saved_checkpoint = true;
    assert.deepEqual(windowsEvidence.renderer_errors, []);
    await native.verifyBinding();
    await writeFile(evidencePath, JSON.stringify({ results, records, projectHash, sourceHash, ...windowsEvidence }, null, 2));
    windowsEvidence.saved_archive_check = await verifyArchive(output, project, evidencePath, 'saved');
    await writeFile(evidencePath, JSON.stringify({ results, records, projectHash, sourceHash, ...windowsEvidence }, null, 2));
  }
  const projectHash = await sha(reopenProject);
  await launch('reopen-profile');
  const scientificPosts = [], reopenPosts = [];
  page.on('request', request => {
    const path = new URL(request.url()).pathname;
    if (request.method() !== 'POST') return;
    if (path.startsWith('/api/')) reopenPosts.push(path);
    if (/^\/api\/(spectrum|timing)\//.test(path)) scientificPosts.push(path);
  });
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
  await exportReopenedProducts();
  await quit();
  windowsEvidence.reopen_profile_proof = await profileProof(output, windowsEvidence, 'reopen-profile');
  assert.deepEqual(scientificPosts, []);
  assert.deepEqual(reopenPosts.filter(path => path === '/api/projects/open' || path === '/api/utilities/io/export'),
    ['/api/projects/open', ...Array(6).fill('/api/utilities/io/export')]);
  assert.ok(!reopenPosts.includes('/api/projects/save'), 'Fresh scientific exports must not save over the project');
  windowsEvidence.scientific_posts_after_reopen = scientificPosts;
  windowsEvidence.reopen_posts = reopenPosts;
  assert.equal(windowsEvidence.renderer_errors.length, 0);
  await native.verifyBinding();
  assert.equal(await sha(receiptPath), values['backend-receipt-sha256']);
  assert.equal(await sha(reopenProject), projectHash);
  assert.equal(await sha(source), sourceHash);
  assert.equal(await sha(observation), observationHash);
  if (prior) {
    assert.equal(await sha(resume), prior.projectHash);
    assert.equal(await sha(resumeEvidence), values['resume-evidence-sha256']);
  }
  const evidencePath = join(output, 'evidence.json');
  await writeFile(evidencePath, JSON.stringify({ results, records, projectHash, sourceHash, ...windowsEvidence }, null, 2));
  const exportLog = execFileSync(resolve(values.python), ['-B', '-m', 'tests.check_nicer_cross_win32_exports', output,
    '--project', reopenProject, '--input-project', source, '--backend-receipt', receiptPath],
    { cwd: checkerRoot, encoding: 'utf8', windowsHide: true, maxBuffer: 8 * 1024 * 1024 });
  const exportLogPath = join(output, 'native-export-check.log');
  await writeFile(exportLogPath, exportLog, { flag: 'wx' });
  windowsEvidence.export_check = { checker_sha256: windowsEvidence.candidate_binding.export_checker_sha256,
    log_sha256: await sha(exportLogPath), archive_sha256: await sha(reopenProject), exit_code: 0 };
  windowsEvidence.complete = true;
  await writeFile(evidencePath, JSON.stringify({ results, records, projectHash, sourceHash, ...windowsEvidence }, null, 2));
} catch (error) {
  await writeFile(join(output, 'partial-evidence.json'), JSON.stringify({ results, records, sourceHash, ...windowsEvidence }, null, 2));
  await page?.screenshot({ path: join(output, 'failure.png'), timeout: 5_000 }).catch(() => {});
  throw error;
} finally {
  await native.cleanup();
}
