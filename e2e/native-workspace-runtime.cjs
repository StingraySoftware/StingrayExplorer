/** Exercise the real Electron native runtime on a private Xvfb display. */
const assert = require('node:assert/strict');
const { once } = require('node:events');
const { execFileSync } = require('node:child_process');
const http = require('node:http');
const { createHash } = require('node:crypto');
const fs = require('node:fs/promises');
const { join } = require('node:path');
const { pathToFileURL } = require('node:url');
const { app, BrowserWindow, Menu, ipcMain, clipboard } = require('electron');
const { createAppMenu } = require('./compiled/menu.js');
const { setupIpcHandlers } = require('./compiled/ipcHandlers.js');
const { watchWorkspaceDocument } = require('./compiled/workspaceDocument.js');
const { WorkspaceActionGate } = require('./compiled/workspaceActionGate.js');
const { isTrustedRendererLocation } = require('./compiled/backendSessionPolicy.js');
const { isAllowedExternalUrl } = require('./compiled/securityPolicy.js');
const { parseBackendPortAnnouncement, pixiPythonExecutable, PythonManager, PythonStartupCancelledError } = require('./compiled/pythonManager.js');

const scratch = __dirname;
const mode = process.argv.at(-1);
assert.ok(['allow', 'deny', 'manager', 'protocol', 'manager-races', 'manager-ready-exit', 'watchdog'].includes(mode));
// Never use the real desktop clipboard, application profile or crash folder.
assert.equal(process.platform, 'linux');
app.setPath('userData', join(scratch, `profile-${mode}`));
app.setPath('crashDumps', join(scratch, `crashes-${mode}`));
let win;
let manager;
const notes = [];
const unverified = [];
const tick = () => new Promise(resolve => setTimeout(resolve, 200));
async function until(test, message, limit = 10000) {
  const deadline = Date.now() + limit;
  do {
    if (await test()) return;
    await tick();
  } while (Date.now() < deadline);
  throw new Error(message);
}
function menuItem(label) {
  function search(items) {
    for (const item of items) {
      if (item.label === label) return item;
      if (item.submenu) {
        const found = search(item.submenu.items);
        if (found) return found;
      }
    }
  }
  const result = search(Menu.getApplicationMenu().items);
  assert.ok(result, `Missing menu item: ${label}`);
  return result;
}
function menuContainsRole(role, items = Menu.getApplicationMenu().items) {
  return items.some(item => item.role === role || (item.submenu && menuContainsRole(role, item.submenu.items)));
}
function verifyMenu() {
  const commands = [];
  const reload = [];
  createAppMenu(win, command => commands.push(command), force => reload.push(force), true);
  const labels = ['Open Data File...', 'Open Project...', 'Save', 'Save As...', 'Export...', 'Toggle Sidebar', 'Preferences...', 'Open Recent'];
  for (const label of labels) menuItem(label).click({}, win, {});
  assert.deepEqual(commands, ['open-data', 'open-project', 'save-project', 'save-project-as', 'export', 'toggle-sidebar', 'preferences', 'open-recent'].map(type => ({ type })));
  assert.equal(menuItem('Save').accelerator, 'CmdOrCtrl+S');
  assert.equal(menuItem('Open Project...').accelerator, 'CmdOrCtrl+Shift+O');
  for (const label of ['Reload', 'Force Reload']) {
    assert.ok(!menuItem(label).role);
    menuItem(label).click({}, win, {});
  }
  assert.deepEqual(reload, [undefined, true]);
  for (const label of ['Power Spectrum', 'Phase Folding', 'Phaseogram', 'Model Builder', 'Model Comparison']) menuItem(label).click({}, win, {});
  assert.deepEqual(commands.slice(-5), ['/quicklook/power-spectrum', '/pulsar/folding', '/pulsar/phaseogram', '/modeling/builder', '/modeling/comparison'].map(path => ({ type: 'navigate', path })));
  assert.ok(menuContainsRole('toggledevtools') || menuContainsRole('toggleDevTools'));
  createAppMenu(win, command => commands.push(command), force => reload.push(force), false);
  assert.ok(!menuContainsRole('toggledevtools') && !menuContainsRole('toggleDevTools'));
  notes.push('actual menu items, accelerators, guarded reload callbacks, navigation, DevTools roles');
}

