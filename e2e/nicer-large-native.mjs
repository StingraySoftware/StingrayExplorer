/** Native macOS picker and large-file sizing / partial-selection acceptance. */
import assert from 'node:assert/strict';
import { mkdir, stat, writeFile } from 'node:fs/promises';
import { createRequire } from 'node:module';
import { basename, dirname, join, resolve } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { parseArgs } from 'node:util';
import { nativeMacosPicker } from './native-macos-picker.mjs';

const { values } = parseArgs({ options: {
  root: { type: 'string' }, 'tools-dir': { type: 'string' }, output: { type: 'string' },
  source: { type: 'string' },
} });
assert.ok(values.output, 'Pass an unused output directory');
assert.equal(process.platform, 'darwin');
const root = values.root ? resolve(values.root) : resolve(dirname(fileURLToPath(import.meta.url)), '..');
const output = resolve(values.output);
const source = resolve(values.source ?? join(
  process.env.STINGRAY_TEST_NAS_ROOT || '/Volumes/data/StingrayExplorer',
  'mission-observations', 'nicer', '1200120106-zenodo-v1', 'ni1200120106_0mpu7_cl_bary.evt',
));
const original = await stat(source, { bigint: true });
assert.equal(original.size, 4_364_369_280n);
await mkdir(output);
const requireProject = createRequire(join(root, 'package.json'));
const requireTools = values['tools-dir'] ? createRequire(join(resolve(values['tools-dir']), 'package.json')) : requireProject;
const { _electron: electron } = requireTools('playwright');
const { preview } = await import(pathToFileURL(requireProject.resolve('vite')).href);
const server = await preview({
  configFile: false, root, envDir: false, build: { outDir: join(root, 'dist') },
  preview: { host: 'localhost', port: 5173, strictPort: true }, logLevel: 'warn',
});
const small = join(root, 'python-backend/tests/fixtures/ni2300020114_0mpu7_cl.evt.gz');
const records = [];
let app, child, page;
const button = name => page.getByRole('button', { name, exact: true });
const pause = delay => new Promise(resolve => setTimeout(resolve, delay));

async function selected(path) {
  const response = page.waitForResponse(item => new URL(item.url()).pathname === '/api/data/check-size' && item.request().method() === 'POST');
  await nativeMacosPicker(child.pid, path, () => button('Browse Files').click());
  const result = await (await response).json();
  assert.equal(result.success, true, result.message);
  await page.getByText(basename(path), { exact: true }).waitFor();
  return result.data;
}

async function partialControls(recommended, start, count) {
  const advanced = button('Advanced Options');
  if (await advanced.isVisible()) await advanced.click();
  const checkbox = page.getByRole('checkbox', { name: 'Partial loading' });
  if (recommended) assert.equal(await checkbox.isChecked(), true);
  if (!await checkbox.isChecked()) await checkbox.check();
  await page.getByRole('combobox', { name: 'Loading Mode' }).click();
  await page.getByRole('option', { name: 'Load by Event Count' }).click();
  await page.getByLabel('Start Index').fill(String(start));
  await page.getByLabel('Event Count').fill('0');
  assert.equal(await button('Load Event List').isDisabled(), true);
  await page.getByLabel('Event Count').fill(String(count));
  assert.equal(await button('Load Event List').isEnabled(), true);
}

try {
  app = await electron.launch({
    executablePath: requireProject('electron'), cwd: root,
    args: [root, `--user-data-dir=${join(output, 'profile')}`], timeout: 120_000,
  });
  child = app.process();
  page = await app.firstWindow();
  page.setDefaultTimeout(60_000);
  await page.waitForURL(url => url.origin === 'http://localhost:5173');
  const deadline = Date.now() + 120_000;
  while (Date.now() < deadline) {
    const status = await page.evaluate(() => window.electronAPI.getBackendStatus());
    if (status.phase === 'ready') break;
    await pause(250);
  }
  assert.equal((await page.evaluate(() => window.electronAPI.getBackendStatus())).phase, 'ready');
  await page.evaluate(() => { location.hash = '/data-ingestion'; });
  await page.getByRole('heading', { name: 'Data Ingestion', exact: true }).waitFor();

  const size = await selected(source);
  assert.equal(size.file_size_bytes, Number(original.size));
  await page.getByText(`${(size.file_size_bytes / 1024 ** 3).toFixed(2)} GB`, { exact: true }).waitFor();
  await page.getByText(size.risk_level.toUpperCase(), { exact: true }).waitFor();
  await partialControls(size.recommend_lazy, 55_950_593, 131_072);
  await page.screenshot({ path: join(output, 'large-partial-selection.png') });
  records.push({ observationId: '1200120106', verifiedDecodedSha256: '7d4f165bf6ba07339952ccfc8ef7cb25076a018ee83f51350a50648b437aed50',
    decodedBytes: size.file_size_bytes, risk: size.risk_level,
    recommendedPartial: size.recommend_lazy, estimatedMemoryMB: size.estimated_memory_mb,
    availableMemoryMB: size.memory_info.available_mb, start: 55_950_593, selectedRows: 131_072 });
  // The actual large scientific scan is independently qualified. This UI
  // receipt checks native authority, size guidance and valid controls without
  // another 4.36 GB retained snapshot or scientific data scan.
  await button('Clear All').click();
  const final = await stat(source, { bigint: true });
  assert.equal(final.size, original.size);
  assert.equal(final.mtimeNs, original.mtimeNs);

  const smallSize = await selected(small);
  assert.equal(smallSize.file_size_bytes, 2_032_317);
  await page.getByLabel('Event list name for ' + basename(small)).fill('nicer_native_selected');
  await partialControls(smallSize.recommend_lazy, 1000, 128);
  const submitted = page.waitForResponse(item => new URL(item.url()).pathname === '/api/jobs/submit-load' && item.request().method() === 'POST');
  await button('Load Event List').click();
  const receipt = await (await submitted).json();
  assert.equal(receipt.success, true, receipt.message);
  await page.getByText('nicer_native_selected', { exact: true }).first().waitFor({ timeout: 120_000 });
  await page.getByText('128 events', { exact: true }).waitFor();
  await page.screenshot({ path: join(output, 'native-slice.png') });
  records.push({ observationId: '2300020114', verifiedSourceSha256: 'e66f8a675eccb2316c76cfa3cb8220a6d1aab23a4a959310db8271ae72ba3961',
    selectedRows: 128, start: 1000, nativeWorker: 'completed' });
  await writeFile(join(output, 'qualification.json'), JSON.stringify(records, null, 2));
  console.log(JSON.stringify(records));
} finally {
  try {
    if (app && child) {
      const quitting = app.evaluate(({ app }) => app.quit()).catch(() => undefined);
      const deadline = Date.now() + 60_000;
      while (child.exitCode === null && Date.now() < deadline) {
        const discard = button('Discard changes and continue');
        if (await discard.isVisible().catch(() => false)) await discard.click().catch(() => undefined);
        await pause(200);
      }
      await quitting;
      if (child.exitCode === null) await app.close().catch(() => undefined);
      assert.equal(child.exitCode, 0, 'isolated native app did not quit cleanly');
    }
  } finally {
    await new Promise(resolve => server.httpServer.close(resolve));
  }
}
