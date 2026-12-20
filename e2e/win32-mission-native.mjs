/** Shared private Windows ARM64 packaged admission for the measured mission drivers. */
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { createReadStream } from 'node:fs';
import { mkdir, writeFile } from 'node:fs/promises';
import { dirname, isAbsolute, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { nativeWin32Picker, win32Bundle, win32Isolation, inspectWin32Processes, sameWin32Path, resolveWin32ApplicationIdentity, watchWin32ApplicationExit } from './native-win32-picker.mjs';
import { recordApplicationProcesses, watchApplicationExit } from './native_evidence.mjs';

export const nativeWindowsOptions = {
  'package-root': { type: 'string' }, 'tools-dir': { type: 'string' }, python: { type: 'string' },
  output: { type: 'string' }, 'app-manifest-sha256': { type: 'string' }, 'app-manifest': { type: 'string' },
  'package-executable-sha256': { type: 'string' }, 'package-asar-sha256': { type: 'string' },
  'package-backend-sha256': { type: 'string' },
};
const here = dirname(fileURLToPath(import.meta.url));
export async function fileDigest(path) {
  const hash = createHash('sha256');
  for await (const chunk of createReadStream(path)) hash.update(chunk);
  return hash.digest('hex');
}
function snapshot(python, pid, expectedCreated = null) {
  return JSON.parse(execFileSync(python, ['-B', '-c', `
import json, psutil, sys
try:
    root = psutil.Process(int(sys.argv[1]))
    processes = [] if sys.argv[2] and root.create_time() != float(sys.argv[2]) else [root, *root.children(recursive=True)]
except psutil.NoSuchProcess:
    processes = []
rows = []
for p in processes:
    try:
        rows.append(dict(pid=p.pid, created=p.create_time(), executable=p.exe()))
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        pass
print(json.dumps(rows))
`, String(pid), expectedCreated === null ? '' : String(expectedCreated)], { encoding: 'utf8', windowsHide: true }));
}
function terminateOwned(python, items) {
  return JSON.parse(execFileSync(python, ['-B', '-c', `
import json, psutil, sys
rows = json.load(sys.stdin)
def live():
    result = []
    for row in rows:
        try:
            p = psutil.Process(row['pid'])
            if p.create_time() == row['created'] and p.status() != psutil.STATUS_ZOMBIE:
                result.append(p)
        except psutil.NoSuchProcess:
            pass
    return result
for p in reversed(live()):
    try: p.terminate()
    except psutil.NoSuchProcess: pass
_, pending = psutil.wait_procs(live(), timeout=5)
for p in pending:
    try: p.kill()
    except psutil.NoSuchProcess: pass
psutil.wait_procs(pending, timeout=5)
print(json.dumps([p.pid for p in live()]))
`], { input: JSON.stringify(items), encoding: 'utf8', windowsHide: true }));
}
export async function win32MissionSession(values, evidence) {
  assert.equal(process.platform, 'win32', 'Actual Windows native desktop required');
  assert.equal(process.arch, 'arm64', 'Actual Windows native ARM64 Node required');
  for (const key of ['package-root', 'tools-dir', 'python', 'output']) assert.ok(values[key] && isAbsolute(values[key]), `Pass absolute --${key}`);
  for (const key of ['app-manifest-sha256', 'package-executable-sha256', 'package-asar-sha256', 'package-backend-sha256']) {
    assert.match(values[key] ?? '', /^[a-f0-9]{64}$/, `Bind exact --${key}`);
  }
  const python = resolve(values.python), output = resolve(values.output);
  const bundle = await win32Bundle(values['package-root']);
  const binding = async () => ({ manifest_sha256: values['app-manifest-sha256'],
    executable_sha256: await fileDigest(bundle.executable), asar_sha256: await fileDigest(bundle.asar), backend_sha256: await fileDigest(bundle.backend) });
  const initial = await binding();
  assert.deepEqual(initial, { manifest_sha256: values['app-manifest-sha256'], executable_sha256: values['package-executable-sha256'],
    asar_sha256: values['package-asar-sha256'], backend_sha256: values['package-backend-sha256'] });
  // The host qualification runner independently seals the whole application
  // tree. When its actual manifest file is supplied, independently hash it too.
  if (values['app-manifest']) assert.equal(await fileDigest(resolve(values['app-manifest'])), initial.manifest_sha256);
  evidence.application_binding = { manifest_sha256: initial.manifest_sha256, executable_sha256: initial.executable_sha256, asar_sha256: initial.asar_sha256 };
  evidence.backend_sha256 = initial.backend_sha256;
  evidence.windows_picker_sources = Object.fromEntries(await Promise.all(['native-win32-picker.mjs','native-win32-picker.py'].map(async name => [name, await fileDigest(join(here,name))])));
  evidence.windows_native_pickers = [];
  evidence.windows_native_processes = [];
  evidence.windows_application_exit_receipts = [];
  evidence.windows_profiles = [];
  evidence.windows_file_permissions = [];
  let active;
  function capture() {
    if (!active) return;
    const retain = items => {
      for (const item of items) active.owned.set(`${item.pid}:${item.created}`, item);
    };
    if (active.child.exitCode === null && active.child.signalCode === null) {
      retain(snapshot(python, active.child.pid, active.application?.launcher.created ?? null));
    }
    if (active.application && active.application.pid !== active.child.pid) {
      retain(snapshot(python, active.application.pid, active.application.created));
    }
  }
  function inspect(role, identities) {
    const known = new Set(evidence.windows_native_processes.map(item => `${item.pid}:${item.created}`));
    const fresh = identities.filter(item => !known.has(`${item.pid}:${item.created}`));
    if (!fresh.length) return;
    const observed = inspectWin32Processes(python, fresh);
    assert.equal(observed.length, fresh.length);
    for (const item of observed) {
      assert.equal(item.process_machine, 0, 'Actual owned process must be native, not emulated');
      assert.equal(item.native_machine, 0xaa64, 'Actual owned process must be ARM64');
      evidence.windows_native_processes.push({ role, profile: active.profile, ...item });
    }
  }
  return {
    bundle,
    async launch(electron, profile) {
      assert.ok(!active, 'Prior private application must have exited');
      const runtime = join(output, `${profile}-runtime`), profilePath = join(output, profile);
      await mkdir(runtime); await mkdir(profilePath);
      const working = join(runtime, 'working'), emptyPath = join(runtime, 'empty-path');
      await Promise.all([working, emptyPath].map(path => mkdir(path)));
      const isolated = await win32Isolation(python, runtime);
      const app = await electron.launch({ executablePath: bundle.executable, cwd: working,
        args: [`--user-data-dir=${profilePath}`], chromiumSandbox: true, timeout: 120_000,
        env: { ...isolated, PATH: emptyPath, NODE_ENV: 'development', ELECTRON_RENDERER_URL: 'http://127.0.0.1:1/must-not-be-used' } });
      const child = app.process();
      active = { child, app, profile, runtime, owned: new Map(), exit: watchApplicationExit(child, runtime) };
      capture();
      const application = await resolveWin32ApplicationIdentity(app, child.pid, python, bundle.executable);
      active.application = application;
      const { pid, created, executable } = application;
      active.owned.set(`${pid}:${created}`, { pid, created, executable });
      for (const identity of application.ancestry) active.owned.set(`${identity.pid}:${identity.created}`, identity);
      evidence.windows_native_processes.push({ role: 'application', profile, ...application });
      active.watcher = await watchWin32ApplicationExit(application, python, runtime);
      const page = await app.firstWindow();
      await page.waitForURL(url => url.protocol === 'file:', { timeout: 120_000 });
      await page.waitForFunction(() => Boolean(window.electronAPI), undefined, { timeout: 120_000 });
      const shell = await app.evaluate(({ app }) => ({ packaged: app.isPackaged, architecture: process.arch, executable: process.execPath,
        appPath: app.getAppPath(), userData: app.getPath('userData'), sessionData: app.getPath('sessionData'), cwd: process.cwd(),
        sandboxDisabled: app.commandLine.hasSwitch('no-sandbox') }));
      assert.equal(shell.packaged, true); assert.equal(shell.architecture, 'arm64'); assert.equal(shell.sandboxDisabled, false);
      for (const [actual, expected] of [[shell.executable,bundle.executable],[shell.appPath,bundle.asar],[shell.userData,profilePath],
        [shell.sessionData,profilePath],[shell.cwd,working]]) assert.ok(sameWin32Path(actual, expected));
      assert.equal(await page.evaluate(() => window.electronAPI.isDev()), false);
      evidence.windows_profiles.push({ profile, shell });
      return { app, page, child };
    },
    async ready() {
      const deadline = Date.now()+30_000;
      do {
        capture();
        const candidates = snapshot(python, active.application.pid, active.application.created).filter(item => sameWin32Path(item.executable, bundle.backend));
        if (candidates.length) { inspect('backend', candidates); return; }
        await new Promise(resolve => setTimeout(resolve,150));
      } while (Date.now()<deadline);
      throw Error('Actual native bundled Windows backend process was not observed');
    },
    capture,
    async picker(action, path, save, title) {
      assert.ok(active);
      const receipt = await nativeWin32Picker(python, active.application.pid, path, action, save, { title });
      evidence.windows_native_pickers.push({ profile: active.profile, ...receipt });
      capture();
      return receipt;
    },
    privateFile(path) {
      const receipt = JSON.parse(execFileSync(python, ['-B', join(here,'check-private-win32-file.py'), path], { encoding: 'utf8', windowsHide: true }));
      evidence.windows_file_permissions.push({ path, ...receipt });
      return receipt;
    },
    async finish() {
      assert.ok(active && active.child.exitCode === 0 && active.child.signalCode === null);
      const deadline = Date.now()+15_000;
      while (!active.exit() && Date.now()<deadline) await new Promise(resolve=>setTimeout(resolve,100));
      const actualExit = await active.watcher.wait();
      evidence.windows_application_exit_receipts.push({ profile: active.profile, ...actualExit });
      await active.watcher.stop();
      const receipt = recordApplicationProcesses(python, active.runtime, active.exit(), [...active.owned.values()]);
      assert.deepEqual(receipt.remaining, []);
      active = undefined;
    },
    async cleanup() {
      if (!active) return;
      try {
        capture();
        const remaining = terminateOwned(python, [...active.owned.values()]);
        evidence.windows_failure_cleanup = { remaining };
        await writeFile(join(active.runtime,'failure-cleanup.json'),JSON.stringify(evidence.windows_failure_cleanup,null,2));
        assert.deepEqual(remaining,[],'An owned test process survived failure cleanup');
      } finally {
        await active.watcher?.stop();
        active = undefined;
      }
    },
    async verifyBinding() {
      assert.ok(!active,'All private application processes must exit');
      assert.deepEqual(await binding(),initial);
      if (values['app-manifest']) assert.equal(await fileDigest(resolve(values['app-manifest'])),initial.manifest_sha256);
    },
  };
}