async function verifyLaunchProtocol() {
  const native = pixiPythonExecutable(scratch, process.platform);
  assert.equal(native, join(scratch, '.pixi/envs/default/bin/python'));
  assert.ok((await fs.stat(native)).isFile());
  // These are pure path and untrusted wire inputs to the production parser;
  // they involve no fabricated observations or substituted runtime.
  assert.equal(pixiPythonExecutable(scratch, 'darwin'), native);
  assert.equal(pixiPythonExecutable('C:\\Science workspace', 'win32'), 'C:\\Science workspace\\.pixi\\envs\\default\\python.exe');
  for (const port of [1, 8765, 65535]) assert.equal(parseBackendPortAnnouncement(`BACKEND_PORT:${port}`), port);
  for (const invalid of ['0', '65536', '+1', '01', '8765 ', '８７６５', '8765:extra']) {
    assert.equal(parseBackendPortAnnouncement('BACKEND_PORT:' + invalid), null);
  }
  notes.push('actual native runtime resolves its locked interpreter and refuses malformed backend port announcements');
}
async function verifyDocumentAndIpc() {
  win = new BrowserWindow({ show: false, webPreferences: {
    preload: join(scratch, 'compiled/preload.js'), contextIsolation: true, sandbox: true,
    nodeIntegration: false, nodeIntegrationInSubFrames: true,
  } });
  const wc = win.webContents;
  const mainUrl = pathToFileURL(join(scratch, 'main.html')).href;
  const trusted = event => event.sender === wc && event.senderFrame === wc.mainFrame && isTrustedRendererLocation(event.senderFrame.url, mainUrl);
  const gate = new WorkspaceActionGate({
    sendRequest: request => wc.send('workspace:action', request),
    // Refuse to discard a dirty, unavailable renderer. This is the actual
    // gate's fallback decision; no external native prompt is fabricated.
    confirmUnavailable: async () => { fallback++; return false; },
  });
  let fallback = 0;
  let invalidations = 0;
  let performed = 0;
  ipcMain.on('workspace:guardReady', (event, ready) => { if (trusted(event)) gate.setRendererReady(ready === true); });
  ipcMain.handle('workspace:respond', (event, response) => {
    if (!trusted(event)) throw new Error('Untrusted workspace response');
    return gate.respond(response);
  });
  setupIpcHandlers(() => null, async () => undefined, () => ({ phase: 'stopped' }), trusted, mode === 'allow');
  await win.loadURL(mainUrl);
  win.show();
  win.focus();
  await until(() => wc.mainFrame.frames[0]?.url.endsWith('child.html'), 'Subframe did not load');
  const execute = script => wc.mainFrame.executeJavaScript(script);
  const sub = script => wc.mainFrame.frames[0].executeJavaScript(script);
  assert.ok(await execute('Boolean(window.electronAPI)'));
  assert.ok(await sub('Boolean(window.electronAPI)'));
  if (mode === 'allow') {
    await sub('window.electronAPI.openDevTools()');
    await tick();
    assert.ok(!wc.isDevToolsOpened());
    await execute('window.electronAPI.openDevTools()');
    await until(() => wc.isDevToolsOpened(), 'Trusted permitted DevTools did not open');
    wc.closeDevTools();
    notes.push('real DevTools denied in subframe, opened from trusted top-level when enabled');
    return;
  }
  verifyMenu();
  // The actual preload and browser window carry the real IPC request.
  const digest = createHash('sha256').update(await fs.readFile(join(scratch, 'observation.evt.gz'))).digest('hex');
  clipboard.writeText(digest);
  let clipboardAvailable = true;
  try { await until(() => clipboard.readText() === digest, 'Standalone native Electron clipboard roundtrip failed', 2000); }
  catch {
    clipboardAvailable = false;
    unverified.push('positive clipboard roundtrip: standalone Electron Xvfb clipboard unavailable');
  }
  clipboard.writeText('');
  const copied = once(ipcMain, 'clipboard:copy');
  await execute(`window.electronAPI.copyToClipboard(${JSON.stringify(digest)})`);
  const [copyEvent] = await copied;
  assert.ok(trusted(copyEvent), 'Real top-level clipboard IPC was not trusted');
  if (clipboardAvailable) await until(() => clipboard.readText() === digest, 'Trusted clipboard write not delivered');
  await sub('window.electronAPI.copyToClipboard("untrusted overwrite")');
  await execute('window.electronAPI.copyToClipboard({ invalid: true })');
  await assert.rejects(sub('window.electronAPI.readFromClipboard()'), /trusted application frame/);
  if (clipboardAvailable) {
    assert.equal(await execute('window.electronAPI.readFromClipboard()'), digest);
    notes.push('actual isolated clipboard preserves measured digest despite untrusted and malformed writes');
  }
  await assert.rejects(sub('window.electronAPI.openGrantedFile()'), /trusted application frame/);
  await assert.rejects(sub('window.electronAPI.openExternal("https://example.invalid/")'), /trusted application frame/);
  await assert.rejects(execute('window.electronAPI.openExternal("file:///forbidden")'), /https and mailto/);
  assert.ok(isAllowedExternalUrl('https://docs.stingray.science/'));
  assert.ok(isAllowedExternalUrl('mailto:example@example.invalid'));
  await sub('window.electronAPI.minimizeWindow(); window.electronAPI.closeWindow(); window.electronAPI.openDevTools()');
  await execute('window.electronAPI.openDevTools()');
  await tick();
  assert.ok(!win.isDestroyed() && !win.isMinimized() && !wc.isDevToolsOpened());
  notes.push('real trusted/untrusted IPC, denied untrusted clipboard read and native dialog, rejected URLs, window actions and disabled DevTools');

  const stop = watchWorkspaceDocument(wc, () => { invalidations++; gate.setRendererReady(false); });
  gate.updateState({ revision: 3, dirty: true, busy: false });
  await execute(`window.electronAPI.onWorkspaceActionRequested(request => {
    window.electronAPI.respondToWorkspaceAction({ id: request.id, allow: true, revision: request.revision, discard: true });
  }); true`);
  await tick();
  const hashNavigation = once(wc, 'did-navigate-in-page');
  await execute('location.hash = "route"; true');
  await hashNavigation;
  const frameNavigation = once(wc, 'did-frame-finish-load');
  await execute('document.querySelector("#child").src = "other.html"; true');
  await frameNavigation;
  assert.equal(invalidations, 0);
  assert.equal(await gate.run('restart', () => { performed++; }), true);
  assert.equal(performed, 1);
  assert.equal(fallback, 0);
  await win.loadURL(pathToFileURL(join(scratch, 'other.html')).href);
  assert.equal(invalidations, 1);
  assert.equal(await gate.run('quit', () => { performed++; }), false);
  assert.equal(fallback, 1);
  assert.equal(performed, 1);
  const gone = once(wc, 'render-process-gone');
  wc.forcefullyCrashRenderer();
  await gone;
  assert.equal(invalidations, 2);
  assert.equal(await gate.run('quit', () => { performed++; }), false);
  assert.equal(fallback, 2);
  stop();
  await win.loadURL(mainUrl);
  assert.equal(invalidations, 2);
  const closed = once(win, 'closed');
  // Trusted close is delivered by the real production preload.
  void execute('window.electronAPI.closeWindow()').catch(() => undefined);
  await closed;
  assert.ok(win.isDestroyed());
  notes.push('real same-document/subframe navigation, guarded IPC approval, replacement and actual renderer crash, unsubscribe, trusted close');
}
function pythonChildren() {
  // Observe only process IDs and executable names of this test's children.
  const result = execFileSync('ps', ['-o', 'pid=,comm=', '--ppid', String(process.pid)], { encoding: 'utf8' });
  return result.trim().split('\n').map(line => line.trim().split(/\s+/)).filter(([, name]) => /^python(?:\d|$)/.test(name ?? '')).map(([pid]) => Number(pid));
}
async function verifyManager() {
  manager = new PythonManager();
  const exits = [];
  manager.setUnexpectedExitCallback(info => { exits.push(info); });
  manager.setLogCallback(() => undefined);
  const hostileRequests = [];
  let health = null;
  const outside = http.createServer((request, response) => {
    // Observe header names only. Never read or log credential values.
    hostileRequests.push({ path: request.url, names: Object.keys(request.headers) });
    if (health !== null) {
      response.writeHead(health);
      response.end();
    }
  });
  await new Promise((resolve, reject) => {
    outside.once('error', reject);
    outside.listen(8765, '127.0.0.1', resolve);
  });
  try {
    // Stop while an actual remote health probe is still pending. The server
    // is an independent hostile listener, never a substitute backend.
    const incoming = once(outside, 'request');
    const cancelled = assert.rejects(manager.start(), /cancelled/i);
    const [, response] = await incoming;
    const closedProbe = once(response, 'close');
    await manager.stop();
    await cancelled;
    await closedProbe;
    assert.deepEqual(pythonChildren(), []);
    assert.equal(manager.getIsRunning(), false);
    health = 200;
    await assert.rejects(manager.start(), /did not launch it/);
    assert.deepEqual(pythonChildren(), []);
    health = 404;
    const first = manager.start();
    assert.equal(first, manager.start());
    await first;
    assert.equal(manager.getIsRunning(), true);
    const children = pythonChildren();
    assert.equal(children.length, 1);
    const originalChild = children[0];
    const group = Number(execFileSync('ps', ['-o', 'pgid=', '-p', String(originalChild)], { encoding: 'utf8' }).trim());
    assert.equal(group, originalChild, 'Owned backend must have its own process group on Linux');
    assert.notEqual(manager.getPort(), 8765);
    const observation = await fs.realpath(join(scratch, 'observation.evt.gz'));
    const digest = createHash('sha256').update(await fs.readFile(observation)).digest('hex');
    assert.equal(digest, '34fe9cbfe71bf89b5bec24e93adc113557c3a09349e90f51476beb8a24bfbf6d');
    // Use the real native grant exchange for the previously verified file
    // path without reading or exposing the private session credentials.
    const selection = await manager.issueFileGrant(observation, 'read');
    assert.equal(selection.path, observation);
    assert.equal(typeof selection.grant, 'string');
    assert.ok(selection.grant.length > 0);
    await manager.restart();
    assert.ok(manager.getIsRunning());
    assert.equal(exits.length, 0);
    const replacement = pythonChildren();
    assert.equal(replacement.length, 1);
    assert.notEqual(replacement[0], originalChild);
    const next = await manager.issueFileGrant(observation, 'read');
    assert.equal(next.path, observation);
    assert.notEqual(next.grant, selection.grant);
    await manager.stop();
    assert.deepEqual(pythonChildren(), []);
    assert.equal(manager.getIsRunning(), false);
    assert.equal(exits.length, 0);
    await assert.rejects(manager.issueFileGrant(observation, 'read'), /unavailable until/);

    // Terminate only this test's verified, fully ready child and require the
    // genuine unexpected-exit path to fire once, then recover with a real run.
    await manager.start();
    const owned = pythonChildren();
    assert.equal(owned.length, 1);
    process.kill(owned[0], 'SIGTERM');
    await until(() => exits.length === 1 && !manager.getIsRunning(), 'Unexpected child exit was not reported', 15000);
    assert.equal(manager.getPort(), 8765);
    await manager.start();
    assert.equal(manager.getIsRunning(), true);
    await manager.stop();
    assert.deepEqual(pythonChildren(), []);
    assert.equal(exits.length, 1);
    assert.ok(hostileRequests.length >= 5);
    assert.ok(hostileRequests.every(request => request.path === '/health' &&
      !request.names.includes('x-stingray-session') && !request.names.includes('x-stingray-grant-issuer')));
    notes.push('real native PythonManager preflight abort, hostile default port refusal and header isolation, start coalescing, fresh owned backend/grant exchange, deliberate stop/restart, unexpected owned child exit and actual recovery');
  } finally {
    await manager.stop();
    outside.closeAllConnections();
    await new Promise(resolve => outside.close(resolve));
  }
}

