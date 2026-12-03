/** Launch an extracted production app outside the checkout and observe quit. */
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { mkdir, mkdtemp, readdir, realpath, writeFile } from 'node:fs/promises';
import { createRequire } from 'node:module';
import { dirname, join, resolve } from 'node:path';
import { tmpdir } from 'node:os';
import { fileURLToPath } from 'node:url';
import { parseArgs } from 'node:util';
import { recordApplicationProcesses, watchApplicationExit, monitorFinalQuit, monitorQuitDialogs } from './native_evidence.mjs';

const { values } = parseArgs({ options: {
  app: { type: 'string' },
  python: { type: 'string' },
  'tools-dir': { type: 'string' },
  output: { type: 'string' },
  'disconnect-inspector-on-quit': { type: 'boolean', default: false },
} });
assert.ok(values.app, 'Pass --app /absolute/path/Stingray Explorer.app');
const root = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const bundle = await realpath(resolve(values.app));
assert.ok(!bundle.startsWith(`${root}/`), 'The portability smoke must use an extracted app outside the checkout');
const binaries = await readdir(join(bundle, 'Contents/MacOS'));
assert.equal(binaries.length, 1);
const outputCandidate = values.output ? resolve(values.output) : await mkdtemp(join(tmpdir(), 'stingray-portable-smoke-'));
await mkdir(outputCandidate, { recursive: true });
const output = await realpath(outputCandidate);
const cwd = join(output, 'working-directory');
const profile = join(output, 'chromium-profile');
const emptyPath = join(output, 'empty-tool-path');
const scratch = join(output, 'temporary-files');
await Promise.all([cwd, profile, emptyPath, scratch].map((path) => mkdir(path)));
const requireTools = createRequire(join(resolve(values['tools-dir'] ?? root), 'package.json'));
const { _electron: electron } = requireTools('playwright');
const python = values.python ? resolve(values.python) : join(root, '.pixi/envs/default/bin/python');
const rendererErrors = [];
let lifecycle;
let quitRequested = false;
let app;
let processHandle;
let children = [];
let successfulQuit = false;
const startedAt = performance.now();

async function poll(operation, predicate, label, timeout = 180_000) {
  const end = Date.now() + timeout;
  do {
    const result = await operation();
    if (predicate(result)) return result;
    await new Promise((resolvePromise) => setTimeout(resolvePromise, 100));
  } while (Date.now() < end);
  throw new Error(`Timed out waiting for ${label}`);
}

function inspectChildren() {
  return JSON.parse(execFileSync(python, ['-c',
    'import json,psutil,sys\nitems=[]\nfor p in psutil.Process(int(sys.argv[1])).children(recursive=True):\n try: items.append({"pid":p.pid,"created":p.create_time(),"executable":p.exe()})\n except (psutil.NoSuchProcess,psutil.AccessDenied): pass\nprint(json.dumps(items))', String(processHandle.pid)], { encoding: 'utf8' }));
}

function remainingChildren() {
  return JSON.parse(execFileSync(python, ['-c',
    'import json,psutil,sys\nitems=[]\nfor item in json.loads(sys.argv[1]):\n try:\n  p=psutil.Process(item["pid"])\n  if p.create_time()==item["created"] and p.is_running() and p.status()!=psutil.STATUS_ZOMBIE: items.append(p.pid)\n except psutil.NoSuchProcess: pass\nprint(json.dumps(items))', JSON.stringify(children)], { encoding: 'utf8' }));
}

