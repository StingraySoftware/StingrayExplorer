/**
 * Actual macOS external IPC qualification. Run only with explicit authorization
 * to open the official docs and the unsent qa@example.invalid mailto composer.
 * Usage: node e2e/native-external-macos.mjs NEW_PRIVATE_OUTPUT ELECTRON_EXE PLAYWRIGHT_TOOLS
 * In a second terminal run the observer's baseline, https and mailto commands
 * when indicated. It observes only new owned browser tabs and never sends mail.
 * Preserve the private result evidence and remove the private output afterward.
 */
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { access, copyFile, mkdir, writeFile } from 'node:fs/promises';
import { dirname, isAbsolute, join, relative, resolve, sep } from 'node:path';
import { execFileSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';
const [, , outputArg, executableArg, toolsArg] = process.argv;
assert.equal(process.platform,'darwin');
assert.ok(outputArg && executableArg && toolsArg);
const source=resolve(dirname(fileURLToPath(import.meta.url)),'..');
const scratch=resolve(outputArg);
const location=relative(source,scratch);
assert.ok(location==='..' || location.startsWith('..'+sep) || isAbsolute(location), 'Use a new private output outside the checkout');
await mkdir(scratch);
for (const name of ['profile','crashes','compiled']) await mkdir(join(scratch,name));
await copyFile(join(source,'e2e','native-external-macos-harness.cjs'),join(scratch,'harness.cjs'));
await writeFile(join(scratch,'trusted.html'),`<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>Stingray native external handler qualification</title></head>
<body><h1>Native external handler qualification</h1><p>Private Electron preload and IPC test window.</p></body></html>
`);
execFileSync(process.execPath,[join(source,'node_modules','typescript','bin','tsc'),
  '--ignoreConfig','--target','es2022','--module','commonjs','--moduleResolution','node',
  '--ignoreDeprecations','6.0','--esModuleInterop','--skipLibCheck','--rootDir',source,
  '--outDir',join(scratch,'compiled'),...['preload','ipcHandlers','backendSessionPolicy','backendStatus'].map(name=>join(source,'electron',name+'.ts'))],{cwd:source,stdio:'inherit'});
const {_electron:electron}=createRequire(join(resolve(toolsArg),'package.json'))('playwright');
const executable=resolve(executableArg);
const evidence={platform:process.platform,arch:process.arch,events:[]};
async function record(phase,details={}){evidence.events.push({phase,utc:new Date().toISOString(),...details});await writeFile(join(scratch,'electron-evidence.json'),JSON.stringify(evidence,null,2));console.log(phase,JSON.stringify(details));}
async function waitMarker(name,timeout=120000){const end=Date.now()+timeout;for(;;){try{await access(join(scratch,name));return;}catch{}if(Date.now()>end)throw Error('Timed out waiting for '+name);await new Promise(r=>setTimeout(r,150));}}
let app;
try {
 console.log('Run the native observer baseline command before dispatch.');
 await waitMarker('baseline-tab-ids.json');
 app=await electron.launch({executablePath:executable,args:[join(scratch,'harness.cjs')],chromiumSandbox:true,timeout:60000});
 const page=await app.firstWindow();
 await page.getByRole('heading',{name:'Native external handler qualification'}).waitFor();
 const native=await app.evaluate(({app,BrowserWindow})=>({version:process.versions.electron,platform:process.platform,arch:process.arch,profile:app.getPath('userData'),sandboxSwitch:!app.commandLine.hasSwitch('no-sandbox'),windowPrefs:BrowserWindow.getAllWindows()[0].webContents.getLastWebPreferences()}));
 assert.equal(native.platform,'darwin');assert.equal(native.arch,'arm64');assert.equal(native.sandboxSwitch,true);assert.equal(native.windowPrefs.sandbox,true);assert.equal(native.windowPrefs.contextIsolation,true);assert.equal(native.profile,join(scratch,'profile'));
 await record('actual trusted native Electron ready',{electron:native.version,pid:app.process().pid,sandbox:true,contextIsolation:true,privateProfile:true});
 const docs='https://stingrayexplorer.readthedocs.io/';
 assert.equal(await page.evaluate(async url=>{await window.electronAPI.openExternal(url);return true;},docs),true);
 await record('real native HTTPS IPC resolved',{url:docs});
 console.log('Run the native observer https command to verify and close only the owned docs tab.');
 await waitMarker('dispatch-mail');
 const mail='mailto:qa@example.invalid?subject=Stingray%20Explorer%20native%20handler%20qualification%20(unsent)';
 assert.equal(await page.evaluate(async url=>{await window.electronAPI.openExternal(url);return true;},mail),true);
 await record('real native mailto IPC resolved',{recipient:'qa@example.invalid',subject:'Stingray Explorer native handler qualification (unsent)'});
 console.log('Run the native observer mailto command. No message may be sent.');
 await waitMarker('finished');
 await app.close();
 await record('actual private Electron closed');
} finally {if(app)await app.close().catch(()=>undefined);}