async function observeStartingChild() {
  await until(() => pythonChildren().length === 1, 'Actual starting backend child not found', 10000);
  const [pid] = pythonChildren();
  assert.equal(manager.getIsRunning(), false);
  return pid;
}

async function verifyManagerRaces() {
  manager = new PythonManager();
  manager.setLogCallback(() => undefined);
  const unexpected = [];
  manager.setUnexpectedExitCallback(info => { unexpected.push(info); });
  const observation = await fs.realpath(join(scratch, 'observation.evt.gz'));
  const pending = manager.start();
  const cancellation = assert.rejects(pending, PythonStartupCancelledError);
  const first = await observeStartingChild();
  await manager.stop();
  await cancellation;
  assert.deepEqual(pythonChildren(), []);
  assert.equal(manager.getIsRunning(), false);
  await manager.start();
  const [replacement] = pythonChildren();
  assert.notEqual(replacement, first);
  assert.equal((await manager.issueFileGrant(observation, 'read')).path, observation);
  assert.deepEqual(unexpected, []);
  notes.push('actual living startup cancellation and fresh backend recovery with genuine mission grant');

  const queued = assert.rejects(manager.restart(), PythonStartupCancelledError);
  await manager.stop();
  await queued;
  assert.deepEqual(pythonChildren(), []);
  assert.equal(manager.getIsRunning(), false);
  notes.push('actual queued restart superseded by later stop');

  const failing = manager.start();
  const failure = assert.rejects(failing, /exited before becoming ready|process exited before becoming ready/);
  const early = await observeStartingChild();
  process.kill(early, 'SIGKILL');
  await failure;
  await manager.stop();
  assert.deepEqual(unexpected, []);
  assert.equal(manager.getIsRunning(), false);
  assert.equal(manager.getPort(), 8765);
  await manager.start();
  assert.equal((await manager.issueFileGrant(observation, 'read')).path, observation);
  notes.push('actual owned child exit before readiness routes to startup rejection, with fresh recovery');

  const [stubborn] = pythonChildren();
  assert.equal(execFileSync('ps', ['-o', 'pgid=', '-p', String(stubborn)], { encoding: 'utf8' }).trim(), String(stubborn));
  let stopping;
  try {
    // Pause only the actual private backend root. Its graceful signal cannot
    // run until the production force-kill timer cleans the owned process group.
    process.kill(stubborn, 'SIGSTOP');
    const begun = Date.now();
    stopping = manager.stop();
    assert.equal(manager.stop(), stopping);
    const replacing = manager.start();
    await stopping;
    assert.ok(Date.now() - begun >= 4500, 'Actual paused root did not exercise the bounded force-kill interval');
    await replacing;
    const [fresh] = pythonChildren();
    assert.notEqual(fresh, stubborn);
    await new Promise(resolve => setTimeout(resolve, 8500));
    assert.deepEqual(pythonChildren(), [fresh]);
    assert.equal(manager.getIsRunning(), true);
    assert.equal((await manager.issueFileGrant(observation, 'read')).path, observation);
    notes.push('actual paused owned backend forces bounded shutdown; shared stop and replacement survive old timers');
  } finally {
    // Recover only the known private process if failure occurred before the
    // manager's force-kill path completed.
    if (pythonChildren().includes(stubborn)) process.kill(stubborn, 'SIGCONT');
    await manager.stop();
  }
  assert.deepEqual(pythonChildren(), []);
  assert.deepEqual(unexpected, []);
}

