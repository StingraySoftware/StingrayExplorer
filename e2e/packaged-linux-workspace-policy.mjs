/** Actual Linux packaged backend admission and isolated desktop MIME route. */
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { createRequire } from 'node:module';
import { constants, createReadStream } from 'node:fs';
import { chmod, copyFile, mkdir, readFile, readlink, rename, stat, writeFile } from 'node:fs/promises';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { parseArgs } from 'node:util';
import { execFile, spawn } from 'node:child_process';
import { once } from 'node:events';
import { promisify } from 'node:util';

const run = promisify(execFile);
const { values } = parseArgs({ options: {
  'package-root': { type: 'string' }, 'tools-dir': { type: 'string' }, output: { type: 'string' },
  project: { type: 'string' }, 'project-sha256': { type: 'string' }, 'result-id': { type: 'string' },
  'desktop-file': { type: 'string' }, 'mime-file': { type: 'string' },
  'app-sha256': { type: 'string' }, 'asar-sha256': { type: 'string' }, 'backend-sha256': { type: 'string' },
  'expected-version': { type: 'string' }, 'reference-evidence': { type: 'string' },
  only: { type: 'string' },
} });
assert.ok(process.platform === 'linux' && values['package-root'] && values.output && values['tools-dir']);
assert.ok(values.project && values['project-sha256'] && values['result-id'] && values['desktop-file'] && values['mime-file']);
assert.ok(values['app-sha256'] && values['asar-sha256'] && values['backend-sha256'] && values['expected-version'] && values['reference-evidence']);
assert.ok(!values.only || ['backend-policy', 'association'].includes(values.only));
const originalRoot = resolve(values['package-root']);
const output = resolve(values.output);
await mkdir(output);
const root = values.only === 'association' ? originalRoot : join(output, 'package-copy');
// Only deliberate fault checks need a real private derivative. A focused
// association/reopen check can use the immutable package with a private
// application profile, avoiding another large bundle copy.
if (root !== originalRoot) await run('/usr/bin/cp', ['-a', '--reflink=auto', originalRoot, root]);
const appPath = join(root, 'stingray-explorer');
const relativeBackend = 'resources/python-backend/stingray-backend';
const originalBackend = join(originalRoot, relativeBackend);
const backend = join(root, relativeBackend);
const held = join(root, relativeBackend + '.held');
async function digest(path) {
  const hash = createHash('sha256');
  for await (const chunk of createReadStream(path)) hash.update(chunk);
  return hash.digest('hex');
}
const originalHash = await digest(originalBackend);
assert.equal(originalHash, values['backend-sha256']);
assert.equal(await digest(join(originalRoot, 'stingray-explorer')), values['app-sha256']);
assert.equal(await digest(join(originalRoot, 'resources/app.asar')), values['asar-sha256']);
const originalMode = (await stat(originalBackend)).mode & 0o777;
assert.equal(await digest(backend), originalHash);
assert.ok(originalMode & 0o111);
const project = resolve(values.project);
assert.equal(await digest(project), values['project-sha256']);
const reference = JSON.parse(await readFile(resolve(values['reference-evidence']), 'utf8'));
const measuredProject = Object.values(reference.projects).find(item => item.sha256 === values['project-sha256']);
assert.equal(measuredProject?.result.result_id, values['result-id']);
const picker = join(dirname(fileURLToPath(import.meta.url)), 'native-linux-workspace-picker.py');
const requireTools = createRequire(join(resolve(values['tools-dir']), 'package.json'));
const { _electron: electron } = requireTools('playwright');
const pause = ms => new Promise(resolve => setTimeout(resolve, ms));
const evidence = { project: { sha256: await digest(project), resultId: values['result-id'] }, backend: { sha256: originalHash, mode: originalMode },
  app: { sha256: values['app-sha256'], asar: values['asar-sha256'], version: values['expected-version'] }, cases: {} };
let app, page, owned, clean = false;

