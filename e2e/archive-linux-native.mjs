/** Actual HEASARC desktop acceptance using a private Linux Xvfb/GTK chooser. */
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { createRequire } from 'node:module';
import { mkdir, readFile, readdir, rename, rmdir, stat, writeFile } from 'node:fs/promises';
import { basename, dirname, join, resolve } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { parseArgs } from 'node:util';
import { execFileSync, spawn } from 'node:child_process';
import { once } from 'node:events';

const { values } = parseArgs({ options: {
  root: { type: 'string' }, 'tools-dir': { type: 'string' }, output: { type: 'string' },
  resume: { type: 'boolean' }, 'quit-only': { type: 'boolean' }, 'retry-complete': { type: 'boolean' }, 'issuer-race': { type: 'boolean' },
} });
assert.ok(process.platform === 'linux' && values.output && values['tools-dir']);
const root = values.root ? resolve(values.root) : resolve(dirname(fileURLToPath(import.meta.url)), '..');
const output = resolve(values.output);
const recovery = values.resume || values['quit-only'];
assert.ok(!values['retry-complete'] || !values.resume, 'Use --quit-only to recover a completed retry without downloading again');
assert.ok(!values['issuer-race'] || (!recovery && !values['retry-complete']), 'Issuer race uses a fresh isolated application');
if (!recovery) await mkdir(output);
const requireProject = createRequire(join(root, 'package.json'));
const requireTools = createRequire(join(resolve(values['tools-dir']), 'package.json'));
const { _electron: electron } = requireTools('playwright');
const { preview } = await import(pathToFileURL(requireProject.resolve('vite')).href);
const server = await preview({ configFile: false, root, envDir: false, build: { outDir: join(root, 'dist') }, preview: { host: 'localhost', port: 5173, strictPort: true }, logLevel: 'warn' });
const picker = join(dirname(fileURLToPath(import.meta.url)), 'native-linux-workspace-picker.py');
const evidence = recovery
  ? JSON.parse(await readFile(join(output, 'evidence.json'), 'utf8'))
  : { archiveRequests: [], steps: [], complete: null };
const pause = ms => new Promise(resolve => setTimeout(resolve, ms));
let application, page, ownedProcess, cleanExit = false;
const errors = [];
let catalogRefreshes = 0;

