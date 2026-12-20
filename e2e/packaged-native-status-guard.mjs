/** Real native ready-workspace TCP interruption and clean recovered restart.
 * Run in an isolated offline Linux network namespace containing loopback only;
 * pass the outer host namespace identifier obtained with `readlink /proc/self/ns/net`
 * BEFORE entering the namespace. Use a separate Xvfb/D-Bus display and profile.
 * Usage: node e2e/packaged-native-status-guard.mjs PACKAGE_ROOT TOOLS_ROOT OUTPUT ARCHIVE REFERENCE HOST_NET_NAMESPACE
 *        [APP_SHA BACKEND_SHA ASAR_SHA]
 * OUTPUT must be a new directory. ARCHIVE and REFERENCE identify the unchanged
 * genuine measured M82 qualification source and validated result. Artifact
 * hashes default to the verified 1ef7416 Linux package. The driver applies and
 * removes an actual TCP rejection rule only within the proven private namespace.
 */
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { createReadStream } from 'node:fs';
import { mkdir, readFile, readlink, writeFile } from 'node:fs/promises';
import { createRequire } from 'node:module';
import { join, resolve } from 'node:path';
import { execFileSync } from 'node:child_process';
const [, , packageRoot, toolsRoot, outputArg, archiveArg, referenceArg, hostNamespace, ...candidateHashes] = process.argv;
assert.ok(candidateHashes.length === 0 || (candidateHashes.length === 3 && candidateHashes.every(hash => /^[a-f0-9]{64}$/.test(hash))), 'Provide all three verified candidate hashes or omit them.');
assert.ok(process.platform==='linux'&&packageRoot&&toolsRoot&&outputArg&&archiveArg&&referenceArg);
const root=resolve(packageRoot), output=resolve(outputArg), archive=resolve(archiveArg);
const expected=JSON.parse(await readFile(resolve(referenceArg),'utf8')).projects.a;
const executable=join(root,'stingray-explorer'), backend=join(root,'resources/python-backend/stingray-backend'), asar=join(root,'resources/app.asar');
const hashes=[candidateHashes[0] ?? 'e76f0a73325dd2aba2074beb5fafa564fd8a7595d47349c81f35b58c717bf924', candidateHashes[1] ?? 'f5cb93f3c93d1a06c55fc9d031ae420bf378712dded59c027619e408de3ac0ee', candidateHashes[2] ?? '3579201d75c2c7545f800434494c16e2bf8175f043a5044b9a98a8ab2ca096d9',expected.sha256];
async function hash(path){const h=createHash('sha256');for await(const chunk of createReadStream(path))h.update(chunk);return h.digest('hex');}
const assertHashes=async()=>assert.deepEqual(await Promise.all([executable,backend,asar,archive].map(hash)),hashes);
await assertHashes();await mkdir(output);
const { _electron: electron }=createRequire(join(resolve(toolsRoot),'package.json'))('playwright');
const pause=ms=>new Promise(resolve=>setTimeout(resolve,ms));
async function until(operation,condition,message,timeout=30000){const limit=Date.now()+timeout;do{const value=await operation();if(condition(value))return value;await pause(100);}while(Date.now()<limit);throw Error('Timed out waiting for '+message);}
// Confirm an entirely private network namespace with no interface other than
// loopback before exercising a real TCP rejection. Never alter host rules.
assert.match(hostNamespace,/^net:\[\d+\]$/);
assert.notEqual(await readlink('/proc/self/ns/net'),hostNamespace);
const linkList=JSON.parse(execFileSync('/usr/sbin/ip',['-j','link','show'],{encoding:'utf8'}));
assert.deepEqual(linkList.map(link=>link.ifname),['lo']);
const evidence={artifact:{app:hashes[0],backend:hashes[1],asar:hashes[2]},archive:{sha256:expected.sha256,originalId:expected.result.result_id},events:[]};
async function record(label,details={}){evidence.events.push({label,...details});await writeFile(join(output,'evidence.json'),JSON.stringify(evidence,null,2));console.log(label,JSON.stringify(details));}
let app,page,owner,clean=false,ruleArgs;
const removeRule=()=>{if(ruleArgs){execFileSync('/usr/sbin/iptables',['-D','OUTPUT',...ruleArgs]);ruleArgs=null;}};
async function identity(pid){try{const stat=await readFile(`/proc/${pid}/stat`,'utf8');const fields=stat.slice(stat.lastIndexOf(')')+2).split(' ');return {state:fields[0],parent:Number(fields[1]),group:Number(fields[2]),started:fields[19]};}catch(error){if(error.code==='ENOENT'||error.code==='ESRCH')return null;throw error;}}
async function ownedRoot(){const children=(await readFile(`/proc/${owner.pid}/task/${owner.pid}/children`,'utf8')).trim().split(/\s+/).filter(Boolean).map(Number);const candidates=[];for(const child of children){if(await readlink(`/proc/${child}/exe`).catch(()=>null)===backend)candidates.push(child);}assert.equal(candidates.length,1);const pid=candidates[0],current=await identity(pid);assert.equal(current.parent,owner.pid);assert.equal(current.group,pid);return {pid,...current};}
try {
 app=await electron.launch({executablePath:executable,cwd:root,args:[`--user-data-dir=${join(output,'profile')}`,'--ozone-platform=x11'],chromiumSandbox:true,timeout:120000});
 owner=app.process();page=await app.firstWindow();page.setDefaultTimeout(45000);
 assert.equal(await app.evaluate(({app})=>app.isPackaged&&!app.commandLine.hasSwitch('no-sandbox')),true);
 const status=()=>page.evaluate(()=>window.electronAPI.getBackendStatus());
 const initial=await until(status,value=>value.phase==='ready','actual frozen backend ready',120000);
 const fetchStatus=()=>page.evaluate(async port=>{const response=await fetch(`http://127.0.0.1:${port}/api/projects/status`);return response.json();},initial.port);
 const initialWorkspace=await fetchStatus();assert.equal(initialWorkspace.success,true);assert.equal(initialWorkspace.data.has_data,false);
 const initialRoot=await ownedRoot();
 const confirmation=page.getByRole('dialog',{name:'Unsaved analysis work'});
 assert.equal(await confirmation.isVisible(),false);
 const rejection=['-o','lo','-p','tcp','--dport',String(initial.port),'-j','REJECT','--reject-with','tcp-reset'];
 execFileSync('/usr/sbin/iptables',['-A','OUTPUT',...rejection]);
 ruleArgs=rejection;
 const failedRequest=page.waitForEvent('requestfailed',{predicate:item=>new URL(item.url()).pathname==='/api/projects/status',timeout:30000});
 const quit=page.evaluate(()=>window.electronAPI.quitApplication());
 const failed=await failedRequest;await confirmation.waitFor();
 const error=await confirmation.getByRole('alert').innerText();assert.ok(error.length>0);
 assert.equal(owner.exitCode,null);assert.equal((await status()).phase,'ready');
 const sameRoot=await identity(initialRoot.pid);assert.equal(sameRoot.started,initialRoot.started);
 await record('actual ready clean workspace fails closed on genuine private TCP rejection',{status:failed.failure()?.errorText,warning:error,ownerAlive:true,backendPhase:'ready',generation:initial.generation,nativeBackendPid:initialRoot.pid,initialWorkspaceHasData:false});
 await confirmation.getByRole('button',{name:'Cancel',exact:true}).click();await quit;await confirmation.waitFor({state:'hidden'});
 removeRule();assert.equal((await fetchStatus()).success,true);assert.equal(owner.exitCode,null);
 await record('actual native cancel retains existing backend; real network status restored');
 // Actual owner-only root loss before a new project is opened. The clean
 // recovery exception must allow guarded restart even with backend unavailable.
 const current=await identity(initialRoot.pid);assert.equal(current.started,initialRoot.started);assert.equal(current.parent,owner.pid);
 process.kill(initialRoot.pid,'SIGKILL');
 const lost=await until(status,value=>value.phase==='error','actual unexpected root loss',15000);
 const restart=page.evaluate(()=>window.electronAPI.restartPython());
 const progress=await until(async()=>{if(await confirmation.isVisible().catch(()=>false))return 'confirmation';if((await status()).phase==='starting')return 'starting';return null;},Boolean,'actual clean native recovery');
 assert.equal(progress,'starting','Clean unready recovery should not ask for explicit discard.');
 await restart;
 const recovered=await until(status,value=>value.phase==='ready'&&value.generation!==initial.generation,'actual authenticated ready fresh process',120000);
 assert.equal(await confirmation.isVisible(),false);
 const newRoot=await ownedRoot();assert.notEqual(newRoot.pid,initialRoot.pid);
 await record('clean unavailable native backend restarts without destructive approval',{oldGeneration:lost.generation,newGeneration:recovered.generation,oldRoot:initialRoot.pid,newRoot:newRoot.pid});
 const finalQuit=page.evaluate(()=>window.electronAPI.quitApplication()).catch(()=>undefined);
 await until(async()=>{if(owner.exitCode!==null)return true;const discard=page.getByRole('button',{name:'Discard changes and continue',exact:true});if(await discard.isVisible().catch(()=>false)&&await discard.isEnabled().catch(()=>false))await discard.click({timeout:5000}).catch(error=>{if(owner.exitCode===null&&!page.isClosed())throw error;});return owner.exitCode!==null;},Boolean,'actual native quit',90000);
 await finalQuit;assert.equal(owner.exitCode,0);clean=true;
 await assertHashes();await record('clean native quit; immutable package/archive hashes intact',{exitCode:owner.exitCode});
} finally {
 removeRule();
 if(app&&!clean){await page?.screenshot({path:join(output,'failure.png')}).catch(()=>undefined);await Promise.race([app.close().catch(()=>undefined),pause(5000)]);if(owner?.exitCode===null&&owner?.signalCode===null)owner.kill('SIGTERM');}
}
