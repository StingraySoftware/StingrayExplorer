/** Test-only packaged Electron harness importing the real compiled manager. */
const assert = require('node:assert/strict');
const { createHash } = require('node:crypto');
const fs = require('node:fs/promises');
const path = require('node:path');
const { app } = require('electron');
const { PythonManager } = require('./compiled/pythonManager.js');
const scratch = path.join(__dirname, '..', '..', '..');
const control = path.join(scratch, 'control.json');
const pause = ms => new Promise(resolve => setTimeout(resolve, ms));
let manager;
app.setPath('userData', path.join(scratch, 'profile'));
app.setPath('crashDumps', path.join(scratch, 'crashes'));
app.whenReady().then(async () => {
  const evidence = { platform: process.platform, arch: process.arch, electron: process.versions.electron, ownerPid: process.pid, events: [] };
  async function record(details) {
    evidence.events.push(details);
    await fs.writeFile(path.join(scratch, 'manager-evidence.json'), JSON.stringify(evidence, null, 2));
  }
  let result = 1;
  try {
    assert.equal(process.platform, 'win32');
    assert.equal(process.arch, 'x64');
    assert.equal(app.isPackaged, true, 'Actual packaged-mode backend selection required');
    assert.equal(app.commandLine.hasSwitch('no-sandbox'), false);
    const inputs = JSON.parse(await fs.readFile(control,'utf8'));
    const observation = await fs.realpath(inputs.observation);
    assert.equal(createHash('sha256').update(await fs.readFile(observation)).digest('hex'), '34fe9cbfe71bf89b5bec24e93adc113557c3a09349e90f51476beb8a24bfbf6d');
    const executable = path.join(process.resourcesPath,'python-backend','stingray-backend.exe');
    assert.equal(createHash('sha256').update(await fs.readFile(executable)).digest('hex'), inputs.backendSha256);
    manager = new PythonManager();
    const starting = [];
    const unexpectedExits = [];
    manager.setLogCallback((_level,message) => {
      if (message.startsWith('Starting Python backend: ')) starting.push(Date.now());
      // Do not expose log contents, private keys or grants.
    });
    manager.setUnexpectedExitCallback(info => unexpectedExits.push(info));
    const first = manager.start();
    const overlapping = manager.start();
    assert.strictEqual(overlapping,first,'Simultaneous starts must share one promise');
    await record({phase:'simultaneous-starts',samePromise:true});
    await first;
    assert.equal(manager.getIsRunning(),true);
    assert.equal(starting.length,1);
    const file = await manager.issueFileGrant(observation,'read');
    // Observe only the authorized file path, never read/log grant/token fields.
    assert.equal(path.normalize(file.path).toLowerCase(),path.normalize(observation).toLowerCase());
    await record({phase:'authenticated-ready',startedOnce:true,port:manager.getPort(),measuredObservationSha256:'34fe9cbfe71bf89b5bec24e93adc113557c3a09349e90f51476beb8a24bfbf6d',genuineReadGrant:true});
    // Wait for the independent Win32 observer's genuine process+console sample.
    const deadline=Date.now()+20000;
    for(;;) {
      try { await fs.access(path.join(scratch,'observer-ready')); break; }
      catch { if(Date.now()>deadline)throw Error('Win32 observer failed to inspect ready backend'); }
      await pause(100);
    }
    await manager.stop();
    assert.equal(manager.getIsRunning(),false);
    assert.equal(unexpectedExits.length,0);
    await record({phase:'clean-stop',unexpectedExitCount:0});
    result=0;
  } catch(error){
    await record({phase:'failed',error:error instanceof Error?error.message:String(error)});
  } finally {
    if(manager)await manager.stop().catch(()=>undefined);
    app.exit(result);
  }
});