async function until(operation, condition, message, timeout = 60000) {
  const deadline = Date.now() + timeout;
  do {
    const value = await operation();
    if (condition(value)) return value;
    await pause(150);
  } while (Date.now() < deadline);
  throw Error('Timed out waiting for ' + message);
}
async function record(key, value) {
  evidence.cases[key] = value;
  await writeFile(join(output, 'evidence.json'), JSON.stringify(evidence, null, 2));
  console.log(key, JSON.stringify(value));
}
function children(pid) {
  return readFile(`/proc/${pid}/task/${pid}/children`, 'utf8').then(text => text.trim().split(/\s+/).filter(Boolean).map(Number)).catch(() => []);
}
async function executableChildren(pid) {
  const result = [];
  for (const child of await children(pid)) {
    const image = await readlink(`/proc/${child}/exe`).catch(() => null);
    if (image) result.push(image);
    result.push(...await executableChildren(child));
  }
  return result;
}
async function launch(profile) {
  const profilePath = join(output, profile);
  app = await electron.launch({ executablePath: appPath, cwd: root,
    args: [`--user-data-dir=${profilePath}`, '--ozone-platform=x11'], chromiumSandbox: true, timeout: 120000 });
  owned = app.process();
  clean = false;
  page = await app.firstWindow();
  page.setDefaultTimeout(45000);
  await page.waitForFunction(() => Boolean(window.electronAPI));
  assert.ok(page.url().startsWith('file:'), 'Packaged renderer must remain the bundled document');
  assert.equal(await app.evaluate(({ app }) => app.isPackaged), true);
  assert.equal(await app.evaluate(({ app }) => app.commandLine.hasSwitch('no-sandbox')), false);
}
async function shutdown() {
  const quit = page.evaluate(() => window.electronAPI.quitApplication()).catch(() => undefined);
  await until(async () => {
    if (owned.exitCode !== null) return true;
    const discard = page.getByRole('button', { name: 'Discard changes and continue', exact: true });
    if (await discard.isVisible().catch(() => false) && await discard.isEnabled().catch(() => false)) {
      await discard.click({ timeout: 5000 }).catch(error => { if (owned.exitCode === null && !page.isClosed()) throw error; });
    }
    return owned.exitCode !== null;
  }, Boolean, 'actual packaged application shutdown', 90000);
  await quit;
  assert.equal(owned.exitCode, 0);
  clean = true;
}
async function waitReady() {
  return await until(() => page.evaluate(() => window.electronAPI.getBackendStatus()), status => status.phase === 'ready', 'actual packaged backend readiness', 120000);
}
async function verifyRefusal(name) {
  // Electron reports startup failure through a synchronous native GTK error
  // dialog before the renderer can complete its status handshake. Acknowledge
  // the actual visible test-owned error box, then inspect the real status.
  const nativeError = spawn('/usr/bin/python3', [picker, 'dismiss-backend-error'], { stdio: 'inherit' });
  await Promise.all([
    launch(name),
    once(nativeError, 'exit').then(([code]) => assert.equal(code, 0, 'Actual packaged backend error dialog did not appear')),
  ]);
  const status = await until(() => page.evaluate(() => window.electronAPI.getBackendStatus()), status => status.phase === 'error', 'actual packaged missing or nonexecutable backend refusal');
  assert.match(JSON.stringify(status), /bundled scientific backend is missing or is not executable/i);
  const descendants = await executableChildren(owned.pid);
  assert.equal(descendants.some(path => /(?:^|\/)(?:python(?:[0-9.]+)?|stingray-backend)$/.test(path)), false);
  await record(name, { phase: status.phase, noScientificChild: true, bundledRenderer: true });
  await shutdown();
}
async function privateAssociation(profile) {
  const data = join(output, 'xdg-data');
  const packages = join(data, 'mime', 'packages');
  const applications = join(data, 'applications');
  await mkdir(packages, { recursive: true });
  await mkdir(applications);
  // Reuse the installed package's actual MIME metadata. Relocate only the
  // executable and supply the private test profile for this isolated desktop.
  const actualDesktop = await readFile(values['desktop-file'], 'utf8');
  assert.match(actualDesktop, /^MimeType=.*application\/x-stingray-project;/m);
  assert.match(actualDesktop, /^Exec=.*%U/m);
  const desktop = actualDesktop.replace(/^Exec=.*$/m, `Exec="${appPath}" "--user-data-dir=${join(output, profile)}" --ozone-platform=x11 %U`);
  await writeFile(join(applications, 'stingray-explorer.desktop'), desktop, { flag: 'wx' });
  await copyFile(values['mime-file'], join(packages, 'stingray-explorer.xml'), constants.COPYFILE_EXCL);
  // These explicit paths configure only the disposable test desktop. No
  // inherited private configuration or global user association is edited.
  await run('update-mime-database', [join(data, 'mime')]);
  await run('update-desktop-database', [applications]);
  await run('gio', ['mime', 'application/x-stingray-project', 'stingray-explorer.desktop']);
  const { stdout } = await run('gio', ['info', '-a', 'standard::content-type', project]);
  assert.match(stdout, /application\/x-stingray-project/);
}
async function chooseActual(input) {
  const interaction = spawn('/usr/bin/python3', [picker, input ? 'select' : 'cancel', ...(input ? [input] : [])], { stdio: 'inherit' });
  const result = once(interaction, 'exit');
  await run('gio', ['open', project]);
  const [code] = await result;
  assert.equal(code, 0, 'Actual OS project association must request fresh GTK approval');
}

