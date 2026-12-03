/** Sample only an owned desktop process and its descendants using host psutil.
 *
 * RSS is summed across processes and can count shared pages more than once.
 * USS is reported only where psutil exposes it for every sampled process.
 * The monitor is outside the application tree and never reads its environment.
 */
import { spawn } from 'node:child_process';
import { performance } from 'node:perf_hooks';

const MONITOR = String.raw`
import json
import signal
import sys
import threading
import time

import psutil

root_pid = int(sys.argv[1])
interval = float(sys.argv[2]) / 1000
root = psutil.Process(root_pid)
root_created = root.create_time()
stopped = threading.Event()
signal.signal(signal.SIGTERM, lambda *_: stopped.set())
signal.signal(signal.SIGINT, lambda *_: stopped.set())
started = time.monotonic()
print(json.dumps({"type": "ready", "root_pid": root_pid, "started_epoch_seconds": time.time()}), flush=True)

while not stopped.is_set():
    resident_complete = True
    try:
        if root.create_time() != root_created:
            break
        members = [root, *root.children(recursive=True)]
    except psutil.NoSuchProcess:
        break
    except psutil.AccessDenied:
        members = [root]
        resident_complete = False
    resident = 0
    unique = 0
    seen = set()
    sampled = 0
    denied = 0
    uss_complete = resident_complete
    for process in members:
        try:
            identity = (process.pid, process.create_time())
            if identity in seen or process.status() == psutil.STATUS_ZOMBIE:
                continue
            seen.add(identity)
            resident += process.memory_info().rss
            sampled += 1
            try:
                memory = process.memory_full_info()
                value = getattr(memory, "uss", None)
                if value is None:
                    uss_complete = False
                else:
                    unique += value
            except (psutil.NoSuchProcess, psutil.AccessDenied, NotImplementedError):
                uss_complete = False
        except psutil.NoSuchProcess:
            continue
        except psutil.AccessDenied:
            denied += 1
            resident_complete = False
            uss_complete = False
    print(json.dumps({
        "type": "sample",
        "elapsed_seconds": time.monotonic() - started,
        "rss_bytes": resident,
        "uss_bytes": unique if uss_complete else None,
        "uss_partial_bytes": unique,
        "process_count": sampled,
        "access_denied_processes": denied,
        "rss_coverage_complete": resident_complete,
    }), flush=True)
    stopped.wait(interval)
`;

/** @returns {Promise<{mark: (label: string) => void, stop: () => Promise<object>}>} */
export async function startProcessMetrics({ pid, python, intervalMs = 100 }) {
  if (!Number.isSafeInteger(pid) || pid <= 0 || typeof python !== 'string' || !python) {
    throw new Error('Process metrics require an owned PID and an absolute host Python path');
  }
  if (!Number.isFinite(intervalMs) || intervalMs < 50) {
    throw new Error('Process metrics sampling interval must be at least 50 ms');
  }
  const startedEpochSeconds = Date.now() / 1000;
  const started = performance.now();
  const marks = [];
  const samples = [];
  let pendingText = '';
  let errorText = '';
  let monitorStartOffsetSeconds = null;
  let resolveReady;
  let rejectReady;
  const ready = new Promise((resolve, reject) => { resolveReady = resolve; rejectReady = reject; });
  const child = spawn(python, ['-u', '-c', MONITOR, String(pid), String(intervalMs)], {
    stdio: ['ignore', 'pipe', 'pipe'],
  });
  child.stdout.setEncoding('utf8');
  child.stderr.setEncoding('utf8');
  child.stderr.on('data', (chunk) => { errorText = (errorText + chunk).slice(-4000); });
  child.stdout.on('data', (chunk) => {
    pendingText += chunk;
    while (pendingText.includes('\n')) {
      const separator = pendingText.indexOf('\n');
      const line = pendingText.slice(0, separator);
      pendingText = pendingText.slice(separator + 1);
      if (!line) continue;
      let value;
      try { value = JSON.parse(line); }
      catch { rejectReady(new Error('The process metrics monitor returned invalid JSON')); continue; }
      if (value.type === 'ready') {
        monitorStartOffsetSeconds = value.started_epoch_seconds - startedEpochSeconds;
        resolveReady();
      }
      if (value.type === 'sample') samples.push({
        ...value,
        monitor_elapsed_seconds: value.elapsed_seconds,
        elapsed_seconds: value.elapsed_seconds + (monitorStartOffsetSeconds ?? 0),
      });
    }
  });
  const exited = new Promise((resolve) => {
    child.once('error', (error) => { rejectReady(error); resolve({ code: null, signal: null, error: String(error) }); });
    child.once('exit', (code, signal) => {
      rejectReady(new Error(`Process metrics monitor exited before readiness (${code ?? signal}): ${errorText}`));
      resolve({ code, signal });
    });
  });
  await ready;
  let completion;
  return {
    mark(label) {
      marks.push({ label, elapsed_seconds: (performance.now() - started) / 1000 });
    },
    stop() {
      if (completion) return completion;
      completion = (async () => {
        if (child.exitCode === null && child.signalCode === null) child.kill('SIGTERM');
        const exit = await exited;
        const completeUnique = samples.filter((sample) => sample.uss_bytes !== null);
        const gaps = samples.slice(1).map((sample, index) => sample.elapsed_seconds - samples[index].elapsed_seconds);
        return {
          method: 'psutil process tree sampled from an external monitor; PID plus creation time binds the owned root',
          rss_policy: 'sum of resident bytes across root and descendants; shared pages can be counted more than once',
          uss_policy: 'sum of unique bytes; overall peak is null unless every process in every sample exposes USS; partial-coverage maximum is reported separately',
          requested_interval_ms: intervalMs,
          sample_count: samples.length,
          duration_seconds: (performance.now() - started) / 1000,
          clock_alignment: 'Samples and marks use the host start origin; monitor offset is established once from same-host epoch clocks, then both advance monotonically',
          monitor_start_offset_seconds: monitorStartOffsetSeconds,
          peak_rss_bytes: Math.max(0, ...samples.map((sample) => sample.rss_bytes)),
          rss_coverage_complete: samples.length > 0 && samples.every((sample) => sample.rss_coverage_complete),
          peak_uss_bytes: completeUnique.length === samples.length && samples.length > 0
            ? Math.max(...completeUnique.map((sample) => sample.uss_bytes)) : null,
          maximum_uss_bytes_complete_samples_only: completeUnique.length
            ? Math.max(...completeUnique.map((sample) => sample.uss_bytes)) : null,
          complete_uss_samples: completeUnique.length,
          complete_uss_sample_count: completeUnique.length,
          uss_coverage_complete: samples.length > 0 && completeUnique.length === samples.length,
          peak_uss_scope: 'Overall workflow peak is unavailable when any sample lacks complete USS coverage; the complete-samples-only maximum can understate the actual peak',
          peak_process_count: Math.max(0, ...samples.map((sample) => sample.process_count)),
          maximum_sample_gap_seconds: gaps.length ? Math.max(...gaps) : null,
          baseline: samples[0] ?? null,
          marks,
          samples,
          monitor_exit: exit,
          limitation: 'Short-lived processes and peaks between samples can be missed; concurrent system load affects elapsed timings.',
        };
      })();
      return completion;
    },
  };
}
