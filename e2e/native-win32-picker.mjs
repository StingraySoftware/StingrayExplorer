/** Native Windows picker, isolated paths and independent OS process architecture. */
import assert from 'node:assert/strict';
import { execFileSync, spawn } from 'node:child_process';
import { existsSync, statSync } from 'node:fs';
import { mkdir, realpath, stat, writeFile } from 'node:fs/promises';
import { basename, dirname, isAbsolute, join, normalize, parse, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { createInterface } from 'node:readline';
import { captureProcessTree, remainingProcessTree } from './native-process-lifetime.mjs';

const helper = join(dirname(fileURLToPath(import.meta.url)), 'native-win32-picker.py');

/** Expected PE machine for the qualifying Node process; prove native execution separately. */
export function expectedWin32NativeMachine() {
  assert.equal(process.platform, 'win32', 'Actual Windows native desktop required');
  assert.ok(process.arch === 'x64' || process.arch === 'arm64', 'Actual Windows x64 or ARM64 Node required');
  return process.arch === 'x64' ? 0x8664 : 0xaa64;
}

function requireWindows(python) {
  const expectedMachine = expectedWin32NativeMachine();
  assert.ok(isAbsolute(python), 'Pass the actual locked host Python executable');
  return expectedMachine;
}

export function sameWin32Path(left, right) {
  return normalize(resolve(left)).toLowerCase() === normalize(resolve(right)).toLowerCase();
}

export async function win32Bundle(app) {
  assert.equal(process.platform, 'win32');
  const selected = await realpath(resolve(app));
  const executable = (await stat(selected)).isDirectory() ? await realpath(join(selected, 'Stingray Explorer.exe')) : selected;
  assert.equal(basename(executable).toLowerCase(), 'stingray explorer.exe');
  assert.ok((await stat(executable)).isFile());
  const bundle = dirname(executable);
  const asar = await realpath(join(bundle, 'resources', 'app.asar'));
  const backend = await realpath(join(bundle, 'resources', 'python-backend', 'stingray-backend.exe'));
  return { bundle, executable, asar, backend };
}

export async function win32Isolation(python, outputDir) {
  requireWindows(python);
  const { windows_directory } = JSON.parse(execFileSync(python, ['-B', helper, 'system-directory'], {
    encoding: 'utf8', windowsHide: true,
  }));
  assert.ok(isAbsolute(windows_directory));
  const home = join(outputDir, 'isolated-windows-home');
  const appData = join(outputDir, 'isolated-windows-appdata');
  const localData = join(outputDir, 'isolated-windows-localappdata');
  const temporary = join(outputDir, 'isolated-windows-tmp');
  await Promise.all([home, appData, localData, temporary].map(path => mkdir(path)));
  // Supply only OS loader necessities and task-owned application paths. The
  // caller separately supplies its private empty PATH and --user-data-dir.
  return { SystemRoot: windows_directory, WINDIR: windows_directory, SystemDrive: parse(windows_directory).root.slice(0, -1),
    USERPROFILE: home, APPDATA: appData, LOCALAPPDATA: localData, TEMP: temporary, TMP: temporary, TMPDIR: temporary };
}

export function inspectWin32Processes(python, identities) {
  requireWindows(python);
  assert.ok(identities.length);
  for (const item of identities) assert.ok(Number.isSafeInteger(item.pid) && item.pid > 0 && Number.isFinite(item.created) && isAbsolute(item.executable));
  return JSON.parse(execFileSync(python, ['-B', helper, 'inspect'], {
    input: JSON.stringify(identities), encoding: 'utf8', windowsHide: true,
  }));
}

/** Resolve the actual Electron main process, even when Playwright starts it through cmd.exe. */
export async function resolveWin32ApplicationIdentity(app, launcherPid, python, expectedExecutable) {
  const expectedMachine = requireWindows(python);
  assert.ok(Number.isSafeInteger(launcherPid) && launcherPid > 0 && isAbsolute(expectedExecutable));
  const launcher = JSON.parse(execFileSync(python, ['-B', '-c', `
import json, psutil, sys
p = psutil.Process(int(sys.argv[1]))
identity = dict(pid=p.pid, created=p.create_time(), executable=p.exe())
assert p.is_running()
print(json.dumps(identity))
`, String(launcherPid)], { encoding: 'utf8', windowsHide: true }));
  assert.equal(launcher.pid, launcherPid);
  assert.ok(Number.isFinite(launcher.created) && isAbsolute(launcher.executable));
  const pid = await app.evaluate(() => process.pid);
  assert.ok(Number.isSafeInteger(pid) && pid > 0);
  const ownership = JSON.parse(execFileSync(python, ['-B', '-c', `
import json, psutil, sys
from pathlib import Path
request = json.load(sys.stdin)
expected = request['launcher']

def identity(p):
    created, executable = p.create_time(), p.exe()
    assert p.is_running(), 'Owned process exited during identity observation'
    assert psutil.Process(p.pid).create_time() == created, 'Owned process PID was reused'
    return dict(pid=p.pid, created=created, executable=executable)

root = psutil.Process(expected['pid'])
actual_root = identity(root)
assert actual_root['created'] == expected['created'], 'Playwright launcher PID was reused'
assert Path(actual_root['executable']).resolve() == Path(expected['executable']).resolve()
members = {p.pid: p for p in [root, *root.children(recursive=True)]}
assert request['pid'] in members, 'Electron main process is not owned by the Playwright launcher'
application = members[request['pid']]
actual = identity(application)
ancestry = []
current = application
seen = {current.pid}
while current.pid != root.pid:
    parent = members.get(current.ppid())
    assert parent is not None and parent.pid not in seen, 'Unverified Electron launcher ancestry'
    assert parent.create_time() <= current.create_time(), 'Reused parent PID in Electron launcher ancestry'
    ancestry.append(identity(parent))
    seen.add(parent.pid)
    current = parent
assert identity(root) == actual_root and identity(application) == actual
print(json.dumps(dict(application=actual, launcher=actual_root, ancestry=ancestry)))
`], { input: JSON.stringify({ launcher, pid }), encoding: 'utf8', windowsHide: true }));
  assert.equal(ownership.application.pid, pid);
  assert.ok(sameWin32Path(ownership.application.executable, expectedExecutable), 'Actual Electron executable differs from the selected package');
  const [native] = inspectWin32Processes(python, [ownership.application]);
  assert.equal(native.pid, pid);
  assert.equal(native.created, ownership.application.created);
  assert.ok(sameWin32Path(native.executable, expectedExecutable));
  assert.equal(native.process_machine, 0, 'Actual Electron must be native, not emulated');
  assert.equal(native.native_machine, expectedMachine, 'Actual Electron must match the qualifying native Windows architecture');
  return { ...native, launcher: ownership.launcher, ancestry: ownership.ancestry };
}

const APPLICATION_EXIT_WATCH = String.raw`
import ctypes as c
from ctypes import wintypes as w
import json
from pathlib import Path
import psutil
import sys
import time

request = json.load(sys.stdin)
identity = request['identity']
launcher_identity = request['launcher']
expected_machine = request['expected_native_machine']
assert expected_machine in (0x8664, 0xaa64), 'Unsupported expected native Windows architecture'
pid = identity['pid']
observer = psutil.Process()

def verify_observer_launcher():
    launcher = psutil.Process(launcher_identity['pid'])
    assert launcher.create_time() == launcher_identity['created'] and launcher.is_running()
    return launcher

launcher = verify_observer_launcher()
if observer.pid != launcher.pid:
    assert any(p.pid == observer.pid and p.create_time() == observer.create_time()
               for p in launcher.children(recursive=True)), 'Unowned Electron exit observer'

kernel = c.WinDLL('kernel32', use_last_error=True)
kernel.OpenProcess.argtypes = [w.DWORD, w.BOOL, w.DWORD]
kernel.OpenProcess.restype = w.HANDLE
kernel.CloseHandle.argtypes = [w.HANDLE]
kernel.CloseHandle.restype = w.BOOL
kernel.GetProcessId.argtypes = [w.HANDLE]
kernel.GetProcessId.restype = w.DWORD
kernel.IsWow64Process2.argtypes = [w.HANDLE, c.POINTER(w.USHORT), c.POINTER(w.USHORT)]
kernel.IsWow64Process2.restype = w.BOOL
kernel.WaitForSingleObject.argtypes = [w.HANDLE, w.DWORD]
kernel.WaitForSingleObject.restype = w.DWORD
kernel.GetExitCodeProcess.argtypes = [w.HANDLE, c.POINTER(w.DWORD)]
kernel.GetExitCodeProcess.restype = w.BOOL

def require(value):
    if not value:
        raise c.WinError(c.get_last_error())
    return value

def verify_process():
    p = psutil.Process(pid)
    assert p.create_time() == identity['created'] and p.is_running()
    assert Path(p.exe()).resolve() == Path(identity['executable']).resolve()
    return p

verify_process()
# SYNCHRONIZE and PROCESS_QUERY_LIMITED_INFORMATION only. The handle is
# opened while the verified application is alive, before ordinary app quit.
handle = require(kernel.OpenProcess(0x00100000 | 0x1000, False, pid))
try:
    assert kernel.GetProcessId(handle) == pid
    machine, native = w.USHORT(), w.USHORT()
    require(kernel.IsWow64Process2(handle, c.byref(machine), c.byref(native)))
    assert machine.value == identity['process_machine'] == 0
    assert native.value == identity['native_machine'] == expected_machine
    verify_process()
    print(json.dumps({'type': 'ready', 'observer': {'pid': observer.pid, 'created': observer.create_time()}}), flush=True)
    # A venv redirector can be the spawned launcher. If that launcher is
    # unexpectedly lost, the actual observer must not remain blocked.
    if observer.pid == launcher.pid:
        state = kernel.WaitForSingleObject(handle, 3600000)
    else:
        deadline = time.monotonic() + 3600
        while True:
            state = kernel.WaitForSingleObject(handle, 1000)
            if state != 258 or time.monotonic() >= deadline:
                break
            verify_observer_launcher()
    if state == 258:
        raise TimeoutError('Actual Electron process exit was not observed')
    if state != 0:
        raise c.WinError(c.get_last_error())
    exit_code = w.DWORD()
    require(kernel.GetExitCodeProcess(handle, c.byref(exit_code)))
    receipt = {key: identity[key] for key in ('pid','created','executable')}
    receipt.update(process_machine=machine.value, native_machine=native.value,
                   code=exit_code.value, signal=None, at_epoch_ms=time.time_ns() // 1000000)
    print(json.dumps({'type': 'exit', 'receipt': receipt}), flush=True)
finally:
    kernel.CloseHandle(handle)
`;

/** Observe actual Electron exit through a pre-opened, read-only native wait handle. */
export async function watchWin32ApplicationExit(identity, python, output) {
  const expectedMachine = requireWindows(python);
  assert.ok(Number.isSafeInteger(identity.pid) && identity.pid > 0 && Number.isFinite(identity.created));
  assert.ok(isAbsolute(identity.executable) && isAbsolute(output));
  assert.equal(identity.process_machine, 0); assert.equal(identity.native_machine, expectedMachine);
  const monitor = spawn(python, ['-B', '-u', '-c', APPLICATION_EXIT_WATCH], {
    stdio: ['pipe', 'pipe', 'pipe'], windowsHide: true,
  });
  let resolveReady, rejectReady, resolveDone, rejectDone;
  const ready = new Promise((resolvePromise, rejectPromise) => { resolveReady = resolvePromise; rejectReady = rejectPromise; });
  const done = new Promise((resolvePromise, rejectPromise) => { resolveDone = resolvePromise; rejectDone = rejectPromise; });
  let monitorClosed = false;
  const closed = new Promise(resolvePromise => monitor.once('close', () => { monitorClosed = true; resolvePromise(); }));
  done.catch(() => {});
  let observed = false, receipt, stderr = '', monitorOwned = [], draining;
  function captureMonitor() {
    if (Number.isSafeInteger(monitor.pid) && monitor.pid > 0 && monitor.exitCode === null && monitor.signalCode === null) {
      monitorOwned = captureProcessTree(python, monitor.pid, monitorOwned);
    }
  }
  function drainMonitor() {
    if (!draining) draining = Promise.resolve().then(async () => {
      let captureError;
      try { captureMonitor(); } catch (error) { captureError = error; }
      try {
        assert.deepEqual(remainingProcessTree(python, monitorOwned, true), [], 'Owned Electron exit observers survived cleanup');
      } finally {
        // If startup failed before admission, the observer's input reader
        // must also receive EOF even when a redirector exited early.
        if (!monitor.stdin.destroyed) monitor.stdin.destroy();
        if (monitor.exitCode === null && monitor.signalCode === null) monitor.kill();
        await closed;
      }
      assert.deepEqual(remainingProcessTree(python, monitorOwned), []);
      if (captureError) throw captureError;
    });
    return draining;
  }
  const fail = error => {
    rejectReady(error); rejectDone(error);
    drainMonitor().catch(() => {});
  };
  const timer = setTimeout(() => fail(Error('The actual Windows Electron exit observer did not become ready')), 60_000);
  monitor.stderr.setEncoding('utf8');
  monitor.stderr.on('data', chunk => { stderr = (stderr + chunk).slice(-2000); });
  createInterface({ input: monitor.stdout }).on('line', line => {
    try {
      const item = JSON.parse(line);
      if (item.type === 'ready') {
        assert.ok(!observed && !receipt);
        captureMonitor();
        assert.ok(monitorOwned.some(owned => owned.pid === item.observer?.pid && owned.created === item.observer?.created), 'Unowned Electron exit observer');
        observed = true; clearTimeout(timer); resolveReady();
      } else {
        assert.equal(item.type, 'exit'); assert.ok(observed && !receipt);
        receipt = item.receipt;
        for (const key of ['pid', 'created', 'process_machine', 'native_machine']) assert.equal(receipt[key], identity[key]);
        assert.equal(receipt.process_machine, 0); assert.equal(receipt.native_machine, expectedMachine);
        assert.ok(sameWin32Path(receipt.executable, identity.executable));
        assert.ok(Number.isSafeInteger(receipt.code)); assert.equal(receipt.signal, null);
        assert.ok(Number.isSafeInteger(receipt.at_epoch_ms));
      }
    } catch (error) { fail(error); }
  });
  monitor.once('error', fail);
  monitor.stdin.on('error', fail);
  monitor.once('close', async (code, signal) => {
    clearTimeout(timer);
    try {
      if (code !== 0 || !observed || !receipt) throw Error(`Actual Electron exit observer failed (${code ?? signal}): ${stderr}`);
      await writeFile(join(output, 'windows-application-exit.json'), JSON.stringify(receipt, null, 2), { flag: 'wx' });
      resolveDone(receipt);
    } catch (error) { rejectReady(error); rejectDone(error); }
  });
  const stop = async () => {
    if (!monitorClosed || draining) await drainMonitor();
    else {
      await closed;
      assert.deepEqual(remainingProcessTree(python, monitorOwned), [], 'Owned Electron exit observer survived');
    }
    await done.catch(() => {});
  };
  try {
    captureMonitor();
    const launcher = monitorOwned.find(item => item.pid === monitor.pid);
    assert.ok(launcher, 'Actual Electron exit observer launcher was not captured');
    monitor.stdin.end(JSON.stringify({ identity, launcher, expected_native_machine: expectedMachine }));
    await ready;
  } catch (error) { await stop(); throw error; }
  return {
    async wait() {
      const result = await done;
      assert.equal(result.code, 0, 'Actual Electron process did not exit normally');
      return result;
    },
    stop,
  };
}

/** Start an independent helper before the actual Electron native dialog action. */
export function startWin32Picker(python, pid, path, { save = false, title, held = false } = {}) {
  requireWindows(python);
  assert.ok(Number.isSafeInteger(pid) && pid > 0);
  if (path !== null) {
    assert.ok(isAbsolute(path));
    if (save) {
      assert.ok(statSync(dirname(path)).isDirectory());
      assert.ok(!existsSync(path), 'Native save selects only a new task-owned path');
    } else assert.ok(statSync(path).isFile());
  }
  assert.ok(!held || path !== null);
  const args = ['-B', '-u', helper, 'pick', '--pid', String(pid), ...(path ? ['--path', path] : []),
    ...(save ? ['--save'] : []), ...(title ? ['--title', title] : []), ...(held ? ['--held'] : [])];
  const chooser = spawn(python, args, { stdio: ['pipe', 'pipe', 'pipe'], windowsHide: true });
  let resolveReady, rejectReady;
  const ready = new Promise((resolvePromise, rejectPromise) => { resolveReady = resolvePromise; rejectReady = rejectPromise; });
  // A non-held caller ordinarily waits on done, which propagates every error.
  ready.catch(() => {});
  let buffer = '', stderr = '', receipt, observed = false, released = false;
  let timeout;
  const done = new Promise((resolvePromise, rejectPromise) => {
    const fail = error => { rejectReady(error); rejectPromise(error); };
    timeout = setTimeout(() => {
      chooser.kill(); fail(Error('The actual Windows dialog qualification exceeded its deadline'));
    }, 155_000);
    chooser.stdout.setEncoding('utf8'); chooser.stderr.setEncoding('utf8');
    chooser.stdout.on('data', chunk => {
      buffer += chunk;
      while (buffer.includes('\n')) {
        const end = buffer.indexOf('\n');
        const line = buffer.slice(0, end).trim(); buffer = buffer.slice(end + 1);
        if (line === 'CHOOSER_READY') { observed = true; resolveReady(); }
        else if (line) {
          try { receipt = JSON.parse(line); }
          catch { fail(Error('The real Win32 picker returned an invalid evidence receipt')); }
        }
      }
    });
    chooser.stderr.on('data', chunk => { stderr = (stderr + chunk).slice(-2000); });
    chooser.once('error', fail);
    chooser.stdin.on('error', fail);
    chooser.once('close', (code, signal) => {
      clearTimeout(timeout);
      if (code !== 0 || !observed || !receipt?.closed || receipt.pid !== pid || !receipt.owner_hwnd) {
        fail(Error(`Actual native Windows chooser failed (${code ?? signal}): ${stderr}`));
        return;
      }
      resolvePromise(receipt);
    });
  });
  done.catch(() => {});
  if (!held) chooser.stdin.end();
  return { ready, done,
    release(mode) {
      assert.ok(held && observed && !released && ['SELECT', 'CANCEL'].includes(mode));
      released = true;
      chooser.stdin.end(`${mode}\n`);
    },
    stop() { if (chooser.exitCode === null && chooser.signalCode === null) chooser.kill(); },
  };
}

/** Select the real path or cancel via actual native keyboard input, no IPC bypass. */
export async function nativeWin32Picker(python, pid, path, action, save = false, options = {}) {
  const chooser = startWin32Picker(python, pid, path, { ...options, save });
  try {
    const [, receipt] = await Promise.all([Promise.resolve().then(action), chooser.done]);
    assert.equal(receipt.action, path === null ? 'cancel' : 'select');
    if (path !== null) assert.ok(sameWin32Path(receipt.path, path));
    return receipt;
  } finally { chooser.stop(); }
}