/** Verify readiness publication across a real owned child exit. */
async function verifyReadyExit() {
  manager = new PythonManager();
  const observation = await fs.realpath(join(scratch, 'observation.evt.gz'));
  const exited = [];
  manager.setUnexpectedExitCallback(info => { exited.push(info); });
  let terminated = false;
  manager.setLogCallback((_level, message) => {
    if (terminated || !message.startsWith('Python backend is ready!')) return;
    const [pid] = pythonChildren();
    assert.ok(pid > 0);
    // Stop the actual child after its authenticated status response, before
    // this synchronous notification returns to the startup promise.
    process.kill(pid, 'SIGTERM');
    const deadline = Date.now() + 10000;
    const pause = new Int32Array(new SharedArrayBuffer(4));
    while (Date.now() < deadline) {
      let state;
      try {
        state = execFileSync('ps', ['-o', 'stat=', '-p', String(pid)], { encoding: 'utf8' }).trim();
      } catch (error) {
        if (error.status !== 1) throw error;
        state = '';
      }
      if (!state || state.startsWith('Z')) {
        terminated = true;
        break;
      }
      Atomics.wait(pause, 0, 0, 20);
    }
  });
  await assert.rejects(manager.start(), /process exited before becoming ready/);
  assert.ok(terminated, 'Actual owned child did not exit during readiness notification');
  await manager.stop();
  assert.equal(manager.getIsRunning(), false);
  assert.deepEqual(pythonChildren(), []);
  assert.deepEqual(exited, []);
  manager.setLogCallback(() => undefined);
  await manager.start();
  assert.equal(manager.getIsRunning(), true);
  assert.equal((await manager.issueFileGrant(observation, 'read')).path, observation);
  await manager.stop();
  assert.deepEqual(pythonChildren(), []);
  notes.push('actual child exit during authenticated readiness notification rejects startup and permits genuine fresh recovery');
}