const digest = async path => createHash('sha256').update(await readFile(path)).digest('hex');
async function until(operation, description, timeout = 30000) {
  const deadline = Date.now() + timeout;
  do {
    if (await operation()) return;
    await pause(150);
  } while (Date.now() < deadline);
  throw Error('Timed out waiting for ' + description);
}
async function checkpoint() { await writeFile(join(output, 'evidence.json'), JSON.stringify(evidence, null, 2)); }
async function record(step) {
  evidence.steps.push(step);
  console.log(step);
  await checkpoint();
}
async function chooseNative(action, path) {
  const args = [picker, path ? 'select' : 'cancel', ...(path ? [path] : [])];
  const input = spawn('/usr/bin/python3', args, { stdio: 'inherit' });
  await Promise.all([action(), once(input, 'exit').then(([code]) => assert.equal(code, 0))]);
}
const button = name => page.getByRole('button', { name, exact: true });
const dialog = () => page.getByRole('dialog');
const download = () => dialog().getByRole('button', { name: 'Download', exact: true });
async function noStaging(path) {
  assert.equal(await stat(path).catch(() => null), null);
  await until(async () => !(await readdir(output)).some(name => name.startsWith('.stingray-export-')), 'private staging cleanup');
  assert.equal(await stat(path).catch(() => null), null);
}
async function browse(mission, obsid, filename) {
  await page.getByRole('combobox', { name: 'Mission', exact: true }).click();
  await page.getByRole('option', { name: new RegExp('^' + mission + ' -') }).click();
  await button('ObsID').click();
  await page.getByRole('textbox', { name: 'Observation ID', exact: true }).fill(obsid);
  await button('Search HEASARC').click();
  const browseButton = button(`Browse files for ${obsid}`);
  await browseButton.waitFor({ timeout: 120000 });
  const [response] = await Promise.all([
    page.waitForResponse(item => new URL(item.url()).pathname === '/api/archive/list-files' && item.request().method() === 'POST', { timeout: 150000 }),
    browseButton.click(),
  ]);
  assert.equal(response.status(), 200);
  const listing = await response.json();
  assert.equal(listing.success, true, listing.message);
  const selected = dialog().getByRole('checkbox', { name: `Select ${filename}`, exact: true });
  await selected.waitFor({ timeout: 150000 });
  for (const item of await dialog().getByRole('checkbox', { checked: true }).all()) {
    if (await item.getAttribute('aria-label') !== `Select ${filename}`) await item.uncheck();
  }
  await selected.check();
  assert.equal(await dialog().getByRole('checkbox', { checked: true }).count(), 1);
  assert.equal(await download().isEnabled(), true);
  return listing.data.base_url;
}
async function startDownload(path) {
  await chooseNative(() => download().click(), path);
  await dialog().getByRole('button', { name: 'Cancel Download', exact: true }).waitFor({ timeout: 45000 });
}
async function cancelTransfer(path) {
  await startDownload(path);
  await dialog().getByText(/^Downloading: /).waitFor({ timeout: 120000 });
  await dialog().getByRole('button', { name: 'Cancel Download', exact: true }).click();
  const cancellation = dialog().getByText(/Cancellation requested.*Check the destination before retrying|Download cancelled/);
  await cancellation.waitFor({ timeout: 45000 });
  await until(() => download().isEnabled(), 'fresh download action after cancellation');
  await noStaging(path);
  await record('Actual UI cancellation: ' + await cancellation.innerText());
}


async function retryComplete() {
  const name = 'ni2300020114_0mpu7_ufa.evt.gz';
  const base = 'https://heasarc.gsfc.nasa.gov/FTP/nicer/data/obs/2019_12/2300020114/';
  const target = join(output, name);
  if (values['quit-only']) {
    assert.equal(evidence.complete.file_name, name);
    assert.equal(evidence.complete.size_bytes, (await stat(target)).size);
    assert.equal(evidence.complete.sha256, await digest(target));
    assert.equal(evidence.complete.catalog_refresh_count, 1);
    assert.equal(evidence.archiveRequests.length, 2);
    await record('Retained verified NICER completion and callback evidence for clean-exit recovery');
    return;
  }
  assert.equal(await browse('NICER', '2300020114', name), base);
  const initialRefreshes = catalogRefreshes;
  await cancelTransfer(target);
  await pause(250);
  assert.equal(catalogRefreshes, initialRefreshes, 'Cancellation must not trigger the completion callback');
  assert.equal(evidence.archiveRequests.length, 1);
  assert.equal(await dialog().getByRole('checkbox', { checked: true }).count(), 1);
  await record('Cancellation left the same NICER dialog and selection open with no dataset catalog refresh');

  const [catalogResponse] = await Promise.all([
    page.waitForResponse(item => new URL(item.url()).pathname === '/api/data/' && item.request().method() === 'GET', { timeout: 300000 }),
    startDownload(target),
  ]);
  assert.equal(catalogResponse.status(), 200);
  const catalog = await catalogResponse.json();
  assert.equal(catalog.success, true);
  assert.deepEqual(catalog.data, [], 'Download refresh must not silently load the file into a fresh workspace');
  const receipt = dialog().getByText(new RegExp('^Downloaded ' + name.replaceAll('.', '\\.')));
  await receipt.waitFor({ timeout: 300000 });
  await until(async () => !!(await stat(target).catch(() => null))?.size, 'actual published NICER unfiltered file');
  const finalRequests = evidence.archiveRequests;
  assert.equal(finalRequests.length, 2);
  assert.ok(finalRequests.every(request => request.url === base + 'xti/event_cl/' + name &&
    request.basename === name && request.grant_present && request.keys.join(',') === 'destination_grant,destination_path,url'));
  assert.equal(catalogRefreshes - initialRefreshes, 1, 'Completion must trigger exactly one actual dataset refresh');
  assert.ok(!(await readdir(output)).some(entry => entry.startsWith('.stingray-export-')));
  assert.ok(!(await dialog().innerText()).includes(target));
  assert.equal(await dialog().getByRole('button', { name: 'Show in Folder' }).count(), 0);
  evidence.complete = {
    file_name: name, size_bytes: (await stat(target)).size, sha256: await digest(target),
    ui_message: await receipt.innerText(), catalog_refresh_count: catalogRefreshes - initialRefreshes,
    catalog_event_count: catalog.data.length,
  };
  await page.screenshot({ path: join(output, 'nicer-retry-complete.png') });
  await record('Same NICER dialog successfully retried genuine native save and invoked the real completion catalog refresh once');
  await dialog().getByRole('button', { name: 'Close', exact: true }).click();
}


