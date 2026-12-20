/** Actual macOS Open Documents association during a naturally starting backend. */
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { constants, createReadStream } from 'node:fs';
import { copyFile, mkdir, realpath, writeFile } from 'node:fs/promises';
import { createRequire } from 'node:module';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { parseArgs } from 'node:util';
import { monitorFinalQuit, monitorQuitDialogs, recordApplicationProcesses, watchApplicationExit } from './native_evidence.mjs';
import { captureProcessTree, remainingProcessTree } from './native-process-lifetime.mjs';

const optionNames = ['app', 'tools-dir', 'output', 'python', 'project', 'project-sha256',
  'launcher-sha256', 'asar-sha256', 'backend-sha256'];
const { values } = parseArgs({ options: Object.fromEntries(optionNames.map(name => [name, { type: 'string' }])) });
assert.equal(process.platform, 'darwin', 'An actual private macOS desktop session is required');
for (const name of optionNames) assert.ok(values[name], `Missing --${name}`);
for (const name of optionNames.filter(name => name.endsWith('-sha256'))) {
  assert.match(values[name], /^[a-f0-9]{64}$/, `Invalid --${name}`);
}
const appPath = await realpath(values.app);
const executable = join(appPath, 'Contents/MacOS/Stingray Explorer');
const asar = join(appPath, 'Contents/Resources/app.asar');
const backend = join(appPath, 'Contents/Resources/python-backend/stingray-backend');
const python = resolve(values.python);
const originalProject = await realpath(values.project);
const output = resolve(values.output);
assert.ok(!output.startsWith(appPath + '/'), 'Output must be outside the immutable application');
const expectedHashes = [values['launcher-sha256'], values['asar-sha256'],
  values['backend-sha256'], values['project-sha256']];
async function hash(path) {
  const digest = createHash('sha256');
  for await (const chunk of createReadStream(path)) digest.update(chunk);
  return digest.digest('hex');
}
const assertHashes = async () => assert.deepEqual(
  await Promise.all([executable, asar, backend, originalProject].map(hash)), expectedHashes);
await assertHashes();
const source = dirname(fileURLToPath(import.meta.url));
await mkdir(output);
const project = join(output, 'prior-measured-m82.srproj');
await copyFile(originalProject, project, constants.COPYFILE_EXCL);
assert.equal(await hash(project), values['project-sha256']);
const eventHelper = join(output, 'open-documents-helper');
execFileSync('/usr/bin/swiftc', [join(source, 'open-project-macos.swift'), '-o', eventHelper], {
  timeout: 90_000, stdio: 'pipe',
});
const { _electron: electron } = createRequire(join(resolve(values['tools-dir']), 'package.json'))('playwright');
const pause = ms => new Promise(resolve => setTimeout(resolve, ms));
const report = {
  status: 'running', application_binding: { launcher_sha256: expectedHashes[0],
    asar_sha256: expectedHashes[1], backend_sha256: expectedHashes[2] },
  project: { original: originalProject, copy: project, sha256: expectedHashes[3] },
  harness_source_sha256: await hash(fileURLToPath(import.meta.url)),
  native_event_source_sha256: await hash(join(source, 'open-project-macos.swift')),
  checks: [], api_posts: [],
};
const persist = () => writeFile(join(output, 'result.json'), JSON.stringify(report, null, 2) + '\n');
let application, child, page, exitReceipt, monitorDialogs;
let quitting = false;
let captured = [];
let ownedTree = [];
function rememberOwnedTree() {
  if (child && child.exitCode === null && child.signalCode === null) {
    ownedTree = captureProcessTree(python, child.pid, ownedTree);
  }
}
async function until(operation, condition, label, timeout = 120_000) {
  const deadline = Date.now() + timeout;
  do {
    const value = await operation();
    if (condition(value)) return value;
    await pause(100);
  } while (Date.now() < deadline);
  throw Error(`Timed out waiting for actual ${label}`);
}
const inventory = () => JSON.parse(execFileSync(python, ['-B', '-c', `
import json, psutil, sys
rows=[]
for child in psutil.Process(int(sys.argv[1])).children(recursive=True):
    try:
        rows.append(dict(pid=child.pid, created=child.create_time(), executable=child.exe()))
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        pass
print(json.dumps(rows))
`, String(child.pid)], { encoding: 'utf8' }));
const status = () => page.evaluate(() => window.electronAPI.getBackendStatus());
const guard = () => page.getByRole('dialog', { name: 'Unsaved analysis work', exact: true });