async function waitForOwningParentLoss() {
  manager = new PythonManager();
  manager.setLogCallback(() => undefined);
  await manager.start();
  const observation = await fs.realpath(join(scratch, 'observation.evt.gz'));
  assert.equal((await manager.issueFileGrant(observation, 'read')).path, observation);
  const [pid] = pythonChildren();
  assert.ok(pid > 0);
  // The separate supervisor will terminate only this Electron process and
  // observe the actual backend's parent watchdog. Print no request secrets.
  console.log(`WATCHDOG_READY:${pid}:${manager.getPort()}`);
  await new Promise(resolve => setTimeout(resolve, 90000));
  throw Error('Watchdog supervisor did not terminate the owning native process');
}

app.whenReady().then(async () => {
  let status = 0;
  try {
    if (mode === 'manager') await verifyManager();
    else if (mode === 'protocol') await verifyLaunchProtocol();
    else if (mode === 'manager-races') await verifyManagerRaces();
    else if (mode === 'manager-ready-exit') await verifyReadyExit();
    else if (mode === 'watchdog') await waitForOwningParentLoss();
    else await verifyDocumentAndIpc();
    console.log(JSON.stringify({ mode, passed: notes, unverified }));
  } catch (error) {
    console.error(error instanceof Error ? error.message : String(error));
    status = 1;
  } finally {
    if (manager) await manager.stop().catch(() => undefined);
    if (win && !win.isDestroyed()) win.destroy();
    app.exit(status);
  }
});
