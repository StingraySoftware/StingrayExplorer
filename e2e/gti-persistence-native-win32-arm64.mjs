/** Actual native Windows GTI threshold, mask, persistence and catalogue controls. */
import assert from 'node:assert/strict';
import { mkdir, readFile, stat, writeFile } from 'node:fs/promises';
import { createRequire } from 'node:module';
import { basename, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { parseArgs } from 'node:util';
import { gunzipSync } from 'node:zlib';
import { nativeWindowsOptions, win32MissionSession, fileDigest } from './win32-mission-native.mjs';
import { expectedWin32NativeMachine } from './native-win32-picker.mjs';

const { values } = parseArgs({ options: { ...nativeWindowsOptions, 'package-version': { type: 'string' } } });
assert.equal(process.platform, 'win32');
const architectureLabel = expectedWin32NativeMachine() === 0xaa64 ? 'ARM64' : 'x64';
assert.ok(values.output, 'Pass an unused absolute private output directory');
const out = resolve(values.output);
const report = { source: 'actual RXTE PCA M82_ULX original 2009-12-18 observation; native decoded measured FITS', curves: {}, products: {}, plots: {}, checks: [], errors: [] };
report.renderer_errors = report.errors;
report.driver_sha256 = await fileDigest(fileURLToPath(import.meta.url));
const native = await win32MissionSession(values, report);
const source = join(native.bundle.bundle, 'resources/files/data/xte_gx_test.evt.gz');
const sourceSha = '34fe9cbfe71bf89b5bec24e93adc113557c3a09349e90f51476beb8a24bfbf6d';
const decodedSha = 'eacf49b9740968dc591f66e25fea32f9657812f381f3acb6c2ada221f22a3aaf';
const sha = fileDigest;
assert.equal(await sha(source), sourceSha);
await mkdir(out);
const input = join(out, 'm82.evt');
await writeFile(input, gunzipSync(await readFile(source)), { flag: 'wx' });
assert.equal(await sha(input), decodedSha);
report.source_sha256 = sourceSha; report.decoded_fits_sha256 = decodedSha;
const { _electron: electron } = createRequire(join(resolve(values['tools-dir']), 'package.json'))('playwright');
let app, page, child; let success = false;
const pause = ms => new Promise(resolve => setTimeout(resolve, ms));
function record(name,detail={}) { report.checks.push({name,detail}); console.log('PASS',name); }
async function poll(action,test,title,timeout=120_000){const end=Date.now()+timeout; do {const value=await action(); if(test(value)) return value; await pause(150);} while(Date.now()<end); throw Error('Timed out waiting for '+title);}
const button=(name,scope=page)=>scope.getByRole('button',{name,exact:true});
const field=(name,scope=page)=>scope.getByLabel(name,{exact:true});
const heading=name=>page.getByRole('heading',{name,exact:true});
const status=()=>page.evaluate(()=>window.electronAPI.getBackendStatus());
async function menu(labels){await app.evaluate(({Menu},path)=>{let options=Menu.getApplicationMenu()?.items??[],item; for(const label of path){item=options.find(candidate=>candidate.label.replaceAll('&','')===label); if(!item) throw Error('Missing native menu '+label); options=item.submenu?.items??[];} if(!item?.enabled) throw Error('Disabled native menu '+path.join('/')); item.click();},labels);}
async function navigate(route,title){await page.evaluate(path=>{location.hash=path;},route); await heading(title).waitFor();}
async function select(label,option,scope=page){const control=scope.getByRole('combobox',{name:label,exact:true}); await control.click(); const item=page.getByRole('option',{name:option,...(typeof option==='string'?{exact:true}:{})}); await item.focus(); await item.press('Enter'); await poll(async()=> (await control.textContent())?.trim()??'', text=>typeof option==='string'?text===option:option.test(text),'selection '+label,30_000);}
async function responseAfter(endpoint,action,science=true){const [response]=await Promise.all([page.waitForResponse(item=>new URL(item.url()).pathname===endpoint&&item.request().method()==='POST',{timeout:150_000}),action()]); const payload=await response.json(); assert.equal(response.status(),200,endpoint); assert.equal(payload.success,true,payload.message); return science?{payload,request:response.request().postDataJSON()}:{payload};}
const id=r=>r.payload.stored_result?.result_id??r.payload.data.result_id;
async function capture(scope){return await scope.locator('.js-plotly-plot').evaluateAll(elements=>elements.map(e=>({x:e.layout?.xaxis?.title?.text,y:e.layout?.yaxis?.title?.text,traces:e.data?.map(t=>({x:t.x?Array.from(t.x):null,y:t.y?Array.from(t.y):null,base:t.base?Array.from(t.base):null,z:t.z??null,error_y:t.error_y?.array?Array.from(t.error_y.array):null,name:t.name, type:t.type,marker:t.marker??null,colorbar:t.colorbar??null}))})));}
async function plotted(scope,predicate,title){return poll(()=>capture(scope).catch(()=>[]),predicate,title,30_000);}
const tab = name => page.getByRole('tab',{name,exact:true});
const blank=label=>poll(()=>page.getByRole('combobox',{name:label,exact:true}).textContent(),v=>!v.replace(/\s|\u200b/g,''),'cleared '+label,30_000);
const chooseEvent=(label,name)=>select(label,new RegExp(`^${name} (?:\\()`));
const requests=[]; const catalog=new Map();
const scientific = async (endpoint,label,expected) => {
 const result=await responseAfter('/api/utilities/gti/'+endpoint,()=>button(label).click());
 assert.equal(result.request.expected_dataset_id,expected); assert.equal(result.payload.data.source_dataset_id,expected); return result.payload.data;
};
async function load(name){
 await navigate('/data-ingestion','Data Ingestion'); await chooser(input,()=>button('Browse Files').click(),false);
 await field('Event list name for '+basename(input)).fill(name);
 await button('Load Event List').click();
 await page.getByText(name,{exact:true}).first().waitFor();
 const d=await poll(()=>catalog.get(name),v=>Boolean(v?.dataset_id),'measured catalogue '+name,120_000); assert.equal(d.n_events,3518);return d;
}
const requested='503797844, 503797860\n503797880, 503797900';
const draft='503797850, 503797860\n503797880, 503797898';
async function goGti(){await navigate('/utilities/gti','GTI Functionality');}

async function chooser(path, action, save = false, title) {
  const receipt = await native.picker(action, path, save, title);
  return receipt;
}
async function checkpointEvidence() { await writeFile(join(out, 'native-evidence.json'), JSON.stringify(report, null, 2)); }
async function launch(profile) {
  ({ app, page, child } = await native.launch(electron, profile));
  catalog.clear(); page.setDefaultTimeout(45_000);
  page.on('pageerror', error => report.errors.push(String(error)));
  page.on('request', request => { if (request.method() === 'POST') requests.push(new URL(request.url()).pathname); });
  page.on('response', async response => {
    if (new URL(response.url()).pathname === '/api/data/' && response.request().method() === 'GET') {
      try { const payload = await response.json(); if (payload.success && Array.isArray(payload.data)) { catalog.clear(); for (const data of payload.data) catalog.set(data.name, data); } }
      catch { /* The actual catalog might be refreshing during shutdown. */ }
    }
  });
  const ready = await poll(status, value => value?.phase === 'ready', 'actual packaged backend ready', 180_000);
  await native.ready(); native.capture();
  const version = await page.evaluate(() => window.electronAPI.getAppVersion());
  if (values['package-version']) assert.equal(version, values['package-version']);
  report.application_version = version;
  record(`actual Windows ${architectureLabel} packaged app and sandboxed backend ready`, { profile, generation: ready.generation });
}
async function quit() {
  native.capture();
  const requested = app.evaluate(({ app }) => app.quit()).catch(error => { if (child.exitCode === null) throw error; });
  await poll(async () => {
    if (child.exitCode !== null) return child.exitCode;
    if (!page.isClosed()) {
      const discard = button('Discard changes and continue');
      if (await discard.isVisible().catch(() => false) && await discard.isEnabled().catch(() => false)) {
        await discard.click({ timeout: 5000 }).catch(error => { if (child.exitCode === null && !page.isClosed()) throw error; });
      }
    }
    return child.exitCode;
  }, value => value === 0, 'normal actual native exit', 90_000);
  await requested; assert.equal(child.signalCode, null); await native.finish();
}

try {
 await launch('first-profile');
 const parent=await load('gti_parent'); report.parent=parent; const old=await load('gti_reused'); report.old=old; assert.notEqual(old.dataset_id,parent.dataset_id); record('native genuine FITS imported twice with distinct identities',{parent:parent.dataset_id,old:old.dataset_id});
 await navigate('/quicklook/light-curve','Light Curve'); await chooseEvent('Event list','gti_parent');
 await field('Time bin dt (s)').fill('0.5'); await field('Store as').fill('gti_lc');
 const curve=await responseAfter('/api/lightcurve/from-event-list',()=>button('Generate').click()); report.curves.gti_lc=curve; const curveId=id(curve); assert.ok(curveId); assert.equal(curve.request.expected_dataset_id,parent.dataset_id); assert.equal(curve.payload.data.dt,.5); assert.equal(curve.payload.data.n_bins,198); record('actual measured half-second curve', {curveId});
 await goGti(); await tab('Conditions & tables').click(); await select('Interval source','Light curve condition'); await select('Condition light curve',/^gti_lc/); await select('Bin quantity','Rate (counts/s)');
 const create=button('Create GTI table'); assert.ok(await create.isDisabled()); await field('Minimum (inclusive)').fill('24'); await field('Maximum (exclusive)').fill('24'); assert.ok(await create.isDisabled()); await page.getByText('Enter finite bounds in increasing order.').waitFor(); await field('Maximum (exclusive)').fill('40');
 for(const [name,value] of [['Trim start (s)','0.125'],['Trim stop (s)','0.125'],['Minimum duration (s)','0.75']])await field(name).fill(value);
 const condition=await responseAfter('/api/utilities/gti/condition',()=>create.click()); report.products.condition=condition; const table=condition.payload.data; assert.equal(table.metadata.condition.expected_result_id,curveId); assert.equal(table.provenance.input_source.result_id,curveId); assert.equal(table.interval_count,28); assert.equal(table.total_exposure_s,50.5);
 const rendered=page.getByRole('table',{name:'GTI table — exact intervals'}); await rendered.waitFor(); report.tableText=await rendered.innerText(); report.plots.threshold=await plotted(page,rows=>rows.some(p=>p.x==='Mission/relative time (s)'&&p.y==='Interval index'),'exact threshold plot'); await page.screenshot({path:join(out,'threshold.png')});
 await field('Minimum (inclusive)').fill('26'); await page.getByText('gti_lc · rate in [24, 40)',{exact:true}).waitFor();
 const checkpoint=join(out,'threshold-checkpoint.srproj'); await responseAfter('/api/projects/save',()=>chooser(checkpoint,()=>menu(['File','Save As...']),true,'Save analysis project'),false); await poll(()=>button('Save analysis project').isEnabled(),Boolean,'threshold checkpoint acknowledged'); report.thresholdCheckpoint={sha:await sha(checkpoint)}; native.privateFile(checkpoint); await checkpointEvidence(); record('actual threshold checkpoint saved before native CSV chooser');
 const csv=join(out,'windows.csv'); const export0=await responseAfter('/api/utilities/gti/table/export',()=>chooser(csv,()=>button('Export GTI CSV').click(),true,'Export GTI table'),false); report.products.export=export0.payload.data; assert.ok(export0.payload.data.verified); assert.equal(export0.payload.data.sha256,await sha(csv));
 await select('Interval source','Import CSV'); const imported=await responseAfter('/api/utilities/gti/table/import',()=>chooser(csv,()=>button('Import GTI CSV').click(),false,'Import GTI table'),false); report.products.imported=imported.payload.data; assert.deepEqual(imported.payload.data.intervals,table.intervals); assert.deepEqual(imported.payload.data.metadata,table.metadata); assert.equal(imported.payload.data.provenance.input_source.sha256,await sha(csv)); record('native threshold table validates bounds and exports/imports identical intervals, metadata and digest');
 await tab('Inspection').click(); await chooseEvent('Event list to inspect','gti_parent'); report.products.inspection=await scientific('inspect','Inspect effective GTIs',parent.dataset_id);
 await tab('Mask & save').click(); await chooseEvent('Source event list','gti_reused'); assert.ok(await button('Use inspected effective GTIs from gti_parent').isDisabled()); await page.getByText(/Those inspected GTIs belong to gti_parent/).waitFor(); await chooseEvent('Source event list','gti_parent'); assert.ok(await button('Use inspected effective GTIs from gti_parent').isEnabled());
 await field('Requested mask GTIs').fill(requested); const preview=await scientific('mask/preview','Preview mask',parent.dataset_id); report.products.mask=preview; assert.equal(preview.retained_event_count,1218); assert.equal(preview.retained_exposure_s,35.28388237953186); assert.equal(preview.mask_preview.shown,3518); assert.equal(preview.mask_preview.truncated,false);
 report.plots.mask=await plotted(page,rows=>rows.some(p=>p.x==='Mission time (s)'&&p.traces[0]?.x?.length>0),'mask preview plot'); await page.screenshot({path:join(out,'mask.png')});
 await field('Save as EventList name').fill('gti_parent'); await page.getByText('An EventList with this name already exists').waitFor(); assert.ok(await button('Save as new EventList').isDisabled()); await field('Save as EventList name').fill('gti_masked'); await field('Requested mask GTIs').fill(draft); await page.getByText(/Preview again before saving/).waitFor(); assert.ok(await button('Save as new EventList').isDisabled()); await field('Requested mask GTIs').fill(requested);
 await poll(()=>button('Save as new EventList').isEnabled(),Boolean,'exact original preview signature enabled',30_000);
 const saved=await scientific('mask/save','Save as new EventList',parent.dataset_id); report.products.saved=saved; assert.equal(saved.retained_event_count,preview.retained_event_count); assert.equal(saved.retained_exposure_s,preview.retained_exposure_s); assert.notEqual(saved.destination_dataset_id,parent.dataset_id); record('native wrong-source handoff blocked; duplicate and changed mask draft refuse save; real filtered EventList saved',{child:saved.destination_dataset_id});
 const maskCheckpoint=join(out,'mask-checkpoint.srproj'); await responseAfter('/api/projects/save',()=>chooser(maskCheckpoint,()=>menu(['File','Save As...']),true,'Save analysis project'),false); await poll(()=>button('Save analysis project').isEnabled(),Boolean,'mask checkpoint acknowledged'); report.maskCheckpoint={sha:await sha(maskCheckpoint)}; native.privateFile(maskCheckpoint); await checkpointEvidence(); record('actual filtered EventList checkpoint saved before deletion');
 await tab('Inspection').click(); await chooseEvent('Event list to inspect','gti_reused'); report.products.oldInspection=await scientific('inspect','Inspect effective GTIs',old.dataset_id);
 await tab('Mask & save').click(); await chooseEvent('Source event list','gti_reused'); await button('Use inspected effective GTIs from gti_reused').click(); report.products.oldPreview=await scientific('mask/preview','Preview mask',old.dataset_id); await field('Save as EventList name').fill('stale_must_not_save'); await poll(()=>button('Save as new EventList').isEnabled(),Boolean,'current disposable preview eligible');
 await navigate('/data-ingestion','Data Ingestion'); const row=page.locator('li').filter({has:page.getByText('gti_reused',{exact:true})});
 const [removed]=await Promise.all([page.waitForResponse(item=>item.request().method()==='DELETE'&&new URL(item.url()).pathname==='/api/data/gti_reused'),row.getByRole('button',{name:'Delete',exact:true}).click()]); assert.equal((await removed.json()).success,true); assert.equal(new URL(removed.url()).searchParams.get('expected_dataset_id'),old.dataset_id); await poll(()=>!catalog.has('gti_reused'),Boolean,'deleted exact original dataset');
 await goGti(); await tab('Inspection').click(); await blank('Event list to inspect'); assert.ok(await button('Inspect effective GTIs').isDisabled()); await tab('Mask & save').click(); await blank('Source event list'); assert.ok(await button('Save as new EventList').isDisabled()); assert.ok(await button('Preview mask').isDisabled());
 const current=await load('gti_reused'); report.current=current; assert.notEqual(current.dataset_id,old.dataset_id); await goGti(); await tab('Mask & save').click(); await blank('Source event list'); assert.ok(await button('Save as new EventList').isDisabled()); await chooseEvent('Source event list','gti_reused'); assert.ok(await button('Save as new EventList').isDisabled()); assert.equal(await button('Use inspected effective GTIs from gti_reused').count(),0); report.products.currentPreview=await scientific('mask/preview','Preview mask',current.dataset_id); record('actual native deletion clears inspection and mask selections, same-name replacement requires explicit new identity and preview',{old:old.dataset_id,current:current.dataset_id});
 await chooseEvent('Source event list','gti_parent'); await field('Requested mask GTIs').fill(requested); report.products.finalPreview=await scientific('mask/preview','Preview mask',parent.dataset_id); await field('Save as EventList name').fill('unsent_mask_destination'); await field('Requested mask GTIs').fill(draft); await page.getByText(/Preview again before saving/).waitFor(); assert.ok(await button('Save as new EventList').isDisabled());
 await tab('Conditions & tables').click(); await select('Interval source','Light curve condition'); assert.equal(await field('Minimum (inclusive)').inputValue(),'26'); await page.getByText('gti_lc · rate in [24, 40)',{exact:true}).waitFor();
 const archive=join(out,'gti.srproj'); await responseAfter('/api/projects/save',()=>chooser(archive,()=>menu(['File','Save As...']),true,'Save analysis project'),false); await poll(()=>button('Save analysis project').isEnabled(),Boolean,'save acknowledged'); assert.ok((await stat(archive)).size>0); report.archive={sha:await sha(archive)}; native.privateFile(archive); await checkpointEvidence(); native.capture();

 // The actual saved file is immutable. A real cancelled Save As must not submit or publish anything.
 const afterSave = requests.length;
 const cancel = await chooser(null, () => menu(['File','Save As...']), true, 'Save analysis project');
 assert.equal(cancel.action, 'cancel'); assert.deepEqual(requests.slice(afterSave), []);
 assert.equal(await sha(archive), report.archive.sha);
 report.cancelled_native_save = cancel;
 native.privateFile(csv);
 await checkpointEvidence();
 await quit();
 await launch('fresh-profile');
 const reopenStart=requests.length; await responseAfter('/api/projects/open',()=>chooser(archive,()=>menu(['File','Open Project...']),false,'Open analysis project'),false); await poll(()=>button('Save analysis project').isEnabled(),Boolean,'saved Open acknowledged'); await goGti(); await tab('Conditions & tables').click(); await page.getByText(/Read-only GTI snapshot/).waitFor(); assert.ok(await button('Copy result to table input').isDisabled()); assert.equal(await field('Minimum (inclusive)').inputValue(),'26'); assert.equal(await field('Maximum (exclusive)').inputValue(),'40'); assert.equal(await field('Trim start (s)').inputValue(),'0.125'); assert.equal(await field('Trim stop (s)').inputValue(),'0.125'); assert.equal(await field('Minimum duration (s)').inputValue(),'0.75'); await page.getByText('gti_lc · rate in [24, 40)',{exact:true}).waitFor();
 const restoredTable=page.getByRole('table',{name:'GTI table — exact intervals'}); await restoredTable.waitFor(); assert.equal(await restoredTable.innerText(),report.tableText); report.thresholdReopenedPlot=await plotted(page,rows=>rows.some(p=>p.x==='Mission/relative time (s)'&&p.y==='Interval index'&&p.traces[0]?.x?.length===28),'restored threshold array'); const originalThreshold=report.plots.threshold.find(p=>p.x==='Mission/relative time (s)'&&p.y==='Interval index'&&p.traces[0]?.x?.length===28).traces[0]; const restoredThreshold=report.thresholdReopenedPlot.find(p=>p.x==='Mission/relative time (s)'&&p.y==='Interval index'&&p.traces[0]?.x?.length===28).traces[0]; for(const key of ['base','x','y']) assert.deepEqual(restoredThreshold[key],originalThreshold[key]); await page.screenshot({path:join(out,'threshold-reopened.png')}); const reopened=join(out,'windows-reopened.csv'); const reopenedExport=await responseAfter('/api/utilities/gti/table/export',()=>chooser(reopened,()=>button('Export GTI CSV').click(),true,'Export GTI table'),false); report.products.reopenedExport=reopenedExport.payload.data; native.privateFile(reopened); assert.deepEqual(await readFile(reopened),await readFile(csv));
 await tab('Mask & save').click(); assert.equal(await field('Requested mask GTIs').inputValue(),draft); assert.equal(await field('Save as EventList name').inputValue(),'unsent_mask_destination'); await page.getByText(/Preview again before saving/).waitFor(); assert.ok(await button('Save as new EventList').isDisabled()); const restoredMask=await plotted(page,rows=>rows.some(p=>p.x==='Mission time (s)'&&p.y==='Mask'&&p.traces[0]?.x?.length===3518),'restored measured mask array'); const firstMask=report.plots.mask.find(p=>p.x==='Mission time (s)'&&p.y==='Mask'&&p.traces[0]?.x?.length===3518).traces[0]; const savedMask=restoredMask.find(p=>p.x==='Mission time (s)'&&p.y==='Mask'&&p.traces[0]?.x?.length===3518).traces[0]; for(const key of ['x','y']) assert.deepEqual(savedMask[key],firstMask[key]); report.maskReopenedPlot=restoredMask; await page.screenshot({path:join(out,'mask-reopened.png')});
 await navigate('/data-ingestion','Data Ingestion'); await page.getByText('gti_masked',{exact:true}).first().waitFor(); const restored=await poll(()=>catalog.get('gti_masked'),d=>d?.dataset_id===saved.destination_dataset_id,'restored filtered independent dataset'); assert.equal(restored.n_events,saved.retained_event_count); assert.equal(catalog.get('gti_parent').dataset_id,parent.dataset_id); assert.equal(catalog.get('gti_reused').dataset_id,current.dataset_id); assert.ok(!catalog.has('stale_must_not_save')); assert.ok(!catalog.has('unsent_mask_destination')); report.restored=[...catalog.values()];
 assert.deepEqual(requests.slice(reopenStart), ['/api/projects/open','/api/utilities/gti/table/export']);
 report.reopenPosts = requests.slice(reopenStart);
 assert.equal(await sha(archive),report.archive.sha); assert.equal(await sha(input),decodedSha);
 record('actual fresh profile restores read-only historical GTI table, measured mask plots, drafts, identities and byte-identical verified CSV without science recomputation');
 // Exercise the final post-reopen catalogue fix from the accepted Linux fa3f635 driver.
 await goGti(); await tab('Inspection').click(); await chooseEvent('Event list to inspect','gti_masked');
 const childGti = await scientific('inspect','Inspect effective GTIs',saved.destination_dataset_id);
 assert.equal(childGti.event_count,1218); assert.equal(childGti.total_exposure_s,35.28388237953186);
 assert.equal(childGti.time_unit,'s'); assert.equal(childGti.time_reference,'absolute_mission_time');
 assert.deepEqual(childGti.intervals.map(row=>[row.start,row.stop]),saved.applied_gtis.intervals.map(row=>[row.start,row.stop])); report.childInspection=childGti;
 await chooseEvent('Event list to inspect','gti_reused'); report.currentInspection=await scientific('inspect','Inspect effective GTIs',current.dataset_id);
 await navigate('/data-ingestion','Data Ingestion'); const row2=page.locator('li').filter({has:page.getByText('gti_reused',{exact:true})});
 const [removed2]=await Promise.all([page.waitForResponse(item=>item.request().method()==='DELETE'&&new URL(item.url()).pathname==='/api/data/gti_reused'),row2.getByRole('button',{name:'Delete',exact:true}).click()]);
 assert.equal((await removed2.json()).success,true); assert.equal(new URL(removed2.url()).searchParams.get('expected_dataset_id'),current.dataset_id);
 await poll(()=>!catalog.has('gti_reused'),Boolean,'actual deleted replacement absent');
 await goGti(); await tab('Inspection').click(); await blank('Event list to inspect'); assert.ok(await button('Inspect effective GTIs').isDisabled());
 const control=page.getByRole('combobox',{name:'Event list to inspect',exact:true}); await control.click();
 assert.equal(await page.getByRole('option',{name:/gti_reused/}).count(),0); assert.ok(await page.getByRole('option',{name:/gti_parent/}).isVisible()); assert.ok(await page.getByRole('option',{name:/gti_masked/}).isVisible());
 await page.getByRole('option',{name:/gti_parent/}).click(); await poll(()=>control.textContent(),text=>/^gti_parent/.test(text),'surviving source selectable');
 assert.ok(await button('Inspect effective GTIs').isEnabled()); assert.equal(catalog.get('gti_parent').dataset_id,parent.dataset_id); assert.equal(catalog.get('gti_masked').dataset_id,saved.destination_dataset_id);
 report.deletedAfterReopen={deleted:current.dataset_id,parent:parent.dataset_id,child:saved.destination_dataset_id};
 await page.screenshot({path:join(out,'deleted-selection.png')});
 await navigate('/data-ingestion','Data Ingestion'); await page.getByText('gti_parent',{exact:true}).first().waitFor();
 const [cleared]=await Promise.all([page.waitForResponse(item=>item.request().method()==='DELETE'&&new URL(item.url()).pathname==='/api/data/'),button('Clear All').click()]);
 assert.equal((await cleared.json()).success,true); await page.getByText(/No event lists loaded yet/).waitFor(); await poll(()=>catalog.size===0,Boolean,'actual empty catalogue');
 await goGti(); await tab('Inspection').click(); await page.getByText(/No event lists loaded/).first().waitFor(); assert.ok(await button('Inspect effective GTIs').isDisabled());
 await page.screenshot({path:join(out,'cleared-selection.png')}); report.clearAll={empty:true,inspectDisabled:true};
 assert.deepEqual(requests.slice(reopenStart), [...report.reopenPosts,'/api/utilities/gti/inspect','/api/utilities/gti/inspect']);
 assert.equal(await sha(archive),report.archive.sha); assert.equal(await sha(csv),report.products.export.sha256);
 assert.equal(await sha(source),sourceSha); assert.equal(await sha(input),decodedSha);
 await quit(); await native.verifyBinding(); assert.deepEqual(report.errors,[]);
 assert.equal(await fileDigest(fileURLToPath(import.meta.url)),report.driver_sha256);
 success=true; record('actual identity-bound deletion/Clear All and both native profile exits verified');
} catch(error) {
 report.failure=String(error); if(page&&!page.isClosed()) await page.screenshot({path:join(out,'failure.png'),fullPage:true}).catch(()=>{}); throw error;
} finally {
 report.success=success; report.posts=requests; await checkpointEvidence();
 await native.cleanup(); await checkpointEvidence();
}