function assertNoNativeChooser() {
  const script = `on run argv
set targetPid to item 1 of argv as integer
tell application "System Events"
set p to first application process whose unix id is targetPid
repeat with w in (get windows of p)
  if (subrole of w as text) is in {"AXDialog", "AXSystemDialog"} then return false
  if exists sheet 1 of w then return false
end repeat
return true
end tell
end run`;
  assert.equal(execFileSync('/usr/bin/osascript', ['-e', script, String(child.pid)], {
    encoding: 'utf8', timeout: 15_000,
  }).trim(), 'true', 'Guard must precede any actual OS project chooser');
}

try {
  const profile = join(output, 'profile');
  const cwd = join(output, 'cwd');
  const emptyPath = join(output, 'empty-tool-path');
  const temporary = join(output, 'isolated-tmp');
  await Promise.all([cwd, emptyPath, temporary].map(path => mkdir(path)));
  application = await electron.launch({
    executablePath: executable, cwd, args: [`--user-data-dir=${profile}`],
    env: { PATH: emptyPath, TMPDIR: temporary, LANG: 'en_US.UTF-8' }, timeout: 180_000,
  });
  child = application.process();
  exitReceipt = watchApplicationExit(child, output);
  rememberOwnedTree();
  const lifecycle = await monitorFinalQuit(application, output, true);
  page = await application.firstWindow();
  page.setDefaultTimeout(60_000);
  monitorDialogs = monitorQuitDialogs(page, lifecycle.markers, () => quitting);
  page.on('request', request => {
    const path = new URL(request.url()).pathname;
    if (request.method() === 'POST' && path.startsWith('/api/')) report.api_posts.push(path);
  });
  assert.equal(await page.evaluate(() => window.electronAPI.isDev()), false);
  captured.push(...inventory());
  rememberOwnedTree();

  // Do not wait, restart, or change readiness to create an artificial race.
  const starting = await status();
  report.starting = starting;
  let edited = false;
  let delivered = false;
  if (starting.phase === 'starting') {
    await application.evaluate(({ Menu }) => {
      let items = Menu.getApplicationMenu()?.items ?? [];
      let selected;
      for (const name of ['Analysis', 'QuickLook', 'Power Spectrum']) {
        selected = items.find(item => item.label.replaceAll('&', '') === name);
        if (!selected) throw Error(`Missing native menu ${name}`);
        items = selected.submenu?.items ?? [];
      }
      if (!selected.enabled) throw Error('Actual native menu disabled');
      selected.click();
    });
    const field = page.getByLabel('Store as (optional)', { exact: true });
    const available = await field.waitFor({ timeout: 5_000 }).then(() => field.isEnabled(), () => false);
    const beforeEdit = await status();
    report.beforeEdit = { backend: beforeEdit, field_available: available };
    if (available && beforeEdit.phase === 'starting') {
      const draft = 'startup_observed_m82_draft';
      await field.fill(draft);
      edited = true;
      assert.equal(await field.inputValue(), draft);
      const beforeEvent = await status();
      report.beforeEvent = beforeEvent;
      if (beforeEvent.phase === 'starting') {
        execFileSync(eventHelper, [String(child.pid), project], { timeout: 20_000, stdio: 'pipe' });
        delivered = true;
        const afterEvent = await status();
        report.afterEvent = afterEvent;
        await guard().waitFor({ timeout: 180_000 });
        assertNoNativeChooser();
        assert.deepEqual(report.api_posts, []);
        await guard().getByRole('button', { name: 'Cancel', exact: true }).click();
        await guard().waitFor({ state: 'hidden' });
        const ready = await until(status, row => row.phase === 'ready', 'ordinary startup readiness after association');
        assert.equal(await field.inputValue(), draft);
        assert.deepEqual(report.api_posts, []);
        if (afterEvent.phase === 'starting') {
          for (const observed of [beforeEdit, beforeEvent, afterEvent, ready]) {
            assert.equal(observed.generation, starting.generation);
          }
          report.checks.push({ name: 'actual pre-readiness Open Documents protects real draft before any native chooser or project POST',
            status: 'passed', starting, beforeEdit, beforeEvent, afterEvent, ready, draft });
        } else {
          report.startup_gap = 'Real event delivery straddled readiness transition; pre-readiness receipt not established';
        }
      } else {
        report.startup_gap = 'Backend reached ready before actual association delivery';
      }
    } else {
      report.startup_gap = 'No actual editable form before backend ready';
    }
  } else {
    report.startup_gap = 'Actual backend was not starting when ordinary renderer became available';
  }
  await until(status, row => row.phase === 'ready', 'ordinary authenticated startup readiness');
  assert.deepEqual(report.api_posts, []);
  report.edited = edited;
  report.delivered = delivered;
  captured.push(...inventory());
  rememberOwnedTree();
  assert.ok(captured.some(item => item.executable === backend), 'Expected actual packaged backend child');
  quitting = true;
  await application.evaluate(({ app }) => { app.quit(); });
  if (edited) {
    await guard().getByRole('button', { name: 'Discard changes and continue', exact: true }).click().catch(error => {
      if (child.exitCode !== 0) throw error;
    });
  }
  await until(() => ({ code: child.exitCode, signal: child.signalCode }),
    state => state.code !== null || state.signal !== null, 'normal application exit', 60_000);
  assert.equal(child.exitCode, 0);
  assert.equal(child.signalCode, null);
  await monitorDialogs();
  report.processes = recordApplicationProcesses(python, output, exitReceipt(), captured);
  await assertHashes();
  assert.equal(await hash(project), values['project-sha256']);
  assert.deepEqual(report.api_posts, []);
  report.status = report.startup_gap ? 'startup-timing-unobserved' : 'passed';
  await persist();
  console.log(report.status, report.startup_gap ?? report.checks[0].name);
  // An unobserved timing window is explicit pending evidence, never a pass.
  if (report.startup_gap) process.exitCode = 2;
} catch (error) {
  report.status = 'failed';
  report.error = error.message;
  const cleanup = { captured: [], remaining: null, root_exit: null, errors: [] };
  try { rememberOwnedTree(); } catch (captureError) { cleanup.errors.push(captureError.message); }
  cleanup.captured = ownedTree;
  try {
    cleanup.remaining = ownedTree.length ? remainingProcessTree(python, ownedTree, true) : child ? null : [];
  } catch (cleanupError) {
    cleanup.errors.push(cleanupError.message);
  }
  if (child) {
    try {
      await until(() => child.exitCode !== null || child.signalCode !== null, Boolean, 'failed native root cleanup', 2_000);
    } catch (exitError) {
      // The exact ChildProcess we launched is a fallback if the identity
      // inventory itself failed. Never address a PID found outside that tree.
      cleanup.errors.push(exitError.message);
      try {
        child.kill('SIGTERM');
        await pause(1000);
        if (child.exitCode === null && child.signalCode === null) child.kill('SIGKILL');
        await pause(100);
      } catch (rootError) { cleanup.errors.push(rootError.message); }
    }
    cleanup.root_exit = exitReceipt?.() ?? { pid: child.pid, code: child.exitCode, signal: child.signalCode };
    try { if (ownedTree.length) cleanup.remaining = remainingProcessTree(python, ownedTree); }
    catch (cleanupError) { cleanup.errors.push(cleanupError.message); }
  }
  report.failure_cleanup = cleanup;
  // Preserve the original regression error even if cleanup or receipt writing fails.
  await writeFile(join(output, 'failure-cleanup.json'), JSON.stringify(cleanup, null, 2) + '\n').catch(receiptError => {
    console.error('Failure cleanup receipt:', receiptError.message);
  });
  await persist().catch(receiptError => console.error('Regression receipt:', receiptError.message));
  throw error;
}
