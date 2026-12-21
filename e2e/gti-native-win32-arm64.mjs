/** Actual native Windows packaged GTI page against a measured RXTE selection. */
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { createRequire } from 'node:module';
import { mkdir, readFile, writeFile } from 'node:fs/promises';
import { basename, isAbsolute, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { parseArgs } from 'node:util';
import { nativeWindowsOptions, win32MissionSession, fileDigest } from './win32-mission-native.mjs';
import { expectedWin32NativeMachine } from './native-win32-picker.mjs';

const { values } = parseArgs({ options: { ...nativeWindowsOptions, reference: { type: 'string' } } });
assert.ok(process.platform === 'win32' && values['package-root'] && values['tools-dir'] && values.output && values.python && values.reference && isAbsolute(values.reference));
expectedWin32NativeMachine();
const output = resolve(values.output);
const referencePath = resolve(values.reference);
assert.equal(await fileDigest(referencePath),'b06b86a16c999d1d122a6d551b5a2aca2f9cea77885dd0217234adf067760798');
const reference = JSON.parse(await readFile(referencePath,'utf8'));
const digest = async path => createHash('sha256').update(await readFile(path)).digest('hex');
await mkdir(output);
const requireTools = createRequire(join(resolve(values['tools-dir']), 'package.json'));
const { _electron: electron } = requireTools('playwright');
const evidence = { reference, reference_sha256: await digest(referencePath), renderer_errors: [], gti_numeric_warnings: [], complete: false,
  driver_sha256: await fileDigest(fileURLToPath(import.meta.url)) };
const native = await win32MissionSession(values,evidence);
const source = join(native.bundle.bundle,'resources/files/data/xte_gx_test.evt.gz');
assert.equal(reference.source_sha256,'34fe9cbfe71bf89b5bec24e93adc113557c3a09349e90f51476beb8a24bfbf6d');
assert.equal(await digest(source),reference.source_sha256);
let page, owned;
const button = name => page.getByRole('button', { name, exact: true });
const panel = () => page.getByRole('tabpanel');
const inspectName = 'm82_gti_source';
const route = '/api/utilities/gti/';
const delay = ms => new Promise(resolve => setTimeout(resolve, ms));
async function until(operation, predicate, description, timeout = 120000) {
  const deadline = Date.now() + timeout;
  do {
    const value = await operation();
    if (predicate(value)) return value;
    await delay(150);
  } while (Date.now() < deadline);
  throw Error('Timed out waiting for '+description);
}
const checkpoint = () => writeFile(join(output,'evidence.json'), JSON.stringify(evidence,null,2));
async function navigate(hash, heading) {
  await page.evaluate(hash => { location.hash = hash; }, hash);
  await page.getByRole('heading', { name: heading, exact: true }).waitFor();
}
function waitResponse(endpoint) {
  return page.waitForResponse(item => new URL(item.url()).pathname === endpoint && item.request().method() === 'POST', { timeout: 120000 });
}
async function handleResponse(pending) {
  const response = await pending;
  assert.equal(response.status(),200);
  const payload = await response.json();
  assert.equal(payload.success,true,payload.message);
  return { request: response.request().postDataJSON(), data: payload.data };
}
async function post(endpoint, action) {
  const pending = waitResponse(endpoint);
  await action();
  return await handleResponse(pending);
}
async function chooseNative(action,path) {
  await native.picker(action,path,false);
}
async function select(label, option) {
  await panel().getByRole('combobox',{name:label,exact:true}).click();
  await page.getByRole('option',{name:option}).click();
}
const pairs = rows => rows.map(row => [row.start,row.stop]);
async function plot(name, expectedCount) {
  const captured = await until(async () => page.locator('.js-plotly-plot').evaluateAll(graphs => {
    return graphs.map(graph => ({ name:graph.data?.[0]?.name,
      base:Array.from(graph.data?.[0]?.base ?? []), x:Array.from(graph.data?.[0]?.x ?? []),
      y:Array.from(graph.data?.[0]?.y ?? []), xaxis:graph.layout?.xaxis?.title?.text,
      yaxis:graph.layout?.yaxis?.title?.text }));
  }), traces => traces.some(trace => trace.name===name && trace.base.length===expectedCount),name+' plot');
  return captured.find(trace=>trace.name===name);
}
async function launch() {
  ({ page, child: owned } = await native.launch(electron,'profile'));
  page.setDefaultTimeout(45000);
  page.on('pageerror',error=>evidence.renderer_errors.push(String(error)));
  evidence.application_version=await page.evaluate(()=>window.electronAPI.getAppVersion());
  assert.equal(evidence.application_version,'2.0.0-alpha.1');
  await page.evaluate(()=>{
    window.gtiWarningCount=0;
    window.electronAPI.onLog(log=>{
      if(log.source==='python' && /(?:underflow|overflow) encountered in nextafter/.test(log.message)) window.gtiWarningCount++;
    });
  });
  await until(()=>page.evaluate(()=>window.electronAPI.getBackendStatus()),status=>status.phase==='ready','packaged backend');
  await native.ready();
}
async function quit() {
  native.capture();
  const pending=page.evaluate(()=>window.electronAPI.quitApplication()).catch(()=>undefined);
  await until(async()=>{
    if(owned.exitCode!==null) return true;
    const discard=button('Discard changes and continue');
    if(await discard.isVisible().catch(()=>false) && await discard.isEnabled().catch(()=>false)) {
      await discard.click({timeout:5000}).catch(error=>{if(owned.exitCode===null&&!page.isClosed())throw error;});
    }
    return owned.exitCode!==null;
  },Boolean,'native shutdown',90000);
  await pending; assert.equal(owned.exitCode,0);await native.finish();
}
try {
  await launch();
  await navigate('/data-ingestion','Data Ingestion');
  const size=waitResponse('/api/data/check-size');
  await chooseNative(()=>button('Browse Files').click(),source);
  // Capture status only for the size response because the native file grant is transient.
  const statResult=await size; assert.equal(statResult.status(),200); assert.equal((await statResult.json()).success,true);
  await page.getByLabel('Event list name for '+basename(source),{exact:true}).fill(inspectName);
  const submitted=waitResponse('/api/jobs/submit-load'); await button('Load Event List').click();
  const load=await submitted; assert.equal(load.status(),200); assert.equal((await load.json()).success,true);
  await page.getByText(inspectName,{exact:true}).first().waitFor({timeout:120000});
  await page.getByText('3,518 events',{exact:true}).waitFor();
  await navigate('/utilities/gti','GTI Functionality');
  await select('Event list to inspect', new RegExp(inspectName));
  const inspected=await post(route+'inspect',()=>button('Inspect effective GTIs').click());
  const identity=inspected.data.source_dataset_id;
  assert.ok(identity);assert.equal(inspected.request.expected_dataset_id,identity);
  assert.equal(inspected.data.event_count,reference.raw_event_count);
  assert.equal(inspected.data.mjdref,reference.mjdref_wire);
  assert.deepEqual(pairs(inspected.data.intervals), reference.raw_gti_s);
  await panel().getByRole('table',{name:'Effective GTIs — exact intervals'}).waitFor();
  evidence.inspected=inspected;await checkpoint();
  await page.getByRole('tab',{name:'Segmentation',exact:true}).click();
  await button('Use inspected effective GTIs from '+inspectName).click();
  await panel().getByLabel('GTIs to segment',{exact:true}).fill(reference.selected_gti_s.map(row=>row.join(', ')).join('\n'));
  await select('Time reference','Relative seconds');
  await panel().getByLabel('Segment size (s)',{exact:true}).fill(String(reference.segment_size_s));
  const fixed=await post(route+'segment/fixed',()=>button('Generate fixed segments').click());
  assert.deepEqual(fixed.request,{gtis:reference.selected_gti_s,segment_size:reference.segment_size_s,time_reference:'relative_seconds'});
  assert.deepEqual(pairs(fixed.data.intervals),reference.fixed_rows);
  assert.equal(fixed.data.source_exposure_s,reference.source_exposure_s);
  assert.equal(fixed.data.segmented_exposure_s,reference.segmented_exposure_s);
  assert.equal(fixed.data.unused_exposure_s,reference.unused_exposure_s);
  assert.equal(fixed.data.time_unit,'s');assert.equal(fixed.data.time_reference,'relative_seconds');
  assert.ok(fixed.data.warnings.some(warning=>/remainder shorter than one full segment/.test(warning)));
  await panel().getByRole('table',{name:'Fixed segments — exact intervals'}).waitFor();
  const fixedPlot=await plot('Fixed segments',reference.fixed_rows.length);
  assert.deepEqual(fixedPlot.base,reference.fixed_rows.map(row=>row[0]));
  assert.deepEqual(fixedPlot.x,reference.fixed_rows.map(row=>row[1]-row[0]));
  assert.equal(fixedPlot.xaxis,'Mission/relative time (s)');
  assert.deepEqual(fixedPlot.y,[1,2,3,4]);
  evidence.fixed={...fixed,plot:fixedPlot};await checkpoint();
  await panel().getByLabel('Exposure per chunk (s)',{exact:true}).fill(String(reference.exposure_per_chunk_s));
  const split=await post(route+'segment/exposure',()=>button('Split by exposure').click());
  assert.deepEqual(split.request,{gtis:reference.selected_gti_s,exposure_per_chunk:reference.exposure_per_chunk_s,time_reference:'relative_seconds'});
  assert.deepEqual(split.data.chunks.map(chunk=>pairs(chunk.intervals)),reference.exposure_chunks);
  assert.equal(split.data.source_exposure_s,reference.source_exposure_s);
  assert.equal(split.data.output_exposure_s,reference.source_exposure_s);
  assert.equal(split.data.chunk_count,reference.exposure_chunks.length);
  assert.equal(split.data.time_unit,'s');assert.equal(split.data.time_reference,'relative_seconds');
  assert.ok(split.data.warnings.some(warning=>/exposure split is approximate/.test(warning)));
  await panel().getByRole('table',{name:'Exposure chunks — exact intervals'}).waitFor();
  const splitPlot=await plot('Exposure chunks',split.data.interval_count);
  const expectedLengths=reference.exposure_chunks.flatMap(chunk=>chunk.map(row=>row[1]-row[0]));
  assert.deepEqual(splitPlot.base,reference.exposure_chunks.flatMap(chunk=>chunk.map(row=>row[0])));
  assert.equal(splitPlot.xaxis,'Mission/relative time (s)');
  evidence.split={...split,plot:splitPlot,expected_plot_lengths:expectedLengths,
    plot_lengths_match:JSON.stringify(splitPlot.x)===JSON.stringify(expectedLengths)};
  assert.deepEqual(splitPlot.x,expectedLengths);
  assert.deepEqual(splitPlot.y,[1,2]);
  await checkpoint();
  await panel().locator('.js-plotly-plot').last().scrollIntoViewIfNeeded();
  await page.screenshot({path:join(output,'gti-native.png')});
  // Distinct interval durations inside one real chunk must keep their own x
  // lengths even when two rows have the same y chunk index.
  const multi=reference.multi;
  await panel().getByLabel('GTIs to segment',{exact:true}).fill(multi.gtis.map(row=>row.join(', ')).join('\n'));
  await panel().getByLabel('Exposure per chunk (s)',{exact:true}).fill(String(multi.exposure_per_chunk_s));
  const sameChunk=await post(route+'segment/exposure',()=>button('Split by exposure').click());
  assert.deepEqual(sameChunk.request,{gtis:multi.gtis,exposure_per_chunk:multi.exposure_per_chunk_s,time_reference:'relative_seconds'});
  assert.deepEqual(sameChunk.data.chunks.map(chunk=>pairs(chunk.intervals)),multi.chunks);
  assert.equal(sameChunk.data.source_exposure_s,multi.exposure_s);
  assert.equal(sameChunk.data.output_exposure_s,multi.exposure_s);
  assert.equal(sameChunk.data.time_unit,'s');
  assert.equal(sameChunk.data.chunk_count,multi.chunks.length);
  assert.equal(sameChunk.data.time_reference,'relative_seconds');
  const sameChunkPlot=await plot('Exposure chunks',multi.lengths.length);
  evidence.multi={...sameChunk,plot:sameChunkPlot,expected_plot_lengths:multi.lengths};
  await checkpoint();
  assert.deepEqual(sameChunkPlot.base,multi.starts);
  assert.deepEqual(sameChunkPlot.x,multi.lengths);
  assert.deepEqual(sameChunkPlot.y,multi.chunk_indices);
  assert.equal(sameChunkPlot.xaxis,'Mission/relative time (s)');
  assert.equal(sameChunkPlot.yaxis,'Chunk index');
  await panel().locator('.js-plotly-plot').last().scrollIntoViewIfNeeded();
  await page.screenshot({path:join(output,'gti-multi-plot.png')});
  // Re-inspect the still-identical source after the two manual interval operations.
  await page.getByRole('tab',{name:'Inspection',exact:true}).click();
  const after=await post(route+'inspect',()=>button('Inspect effective GTIs').click());
  assert.equal(after.data.source_dataset_id,identity);
  assert.deepEqual(pairs(after.data.intervals),reference.raw_gti_s);
  assert.equal(after.data.event_count,reference.raw_event_count);
  assert.equal(await digest(source),reference.source_sha256);
  evidence.source_unchanged=true;
  evidence.gti_numeric_warning_count=await page.evaluate(()=>window.gtiWarningCount);
  assert.equal(evidence.gti_numeric_warning_count,0);
  assert.equal(evidence.renderer_errors.length,0);
  await quit();
  assert.equal(await digest(referencePath),evidence.reference_sha256);
  await native.verifyBinding();
  evidence.complete=true;await checkpoint();
  console.log('native GTI exact boundaries and both exposure plots passed',splitPlot.x, sameChunkPlot.x, sameChunkPlot.y);
} finally {
  try { await native.cleanup(); } finally { await checkpoint(); }
}
