/** Actual native Windows packaged bundled sample and genuine NuSTAR Vela X-1 FAD qualification. */
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { createRequire } from 'node:module';
import { mkdir, readFile, stat, writeFile } from 'node:fs/promises';
import { basename, isAbsolute, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { parseArgs } from 'node:util';
import { nativeWindowsOptions, win32MissionSession, fileDigest } from './win32-mission-native.mjs';
import { expectedWin32NativeMachine } from './native-win32-picker.mjs';

const { values } = parseArgs({ options: {
  ...nativeWindowsOptions,
  project: { type: 'string' }, receipt: { type: 'string' },
  'package-version': { type: 'string' }, 'vela-only': { type: 'boolean', default: false },
} });
assert.equal(process.platform, 'win32', 'Actual Windows native desktop required');
expectedWin32NativeMachine();
assert.ok(values['package-root'] && values['tools-dir'] && values.output && values.python && values.project && values.receipt && isAbsolute(values.project) && isAbsolute(values.receipt));
const output = resolve(values.output);
await mkdir(output);
const source = resolve(values.project);
const receiptPath = resolve(values.receipt);
assert.equal(await fileDigest(receiptPath), '6fd35c0df62eff5d1d6977213eb138db357428d170555d8e42ac09db4c4b2bd8');
const receipt = JSON.parse(await readFile(receiptPath, 'utf8'));
assert.equal(receipt.project_sha256, 'd902ce503bc291e5af83608e281b78b5ea1d1ee4c3b9075027e5abbda7df9871');
const digest = async path => createHash('sha256').update(await readFile(path)).digest('hex');
assert.equal(await digest(source), receipt.project_sha256);
const requireTools = createRequire(join(resolve(values['tools-dir']), 'package.json'));
const { _electron: electron } = requireTools('playwright');
const pause = delay => new Promise(resolve => setTimeout(resolve, delay));
const evidence = { source_project_sha256: receipt.project_sha256, cases: {}, renderer_errors: [],
  source_receipt_sha256: await digest(receiptPath), driver_sha256: await fileDigest(fileURLToPath(import.meta.url)) };
const native = await win32MissionSession(values, evidence);
const sample = join(native.bundle.bundle, 'resources/files/data/xte_gx_test.evt.gz');
evidence.sample_sha256 = await digest(sample);
assert.equal(evidence.sample_sha256, '34fe9cbfe71bf89b5bec24e93adc113557c3a09349e90f51476beb8a24bfbf6d');
let app, page, owned;

async function until(operation, predicate, description, timeout = 120000) {
  const deadline = Date.now() + timeout;
  do {
    const value = await operation();
    if (predicate(value)) return value;
    await pause(150);
  } while (Date.now() < deadline);
  throw Error('Timed out waiting for ' + description);
}
async function checkpoint() { await writeFile(join(output, 'evidence.json'), JSON.stringify(evidence, null, 2)); }
async function record(key, value) { evidence.cases[key] = value; await checkpoint(); console.log(key); }
const button = name => page.getByRole('button', { name, exact: true });
const field = name => page.getByRole('textbox', { name, exact: true });
async function launch(profile) {
  ({ app, page, child: owned } = await native.launch(electron, profile));
  page.on('pageerror', error => evidence.renderer_errors.push(String(error)));
  page.setDefaultTimeout(45000);
  const version = await page.evaluate(() => window.electronAPI.getAppVersion());
  if (values['package-version']) assert.equal(version, values['package-version']);
  evidence.application_version = version;
  await until(() => page.evaluate(() => window.electronAPI.getBackendStatus()), status => status.phase === 'ready', 'real packaged backend');
  await native.ready();
}
async function quit() {
  native.capture();
  const requested = page.evaluate(() => window.electronAPI.quitApplication()).catch(() => undefined);
  await until(async () => {
    if (owned.exitCode !== null) return true;
    const discard = button('Discard changes and continue');
    if (await discard.isVisible().catch(() => false) && await discard.isEnabled().catch(() => false)) {
      await discard.click({ timeout: 5000 }).catch(error => { if (owned.exitCode === null && !page.isClosed()) throw error; });
    }
    return owned.exitCode !== null;
  }, Boolean, 'actual native app exit', 90000);
  await requested;
  assert.equal(owned.exitCode, 0);
  await native.finish();
}
async function navigate(path, heading) {
  await page.evaluate(path => { location.hash = path; }, path);
  await page.getByRole('heading', { name: heading, exact: true }).waitFor();
}
async function select(label, value) {
  await page.getByRole('combobox', { name: label, exact: true }).click();
  await page.getByRole('option', { name: value }).click();
}
async function menu(labels) {
  await app.evaluate(({ Menu }, names) => {
    let items = Menu.getApplicationMenu()?.items ?? [];
    let item;
    for (const label of names) {
      item = items.find(entry => entry.label.replaceAll('&', '') === label);
      if (!item) throw Error(`Missing menu ${label}`);
      items = item.submenu?.items ?? [];
    }
    if (!item.enabled) throw Error('Native menu unavailable');
    item.click();
  }, labels);
}
async function chooseNative(action, path, save = false) {
  await native.picker(action, path, save);
}
async function openProject(path) {
  const response = waitResponse('/api/projects/open');
  await chooseNative(async () => {
    await menu(['File', 'Open Project...']);
    const discard = button('Discard changes and continue');
    await discard.waitFor({ timeout: 1200 }).catch(() => undefined);
    if (await discard.isVisible().catch(() => false)) await discard.click();
  }, path);
  return await successful(response);
}
function waitResponse(endpoint) {
  return page.waitForResponse(item => new URL(item.url()).pathname === endpoint && item.request().method() === 'POST', { timeout: 120000 });
}
async function successful(response) {
  const r = await response;
  assert.equal(r.status(), 200);
  const payload = await r.json();
  assert.equal(payload.success, true, payload.message);
  return payload;
}
async function responseAfter(endpoint, action) {
  const response = waitResponse(endpoint);
  await action();
  return await successful(response);
}
async function saveProject(path, action) {
  const response = waitResponse('/api/projects/save');
  await chooseNative(action, path, true);
  await successful(response);
  await until(() => stat(path).catch(() => null), value => !!value?.size, 'actual native archive');
  native.privateFile(path);
  return await digest(path);
}
async function verifyPlot(data, signed) {
  const plot = page.locator('.js-plotly-plot').last();
  const measured = await until(async () => plot.evaluate(graph => ({
    traces: (graph.data ?? []).map(trace => ({ x: Array.from(trace.x ?? []), y: Array.from(trace.y ?? []), name: trace.name,
      errorVisible: Boolean(trace.error_y?.visible) })),
    xTitle: graph.layout?.xaxis?.title?.text,
    yTitle: graph.layout?.yaxis?.title?.text,
    yType: graph.layout?.yaxis?.type,
  })).catch(() => null), value => value?.traces.length === (signed ? 4 : 3) && value.traces[0].x.length === 8191, 'actual full FAD plot');
  const fields = signed ? ['pds1','pds2','ptot','cs_real'] : ['pds1','pds2','ptot'];
  for (let i=0;i<fields.length;i++) {
    assert.deepEqual(measured.traces[i].x, data.freq);
    assert.deepEqual(measured.traces[i].y, data[fields[i]]);
    assert.equal(measured.traces[i].errorVisible, false);
  }
  assert.equal(measured.xTitle, 'Frequency (Hz)');
  assert.equal(measured.yType, signed ? 'linear' : 'log');
  return { traceLengths: measured.traces.map(trace => trace.x.length), xTitle: measured.xTitle,
    yTitle: measured.yTitle, yType: measured.yType, errorVisible: measured.traces.some(trace => trace.errorVisible) };
}
async function bundledSample() {
  await navigate('/data-ingestion','Data Ingestion');
  const size = waitResponse('/api/data/check-size');
  await chooseNative(() => button('Browse Files').click(), sample);
  await successful(size);
  await page.getByLabel('Event list name for ' + basename(sample), { exact: true }).fill('m82_bundled');
  await responseAfter('/api/jobs/submit-load', () => button('Load Event List').click());
  await page.getByText('m82_bundled', { exact: true }).first().waitFor({ timeout: 120000 });
  await page.getByText('3,518 events', { exact: true }).waitFor();
  await navigate('/quicklook/light-curve','Light Curve');
  await select('Event list', /^m82_bundled/);
  await field('Time bin dt (s)').fill('0.125');
  await field('Store as').fill('m82_bundled_lc');
  const lightcurve = (await responseAfter('/api/lightcurve/from-event-list', () => button('Generate').click())).data;
  assert.equal(lightcurve.time.length, 792);
  assert.equal(lightcurve.counts.reduce((sum,value)=>sum+value,0), 3415);
  await navigate('/quicklook/power-spectrum','Power Spectrum');
  await select('Event list', /^m82_bundled/);
  await field('Time bin dt (s)').fill('0.125');
  await select('Normalization', 'leahy');
  await field('Store as (optional)').fill('m82_bundled_power');
  const power = (await responseAfter('/api/spectrum/power-spectrum', () => button('Compute').click())).data;
  assert.equal(power.freq.length,395);
  const path = join(output, 'm82-bundled.srproj');
  const sha256 = await saveProject(path, () => button('Save analysis project').click());
  assert.equal(await digest(sample), evidence.sample_sha256);
  await record('bundled_m82', { lightcurve, power, archive: basename(path), sha256 });
  await page.screenshot({path:join(output,'m82-bundled-power.png')});
}
async function setSelection(label, index, lower, upper) {
  await page.getByRole('group', {name: `${label}: photons`}).getByRole('button', {name:'Energy', exact:true}).click();
  await page.getByLabel('From (keV)',{exact:true}).nth(index).fill('3');
  await page.getByLabel('To (keV)',{exact:true}).nth(index).fill('79');
  await button(`${label}: more filters`).click();
  await page.getByLabel('Time intervals (s)',{exact:true}).nth(index).fill(`${lower}, ${upper}`);
}
async function velaFad() {
  await openProject(source);
  await navigate('/quicklook/dead-time-corrections','Dead Time Corrections');
  await select('Detector 1 event list', /^FPA-aperture/);
  await select('Detector 2 event list', /^FPB-aperture/);
  const [lower, upper] = receipt.parameters.gti;
  await setSelection('Detector 1 photons', 0, lower, upper);
  await setSelection('Detector 2 photons', 1, lower, upper);
  await page.getByText(/^48,508 of /).waitFor();
  await page.getByText(/^47,312 of /).waitFor();
  await field('FAD dt (s)').fill('0.0009765625');
  await field('FAD segment size (s)').fill('16');
  await select('FAD normalization','frac');
  await field('Smoothing sigma (bins)').fill('48');
  await field('Store as (optional)').nth(1).fill('vela_measured_fad');
  assert.equal(await button('Compute FAD').isEnabled(), true);
  const pending = waitResponse('/api/deadtime/fad-correction');
  await button('Compute FAD').click();
  const response = await pending;
  const request = response.request().postDataJSON();
  const payload = await successful(Promise.resolve(response));
  const data = payload.data;
  const identity = payload.stored_result.result_id;
  assert.equal(request.output_name,'vela_measured_fad');
  assert.deepEqual(request.expected_dataset_ids,[receipt.sources['FPA-aperture'].dataset_id, receipt.sources['FPB-aperture'].dataset_id]);
  for (const selection of [request.selection_1, request.selection_2]) {
    assert.deepEqual(selection.energy_range,[3,79]);
    assert.deepEqual(selection.time_intervals,[[lower,upper]]);
  }
  assert.equal(data.n_segments,32); assert.equal(data.freq.length,8191); assert.equal(data.is_compliant,true);
  assert.equal(data.dt,receipt.parameters.dt); assert.equal(data.segment_size,16); assert.equal(data.norm,'frac'); assert.equal(data.smoothing_length,48);
  assert.ok(Math.abs(data.fad_delta-receipt.parameters.fad_delta)<2e-14);
  assert.ok(!Object.hasOwn(data,'pds1_err'));
  await page.getByText('Result ID: '+identity,{exact:true}).waitFor();
  await page.getByText('32 segments',{exact:true}).waitFor();
  await page.getByText('FAD Δ: 0.012',{exact:true}).waitFor();
  assert.ok(await page.getByText(/TT LOCAL spacecraft clock/).first().isVisible());
  const powers = await verifyPlot(data,false);
  await page.getByRole('checkbox',{name:'signed cospectrum'}).or(page.getByRole('switch',{name:'signed cospectrum'})).click();
  const signed = await verifyPlot(data,true);
  await page.screenshot({path:join(output,'vela-fad.png')});
  await record('vela_fad', { request, data, result_id: identity, powers, signed });
  const archive = join(output,'vela-fad.srproj');
  const sha256 = await saveProject(archive,()=>menu(['File','Save As...']));
  await record('vela_archive',{archive:basename(archive),sha256,result_id:identity});
  assert.equal(await digest(source),receipt.project_sha256);
  await button('Export result for vela_measured_fad (analysis result)').click();
  await page.getByRole('heading',{name:'General I/O Functionality',exact:true}).waitFor();
  await select('Format','ECSV');
  const destination = join(output,'vela-fad.ecsv');
  await chooseNative(()=>button('Choose destination').click(),destination,true);
  const exported = (await responseAfter('/api/utilities/io/export',()=>button('Export').click())).data;
  assert.equal(exported.result_id,identity); assert.equal(exported.row_count,8191); assert.equal(exported.verified,true);
  native.privateFile(destination);
  await record('vela_export',{filename:basename(destination),sha256:await digest(destination),receipt:exported});
}
async function reopenFad() {
  const archive=join(output,evidence.cases.vela_archive.archive);
  let runs=0;
  page.on('request',request=>{if(request.method()==='POST'&&new URL(request.url()).pathname==='/api/deadtime/fad-correction')runs++;});
  await openProject(archive);
  await navigate('/quicklook/dead-time-corrections','Dead Time Corrections');
  const identity=evidence.cases.vela_fad.result_id;
  await page.getByText('Result ID: '+identity,{exact:true}).waitFor();
  await page.getByText('32 segments',{exact:true}).waitFor();
  const signedControl=page.getByRole('checkbox',{name:'signed cospectrum'}).or(page.getByRole('switch',{name:'signed cospectrum'}));
  if (!(await signedControl.isChecked())) await signedControl.click();
  const plot=await verifyPlot(evidence.cases.vela_fad.data,true);
  assert.equal(runs,0);
  const copy=join(output,'vela-fad-reopened.srproj');
  const sha256=await saveProject(copy,()=>menu(['File','Save As...']));
  assert.equal(await digest(archive),evidence.cases.vela_archive.sha256);
  await record('vela_reopened',{archive:basename(copy),sha256,result_id:identity,plot,recomputations:runs});
  await page.screenshot({path:join(output,'vela-fad-reopened.png')});
}
try {
  await launch('first-run');
  if (!values['vela-only']) await bundledSample();
  await velaFad();
  await quit();
  await launch('fresh-reopen');
  await reopenFad();
  await quit();
  assert.equal(evidence.renderer_errors.length,0);
  assert.equal(await digest(source),receipt.project_sha256);
  assert.equal(await digest(sample),evidence.sample_sha256);
  assert.equal(await digest(receiptPath),evidence.source_receipt_sha256);
  await native.verifyBinding();
  evidence.complete=true; await checkpoint();
} finally {
  try { await native.cleanup(); } finally { await checkpoint(); }
}