async function rejectNativeIssuer() {
  const name = 'ni2300020114_0mpu7_cl.evt.gz';
  const base = 'https://heasarc.gsfc.nasa.gov/FTP/nicer/data/obs/2019_12/2300020114/';
  assert.equal(await browse('NICER', '2300020114', name), base);
  const initialRefreshes = catalogRefreshes;
  const parent = join(output, 'issuer-owned-parent');
  const movedParent = join(output, 'issuer-owned-parent-removed');
  const target = join(parent, name);
  await mkdir(parent);

  // Observe only the actual backend's sanitized access status, using the
  // production preload log subscription. Never inspect the grant or headers.
  await page.evaluate(() => {
    window.archiveIssuerStatuses = [];
    window.electronAPI.onLog(log => {
      if (log.source !== 'python') return;
      const match = /POST \/internal\/file-grants\/issue HTTP\/1\.1" (\d{3})/.exec(log.message);
      if (match) window.archiveIssuerStatuses.push(Number(match[1]));
    });
  });
  const children = execFileSync('/usr/bin/ps', ['--ppid', String(ownedProcess.pid), '-o', 'pid=,ppid=,comm='], { encoding: 'utf8' })
    .trim().split('\n').map(line => line.trim().split(/\s+/));
  const backend = children.filter(row => Number(row[1]) === ownedProcess.pid && /^python(?:\d+(?:\.\d+)?)?$/.test(row[2]));
  assert.equal(backend.length, 1, 'Expected exactly one Python child of this isolated Electron instance');
  const backendPid = Number(backend[0][0]);
  assert.ok(Number.isInteger(backendPid) && backendPid > 1);

  // Delay only this disposable backend while the real GTK picker selects an
  // existing empty destination parent. Remove that parent before the actual
  // grant request can be processed. The backend remains otherwise unmodified.
  process.kill(backendPid, 'SIGSTOP');
  try {
    await chooseNative(() => download().click(), target);
    assert.deepEqual(await readdir(parent), []);
    await rename(parent, movedParent);
    assert.equal(await stat(parent).catch(() => null), null);
  } finally {
    process.kill(backendPid, 'SIGCONT');
  }
  await page.waitForFunction(() => window.archiveIssuerStatuses.includes(400), { timeout: 10000 });
  await page.getByText('Secure Save Failed', { exact: true }).waitFor({ timeout: 10000 });
  const message = 'Could not authorize the selected destination. Please try again.';
  await page.getByText(message, { exact: true }).waitFor({ timeout: 10000 });
  assert.equal(await dialog().isVisible(), true);
  assert.equal(await download().isEnabled(), true);
  assert.equal(await dialog().getByRole('checkbox', { checked: true }).count(), 1);
  assert.equal(evidence.archiveRequests.length, 0);
  assert.equal(catalogRefreshes, initialRefreshes);
  assert.ok(!(await page.locator('body').innerText()).includes(target));
  assert.deepEqual(await readdir(movedParent), []);
  await rmdir(movedParent);
  assert.equal(await page.evaluate(async () => (await window.electronAPI.getBackendStatus()).phase), 'ready');
  evidence.issuer = { status: 400, notification: message, modal_open: true, download_requests: 0, catalog_refreshes: 0, backend_ready: true };
  await page.screenshot({ path: join(output, 'native-issuer-rejection.png') });
  await record('Actual native issuer returned HTTP 400 for a removed isolated destination parent; dialog remained open, no archive request or catalog mutation');
  await dialog().getByRole('button', { name: 'Close', exact: true }).click();
}

