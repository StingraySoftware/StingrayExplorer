import assert from 'node:assert/strict';
import { mkdtemp, mkdir, readFile, rm } from 'node:fs/promises';
import { createRequire } from 'node:module';
import { tmpdir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { parseArgs } from 'node:util';
import { createServer } from 'vite';
import react from '@vitejs/plugin-react';

// Use a disposable headless Chromium profile and permission-scoped clipboard
// on Linux. No interactive desktop or existing clipboard is inspected.
const { values } = parseArgs({ options: {
  'tools-dir': { type: 'string' }, 'browser-executable': { type: 'string' },
} });
const root = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const requireTools = createRequire(join(values['tools-dir'] ? resolve(values['tools-dir']) : root, 'package.json'));
const { chromium } = requireTools('playwright');
const scratch = await mkdtemp(join(tmpdir(), 'stingray-utility-clipboard-'));
const timing = JSON.parse(await readFile(join(root, 'src/test/rxteTiming.json'), 'utf8'));
const bispectrum = JSON.parse(await readFile(join(root, 'src/test/rxteBispectrum.json'), 'utf8'));
const phase = timing.lags.data.phase_lags[0];
const tiny = bispectrum.data.bispec_phase[8][0];
const zero = bispectrum.data.bispec_phase.flat().find(value => value === 0);
assert.ok(Object.is(-zero, -0));
assert.ok(Math.abs(tiny) < 1e-10 && tiny !== 0);
const expected = [
  'Measurement\tPhase (rad)', `Cross-spectrum\t${phase.toString()}`,
  `Bispectrum\t${tiny.toString()}`, 'Reversed zero phase\t-0',
].join('\n');
let server;
let browser;
try {
  const emptyEnvironmentDirectory = join(scratch, 'empty-vite-environment');
  await mkdir(emptyEnvironmentDirectory);
  server = await createServer({
    root, configFile: false, envDir: emptyEnvironmentDirectory, cacheDir: join(scratch, 'vite-cache'),
    plugins: [react()], resolve: { alias: { '@': join(root, 'src') } },
    server: {
      host: '127.0.0.1', port: 0, strictPort: true,
      watch: { ignored: ['**/.pixi/**', '**/node_modules/**', '**/.git/**', '**/dist/**', '**/dist-electron/**'] },
    },
    logLevel: 'warn',
  });
  await server.listen();
  browser = await chromium.launch({
    executablePath: values['browser-executable'] || chromium.executablePath(), headless: true,
    args: ['--ozone-platform=headless'],
  });
  const origin = new URL(server.resolvedUrls.local[0]);
  const context = await browser.newContext();
  await context.grantPermissions(['clipboard-read', 'clipboard-write'], { origin: origin.origin });
  const page = await context.newPage();
  await page.goto(new URL('/e2e/utility-result-clipboard.html', origin).toString());
  const table = page.getByRole('table', { name: 'Measured phase precision' });
  await table.getByText(phase.toString(), { exact: true }).waitFor();
  await table.getByText(tiny.toString(), { exact: true }).waitFor();
  await table.getByText('-0', { exact: true }).waitFor();
  await page.getByRole('button', { name: 'Copy', exact: true }).click();
  await page.waitForFunction(text => navigator.clipboard.readText().then(value => value === text), expected);
  assert.equal(await page.evaluate(() => navigator.clipboard.readText()), expected);
  await context.close();
  console.log('PASS actual NumericResultTable rendered and copied measured RXTE phase values with exact TSV precision');
} finally {
  try { await browser?.close(); }
  finally {
    try { await server?.close(); }
    finally { await rm(scratch, { recursive: true, force: true }); }
  }
}
