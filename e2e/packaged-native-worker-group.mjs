/** Actual frozen native backend worker-group cleanup after root loss.
 * Run on Linux inside a dedicated offline local namespace with loopback, private
 * Xvfb/D-Bus and a task-owned application profile. Keep the package and genuine
 * measured workspace archive immutable. Use a new output directory.
 * Usage: node e2e/packaged-native-worker-group.mjs PACKAGE_ROOT TOOLS_ROOT OUTPUT ARCHIVE REFERENCE
 *        [APP_SHA BACKEND_SHA ASAR_SHA]
 * TOOLS_ROOT must contain the actual Playwright dependency. REFERENCE is the
 * independent M82 workspace comparison JSON containing projects.a, its hash,
 * result arrays, input identity, and unsaved draft. The default hashes identify
 * the exact verified 1ef7416 Linux package. For another candidate provide all
 * three externally verified SHA-256 values in the specified order.
 */
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { createReadStream } from 'node:fs';
import { mkdir, readFile, readlink, writeFile } from 'node:fs/promises';
import { createRequire } from 'node:module';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { execFileSync, spawn } from 'node:child_process';
import { once } from 'node:events';

const [, , packageRoot, toolsRoot, outputArg, archiveArg, referenceArg, ...candidateHashes] = process.argv;
assert.ok(candidateHashes.length === 0 || (candidateHashes.length === 3 && candidateHashes.every(hash => /^[a-f0-9]{64}$/.test(hash))),
  'Provide all three verified candidate SHA-256 values or omit them for the established package.');
