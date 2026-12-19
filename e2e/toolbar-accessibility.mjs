import assert from 'node:assert/strict';
import { mkdtemp, mkdir, rm } from 'node:fs/promises';
import { createRequire } from 'node:module';
import { tmpdir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { parseArgs } from 'node:util';
import { createServer } from 'vite';
import react from '@vitejs/plugin-react';

// Exercise the real renderer and CSS in Chromium without launching a backend
// or touching a user's Electron session. No API responses are intercepted.
const { values } = parseArgs({ options: {
  'tools-dir': { type: 'string' }, 'browser-executable': { type: 'string' },
} });
const root = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const requireTools = createRequire(join(values['tools-dir'] ? resolve(values['tools-dir']) : root, 'package.json'));
const { chromium } = requireTools('playwright');
const scratch = await mkdtemp(join(tmpdir(), 'stingray-toolbar-accessibility-'));
let server;
let browser;
try {
  const emptyEnvironmentDirectory = join(scratch, 'empty-vite-environment');
  await mkdir(emptyEnvironmentDirectory);
  server = await createServer({
    root,
    configFile: false,
    envDir: emptyEnvironmentDirectory,
    cacheDir: join(scratch, 'vite-cache'),
    plugins: [react()],
    resolve: { alias: { '@': join(root, 'src') } },
    server: {
      host: '127.0.0.1', port: 0, strictPort: true,
      watch: { ignored: ['**/.pixi/**', '**/node_modules/**', '**/.git/**', '**/dist/**', '**/dist-electron/**'] },
    },
    logLevel: 'warn',
  });
  await server.listen();
  browser = await chromium.launch({
    executablePath: values['browser-executable'] || chromium.executablePath(), headless: true,
  });
  const page = await browser.newPage({ viewport: { width: 1400, height: 900 }, reducedMotion: 'reduce' });
  page.setDefaultTimeout(120_000);
  await page.goto(server.resolvedUrls.local[0]);
  const heading = page.getByRole('heading', { name: 'Welcome to Stingray Explorer' });
  await heading.waitFor();
  const reveal = page.locator('.stagger-reveal > *');
  assert.ok(await reveal.count() > 0);
  assert.ok(await reveal.evaluateAll(elements => elements.every(element => {
    const style = getComputedStyle(element);
    return style.animationName === 'none' && style.opacity === '1';
  })), 'Reduced motion must leave all reveal content visible without animation');
  const hero = heading.locator('../..');
  assert.equal(await hero.evaluate(element => getComputedStyle(element, '::after').animationName), 'none');
  const status = page.getByRole('status', { name: /System idle.*Backend: Disconnected/ });
  await status.focus();
  assert.equal(await status.evaluate(element => element === document.activeElement), true);
  assert.equal(await page.getByRole('button', { name: /System idle/ }).count(), 0);

  const resources = page.getByRole('button', { name: 'Start resource monitoring' });
  await page.keyboard.press('Tab');
  assert.equal(await resources.evaluate(button => button === document.activeElement), true);
  await resources.press('Enter');
  await page.getByRole('button', { name: 'Paused' }).press('Enter');
  await page.keyboard.press('Escape');
  const activeResources = page.getByRole('button', { name: 'System resources (click to configure)' });
  await activeResources.waitFor();
  assert.equal(await activeResources.evaluate(element => getComputedStyle(element).animationName), 'none');
  await page.emulateMedia({ reducedMotion: 'no-preference' });
  assert.notEqual(await activeResources.evaluate(element => getComputedStyle(element).animationName), 'none');
  assert.equal(await hero.evaluate(element => getComputedStyle(element, '::after').animationName), 'starTwinkle');
  await page.emulateMedia({ reducedMotion: 'reduce' });
  assert.equal(await activeResources.evaluate(element => getComputedStyle(element).animationName), 'none');
  assert.equal(await hero.evaluate(element => getComputedStyle(element, '::after').animationName), 'none');
  await activeResources.press('Enter');
  await page.getByRole('button', { name: 'Active' }).press('Enter');
  await page.keyboard.press('Escape');

  const sidebar = page.getByRole('button', { name: 'toggle sidebar' });
  const wasExpanded = await sidebar.getAttribute('aria-expanded');
  assert.ok(['true', 'false'].includes(wasExpanded));
  await sidebar.press('Enter');
  assert.notEqual(await sidebar.getAttribute('aria-expanded'), wasExpanded);
  await sidebar.press('Enter');
  assert.equal(await sidebar.getAttribute('aria-expanded'), wasExpanded);

  const toolbar = page.getByRole('button', { name: 'toggle right toolbar' });
  assert.equal(await toolbar.getAttribute('aria-expanded'), 'true');
  await toolbar.press('Enter');
  assert.equal(await toolbar.getAttribute('aria-expanded'), 'false');
  assert.equal(await page.getByRole('button', { name: 'Notifications' }).count(), 0);
  await toolbar.press('Enter');
  const notifications = page.getByRole('button', { name: 'Notifications' });
  await notifications.press('Enter');
  await page.keyboard.press('Escape');
  assert.equal(await notifications.evaluate(button => button === document.activeElement), true);
  console.log('PASS actual Chromium layout reduced motion, status and keyboard toolbar controls');
} finally {
  try {
    await browser?.close();
  } finally {
    try {
      await server?.close();
    } finally {
      await rm(scratch, { recursive: true, force: true });
    }
  }
}