try {
  // Known development settings deliberately conflict with packaged launch;
  // read no environment file or inherited critical setting.
  process.env.NODE_ENV = 'development';
  process.env.ELECTRON_RENDERER_URL = 'http://127.0.0.1:1/foreign-renderer';
  process.env.XDG_DATA_HOME = join(output, 'xdg-data');
  process.env.XDG_CONFIG_HOME = join(output, 'xdg-config');
  await mkdir(join(output, 'xdg-data'));
  await mkdir(join(output, 'xdg-config'));
  if (values.only !== 'association') {
    await rename(backend, held);
    await verifyRefusal('missing-backend');
    await copyFile(held, backend, constants.COPYFILE_EXCL);
    await chmod(backend, 0o600);
    await verifyRefusal('nonexecutable-backend');
    await chmod(backend, originalMode);
  }
  assert.equal(await digest(backend), originalHash);
  if (values.only !== 'backend-policy') await privateAssociation('association');
  await launch('association');
  await waitReady();
  const scientificChildren = await executableChildren(owned.pid);
  assert.ok(scientificChildren.includes(backend), 'Actual process must execute the bundled scientific runtime');
  const versions = await page.evaluate(async () => {
    const client = await window.electronAPI.getAppVersion();
    const port = await window.electronAPI.getBackendPort();
    const response = await fetch(`http://127.0.0.1:${port}/openapi.json`, { headers: { 'Content-Type': 'application/json' } });
    return { client, service: (await response.json()).info.version };
  });
  assert.equal(versions.client, versions.service);
  assert.equal(versions.client, values['expected-version']);
  await record('bundled-version', versions);
  if (values.only !== 'backend-policy') {
    await chooseActual(null);
    const current = await page.evaluate(async () => {
      const port = await window.electronAPI.getBackendPort();
      return (await (await fetch(`http://127.0.0.1:${port}/api/status`, { headers: { 'Content-Type': 'application/json' } })).json()).event_lists_loaded;
    });
    assert.equal(current, 0);
    const opened = page.waitForResponse(response => new URL(response.url()).pathname === '/api/projects/open' && response.request().method() === 'POST');
    await chooseActual(project);
    assert.equal((await (await opened).json()).success, true);
    await page.getByText('Result ID: ' + values['result-id'], { exact: true }).waitFor();
    assert.equal(await page.getByRole('textbox', { name: 'Time bin dt (s)', exact: true }).inputValue(), measuredProject.draft);
    const graph = page.locator('.js-plotly-plot').first();
    const plotted = await until(() => graph.evaluate(element => element.data?.map(trace => ({ x: Array.from(trace.x ?? []), y: Array.from(trace.y ?? []) }))),
      series => series?.some(trace => trace.x.length === measuredProject.result.freq.length), 'actual packaged reopened measured plot');
    assert.ok(plotted.some(trace => trace.x.length === measuredProject.result.freq.length
      && trace.x.every((value, index) => value === measuredProject.result.freq[index])
      && trace.y.every((value, index) => value === measuredProject.result.power[index])));
    await record('gio-mime-association', { freshNativeConfirmation: true, cancelPreservedEmptyWorkspace: true,
      restoredIdentity: values['result-id'], exactMeasuredPoints: measuredProject.result.freq.length, draft: measuredProject.draft });
  }
  await shutdown();
  assert.equal(await digest(project), values['project-sha256']);
  assert.equal(await digest(originalBackend), originalHash);
  assert.equal((await stat(originalBackend)).mode & 0o777, originalMode);
  assert.equal(await digest(join(originalRoot, 'stingray-explorer')), values['app-sha256']);
  assert.equal(await digest(join(originalRoot, 'resources/app.asar')), values['asar-sha256']);
} finally {
  if (app && !clean) {
    await page?.screenshot({ path: join(output, 'failure.png') }).catch(() => undefined);
    await Promise.race([app.close().catch(() => undefined), pause(5000)]);
    if (owned?.exitCode === null) owned.kill('SIGTERM');
    if (owned?.exitCode === null) await Promise.race([once(owned, 'exit'), pause(5000)]);
    if (owned?.exitCode === null) owned.kill('SIGKILL');
  }
}