assert.ok(process.platform === 'linux' && packageRoot && toolsRoot && outputArg && archiveArg && referenceArg);
const root = resolve(packageRoot);
const output = resolve(outputArg);
const archive = resolve(archiveArg);
const evidencePath = resolve(referenceArg);
const executable = join(root, 'stingray-explorer');
const backendExecutable = join(root, 'resources/python-backend/stingray-backend');
const expected = JSON.parse(await readFile(evidencePath,'utf8')).projects.a;
const appSha = candidateHashes[0] ?? 'e76f0a73325dd2aba2074beb5fafa564fd8a7595d47349c81f35b58c717bf924';
const backendSha = candidateHashes[1] ?? 'f5cb93f3c93d1a06c55fc9d031ae420bf378712dded59c027619e408de3ac0ee';
const asarSha = candidateHashes[2] ?? '3579201d75c2c7545f800434494c16e2bf8175f043a5044b9a98a8ab2ca096d9';
const picker = join(dirname(fileURLToPath(import.meta.url)), 'native-linux-workspace-picker.py');
const { _electron: electron } = createRequire(join(resolve(toolsRoot), 'package.json'))('playwright');
const pause = ms => new Promise(resolve => setTimeout(resolve, ms));
async function digest(path) { const hash = createHash('sha256'); for await (const chunk of createReadStream(path)) hash.update(chunk); return hash.digest('hex'); }
assert.deepEqual(await Promise.all([digest(executable), digest(backendExecutable), digest(join(root,'resources/app.asar')), digest(archive)]), [appSha,backendSha,asarSha,expected.sha256]);
await mkdir(output);
const actual = { artifact: {appSha,backendSha,asarSha}, archive: {sha256:expected.sha256,id:expected.result.result_id,sourceId:expected.result.inputs[0].dataset_id,draft:expected.draft}, events: [] };
async function record(label, details = {}) { actual.events.push({label,...details}); await writeFile(join(output,'evidence.json'), JSON.stringify(actual,null,2)); console.log(label, JSON.stringify(details)); }
async function until(operation, condition, message, timeout = 30000, interval = 100) {
 const deadline=Date.now()+timeout; do { const value=await operation(); if(condition(value)) return value; await pause(interval); } while(Date.now()<deadline); throw Error('Timed out waiting for '+message);
}
function snapshot(leader) {
 // Only task-owned groups/parent relationships will be returned or inspected.
 return execFileSync('/usr/bin/ps',['-eo','pid=,ppid=,pgid=,sid=,stat=,comm='],{encoding:'utf8'}).trim().split('\n').map(line=>{
  const [pid,parent,pgid,sid,state,name]=line.trim().split(/\s+/); return {pid:Number(pid),parent:Number(parent),pgid:Number(pgid),sid:Number(sid),state,name};
 }).filter(row=>row.parent===leader || row.pgid===leader || row.pid===leader);
}
async function identity(pid) {
 try { const stat=await readFile(`/proc/${pid}/stat`,'utf8'); const fields=stat.slice(stat.lastIndexOf(')')+2).split(' '); return {state:fields[0], parent:Number(fields[1]), group:Number(fields[2]), started:fields[19]}; }
 catch(error){ if(error.code==='ENOENT'||error.code==='ESRCH') return null; throw error; }
}
function alive(row) { return row && !row.state.startsWith('Z'); }
let app,page,owner,rootPid,rootIdentity,workerPid,workerIdentity,clean=false;
const errors=[];
async function getRoot() {
 const candidates=snapshot(owner.pid).filter(row=>row.parent===owner.pid && row.name.startsWith('stingray-backen'));
 assert.equal(candidates.length,1);
 const candidate=candidates[0]; assert.equal(await readlink(`/proc/${candidate.pid}/exe`),backendExecutable);
 assert.equal(candidate.pgid,candidate.pid); assert.equal(candidate.sid,candidate.pid);
 return candidate.pid;
}
async function status(){return await page.evaluate(()=>window.electronAPI.getBackendStatus());}
async function api(path, body) {
 return await page.evaluate(async ({path,body})=>{
   const port=await window.electronAPI.getBackendPort();
   const response=await fetch(`http://127.0.0.1:${port}${path}`,{method:body===undefined?'GET':'POST',headers:{'Content-Type':'application/json'},...(body===undefined?{}:{body:JSON.stringify(body)})});
   return {status:response.status,payload:await response.json()};
 },{path,body});
}
async function menu(names){await app.evaluate(({Menu},names)=>{let items=Menu.getApplicationMenu()?.items??[]; let item; for(const name of names){item=items.find(entry=>entry.label.replaceAll('&','')===name);if(!item) throw Error('Missing actual menu '+name);items=item.submenu?.items??[];}if(!item.enabled)throw Error('Disabled native menu');item.click();},names);}
async function reopen(){
 const result=page.waitForResponse(item=>new URL(item.url()).pathname==='/api/projects/open'&&item.request().method()==='POST',{timeout:120000});
 const native=spawn('/usr/bin/python3',[picker,'select',archive],{stdio:'inherit'});
 await Promise.all([menu(['File','Open Project...']),once(native,'exit').then(([code])=>assert.equal(code,0))]);
 assert.equal((await (await result).json()).success,true);
 await page.getByRole('heading',{name:'Power Spectrum',exact:true}).waitFor();
 await page.getByText('Result ID: '+expected.result.result_id,{exact:true}).waitFor();
 assert.equal(await page.getByRole('textbox',{name:'Time bin dt (s)',exact:true}).inputValue(),expected.draft);
 const displayed=await until(()=>page.locator('.js-plotly-plot').first().evaluate(graph=>graph.data?.map(trace=>({x:Array.from(trace.x??[]),y:Array.from(trace.y??[])}))).catch(()=>null),series=>series?.some(trace=>trace.x.length===expected.result.freq.length), 'actual immutable measured plot');
 assert.ok(displayed.some(trace=>trace.x.length===expected.result.freq.length&&trace.x.every((v,i)=>v===expected.result.freq[i])&&trace.y.every((v,i)=>v===expected.result.power[i])));
}
async function quit(){const requested=page.evaluate(()=>window.electronAPI.quitApplication()).catch(()=>undefined);await until(async()=>{if(owner.exitCode!==null)return true;const discard=page.getByRole('button',{name:'Discard changes and continue',exact:true});if(await discard.isVisible().catch(()=>false)&&await discard.isEnabled().catch(()=>false))await discard.click({timeout:5000}).catch(error=>{if(owner.exitCode===null&&!page.isClosed())throw error;});return owner.exitCode!==null;},Boolean,'actual native quit',90000);await requested;assert.equal(owner.exitCode,0);clean=true;}
try {
 app=await electron.launch({executablePath:executable,cwd:root,args:[`--user-data-dir=${join(output,'profile')}`,'--ozone-platform=x11'],chromiumSandbox:true,timeout:120000});
 owner=app.process();page=await app.firstWindow();page.setDefaultTimeout(45000);page.on('pageerror',error=>errors.push(String(error)));
 assert.equal(await app.evaluate(({app})=>app.isPackaged&&!app.commandLine.hasSwitch('no-sandbox')),true);
 const initial=await until(status,value=>value.phase==='ready','actual frozen backend ready',120000);
 rootPid=await getRoot(); rootIdentity=await identity(rootPid);
 await reopen();
 const startSpectra=await api('/api/spectrum/');assert.equal(startSpectra.payload.success,true);
 assert.ok(startSpectra.payload.data.some(item=>item.name==='measured_a'));
 const name='worker-root-loss-dynamical';
 assert.equal(startSpectra.payload.data.some(item=>item.name===name),false);
 await record('actual measured archive reopened before worker fault',{generation:initial.generation,nativeRootPid:rootPid,points:expected.result.freq.length});
 // This is the real application's authenticated API and actual native
 // background scientific path, with measured RXTE EventList identity.
 const parameters={event_list_name:'example',expected_dataset_id:expected.result.inputs[0].dataset_id,dt:0.000125,segment_size:8,norm:'leahy',output_name:name,background:true};
 const submitted=await api('/api/spectrum/dynamical-power-spectrum',parameters);
 assert.equal(submitted.payload.success,true,submitted.payload.message);
 const jobId=submitted.payload.data.job_id; assert.ok(typeof jobId==='string'&&jobId.length>0);
 const findWorker=async()=>{
  for(const candidate of snapshot(rootPid)){
    if(candidate.parent!==rootPid||candidate.pgid!==rootPid||!alive(candidate))continue;
    if(await readlink(`/proc/${candidate.pid}/exe`).catch(()=>null)!==backendExecutable)continue;
    // The verified direct owned child has only the documented multiprocessing
    // bootstrap arguments. Inspect the protocol marker, never environment.
    const args=await readFile(`/proc/${candidate.pid}/cmdline`,'utf8').catch(()=> '');
    if(args.split('\0').includes('--multiprocessing-fork'))return candidate;
  }
  return null;
 };
 const worker=await until(findWorker,Boolean,'actual spawned frozen analysis worker',15000,20);
 workerPid=worker.pid;workerIdentity=await identity(workerPid);assert.equal(workerIdentity.parent,rootPid);assert.equal(workerIdentity.group,rootPid);
 process.kill(workerPid,'SIGSTOP');
 const paused=await until(()=>identity(workerPid),row=>row?.state==='T','actual scientific worker paused while owned',3000,20);
 const job=await api(`/api/jobs/${jobId}`); assert.equal(job.payload.success,true); assert.equal(job.payload.data.status,'running');
 const beforeLoss=await api('/api/spectrum/'); assert.equal(beforeLoss.payload.data.some(item=>item.name===name),false);
 const groupBefore=snapshot(rootPid).filter(row=>row.pgid===rootPid);
 await record('real native scientific worker active, paused only to guarantee root exits first',{jobId,parameters,publicJobStatus:job.payload.data.status,partialCount:job.payload.data.partial_count??0,workerPid,rootPid,groupBefore:groupBefore.map(({pid,parent,pgid,state,name})=>({pid,parent,pgid,state,name})),noUnfinishedResultPublished:true});
 process.kill(rootPid,'SIGKILL');
 const orphan=await until(async()=>({root:await identity(rootPid),worker:await identity(workerPid)}),value=>(!value.root||value.root.state==='Z')&&value.worker&&value.worker.started===workerIdentity.started&&value.worker.state==='T'&&value.worker.parent!==rootPid,'actual live paused worker survives earlier backend root exit',3000,20);
 await record('actual owned backend root exited first; genuine live worker survived',{workerPid,workerState:orphan.worker.state,workerParent:orphan.worker.parent,rootGone:!orphan.root||orphan.root.state==='Z'});
 const errorStatus=await until(status,value=>value.phase==='error','actual unexpected root exit propagated',15000);
 const groupClean=await until(()=>snapshot(rootPid).filter(row=>row.pgid===rootPid),group=>!group.some(alive),'actual manager cleans all live members of old process group',16000,100);
 await record('production manager cleaned old real worker group before recovery',{phase:errorStatus.phase,oldGeneration:errorStatus.generation,remainingGroup:groupClean.map(({pid,state,name})=>({pid,state,name})),liveMembers:0});
 const restart=page.evaluate(()=>window.electronAPI.restartPython());
 const confirmation=page.getByRole('dialog',{name:'Unsaved analysis work'});
 const progress=await until(async()=>{if(await confirmation.isVisible().catch(()=>false))return 'confirmation';if((await status()).phase==='starting')return 'starting';return null;},Boolean,'actual native recovery action',30000);
 if(progress==='confirmation')await confirmation.getByRole('button',{name:'Discard changes and continue'}).click();
 await restart;
 const recovered=await until(status,value=>value.phase==='ready'&&value.generation!==initial.generation,'actual fresh owned backend after worker group cleanup',120000);
 const newPid=await getRoot();assert.notEqual(newPid,rootPid);
 const freshSpectra=await api('/api/spectrum/');assert.equal(freshSpectra.payload.success,true);assert.equal(freshSpectra.payload.data.length,0);
 const jobs=await api('/api/jobs/');assert.equal(jobs.payload.success,true);assert.equal(jobs.payload.data.length,0);
 await reopen();
 const restored=await api('/api/spectrum/');assert.equal(restored.payload.success,true);assert.equal(restored.payload.data.some(item=>item.name===name),false);assert.ok(restored.payload.data.some(item=>item.name==='measured_a'));
 assert.deepEqual(errors,[]);
 assert.deepEqual(await Promise.all([digest(executable),digest(backendExecutable),digest(join(root,'resources/app.asar')),digest(archive)]),[appSha,backendSha,asarSha,expected.sha256]);
 await record('actual recovered native backend empty before reopen; original measured archive exact and cancelled output absent',{generation:recovered.generation,rootPid:newPid,points:expected.result.freq.length,draft:expected.draft,noPartialPublication:true});
 await quit(); await record('actual packaged native clean exit',{exitCode:owner.exitCode});
} finally {
 if(app&&!clean){await page?.screenshot({path:join(output,'failure.png')}).catch(()=>undefined);}
 // Only recover or terminate the verified task-private worker/root identity
 // when a failing driver did not let production manager finish its cleanup.
 if(workerPid){const current=await identity(workerPid);if(current?.started===workerIdentity?.started&&current.state!=='Z'){process.kill(workerPid,'SIGCONT');process.kill(workerPid,'SIGKILL');}}
 if(app&&!clean){await Promise.race([app.close().catch(()=>undefined),pause(5000)]);if(owner?.exitCode===null&&owner?.signalCode===null)owner.kill('SIGTERM');if(owner?.exitCode===null&&owner?.signalCode===null)await Promise.race([once(owner,'exit'),pause(5000)]);if(owner?.exitCode===null&&owner?.signalCode===null)owner.kill('SIGKILL');}
 if(rootPid){const current=await identity(rootPid);if(current?.started===rootIdentity?.started&&current.state!=='Z')process.kill(rootPid,'SIGKILL');}
}
