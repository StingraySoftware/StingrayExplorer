/** Actual frozen native discard reapproval after a new measured result arrives.
 * Run on Linux inside a dedicated offline local namespace with loopback, private
 * Xvfb/D-Bus and a task-owned application profile. Keep the package and genuine
 * measured workspace archive immutable. Use a new output directory.
 * Usage: node e2e/packaged-native-discard-reapproval.mjs PACKAGE_ROOT TOOLS_ROOT OUTPUT ARCHIVE REFERENCE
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
import { mkdir, readFile, writeFile } from 'node:fs/promises';
import { createRequire } from 'node:module';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { spawn } from 'node:child_process';
import { once } from 'node:events';
const [, , packageRoot, toolsRoot, outputArg, archiveArg, referenceArg, ...candidateHashes] = process.argv;
assert.ok(candidateHashes.length === 0 || (candidateHashes.length === 3 && candidateHashes.every(hash => /^[a-f0-9]{64}$/.test(hash))),
  'Provide all three verified candidate SHA-256 values or omit them for the established package.');
assert.ok(process.platform==='linux'&&packageRoot&&toolsRoot&&outputArg&&archiveArg&&referenceArg);
const root=resolve(packageRoot), output=resolve(outputArg), archive=resolve(archiveArg);
const expected=JSON.parse(await readFile(resolve(referenceArg),'utf8')).projects.a;
const executable=join(root,'stingray-explorer');const backend=join(root,'resources/python-backend/stingray-backend');const asar=join(root,'resources/app.asar');
const hashes=[candidateHashes[0] ?? 'e76f0a73325dd2aba2074beb5fafa564fd8a7595d47349c81f35b58c717bf924', candidateHashes[1] ?? 'f5cb93f3c93d1a06c55fc9d031ae420bf378712dded59c027619e408de3ac0ee', candidateHashes[2] ?? '3579201d75c2c7545f800434494c16e2bf8175f043a5044b9a98a8ab2ca096d9',expected.sha256];
async function hash(path){const h=createHash('sha256');for await(const chunk of createReadStream(path))h.update(chunk);return h.digest('hex');}
const assertHashes=async()=>assert.deepEqual(await Promise.all([executable,backend,asar,archive].map(hash)),hashes);
await assertHashes();await mkdir(output);
const picker=join(dirname(fileURLToPath(import.meta.url)),'native-linux-workspace-picker.py');
const { _electron: electron }=createRequire(join(resolve(toolsRoot),'package.json'))('playwright');
const pause=ms=>new Promise(resolve=>setTimeout(resolve,ms));
async function until(operation,condition,message,timeout=30000){const limit=Date.now()+timeout;do{const value=await operation();if(condition(value))return value;await pause(100);}while(Date.now()<limit);throw Error('Timed out waiting for '+message);}
const app=await electron.launch({executablePath:executable,cwd:root,args:[`--user-data-dir=${join(output,'profile')}`,'--ozone-platform=x11'],chromiumSandbox:true,timeout:120000});
const owner=app.process();const page=await app.firstWindow();page.setDefaultTimeout(45000);let clean=false;let session,paused;
const evidence={artifact:{app:hashes[0],backend:hashes[1],asar:hashes[2]},archive:{sha256:expected.sha256,originalId:expected.result.result_id},events:[]};
async function record(label,details={}){evidence.events.push({label,...details});await writeFile(join(output,'evidence.json'),JSON.stringify(evidence,null,2));console.log(label,JSON.stringify(details));}
const button=name=>page.getByRole('button',{name,exact:true});const field=name=>page.getByRole('textbox',{name,exact:true});
try {
 assert.equal(await app.evaluate(({app})=>app.isPackaged&&!app.commandLine.hasSwitch('no-sandbox')),true);
 await until(()=>page.evaluate(()=>window.electronAPI.getBackendStatus()),value=>value.phase==='ready','actual frozen backend ready',120000);
 const opened=page.waitForResponse(item=>new URL(item.url()).pathname==='/api/projects/open'&&item.request().method()==='POST');
 const native=spawn('/usr/bin/python3',[picker,'select',archive],{stdio:'inherit'});
 await Promise.all([app.evaluate(({Menu})=>{const file=Menu.getApplicationMenu().items.find(item=>item.label.replaceAll('&','')==='File');const open=file.submenu.items.find(item=>item.label.replaceAll('&','')==='Open Project...');open.click();}),once(native,'exit').then(([code])=>assert.equal(code,0))]);
 assert.equal((await (await opened).json()).success,true);
 await page.getByRole('heading',{name:'Power Spectrum',exact:true}).waitFor();await page.getByText('Result ID: '+expected.result.result_id,{exact:true}).waitFor();
 assert.equal(await field('Time bin dt (s)').inputValue(),expected.draft);
 await field('Time bin dt (s)').fill('0.125');await field('Store as (optional)').fill('discard-confirmation-race');
 const endpoint='/api/spectrum/power-spectrum';session=await page.context().newCDPSession(page);
 let arrive;const ready=new Promise(resolve=>{arrive=resolve;});
 const handler=event=>{
  const resume=()=>session.send(event.responseStatusCode!==undefined?'Fetch.continueResponse':'Fetch.continueRequest',{requestId:event.requestId});
  if(event.request.method!=='POST'||paused){void resume().catch(error=>{if(!String(error).includes('Invalid InterceptionId'))console.error(String(error));});return;}
  assert.equal(new URL(event.request.url).pathname,endpoint);paused=resume;arrive();
 };
 session.on('Fetch.requestPaused',handler);await session.send('Fetch.enable',{patterns:[{urlPattern:'*://127.0.0.1:*'+endpoint,requestStage:'Response'}]});
 const computed=page.waitForResponse(item=>new URL(item.url()).pathname===endpoint&&item.request().method()==='POST');
 await button('Compute').click();
 await Promise.race([ready,pause(30000).then(()=>{throw Error('Actual scientific response not held');})]);
 const quit=page.evaluate(()=>window.electronAPI.quitApplication());
 const confirmation=page.getByRole('dialog',{name:'Unsaved analysis work'});await confirmation.waitFor();
 await record('actual dirty native Quit confirmation open while genuine calculation receipt held');
 await paused();paused=null;session.off('Fetch.requestPaused',handler);await session.send('Fetch.disable');await session.detach();session=null;
 const result=await (await computed).json();assert.equal(result.success,true);assert.deepEqual(result.data.freq,expected.result.freq);assert.deepEqual(result.data.power,expected.result.power);assert.notEqual(result.data.result_id,expected.result.result_id);
 await page.getByText('Result ID: '+result.data.result_id,{exact:true}).waitFor();
 await confirmation.getByRole('button',{name:'Discard changes and continue'}).click();
 await confirmation.getByText(/workspace changed while this question was open/i).waitFor();
 assert.equal(owner.exitCode,null);assert.equal((await page.evaluate(()=>window.electronAPI.getBackendStatus())).phase,'ready');
 await record('first actual native discard refused after genuine measured result edit',{newId:result.data.result_id,points:result.data.freq.length,oldId:expected.result.result_id,backendAlive:true});
 await confirmation.getByRole('button',{name:'Discard changes and continue'}).click();
 await until(()=>owner.exitCode,code=>code!==null,'fresh native discard approval permits actual quit',90000);await quit;assert.equal(owner.exitCode,0);clean=true;
 await assertHashes();await record('second actual native discard approved latest revision; clean native quit; source archive/artifact intact');
} finally {
 if(paused)await paused().catch(()=>undefined);if(session)await session.detach().catch(()=>undefined);
 if(!clean){await page.screenshot({path:join(output,'failure.png')}).catch(()=>undefined);await Promise.race([app.close().catch(()=>undefined),pause(5000)]);if(owner.exitCode===null&&owner.signalCode===null)owner.kill('SIGTERM');}
}
