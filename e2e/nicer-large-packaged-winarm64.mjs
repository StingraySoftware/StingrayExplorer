/** Native Windows packaged NICER large-file bounded ingestion acceptance. */
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { execFileSync } from 'node:child_process';
import { createReadStream } from 'node:fs';
import { mkdir, readFile, stat, writeFile } from 'node:fs/promises';
import { createRequire } from 'node:module';
import { basename, dirname, isAbsolute, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { parseArgs } from 'node:util';
import { nativeWin32Picker, win32Bundle, win32Isolation, inspectWin32Processes, sameWin32Path, resolveWin32ApplicationIdentity, watchWin32ApplicationExit, expectedWin32NativeMachine } from './native-win32-picker.mjs';
import { captureProcessTree, remainingProcessTree } from './native-process-lifetime.mjs';
import { monitorFinalQuit, monitorQuitDialogs, recordApplicationProcesses, watchApplicationExit, watchFreshOpenRequests } from './native_evidence.mjs';

const sourceBytes = 4_364_369_280n;
const sourceSha = '7d4f165bf6ba07339952ccfc8ef7cb25076a018ee83f51350a50648b437aed50';
const smallSha = 'e66f8a675eccb2316c76cfa3cb8220a6d1aab23a4a959310db8271ae72ba3961';
const start = 55_950_593, count = 131_072;
const selectedName = 'nicer_large_native_selected';
const { values } = parseArgs({ options: {
  root: { type: 'string' }, 'tools-dir': { type: 'string' }, output: { type: 'string' },
  source: { type: 'string' }, 'source-verified-sha256': { type: 'string' }, 'source-transfer-receipt': { type: 'string' },
  app: { type: 'string' }, python: { type: 'string' },
  'package-executable-sha256': { type: 'string' }, 'package-asar-sha256': { type: 'string' },
  'package-backend-sha256': { type: 'string' }, 'package-backend-receipt-sha256': { type: 'string' },
  'app-manifest-sha256': { type: 'string' }, 'disconnect-inspector-on-quit': { type: 'boolean', default: false },
  'small-only': { type: 'boolean', default: false }, 'reopen-only': { type: 'boolean', default: false },
  'prior-large-output': { type: 'string' },
} });
assert.equal(process.platform, 'win32');
const expectedNativeMachine = expectedWin32NativeMachine();
const reopenOnly = values['reopen-only'];
assert.ok(!(values['small-only'] && reopenOnly), 'Choose either small-only or fresh reopen-only continuation');
assert.equal(Boolean(values['prior-large-output']), values['small-only'] || reopenOnly, 'Continuation requires the verified prior large output');
if (values['prior-large-output']) assert.ok(isAbsolute(values['prior-large-output']));
for (const key of ['root','tools-dir','output','source','source-transfer-receipt','app','python']) {
  assert.ok(values[key] && isAbsolute(values[key]), `Pass an explicit absolute Windows --${key}`);
}
for (const key of ['app-manifest-sha256','package-executable-sha256','package-asar-sha256','package-backend-sha256']) {
  assert.match(values[key] ?? '', /^[a-f0-9]{64}$/, `Bind exact --${key}`);
}
if (values['package-backend-receipt-sha256']) {
  assert.match(values['package-backend-receipt-sha256'], /^[a-f0-9]{64}$/);
}
// The copy/receipt verifies the full source once. Do not hash the multi-GB
// observation again here; the direct reader separately checks selected bytes.
assert.equal(values['source-verified-sha256'], sourceSha, 'Use the actual previously checksum-verified NICER observation');
const here = dirname(fileURLToPath(import.meta.url));
const root = resolve(values.root), output = resolve(values.output), source = resolve(values.source), python = resolve(values.python);
const requireTools = createRequire(join(resolve(values['tools-dir']), 'package.json'));
const { _electron: electron } = requireTools('playwright');
const { bundle, executable, asar, backend } = await win32Bundle(values.app);
const backendReceipt = join(dirname(backend), 'build-receipt.json');
const independentReader = join(here, 'check_native_large_winarm64.py');
const transferReceipt = resolve(values['source-transfer-receipt']);
const transferProof = JSON.parse(execFileSync(python,['-B',independentReader,'--source',source,'--source-transfer-receipt',transferReceipt,'--verify-transfer-only'],
  {encoding:'utf8',windowsHide:true}));
assert.equal(transferProof.source_sha256_previously_verified,sourceSha);
const small = join(root, 'python-backend/tests/fixtures/ni2300020114_0mpu7_cl.evt.gz');
const archived = join(output, 'large-selected.srproj');
const original = await stat(source, { bigint: true });
assert.ok(original.isFile()); assert.equal(original.size, sourceBytes);
await mkdir(output);
const cwd = join(output, 'isolated-working-directory'), toolPath = join(output, 'empty-tool-path'), profile = join(output, 'profile');
await Promise.all([cwd, toolPath, profile].map(path => mkdir(path)));
const windowsEnv = await win32Isolation(python, output);
const records = [], rendererErrors = [], windows_native_pickers = [], windows_native_processes = [];
const catalogues = new Map();
let app, child, page, applicationIdentity, applicationExitWatcher, actualApplicationExit, owned = [], getExit, lifecycle, finishDialogs;
let quitting = false, succeeded = false;
let largeProof, largeDirect, priorLarge, latestCatalogue, reopenProof, finishFreshOpen;
const button = name => page.getByRole('button', { name, exact: true });
const pause = delay => new Promise(resolve => setTimeout(resolve, delay));
async function sha(path) {
  const hash = createHash('sha256');
  for await (const chunk of createReadStream(path)) hash.update(chunk);
  return hash.digest('hex');
}
async function packageIdentity() {
  return { executable_sha256: await sha(executable), asar_sha256: await sha(asar),
    backend_sha256: await sha(backend), backend_receipt_sha256: await sha(backendReceipt),
    ...(values['app-manifest-sha256'] ? { manifest_sha256: values['app-manifest-sha256'] } : {}) };
}
const binding = await packageIdentity();
assert.equal(binding.executable_sha256, values['package-executable-sha256']);
assert.equal(binding.asar_sha256, values['package-asar-sha256']);
assert.equal(binding.backend_sha256, values['package-backend-sha256']);
if (values['package-backend-receipt-sha256']) assert.equal(binding.backend_receipt_sha256, values['package-backend-receipt-sha256']);
assert.equal(await sha(small), smallSha);
const harnessSources = Object.fromEntries(await Promise.all([
  'nicer-large-packaged-winarm64.mjs','check_native_large_winarm64.py','native-win32-picker.mjs',
  'native-win32-picker.py','native-process-lifetime.mjs','native_evidence.mjs',
].map(async name => [name, await sha(join(here,name))])));
const sourceIdentity = value => Object.fromEntries(['dev','ino','size','mtimeNs','mode','nlink'].map(key => [key, String(value[key])]));
const originalIdentity = sourceIdentity(original);
async function verifySourceUnchanged() { assert.deepEqual(sourceIdentity(await stat(source,{bigint:true})),originalIdentity); }
async function readPriorLarge(directory) {
  const checkpointPath = join(directory, 'large-qualification.json');
  const directPath = join(directory, 'independent-large-check.json');
  const archivePath = join(directory, 'large-selected.srproj');
  const prior = JSON.parse(await readFile(checkpointPath, 'utf8'));
  const direct = JSON.parse(await readFile(directPath, 'utf8'));
  assert.equal(prior.status, 'large_passed');
  assert.deepEqual(prior.rendererErrors, []);
  assert.deepEqual(prior.application_binding, binding);
  assert.deepEqual(prior.sourceIdentity, originalIdentity);
  assert.deepEqual(prior.transfer_proof, transferProof);
  assert.equal(prior.sourceUnchanged, true);
  assert.deepEqual(prior.independent_readback, direct);
  assert.deepEqual(direct.transfer_proof, transferProof);
  assert.equal(direct.source_sha256_previously_verified, sourceSha);
  assert.equal(direct.bounded_event_bytes_read, 5_111_808);
  assert.equal(direct.full_events_array_loaded, false);
  assert.equal(direct.full_source_hash_repeated, false);
  assert.equal(direct.exact_time_pi_detector_gtis, true);
  assert.equal(direct.exact_clock_and_metadata, true);
  assert.equal(direct.selected_rows, count);
  assert.equal(direct.start_index, start);
  const saved = prior.records.find(record => record.archivedSha256);
  assert.equal(saved.datasetId, direct.dataset_id);
  assert.equal(saved.archivedSha256, direct.project_sha256);
  assert.equal(await sha(archivePath), direct.project_sha256);
  return { direct, saved, checkpoint: { checkpoint_path: checkpointPath, checkpoint_sha256: await sha(checkpointPath),
    readback_path: directPath, readback_sha256: await sha(directPath), archive_path: archivePath,
    archive_sha256: direct.project_sha256, dataset_id: direct.dataset_id } };
}
if (values['small-only'] || reopenOnly) {
  priorLarge = await readPriorLarge(resolve(values['prior-large-output']));
  largeDirect = priorLarge.direct;
  largeProof = priorLarge.checkpoint;
}
async function poll(action, accept, title, timeout = 120_000) {
  const deadline = Date.now() + timeout;
  do {
    const value = await action(); if (accept(value)) return value;
    await pause(250);
  } while (Date.now() < deadline);
  throw Error(`Timed out waiting for ${title}`);
}
function captureOwned() {
  if (child && child.exitCode === null && child.signalCode === null) owned = captureProcessTree(python,child.pid,owned);
  // Playwright may own a cmd.exe launcher rather than the browser process.
  // Track the verified browser branch too, even if its wrapper exits earlier.
  if (applicationIdentity && applicationIdentity.pid !== child.pid) {
    owned = captureProcessTree(python,applicationIdentity.pid,owned);
  }
}
function processIdentities() {
  return JSON.parse(execFileSync(python,['-B','-c',`
import json, psutil, sys
root = psutil.Process(int(sys.argv[1]))
assert root.create_time() == float(sys.argv[2])
identities = []
for process in [root, *root.children(recursive=True)]:
    try:
        identities.append(dict(pid=process.pid, created=process.create_time(), executable=process.exe()))
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        pass
print(json.dumps(identities))
`,String(applicationIdentity.pid),String(applicationIdentity.created)],{encoding:'utf8',windowsHide:true}));
}
async function confirmNativeProcesses() {
  applicationIdentity = await resolveWin32ApplicationIdentity(app,child.pid,python,executable);
  assert.equal(applicationIdentity.launcher.pid,child.pid);
  assert.ok(sameWin32Path(applicationIdentity.executable,executable));
  assert.equal(applicationIdentity.process_machine,0); assert.equal(applicationIdentity.native_machine,expectedNativeMachine);
  // Keep the OS-created identities for both owned roots; never confuse a
  // recycled PID with the launcher or its proven Electron descendant.
  for (const {pid,created} of [applicationIdentity.launcher,applicationIdentity]) {
    if (!owned.some(item=>item.pid===pid&&item.created===created)) owned.push({pid,created});
  }
  applicationExitWatcher = await watchWin32ApplicationExit(applicationIdentity,python,output);
  const identities = await poll(processIdentities, items => items.some(item => sameWin32Path(item.executable,backend)), 'actual packaged native backend descendant');
  const rootIdentity = identities.find(item => item.pid===applicationIdentity.pid);
  assert.ok(rootIdentity && rootIdentity.created===applicationIdentity.created && sameWin32Path(rootIdentity.executable,executable));
  const selected = identities.filter(item=>item.pid!==applicationIdentity.pid&&sameWin32Path(item.executable,backend));
  assert.ok(selected.length);
  const observed = inspectWin32Processes(python,selected);
  assert.equal(observed.length,selected.length);
  windows_native_processes.push({role:'application',...applicationIdentity});
  for (const item of observed) {
    assert.equal(item.process_machine,0); assert.equal(item.native_machine,expectedNativeMachine);
    windows_native_processes.push({role:'backend',...item});
  }
  captureOwned();
}
function report(status, extra = {}) {
  return { status, observationId:'1200120106', sourcePath:source, sourceSha256PreviouslyVerified:sourceSha,
    sourceIdentity:originalIdentity, transfer_proof:transferProof, application_version: '2.0.0-alpha.1', records, rendererErrors,
    application_binding:binding, harness_sources:harnessSources, windows_native_processes, windows_native_pickers,
    ...(actualApplicationExit ? { windows_application_exit:actualApplicationExit } : {}), ...extra };
}
async function checkpoint() { await writeFile(join(output,'qualification-progress.json'),JSON.stringify(report('running'),null,2)); }
async function pick(path, action, save=false, options={}) {
  assert.ok(applicationIdentity,'Actual native Electron identity must be verified before picker interaction');
  const receipt = await nativeWin32Picker(python,applicationIdentity.pid,path,action,save,options);
  windows_native_pickers.push(receipt); await checkpoint();
  return receipt;
}
async function selected(path) {
  const response = page.waitForResponse(item=>new URL(item.url()).pathname==='/api/data/check-size'&&item.request().method()==='POST',{timeout:180_000});
  const denied = page.getByText(/^Could not open the granted file dialog:/).first();
  const denial = denied.waitFor({timeout:180_000}).then(async()=>({denied:await denied.innerText()}));
  // Neither the opaque read grant nor request headers are read by this harness.
  const accepted = response.then(async item=>({response:await item.json(),status:item.status()}));
  const outcome = Promise.race([accepted,denial]);
  outcome.catch(()=>{});
  await pick(path,()=>button('Browse Files').click());
  const result = await outcome;
  if (result.denied) {
    records.push({nativeGrantRejected:result.denied,path}); await checkpoint();
    throw Error('Actual Windows file grant rejected: '+result.denied);
  }
  assert.equal(result.status,200); assert.equal(result.response.success,true,result.response.message);
  await page.getByText(basename(path),{exact:true}).waitFor();
  return result.response.data;
}
async function menu(labels) {
  await app.evaluate(({Menu},names)=>{
    let choices=Menu.getApplicationMenu()?.items??[],item;
    for (const name of names) {
      item=choices.find(entry=>entry.label.replaceAll('&','')===name);
      if(!item) throw Error(`Missing native menu ${name}`);
      choices=item.submenu?.items??[];
    }
    if(!item?.enabled)throw Error(`Disabled native menu ${names.join('/')}`);
    item.click();
  },labels);
}
async function saveProject(path) {
  const pending=page.waitForResponse(item=>new URL(item.url()).pathname==='/api/projects/save'&&item.request().method()==='POST',{timeout:180_000});
  await pick(path,()=>menu(['File','Save As...']),true);
  const response=await pending; assert.equal(response.status(),200);
  const result=await response.json(); assert.equal(result.success,true,result.message);
  await poll(()=>button('Save analysis project').isEnabled(),Boolean,'project save acknowledgement');
  assert.ok((await stat(path)).size>0);
  return result.data;
}
async function reopenVerifiedLarge() {
  const prior = priorLarge.saved;
  const archive = largeProof.archive_path;
  const archiveIdentity = sourceIdentity(await stat(archive,{bigint:true}));
  assert.equal(prior.catalogue.dataset_id,largeDirect.dataset_id);
  assert.ok(prior.saveReceipt?.backend_session_id);
  assert.equal(await sha(archive),largeProof.archive_sha256);
  finishFreshOpen = watchFreshOpenRequests(page);
  const pending = page.waitForResponse(item=>new URL(item.url()).pathname==='/api/projects/open'&&item.request().method()==='POST',{timeout:180_000});
  await pick(archive,()=>menu(['File','Open Project...']),false,{title:'Open analysis project'});
  const response = await pending; assert.equal(response.status(),200);
  const opened = await response.json(); assert.equal(opened.success,true,opened.message);
  assert.equal(opened.data.was_empty,true); assert.equal(opened.data.merged,false);
  assert.deepEqual(opened.data.counts,{event_data:1,lightcurve_data:0,spectrum_data:0,analysis_results:0});
  assert.ok(opened.data.backend_session_id);
  assert.notEqual(opened.data.backend_session_id,prior.saveReceipt.backend_session_id);
  assert.equal(opened.data.compatibility.cross_version,false);
  assert.equal(opened.data.compatibility.source_stingray_version,largeDirect.stingray_version);
  assert.equal(opened.data.compatibility.runtime_stingray_version,largeDirect.stingray_version);
  await poll(()=>button('Save analysis project').isEnabled(),Boolean,'project reopen acknowledgement');
  await page.evaluate(()=>{location.hash='/data-ingestion';});
  await page.getByRole('heading',{name:'Data Ingestion',exact:true}).waitFor();
  await page.getByText(selectedName,{exact:true}).first().waitFor();
  await page.getByText(`${count.toLocaleString('en-US')} events`,{exact:true}).waitFor();
  const catalogue = await poll(()=>latestCatalogue,items=>Array.isArray(items)&&items.some(item=>item.dataset_id===largeDirect.dataset_id),'fresh restored event catalogue');
  // Includes exact saved dataset identity, calibration, lineage, GTI provenance,
  // timing warnings, count/range and detector/channel presence.
  assert.deepEqual(catalogue,[prior.catalogue]);

  const previewResponse = page.waitForResponse(item=>new URL(item.url()).pathname===`/api/data/${selectedName}/full-preview`&&item.request().method()==='GET',{timeout:120_000});
  const row = page.getByRole('listitem').filter({hasText:selectedName});
  await row.getByRole('button',{name:'Full preview with all attributes'}).click();
  const inspected = await previewResponse; assert.equal(inspected.status(),200);
  assert.equal(new URL(inspected.url()).searchParams.get('expected_dataset_id'),largeDirect.dataset_id);
  const payload = await inspected.json(); assert.equal(payload.success,true,payload.message);
  const preview = payload.data;
  assert.equal(preview.dataset_id,largeDirect.dataset_id); assert.equal(preview.name,selectedName);
  assert.equal(preview.n_events,count); assert.equal(preview.gti_count,largeDirect.gtis);
  assert.deepEqual(preview.time_range,prior.catalogue.time_range);
  assert.equal(preview.times_preview[0],Number(largeDirect.first_time));
  assert.equal(preview.times_preview.length,10);
  assert.equal(preview.mjdref,Number(largeDirect.mjdref));
  assert.equal(String(preview.mission).toLowerCase(),'nicer');
  assert.equal(String(preview.instrument).toLowerCase(),'xti');
  assert.equal(String(preview.timesys).toLowerCase(),'tdb');
  assert.equal(String(preview.timeref).toLowerCase(),'solarsystem');
  assert.equal(String(preview.ephem).toLowerCase().replace(/^jpl-/,''),'de430');
  assert.ok(preview.detector_id&&preview.has_pi&&preview.has_energy);
  assert.deepEqual(preview.calibration,prior.catalogue.calibration);
  // The earlier independent bounded source check verified every selected row
  // and actual PI extrema. Verify the reopened display's retained channel and
  // energy values without another original FITS traversal.
  assert.deepEqual(preview.pi_range,[20,1466]);
  assert.equal(preview.pi_preview.length,10); assert.equal(preview.energy_preview.length,10);
  for(const [index,channel] of preview.pi_preview.entries()) {
    assert.ok(Math.abs(preview.energy_preview[index]-channel/100)<=largeDirect.energy_absolute_tolerance_kev);
  }
  const header = preview.header_info.raw_header;
  assert.equal(preview.header_info.obs_id,'1200120106');
  for(const [key,value] of Object.entries(largeDirect.clock)) {
    assert.ok(Object.hasOwn(header,key),`Missing restored FITS card ${key}`);
    assert.equal(typeof value==='number'?Number(header[key].replace(/[dD]/,'E')):header[key],value,key);
  }
  assert.equal(Number(header.NAXIS2),largeDirect.total_source_rows);
  assert.equal(header.CHECKSUM,'5hUIAhRI6hRIAhRI'); assert.equal(header.DATASUM.trim(),'912601707');
  const dialog = page.getByRole('dialog');
  await dialog.getByText(`Full Preview: ${selectedName}`,{exact:true}).waitFor();
  await dialog.getByRole('tab',{name:'Header',exact:true}).click();
  await dialog.getByText('1200120106',{exact:true}).first().waitFor();
  await page.screenshot({path:join(output,'fresh-reopened-nicer-header.png')});
  await button('Close full preview').click(); await dialog.waitFor({state:'hidden'});
  await page.screenshot({path:join(output,'fresh-reopened-nicer-catalogue.png')});
  assert.deepEqual(sourceIdentity(await stat(archive,{bigint:true})),archiveIdentity);
  assert.equal(await sha(archive),largeProof.archive_sha256);
  await verifySourceUnchanged();
  return {archive_path:archive,archive_sha256:largeProof.archive_sha256,archive_identity:archiveIdentity,
    saved_backend_session_id:prior.saveReceipt.backend_session_id,reopened_backend_session_id:opened.data.backend_session_id,
    compatibility:opened.data.compatibility,counts:opened.data.counts,was_empty:opened.data.was_empty,merged:opened.data.merged,
    exact_catalogue:catalogue[0],preview:{dataset_id:preview.dataset_id,n_events:preview.n_events,gti_count:preview.gti_count,
      mjdref:preview.mjdref,mission:preview.mission,instrument:preview.instrument,timesys:preview.timesys,timeref:preview.timeref,
      ephem:preview.ephem,time_range:preview.time_range,times_preview:preview.times_preview,pi_preview:preview.pi_preview,
      energy_preview:preview.energy_preview,pi_range:preview.pi_range,header_clock:Object.fromEntries(Object.keys(largeDirect.clock).map(key=>[key,header[key]])),
      header_checksum:header.CHECKSUM,header_datasum:header.DATASUM},
    api_post_paths:finishFreshOpen(),original_fits_reread:false};
}
async function partialControls(recommended, firstRow, selectedRows) {
  const checkbox=page.getByRole('checkbox',{name:'Partial loading'});
  if(!await checkbox.isVisible())await button('Advanced Options').click();
  await checkbox.waitFor();
  if(recommended)assert.equal(await checkbox.isChecked(),true);
  if(!await checkbox.isChecked())await checkbox.check();
  const mode = page.getByRole('combobox', { name: 'Loading Mode' });
  await mode.waitFor();
  await mode.click();
  await page.getByRole('option',{name:'Load by Event Count'}).click();
  await page.getByLabel('Start Index').fill(String(firstRow));
  await page.getByLabel('Event Count').fill('0');
  assert.equal(await button('Load Event List').isDisabled(),true);
  await page.getByLabel('Event Count').fill(String(selectedRows));
  assert.equal(await button('Load Event List').isEnabled(),true);
}
async function load(name, rows, timeout) {
  const pending=page.waitForResponse(item=>new URL(item.url()).pathname==='/api/jobs/submit-load'&&item.request().method()==='POST',{timeout:180_000});
  const begin=performance.now(); await button('Load Event List').click();
  const response=await pending; assert.equal(response.status(),200);
  const payload=await response.json(); assert.equal(payload.success,true,payload.message);
  assert.ok(payload.data?.id); captureOwned();
  records.push({name,job_id:payload.data.id,admission_status:payload.data.status}); await checkpoint();
  // A local file-load job runs in the packaged backend's actual job executor.
  // Completion is independently proven by the retained catalogue and archive.
  await page.getByText(`${rows.toLocaleString('en-US')} events`,{exact:true}).waitFor({timeout});
  await page.getByText(name,{exact:true}).first().waitFor({timeout:120_000});
  const catalogue=await poll(()=>catalogues.get(name),item=>Boolean(item?.dataset_id),'actual completed event catalogue');
  assert.equal(catalogue.n_events,rows); assert.ok(catalogue.has_pi&&catalogue.has_energy);
  captureOwned();
  return {job_id:payload.data.id,elapsed_ms:Math.round(performance.now()-begin),catalogue};
}
async function quit() {
  captureOwned(); quitting=true;
  const requested=page.evaluate(()=>window.electronAPI.quitApplication()).catch(()=>undefined);
  await poll(async()=>{
    if(child.exitCode!==null||child.signalCode!==null)return true;
    const discard=button('Discard changes and continue');
    if(await discard.isVisible().catch(()=>false)&&await discard.isEnabled().catch(()=>false)){
      await discard.click({timeout:5000}).catch(error=>{if(child.exitCode===null&&!page.isClosed())throw error;});
    }
    return false;
  },Boolean,'normal packaged application quit',90_000);
  await requested; assert.equal(child.exitCode,0); assert.equal(child.signalCode,null);
  // The wrapper exit is retained independently from the verified native
  // Electron browser's OS wait handle and exit code.
  assert.ok(applicationExitWatcher);
  actualApplicationExit=await applicationExitWatcher.wait();
  const nativeExit=JSON.parse(await readFile(join(output,'windows-application-exit.json'),'utf8'));
  assert.deepEqual(nativeExit,actualApplicationExit);
  assert.equal(nativeExit.pid,applicationIdentity.pid); assert.equal(nativeExit.created,applicationIdentity.created);
  assert.ok(sameWin32Path(nativeExit.executable,executable));
  assert.equal(nativeExit.process_machine,0); assert.equal(nativeExit.native_machine,expectedNativeMachine);
  assert.equal(nativeExit.code,0); assert.equal(nativeExit.signal,null);
  await poll(()=>remainingProcessTree(python,owned),remaining=>remaining.length===0,'captured owned processes exit',30_000);
  const dialogs=await finishDialogs(); const exit=getExit(); assert.ok(exit);
  const inventory=recordApplicationProcesses(python,output,exit,owned);
  return { exit, native_application_exit:nativeExit, inventory, dialogs, lifecycle_markers:lifecycle.markers };
}
try {
  app=await electron.launch({executablePath:executable,cwd,args:[`--user-data-dir=${profile}`],chromiumSandbox:true,timeout:240_000,
    env:{...windowsEnv,PATH:toolPath,LANG:'en_US.UTF-8',NODE_ENV:'development',ELECTRON_RENDERER_URL:'http://127.0.0.1:1/must-not-be-used'}});
  child=app.process(); getExit=watchApplicationExit(child,output);
  lifecycle=await monitorFinalQuit(app,output,values['disconnect-inspector-on-quit']);
  page=await app.firstWindow(); page.setDefaultTimeout(60_000);
  finishDialogs=monitorQuitDialogs(page,lifecycle.markers,()=>quitting);
  page.on('pageerror',error=>rendererErrors.push(String(error)));
  page.on('response',async response=>{
    const path=new URL(response.url()).pathname;
    if(path!=='/api/data/'||response.request().method()!=='GET')return;
    try {const payload=await response.json();if(payload.success&&Array.isArray(payload.data)){
      latestCatalogue=payload.data; for(const item of latestCatalogue)catalogues.set(item.name,item);
    }}
    catch{/* A cancelled response provides no completed catalogue. */}
  });
  await page.waitForURL(url=>url.protocol==='file:');
  await poll(()=>page.evaluate(()=>window.electronAPI.getBackendStatus()),status=>status.phase==='ready','packaged authenticated backend',240_000);
  const shell=await app.evaluate(({app})=>({isPackaged:app.isPackaged,appPath:app.getAppPath(),executable:process.execPath,architecture:process.arch,
    cwd:process.cwd(),userData:app.getPath('userData'),sessionData:app.getPath('sessionData'),hasNoSandbox:app.commandLine.hasSwitch('no-sandbox')}));
  assert.equal(shell.isPackaged,true); assert.equal(shell.architecture,process.arch); assert.equal(shell.hasNoSandbox,false);
  assert.ok(sameWin32Path(shell.appPath,asar)&&sameWin32Path(shell.executable,executable)&&sameWin32Path(shell.cwd,cwd)&&sameWin32Path(shell.userData,profile)&&sameWin32Path(shell.sessionData,profile));
  assert.equal(await page.evaluate(()=>window.electronAPI.isDev()),false);
  assert.equal(await page.evaluate(()=>window.electronAPI.getAppVersion()),'2.0.0-alpha.1');
  await confirmNativeProcesses(); records.push({shell,bundle});await checkpoint();
  if (!reopenOnly) {
    await page.evaluate(()=>{location.hash='/data-ingestion';});
    await page.getByRole('heading',{name:'Data Ingestion',exact:true}).waitFor();
  }
  if (reopenOnly) {
    records.push({ prior_large_qualification: largeProof, fresh_reopen_only: true });
    await checkpoint();
    reopenProof = await reopenVerifiedLarge();
    records.push({ fresh_project_reopen: reopenProof }); await checkpoint();
  } else if (!values['small-only']) {
    const size=await selected(source);
    assert.equal(size.file_size_bytes,Number(sourceBytes));
    await page.getByText(`${(size.file_size_bytes/1024**3).toFixed(2)} GB`,{exact:true}).waitFor();
    await page.getByText(size.risk_level.toUpperCase(),{exact:true}).waitFor();
    await partialControls(size.recommend_lazy,start,count);
    await page.getByLabel('Event list name for '+basename(source)).fill(selectedName);
    await page.getByLabel('Additional Columns',{exact:true}).fill('DET_ID');
    await page.screenshot({path:join(output,'large-partial-selection.png')});
    records.push({observationId:'1200120106',verifiedDecodedSha256:sourceSha,decodedBytes:size.file_size_bytes,risk:size.risk_level,
      recommendedPartial:size.recommend_lazy,estimatedMemoryMB:size.estimated_memory_mb,availableMemoryMB:size.memory_info.available_mb,start,selectedRows:count});
    await checkpoint();
    const large=await load(selectedName,count,900_000);
    assert.equal(large.catalogue.has_detector_id,true);
    await page.screenshot({path:join(output,'large-native-worker.png')});
    const saveReceipt=await saveProject(archived);
    records.push({observationId:'1200120106',worker:'completed',selectedRows:count,start,...large,
      datasetId:large.catalogue.dataset_id,archivedSha256:await sha(archived),saveReceipt});
    await checkpoint();
    // Seal actual large scientific proof before starting any separate small control.
    largeDirect = JSON.parse(execFileSync(python, ['-B', independentReader, '--root', root,
      '--source', source, '--output', output, '--receipt', join(output, 'qualification-progress.json'),
      '--source-transfer-receipt', transferReceipt],
    { encoding: 'utf8', windowsHide: true, maxBuffer: 2 * 1024 * 1024, timeout: 180_000 }));
    assert.equal(largeDirect.dataset_id, large.catalogue.dataset_id);
    assert.equal(largeDirect.exact_time_pi_detector_gtis, true);
    assert.equal(largeDirect.exact_clock_and_metadata, true);
    await verifySourceUnchanged();
    assert.deepEqual(rendererErrors, []);
    const checkpointPath = join(output, 'large-qualification.json');
    await writeFile(checkpointPath, JSON.stringify(report('large_passed', {
      independent_readback: largeDirect, sourceUnchanged: true,
    }), null, 2), { flag: 'wx' });
    const verified = await readPriorLarge(output);
    largeProof = verified.checkpoint;
    if (await button('Clear All').isVisible()) await button('Clear All').click();
  } else {
    records.push({ prior_large_qualification: largeProof, fresh_small_only: true });
    await checkpoint();
  }
  await verifySourceUnchanged();
  if (!reopenOnly) {
    const smallSize=await selected(small);
    assert.equal(smallSize.file_size_bytes,2_032_317);
    const smallName='nicer_native_selected';
    await page.getByLabel('Event list name for '+basename(small)).fill(smallName);
    await partialControls(smallSize.recommend_lazy,1000,128);
    const smallResult=await load(smallName,128,180_000);
    await page.screenshot({path:join(output,'native-slice.png')});
    records.push({observationId:'2300020114',verifiedSourceSha256:smallSha,selectedRows:128,start:1000,nativeWorker:'completed',...smallResult});
    await checkpoint();
  }
  const shutdown=await quit(); assert.deepEqual(rendererErrors,[]);
  if (reopenOnly) {
    assert.deepEqual(finishFreshOpen(),['/api/projects/open']);
    assert.deepEqual(sourceIdentity(await stat(largeProof.archive_path,{bigint:true})),reopenProof.archive_identity);
  }
  await verifySourceUnchanged(); assert.equal(await sha(small),smallSha);
  assert.deepEqual(await packageIdentity(),binding);
  for(const [name,digest] of Object.entries(harnessSources))assert.equal(await sha(join(here,name)),digest);
  assert.ok(largeProof && largeDirect);
  for (const [path, digest] of [[largeProof.checkpoint_path, largeProof.checkpoint_sha256],
    [largeProof.readback_path, largeProof.readback_sha256], [largeProof.archive_path, largeProof.archive_sha256]]) {
    assert.equal(await sha(path), digest);
  }
  await writeFile(join(output, 'qualification.json'), JSON.stringify(report('passed', {
    shutdown, large_qualification: largeProof, independent_readback: largeDirect, sourceUnchanged: true,
    fresh_small_only: values['small-only'], ...(reopenOnly ? { fresh_reopen_only:true, fresh_project_reopen:reopenProof } : {}),
  }), null, 2), { flag: 'wx' });
  succeeded = true;
  console.log(reopenOnly ? `Actual Windows ${process.arch} NICER saved 131072 rows freshly reopened without recomputation`
    : `Actual Windows ${process.arch} NICER 131072 selected rows and 128-row control passed`,
    JSON.stringify({ archive: largeProof.archive_path, dataset_id: largeDirect.dataset_id, fresh_small_only: values['small-only'], fresh_reopen_only:reopenOnly }));
} catch(error) {
  if(page&&!page.isClosed())await page.screenshot({path:join(output,'failure.png')}).catch(()=>{});
  let failureShutdown;
  if (largeProof && finishDialogs && !quitting && child.exitCode === null && child.signalCode === null) {
    try { failureShutdown = await quit(); }
    catch (quitError) { failureShutdown = { error: String(quitError) }; }
  }
  await writeFile(join(output, 'qualification.json'), JSON.stringify(report('failed', {
    error: String(error), ...(largeProof ? { large_qualification: largeProof, independent_readback: largeDirect } : {}),
    ...(failureShutdown ? { shutdown: failureShutdown } : {}),
  }), null, 2), { flag: 'wx' });
  throw error;
} finally {
  try {
    if(app&&!succeeded) {
      try{captureOwned();}catch{/* Owned root may already have exited. */}
      if(child&&child.exitCode===null&&child.signalCode===null){
        await Promise.race([app.close().catch(()=>{}),pause(5000)]);
        if(child.exitCode===null&&child.signalCode===null)child.kill();
      }
      if(owned.length)assert.deepEqual(remainingProcessTree(python,owned,true),[],'Owned actual Windows children must exit');
    }
  } finally {
    if(applicationExitWatcher)await applicationExitWatcher.stop();
  }
}