try {
  app = await electron.launch({
    executablePath: join(bundle, 'Contents/MacOS', binaries[0]), cwd,
    args: [`--user-data-dir=${profile}`],
    env: { PATH: emptyPath, TMPDIR: scratch, LANG: 'en_US.UTF-8', NODE_ENV: 'development', ELECTRON_RENDERER_URL: 'http://127.0.0.1:1/must-not-be-used' },
    timeout: 240_000,
  });
  processHandle = app.process();
  const exitReceipt = watchApplicationExit(processHandle, output);
  lifecycle = await monitorFinalQuit(app, output, values['disconnect-inspector-on-quit']);
  const page = await app.firstWindow();
  const finishQuitDialogs = monitorQuitDialogs(page, lifecycle.markers, () => quitRequested);
  page.on('pageerror', (error) => rendererErrors.push(String(error)));
  const status = await poll(() => page.evaluate(() => window.electronAPI.getBackendStatus()), (state) => state.phase === 'ready', 'relocated frozen backend readiness', 240_000);
  const readyMs = performance.now() - startedAt;
  const shell = await app.evaluate(({ app: nativeApp }) => ({
    isPackaged: nativeApp.isPackaged, appPath: nativeApp.getAppPath(), executable: process.execPath, cwd: process.cwd(),
    userData: nativeApp.getPath('userData'), sessionData: nativeApp.getPath('sessionData'), architecture: process.arch,
  }));
  assert.equal(shell.isPackaged, true);
  assert.equal(shell.architecture, process.arch);
  assert.ok(shell.appPath.startsWith(`${bundle}/`));
  assert.equal(shell.cwd, cwd);
  assert.equal(shell.userData, profile);
  assert.equal(shell.sessionData, profile);
  assert.equal(await page.evaluate(() => window.electronAPI.isDev()), false);
  assert.ok(page.url().startsWith('file://'));
  await page.getByRole('heading', { name: 'Welcome to Stingray Explorer', exact: true }).waitFor();
  children = inspectChildren();
  assert.ok(children.some((child) => child.executable.startsWith(`${bundle}/`) && child.executable.endsWith('/stingray-backend')));
  assert.ok(children.every((child) => child.executable.startsWith(`${bundle}/`)));
  console.log('PASS relocated packaged renderer and backend with empty PATH and isolated app data');
  const quitAtEpoch = Date.now();
  const quitStarted = performance.now();
  quitRequested = true;
  await app.evaluate(({ app: nativeApp }) => nativeApp.quit()).catch((error) => {
    // Inspector disconnection in will-quit can dispose the automation session.
    if (!values['disconnect-inspector-on-quit']) throw error;
  });
  const exit = await poll(async () => ({ code: processHandle.exitCode, signal: processHandle.signalCode }), (state) => state.code !== null || state.signal !== null, 'normal relocated application process exit');
  assert.equal(exit.code, 0);
  assert.equal(exit.signal, null);
  await poll(async () => remainingChildren(), (remaining) => remaining.length === 0, 'relocated application child cleanup', 20_000);
  const quitMs = performance.now() - quitStarted;
  assert.deepEqual(rendererErrors, []);
  const javascriptDialogs = await finishQuitDialogs();
  const markers = lifecycle.markers;
  const processInventory = recordApplicationProcesses(python, output, exitReceipt(), children);
  successfulQuit = true;
  const willQuit = markers.find((marker) => marker.event === 'will-quit');
  const report = {
    schema: 'stingray-explorer.portable-startup.v1', status: 'passed', shell, backend_status: status,
    launch_to_authenticated_ready_ms: readyMs,
    app_will_quit_after_intent_ms: willQuit.at_epoch_ms - quitAtEpoch,
    process_exit_and_child_cleanup_after_intent_ms: quitMs,
    debugger_drain_observed: lifecycle.debuggerDrainObserved,
    inspector_disconnected_in_will_quit: markers.some((marker) => marker.event === 'inspector-detach-requested'),
    lifecycle_markers: markers,
    process_exit: { ...exit, captured_owned_children_remaining: 0 },
    root_exit_receipt: exitReceipt(), process_inventory: processInventory, javascript_dialogs: javascriptDialogs,
    isolation: { cwd, profile, path: emptyPath, app_outside_checkout: true },
  };
  await writeFile(join(output, 'result.json'), JSON.stringify(report, null, 2));
  console.log('PASS relocated app quit with exit code 0 and all captured children gone');
  console.log(`Portability report: ${join(output, 'result.json')}`);
} catch (error) {
  await writeFile(join(output, 'result.json'), JSON.stringify({ status: 'failed', error: String(error), lifecycle_markers: lifecycle?.markers, debugger_drain_observed: lifecycle?.debuggerDrainObserved, rendererErrors }, null, 2));
  throw error;
} finally {
  if (app && !successfulQuit) {
    children.push(...await Promise.resolve().then(inspectChildren).catch(() => []));
    await app.evaluate(({ app: nativeApp }) => nativeApp.exit(1)).catch(() => {});
    if (children.length) execFileSync(python, ['-c',
      'import json,psutil,sys\nowned=[]\nfor item in json.loads(sys.argv[1]):\n try:\n  p=psutil.Process(item["pid"])\n  if p.create_time()==item["created"] and p.is_running(): p.terminate(); owned.append(p)\n except psutil.NoSuchProcess: pass\n_,alive=psutil.wait_procs(owned,timeout=3)\nfor p in alive:\n try: p.kill()\n except psutil.NoSuchProcess: pass\npsutil.wait_procs(alive,timeout=3)', JSON.stringify(children)], { stdio: 'pipe' });
  }
}
