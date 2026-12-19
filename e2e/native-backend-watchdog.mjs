/** Supervise a real Electron-managed scientific backend until the owning app is killed. */
import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { once } from 'node:events';
import { readFile } from 'node:fs/promises';
import { createInterface } from 'node:readline';

const [, , executable, appRoot] = process.argv;
assert.ok(process.platform === 'linux' && executable && appRoot);
const child = spawn(executable, ['--ozone-platform=x11', appRoot, 'watchdog'], { stdio: ['ignore', 'pipe', 'inherit'] });
const exited = once(child, 'exit');
const output = createInterface({ input: child.stdout });
const pause = ms => new Promise(resolve => setTimeout(resolve, ms));
let backend;
async function identity(pid) {
  try {
    const stat = await readFile(`/proc/${pid}/stat`, 'utf8');
    const fields = stat.slice(stat.lastIndexOf(')') + 2).split(' ');
    // Linux proc fields 3 (state), 4 (parent PID), 22 (start time).
    return { state: fields[0], parent: Number(fields[1]), started: fields[19] };
  } catch (error) {
    if (error.code === 'ENOENT' || error.code === 'ESRCH') return null;
    throw error;
  }
}
try {
  const ready = new Promise(resolve => {
    output.on('line', line => {
      const match = /^WATCHDOG_READY:(\d+):(\d+)$/.exec(line);
      if (match) resolve({ pid: Number(match[1]), port: Number(match[2]) });
    });
  });
  let timeout;
  let native;
  try {
    native = await Promise.race([ready, exited.then(() => { throw Error('Actual Electron parent exited before backend readiness'); }),
      new Promise((_, reject) => { timeout = setTimeout(() => reject(Error('Actual native backend startup timed out')), 120000); })]);
  } finally { clearTimeout(timeout); }
  const original = await identity(native.pid);
  assert.ok(original && original.state !== 'Z' && original.parent === child.pid);
  backend = { ...native, started: original.started };
  assert.equal((await fetch(`http://127.0.0.1:${backend.port}/health`)).ok, true);
  child.kill('SIGKILL');
  assert.deepEqual(await exited, [null, 'SIGKILL']);
  // The actual backend is detached from the parent process group. Its own
  // parent watchdog must release the real listener after explicit parent loss.
  const deadline = Date.now() + 30000;
  let stopped = false;
  do {
    const current = await identity(backend.pid);
    const ended = !current || current.started !== backend.started || current.state === 'Z';
    const health = await fetch(`http://127.0.0.1:${backend.port}/health`, { signal: AbortSignal.timeout(1000) }).then(() => true).catch(() => false);
    if (ended && !health) { stopped = true; break; }
    await pause(150);
  } while (Date.now() < deadline);
  assert.equal(stopped, true, 'Actual owned backend or listener survived its owning Electron process');
  console.log('Actual Electron parent SIGKILL: genuine native backend watchdog exited and loopback listener closed');
} finally {
  output.close();
  if (child.exitCode === null && child.signalCode === null) {
    child.kill('SIGKILL');
    await exited;
  }
  if (backend) {
    const current = await identity(backend.pid);
    if (current?.started === backend.started && current.state !== 'Z') process.kill(backend.pid, 'SIGKILL');
  }
}