try {
  application = await electron.launch({
    executablePath: requireProject('electron'), cwd: root,
    args: [root, `--user-data-dir=${join(output, values['quit-only'] ? 'profile-quit' : values.resume ? 'profile-resume' : 'profile')}`, '--ozone-platform=x11'],
    chromiumSandbox: true, timeout: 120000,
  });
  ownedProcess = application.process();
  page = await application.firstWindow();
  page.on('pageerror', error => errors.push(String(error)));
  page.setDefaultTimeout(45000);
  await page.waitForFunction(async () => (await window.electronAPI.getBackendStatus()).phase === 'ready', { timeout: 120000 });
  assert.equal(await application.evaluate(({ app }) => app.commandLine.hasSwitch('no-sandbox')), false);
  page.on('request', request => {
    const path = new URL(request.url()).pathname;
    if (path === '/api/data/' && request.method() === 'GET') catalogRefreshes += 1;
    if (path !== '/api/archive/download-to-disk') return;
    const body = request.postDataJSON();
    // Record public source, basename and schema only. The real native write
    // grant remains in the request and is validated by the actual backend.
    evidence.archiveRequests.push({
      url: body.url, basename: basename(body.destination_path),
      grant_present: typeof body.destination_grant === 'string' && body.destination_grant.length > 0,
      keys: Object.keys(body).sort(),
    });
  });
  await page.evaluate(() => { location.hash = '/data-ingestion'; });
  await page.getByRole('heading', { name: 'Data Ingestion', exact: true }).waitFor();
  await page.getByRole('tab', { name: 'Browse HEASARC', exact: true }).click();

  if (values['issuer-race']) {
    await rejectNativeIssuer();
  } else if (values['retry-complete']) {
    await retryComplete();
  } else {
    const asca = 'ad60000000g200170m.evt.gz';
    const ascaPath = join(output, asca);
    const ascaBase = 'https://heasarc.gsfc.nasa.gov/FTP/asca/data/rev2/60000000/';
    if (recovery) {
      assert.equal(evidence.complete.file_name, asca);
      assert.equal(evidence.complete.size_bytes, (await stat(ascaPath)).size);
      assert.equal(evidence.complete.sha256, await digest(ascaPath));
      assert.equal(evidence.archiveRequests.length, values['quit-only'] ? 3 : 1);
      assert.equal(evidence.archiveRequests[0].url, ascaBase + 'screened/' + asca);
      await record('Retained already verified actual native ASCA publication for scoped cancellation recovery');
    } else {
      assert.equal(await browse('ASCA', '60000000', asca), ascaBase);
      await chooseNative(() => download().click(), null);
      await pause(250);
      assert.equal(evidence.archiveRequests.length, 0);
      assert.equal(await download().isEnabled(), true);
      await record('Actual archive save picker cancellation starts no download');
      const [receiptResponse] = await Promise.all([
        page.waitForResponse(item => new URL(item.url()).pathname === '/api/archive/download-to-disk' && item.request().method() === 'POST', { timeout: 120000 }),
        chooseNative(() => download().click(), ascaPath),
      ]);
      assert.equal(receiptResponse.status(), 200);
      // The production renderer consumes the actual SSE receipt and closes the
      // completed stream. Its visible completion is the native UI evidence.
      const receipt = dialog().getByText(new RegExp(`^Downloaded ${asca.replaceAll('.', '\\.')}`));
      await receipt.waitFor({ timeout: 120000 });
      await until(async () => !!(await stat(ascaPath).catch(() => null))?.size, 'actual published ASCA file');
      evidence.complete = {
        file_name: asca, size_bytes: (await stat(ascaPath)).size, sha256: await digest(ascaPath),
        ui_message: await receipt.innerText(),
      };
      assert.ok(!(await dialog().innerText()).includes(ascaPath));
      assert.equal(await dialog().getByRole('button', { name: 'Show in Folder' }).count(), 0);
      assert.equal(evidence.archiveRequests.length, 1);
      await record('Actual native archive grant and measured ASCA file published with confirmed renderer completion');
      await dialog().getByRole('button', { name: 'Close', exact: true }).click();
    }

    const nustar = 'nu10002007001A01_cl.evt.gz';
    const cancelledPath = join(output, 'cancelled-' + nustar);
    const nustarBase = 'https://heasarc.gsfc.nasa.gov/FTP/nustar/data/obs/00/1/10002007001/';
    if (!values['quit-only']) {
      assert.equal(await browse('NuSTAR', '10002007001', nustar), nustarBase);
      await cancelTransfer(cancelledPath);
      // Retry the same real source and destination with a fresh native grant, and
      // cancel again at measured progress to avoid completing a duplicate large file.
      await cancelTransfer(cancelledPath);
      await dialog().getByRole('button', { name: 'Close', exact: true }).click();
      await record('Actual native same-path retry admitted and cancelled again; completed independent ASCA artifact preserved');
    } else {
      await noStaging(cancelledPath);
      await button('ObsID').click();
      await page.getByRole('textbox', { name: 'Observation ID', exact: true }).fill('10002007001');
      await record('Retained both verified physical archive cancellations for scoped native quit recovery');
    }
    const finalRequests = evidence.archiveRequests;
    assert.equal(finalRequests.length, 3);
    assert.ok(finalRequests.every(request => request.grant_present && request.keys.join(',') === 'destination_grant,destination_path,url'));
    assert.equal(finalRequests[0].url, ascaBase + 'screened/' + asca);
    assert.ok(finalRequests.slice(1).every(request => request.url === nustarBase + 'event_cl/' + nustar && request.basename === basename(cancelledPath)));
    assert.equal(await digest(ascaPath), evidence.complete.sha256);
  }
  const quit = page.evaluate(() => window.electronAPI.quitApplication()).catch(() => undefined);
  await until(async () => {
    if (ownedProcess.exitCode !== null) return true;
    const discard = button('Discard changes and continue');
    if (await discard.isVisible().catch(() => false) && await discard.isEnabled().catch(() => false)) {
      await discard.click({ timeout: 5000 }).catch(error => { if (ownedProcess.exitCode === null && !page.isClosed()) throw error; });
    }
    return ownedProcess.exitCode !== null;
  }, 'actual clean native exit', 60000);
  await quit;
  assert.equal(ownedProcess.exitCode, 0);
  assert.deepEqual(errors, []);
  cleanExit = true;
  await record('Actual Linux HEASARC native picker and archive workflow clean exit');
} finally {
  if (application && !cleanExit) {
    await page?.screenshot({ path: join(output, values['quit-only'] ? 'failure-quit.png' : values.resume ? 'failure-resume.png' : 'failure.png') }).catch(() => undefined);
    // Only the isolated test app is closed.
    await Promise.race([application.close().catch(() => undefined), pause(5000)]);
    if (ownedProcess?.exitCode === null) ownedProcess.kill('SIGTERM');
    if (ownedProcess?.exitCode === null) await Promise.race([once(ownedProcess, 'exit'), pause(5000)]);
    if (ownedProcess?.exitCode === null) ownedProcess.kill('SIGKILL');
  }
  await new Promise(resolve => server.httpServer.close(resolve));
}
