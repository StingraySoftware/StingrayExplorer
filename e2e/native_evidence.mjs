import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { appendFileSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';

/** Preserve the OS-provided exit code separately from the workflow report. */
export function watchApplicationExit(child, output) {
  let receipt;
  child.once('exit', (code, signal) => {
    receipt = { pid: child.pid, code, signal, at_epoch_ms: Date.now() };
    writeFileSync(join(output, 'application-exit.json'), JSON.stringify(receipt, null, 2), { flag: 'wx' });
  });
  return () => receipt;
}

/** Check recorded PID/creation-time pairs after quit, including reparented children. */
export function recordApplicationProcesses(python, output, root, children) {
  assert.ok(root && Number.isSafeInteger(root.pid));
  assert.equal(root.code, 0);
  assert.equal(root.signal, null);
  const captured = [...new Map(children.map((child) => [`${child.pid}:${child.created}`, child])).values()];
  assert.ok(captured.length > 0, 'Expected observed descendants of the packaged executable');
  const remaining = JSON.parse(execFileSync(python, ['-c', `
import json
import sys

import psutil

live = []
for item in json.load(sys.stdin):
    try:
        process = psutil.Process(item['pid'])
        if process.create_time() == item['created'] and process.status() != psutil.STATUS_ZOMBIE:
            live.append(item['pid'])
    except psutil.NoSuchProcess:
        pass
print(json.dumps(live))
`], { input: JSON.stringify(captured), encoding: 'utf8' }));
  const inventory = { root, captured, remaining };
  writeFileSync(join(output, 'application-processes.json'), JSON.stringify(inventory, null, 2), { flag: 'wx' });
  assert.deepEqual(remaining, [], 'A captured application child survived quit');
  return inventory;
}

export async function monitorFinalQuit(electronApp, output, disconnectInspector) {
  const lifecycle = { markers: [], debuggerDrainObserved: false };
  const prefix = 'NATIVE_ACCEPTANCE_LIFECYCLE ';
  for (const stream of [electronApp.process().stdout, electronApp.process().stderr]) {
    let pending = '';
    stream?.setEncoding('utf8');
    stream?.on('data', (chunk) => {
      pending += chunk;
      let end;
      while ((end = pending.indexOf('\n')) !== -1) {
        const line = pending.slice(0, end);
        pending = pending.slice(end + 1);
        if (line.includes('Waiting for the debugger to disconnect')) lifecycle.debuggerDrainObserved = true;
        // Application output can include private data. Store only our markers.
        if (!line.startsWith(prefix)) continue;
        const marker = JSON.parse(line.slice(prefix.length));
        lifecycle.markers.push(marker);
        appendFileSync(join(output, 'application-lifecycle.jsonl'), `${JSON.stringify(marker)}\n`);
      }
      pending = pending.slice(-8192);
    });
  }
  await electronApp.evaluate(({ app, BrowserWindow }, { detach, prefix }) => {
    const inspector = detach ? process.getBuiltinModule('node:inspector') : null;
    if (detach && typeof inspector?.close !== 'function') throw new Error('Node inspector cleanup is unavailable');
    const emit = (event) => process.stdout.write(`${prefix}${JSON.stringify({ event, at_epoch_ms: Date.now(), windows: BrowserWindow.getAllWindows().length })}\n`);
    app.on('before-quit', () => emit('before-quit'));
    app.once('window-all-closed', () => emit('window-all-closed'));
    app.once('will-quit', () => {
      emit('will-quit');
      if (inspector) {
        emit('inspector-detach-requested');
        inspector.close();
      }
    });
    app.once('quit', () => emit('quit'));
  }, { detach: disconnectInspector, prefix });
  return lifecycle;
}

/** Electron can close an already-approved beforeunload dialog before acknowledgment. */
export function monitorQuitDialogs(page, markers, isQuitRequested) {
  const dialogs = [];
  const handled = [];
  const errors = [];
  page.on('dialog', (dialog) => {
    const item = { type: dialog.type(), quit_requested: isQuitRequested(), disposition: 'pending' };
    dialogs.push(item);
    const expected = item.type === 'beforeunload' && item.quit_requested;
    if (!expected) errors.push(`Unexpected ${item.type} dialog outside an approved quit`);
    handled.push(Promise.resolve().then(async () => {
      if (expected && markers.some(({ event, windows }) => ['will-quit', 'quit'].includes(event) && windows === 0)) {
        item.disposition = 'obsolete_after_public_quit';
        return;
      }
      await (expected ? dialog.accept() : dialog.dismiss());
      item.disposition = expected ? 'accepted' : 'unexpected_dismissed';
    }).catch((error) => {
      const message = error instanceof Error ? error.message : String(error);
      if (expected && /(?:No dialog is showing|Target page, context or browser has been closed)$/.test(message)) {
        item.disposition = 'closed_before_acknowledgement';
        return;
      }
      errors.push(message);
    }));
  });
  return async () => {
    await Promise.all(handled);
    assert.deepEqual(errors, []);
    for (const event of ['will-quit', 'quit']) {
      assert.ok(markers.some((marker) => marker.event === event && marker.windows === 0), `Missing public ${event} with zero windows`);
    }
    return dialogs;
  };
}

/** A fresh read-only reopen sends only the project-open POST. Capture paths only. */
export function watchFreshOpenRequests(page) {
  const requests = [];
  page.on('request', (request) => {
    const path = new URL(request.url()).pathname;
    if (request.method() === 'POST' && path.startsWith('/api/')) requests.push(path);
  });
  return () => {
    assert.deepEqual(requests, ['/api/projects/open']);
    return requests;
  };
}
