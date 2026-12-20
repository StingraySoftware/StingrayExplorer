/** Real Linux native exec failure followed by actual same-app backend recovery.
 * Supply an immutable, previously verified x86-64 Linux package and genuine
 * measured M82 workspace reference. Use a dedicated Xvfb/D-Bus display, profile
 * and a coordinated local loopback; the actual native GTK error dialog must
 * work (some nested user namespaces prevent its system image loader).
 * Usage: node e2e/packaged-native-spawn-failure.mjs PACKAGE_ROOT TOOLS_ROOT OUTPUT ARCHIVE REFERENCE
 *        [APP_SHA BACKEND_SHA ASAR_SHA]
 * The driver creates a private package derivative in a NEW output directory,
 * changes only its known ELF interpreter entry, restores the exact original
 * bytes before restart, and verifies all immutable input/package hashes.
 * An actual OS ENOENT after a successful X_OK check exercises the process-error
 * path. Artifact hashes default to the verified 1ef7416 package. Use only a
 * candidate with the known validated ELF interpreter layout below.
 */
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { constants, createReadStream } from 'node:fs';
import { access, copyFile, mkdir, open, readFile, readlink, stat, writeFile } from 'node:fs/promises';
import { createRequire } from 'node:module';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { execFileSync, spawn } from 'node:child_process';
import { once } from 'node:events';
const [, , packageRoot, toolsRoot, outputArg, archiveArg, referenceArg, ...candidateHashes] = process.argv;
assert.ok(candidateHashes.length === 0 || (candidateHashes.length === 3 && candidateHashes.every(hash => /^[a-f0-9]{64}$/.test(hash))), 'Provide all three verified candidate hashes or omit them.');
assert.ok(process.platform === 'linux' && packageRoot && toolsRoot && outputArg && archiveArg && referenceArg);
const original = resolve(packageRoot), output = resolve(outputArg), archive = resolve(archiveArg);
const expected = JSON.parse(await readFile(resolve(referenceArg), 'utf8')).projects.a;
const root = join(output, 'package-copy'), relativeBackend = 'resources/python-backend/stingray-backend';
const originalBackend = join(original, relativeBackend), backend = join(root, relativeBackend);
const executable = join(root, 'stingray-explorer');
const trusted = [candidateHashes[0] ?? 'e76f0a73325dd2aba2074beb5fafa564fd8a7595d47349c81f35b58c717bf924', candidateHashes[1] ?? 'f5cb93f3c93d1a06c55fc9d031ae420bf378712dded59c027619e408de3ac0ee', candidateHashes[2] ?? '3579201d75c2c7545f800434494c16e2bf8175f043a5044b9a98a8ab2ca096d9', expected.sha256];
async function digest(path) { const hash = createHash('sha256'); for await (const chunk of createReadStream(path)) hash.update(chunk); return hash.digest('hex'); }
const hashes = candidate => Promise.all([join(candidate,'stingray-explorer'),join(candidate,relativeBackend),join(candidate,'resources/app.asar'),archive].map(digest));
assert.deepEqual(await hashes(original),trusted);
await mkdir(output);
execFileSync('/usr/bin/cp',['-a','--reflink=auto',original,root]);
assert.deepEqual(await hashes(root),trusted);
const source = await stat(originalBackend), copied = await stat(backend);
assert.ok(source.dev !== copied.dev || source.ino !== copied.ino, 'private derivative must not be a hard link');
assert.deepEqual(copied.mode,source.mode);
// Known verified x86-64 ELF PT_INTERP entry at byte offset 0x238 (28 bytes).
// Damage only the private derivative's ELF loader path. Keep file mode and
// all other bytes; the actual OS must reject exec even though X_OK passes.
const interpreterOffset = 0x238, interpreterLength = 28;
const known = Buffer.alloc(interpreterLength), missing = Buffer.alloc(interpreterLength);
known.write('/lib64/ld-linux-x86-64.so.2');
const missingLoader = '/__missing_stingray_loader';
assert.ok(Buffer.byteLength(missingLoader)<interpreterLength);
missing.write(missingLoader);
await assert.rejects(access(missingLoader), {code:'ENOENT'});
const picker=join(dirname(fileURLToPath(import.meta.url)),'native-linux-workspace-picker.py');
const { _electron: electron }=createRequire(join(resolve(toolsRoot),'package.json'))('playwright');
const pause=ms=>new Promise(resolve=>setTimeout(resolve,ms));
async function until(operation,condition,message,timeout=30000){const limit=Date.now()+timeout;do{const value=await operation();if(condition(value))return value;await pause(100);}while(Date.now()<limit);throw Error('Timed out waiting for '+message);}
const evidence={artifact:{app:trusted[0],backend:trusted[1],asar:trusted[2]},archive:{sha256:expected.sha256,id:expected.result.result_id},events:[]};
async function record(label,details={}){evidence.events.push({label,...details});await writeFile(join(output,'evidence.json'),JSON.stringify(evidence,null,2));console.log(label,JSON.stringify(details));}
async function descendants(pid){const children=(await readFile(`/proc/${pid}/task/${pid}/children`,'utf8').catch(()=> '')).trim().split(/\s+/).filter(Boolean).map(Number);const result=[];for(const child of children){const image=await readlink(`/proc/${child}/exe`).catch(()=>null);if(image)result.push({child,image});result.push(...await descendants(child));}return result;}
let app,page,owner,clean=false;
try {
 const file = await open(backend,'r+');
 try {
  const actual = Buffer.alloc(interpreterLength);
  assert.equal((await file.read(actual,0,actual.length,interpreterOffset)).bytesRead,actual.length);
  assert.deepEqual(actual,known);
  assert.equal((await file.write(missing,0,missing.length,interpreterOffset)).bytesWritten,missing.length);
 } finally { await file.close(); }
 await access(backend,constants.X_OK);
 assert.equal((await stat(backend)).mode,source.mode);
 assert.notEqual(await digest(backend),trusted[1]);
 const faultHash=await digest(backend);
 await record('private genuine executable ELF fault, executable-mode preflight remains valid',{loader:missingLoader,mode:source.mode&0o777,sourceUnchanged:true,faultHash});
 const startTime=Date.now();
 app=await electron.launch({executablePath:executable,cwd:root,args:[`--user-data-dir=${join(output,'profile')}`,'--ozone-platform=x11'],chromiumSandbox:true,timeout:120000});
 owner=app.process();
 const nativeError=spawn('/usr/bin/python3',[picker,'dismiss-backend-error'],{stdio:'inherit'});
 const dismissed=once(nativeError,'exit').then(([code])=>code);
 page=await app.firstWindow();page.setDefaultTimeout(45000);
 const dismissedCode=await dismissed;
 if(dismissedCode!==0){
  console.log('actual private X11 tree',execFileSync('/usr/bin/xwininfo',['-root','-tree'],{encoding:'utf8'}));
  console.log('private native error status before acknowledgement',await page.evaluate(()=>window.electronAPI.getBackendStatus()));
 }
 assert.equal(dismissedCode,0);
 assert.equal(await app.evaluate(({app})=>app.isPackaged&&!app.commandLine.hasSwitch('no-sandbox')),true);
 const status=()=>page.evaluate(()=>window.electronAPI.getBackendStatus());
 const failed=await until(status,value=>value.phase==='error','actual native spawn failure');
 assert.match(failed.error,/spawn.+ENOENT/i);
 assert.equal(failed.port,null);
 const children=await descendants(owner.pid);
 assert.ok(!children.some(({image})=>image===backend||/\/(?:python(?:[0-9.]+)?|stingray-backend)$/.test(image)));
 await record('real native exec returned ENOENT after executable preflight',{generation:failed.generation,error:failed.error,elapsedMs:Date.now()-startTime,nativeChildAbsent:true});
 await copyFile(originalBackend,backend);
 assert.deepEqual(await hashes(root),trusted);
 assert.equal((await stat(backend)).mode,source.mode);
 const restartStart=Date.now();
 const restarting=page.evaluate(()=>window.electronAPI.restartPython());
 const started=await until(async()=>({status:await status(),children:await descendants(owner.pid)}),value=>value.children.some(({image})=>image===backend),'actual immediate fresh process after failed spawn');
 const spawnMs=Date.now()-restartStart;
 assert.ok(spawnMs<4500, `Unexpected delay ${spawnMs} ms waiting on nonexistent process group`);
 await restarting;
 const recovered=await until(status,value=>value.phase==='ready'&&value.generation!==failed.generation,'actual authenticated ready after restoring executable',120000);
 await record('real native restart does not wait on nonexistent prior tree',{spawnMs,newGeneration:recovered.generation,oldGeneration:failed.generation,ownedChild:started.children.find(({image})=>image===backend).child});
 const quit=page.evaluate(()=>window.electronAPI.quitApplication()).catch(()=>undefined);
 await until(async()=>{if(owner.exitCode!==null)return true;const discard=page.getByRole('button',{name:'Discard changes and continue',exact:true});if(await discard.isVisible().catch(()=>false)&&await discard.isEnabled().catch(()=>false))await discard.click({timeout:5000}).catch(error=>{if(owner.exitCode===null&&!page.isClosed())throw error;});return owner.exitCode!==null;},Boolean,'actual native quit',90000);
 await quit;assert.equal(owner.exitCode,0);clean=true;
 assert.deepEqual(await hashes(original),trusted);assert.deepEqual(await hashes(root),trusted);
 await record('clean native quit and original/derivative/package/project hashes intact',{exitCode:owner.exitCode});
} finally {
 if(app&&!clean){await page?.screenshot({path:join(output,'failure.png')}).catch(()=>undefined);await Promise.race([app.close().catch(()=>undefined),pause(5000)]);if(owner?.exitCode===null&&owner?.signalCode===null)owner.kill('SIGTERM');}
 // Restore only the task-owned derivative before cleanup even if a check fails.
 if(await digest(backend)!==trusted[1])await copyFile(originalBackend,backend);
}
