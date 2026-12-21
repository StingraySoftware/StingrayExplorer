/** Native picker and measured mission input shared by PSD desktop workflows. */
import assert from 'node:assert/strict';
import { execFileSync, spawn } from 'node:child_process';
import { createHash } from 'node:crypto';
import { readFile, writeFile } from 'node:fs/promises';
import { once } from 'node:events';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { gunzipSync } from 'node:zlib';
import { nativeMacosPicker } from './native-macos-picker.mjs';

export const linux = process.platform === 'linux';
export const windows = process.platform === 'win32';
export const win32 = windows ? await import('./native-win32-picker.mjs') : null;
export const sha256 = value => createHash('sha256').update(value).digest('hex');

export async function nativePicker(pid, path, action, save = false, python) {
  if (windows) {
    assert.ok(python, 'Windows native picker requires the explicit host Python');
    return win32.nativeWin32Picker(python, pid, path, action, save);
  }
  if (!linux) return nativeMacosPicker(pid, path, action, save);
  const helper = join(dirname(fileURLToPath(import.meta.url)), 'native-linux-workspace-picker.py');
  const selection = spawn('/usr/bin/python3', [helper, 'select', path], { stdio: 'inherit' });
  await Promise.all([action(), once(selection, 'exit').then(([code]) => assert.equal(code, 0, 'Actual GTK chooser failed'))]);
}

export async function loadMeasuredObservation({ page, navigate, clickMenu, picker, root, output, name }) {
  const compressed = await readFile(join(root, 'files/data/xte_gx_test.evt.gz'));
  const sourceSha256 = sha256(compressed);
  assert.equal(sourceSha256, '34fe9cbfe71bf89b5bec24e93adc113557c3a09349e90f51476beb8a24bfbf6d');
  const decoded = gunzipSync(compressed);
  // Choose the losslessly decoded FITS file on GTK and Win32, where the
  // platform chooser may filter compressed mission extensions.
  const decodedFile = linux || windows;
  const filename = decodedFile ? 'm82.evt' : 'xte_gx_test.evt.gz';
  const path = join(output, filename);
  await writeFile(path, decodedFile ? decoded : compressed, { flag: 'wx' });
  if (decodedFile) {
    await navigate('/data-ingestion', 'Data Ingestion');
    await picker(path, () => page.getByRole('button', { name: 'Browse Files', exact: true }).click());
  } else {
    await picker(path, () => clickMenu(['File', 'Open Data File...']));
  }
  await page.getByLabel('Event list name for ' + filename, { exact: true }).fill(name);
  const [delivery] = await Promise.all([
    page.waitForResponse(async response => {
      if (new URL(response.url()).pathname !== '/api/data/' || response.request().method() !== 'GET' || response.status() !== 200) return false;
      const body = await response.json();
      return body.success && body.data?.some(row => row.name === name);
    }, { timeout: 120_000 }),
    page.getByRole('button', { name: 'Load Event List', exact: true }).click(),
  ]);
  const observation = (await delivery.json()).data.find(row => row.name === name);
  assert.equal(observation.n_events, 3518);
  assert.ok(observation.dataset_id);
  return { mission: 'RXTE', instrument: 'PCA', object: 'M82_ULX', sourceSha256,
    decodedSha256: sha256(decoded), eventCount: observation.n_events, eventId: observation.dataset_id, path };
}

export async function verifyNativeParent({ python, root, output, spectrum, fit, family }) {
  const parentPath = join(output, 'measured-parent.json');
  const fitPath = join(output, 'measured-constant-fit.json');
  await writeFile(parentPath, JSON.stringify(spectrum));
  await writeFile(fitPath, JSON.stringify(fit));
  return JSON.parse(execFileSync(python, [join(root, 'e2e/check_native_modeling_parent.py'),
    '--parent', parentPath, '--fit', fitPath, '--family', family], { encoding: 'utf8' }));
}

/** Inspect only processes belonging to the actual packaged Windows workflow. */
export async function proveWindowsModelingProcesses(python, packagePaths, children) {
  assert.ok(windows && win32, 'Windows process evidence requires Win32');
  const expectedMachine = win32.expectedWin32NativeMachine();
  const candidates = [];
  for (const child of children) {
    if (child.frozen_worker) {
      assert.ok(win32.sameWin32Path(child.executable, packagePaths.backend), 'Scientific worker is not the selected frozen backend');
      candidates.push({ ...child, role: 'worker' });
    } else if (win32.sameWin32Path(child.executable, packagePaths.backend)) {
      candidates.push({ ...child, role: 'backend' });
    }
  }
  const observed = await win32.inspectWin32Processes(python, candidates.map(({ pid, created, executable }) => ({ pid, created, executable })));
  assert.equal(observed.length, candidates.length);
  return candidates.map(candidate => {
    const identity = observed.find(item => item.pid === candidate.pid && item.created === candidate.created);
    assert.ok(identity && win32.sameWin32Path(identity.executable, candidate.executable), 'Windows machine receipt changed process identity');
    assert.equal(identity.process_machine, 0, 'An emulated scientific or application executable cannot qualify native Windows');
    assert.equal(identity.native_machine, expectedMachine, 'Expected a native Windows process matching the host Node architecture');
    return { ...identity, role: candidate.role };
  });
}
