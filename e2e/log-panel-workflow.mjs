import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { once } from 'node:events';
import { mkdir, mkdtemp, rm } from 'node:fs/promises';
import { createRequire } from 'node:module';
import { tmpdir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { createInterface } from 'node:readline';
import { fileURLToPath } from 'node:url';
import { parseArgs } from 'node:util';
import { createServer } from 'vite';
import react from '@vitejs/plugin-react';

// Real Chromium viewport, real production Python log route, and actual RXTE
// load/failure events. Only the test controls for observing workspace state
// and selecting the measured load are supplied outside the normal UI.
const { values } = parseArgs({ options: {
  'tools-dir': { type: 'string' }, 'browser-executable': { type: 'string' }, python: { type: 'string' },
  'remaining-scroll-cases': { type: 'boolean' },
} });
const root = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const requireTools = createRequire(join(values['tools-dir'] ? resolve(values['tools-dir']) : root, 'package.json'));
const { chromium } = requireTools('playwright');
const scratch = await mkdtemp(join(tmpdir(), 'stingray-log-qualification-'));
let backend;
let exited;
let server;
let browser;
let page;
try {
  backend = spawn(values.python || 'python', ['-B', '-m', 'tests.serve_renderer_common', '0'], {
    cwd: join(root, 'python-backend'), stdio: ['pipe', 'pipe', 'inherit'],
  });
  exited = once(backend, 'close');
  const control = createInterface({ input: backend.stdout });
  const [line] = await Promise.race([once(control, 'line'), exited.then(() => { throw new Error('Actual backend stopped at startup'); })]);
  const port = Number(line);
  assert.ok(Number.isInteger(port) && port > 0 && port < 65536);
  const command = async (action, fields = {}) => {
    const reply = once(control, 'line');
    backend.stdin.write(JSON.stringify({ action, ...fields }) + '\n');
    const [value] = await reply;
    return JSON.parse(String(value));
  };
  const emptyEnvironmentDirectory = join(scratch, 'empty-vite-environment');
  await mkdir(emptyEnvironmentDirectory);
  server = await createServer({
    root, configFile: false, envDir: emptyEnvironmentDirectory, cacheDir: join(scratch, 'vite-cache'),
    plugins: [react()], resolve: { alias: { '@': join(root, 'src') } },
    server: {
      host: '127.0.0.1', port: 0, strictPort: true,
      proxy: { '/api': { target: `http://127.0.0.1:${port}`, changeOrigin: true } },
      watch: { ignored: ['**/.pixi/**', '**/node_modules/**', '**/.git/**', '**/dist/**', '**/dist-electron/**'] },
    },
    logLevel: 'warn',
  });
  await server.listen();
  browser = await chromium.launch({ executablePath: values['browser-executable'] || chromium.executablePath(), headless: true,
    args: ['--disable-background-networking'] });
  page = await browser.newPage({ viewport: { width: 1200, height: 900 } });
  page.setDefaultTimeout(20000);
  await page.goto(`${server.resolvedUrls.local[0]}e2e/log-panel-qualification.html`);
  await page.waitForFunction(() => window.stingrayLogQualification !== undefined);
  const consoleToggle = page.getByRole('button', { name: 'Toggle console' });
  const region = page.getByRole('region', { name: 'Console entries' });
  const snapshot = () => page.evaluate(() => window.stingrayLogQualification.snapshot());
  const capture = () => page.evaluate(() => window.stingrayLogQualification.saveCapture());
  const acknowledge = revision => page.evaluate(value => window.stingrayLogQualification.acknowledge(value), revision);
  const clean = async () => assert.deepEqual((await snapshot()).changes.dirty, false);
  const target = () => region.evaluate(element => element.scrollHeight - element.clientHeight);
  const scroll = async top => {
    await region.evaluate((element, desired) => element.scrollTo({ top: desired, behavior: 'smooth' }), top);
    await page.waitForFunction(value => Math.abs(document.querySelector('[aria-label="Console entries"]').scrollTop - value) < 3, top);
  };
  const waitBottom = () => page.waitForFunction(() => {
    const element = document.querySelector('[aria-label="Console entries"]');
    return element && element.scrollHeight - element.clientHeight - element.scrollTop < 3;
  });
  const waitLog = async message => {
    await page.waitForFunction(expected => window.stingrayLogQualification.snapshot().last === expected ||
      [...document.querySelectorAll('[aria-label="Console entries"] p')].some(node => node.textContent === expected), message);
  };
  const load = async name => {
    const job = await command('load', { name });
    assert.equal(job.status, 'completed');
    return `Local load job ${job.id} completed`;
  };
  const waitDrained = () => page.waitForFunction(async () => {
    const response = await fetch('/api/logs/status');
    const payload = await response.json();
    return payload.success && payload.data.queue_size === 0;
  });
  const ensureFollowing = async () => {
    await page.waitForTimeout(300);
    await page.evaluate(() => window.stingrayLogQualification.follow());
    await waitBottom();
  };

  await consoleToggle.click();
  await region.waitFor();
  await page.waitForFunction(async () => (await (await fetch('/api/logs/status')).json()).data.active_connections === 1);
  const actualLogs = [];
  for (let index = 0; index < 12; index++) actualLogs.push(await load(`log-measured-${index}`));
  const failure = await command('failed-load', { name: 'log-outside-observation' });
  const failedMessage = `Local load job ${failure.id} failed`;
  await waitLog(failedMessage); await waitDrained();
  assert.ok(await target() > 200, 'Measured log history must overflow a real viewport');
  await page.getByText(actualLogs[0], { exact: true }).waitFor();
  await page.getByRole('textbox', { name: 'Filter logs' }).fill(failure.id);
  await page.getByText(failedMessage, { exact: true }).waitFor();
  assert.equal(await page.getByText(actualLogs[0], { exact: true }).count(), 0);
  await page.getByRole('textbox', { name: 'Filter logs' }).clear();
  await waitBottom();
  console.log('PASS genuine load/failure SSE history and filtering');

  if (!values['remaining-scroll-cases']) {
    await capture();
    const saved = await snapshot();
    await scroll(0); await scroll(await target());
    assert.deepEqual((await snapshot()).workspace, saved.workspace);
    await clean();
    console.log('PASS real passive smooth-scroll transitions preserve saved workspace');

    await consoleToggle.click(); await region.waitFor({ state: 'detached' });
    const capturedCollapsed = await capture();
    const oldCount = (await snapshot()).count;
    const collapsed = await load('log-collapsed-measured');
    await waitLog(collapsed); await waitDrained();
    assert.ok((await snapshot()).count > oldCount);
    assert.equal(await page.getByText(collapsed, { exact: true }).count(), 0);
    await consoleToggle.click(); await region.waitFor();
    assert.equal(await region.getAttribute('tabindex'), '0');
    await page.getByText(collapsed, { exact: true }).waitFor();
    await waitBottom(); await scroll(0); await scroll(await target());
    await consoleToggle.click(); await region.waitFor({ state: 'detached' });
    assert.equal(await acknowledge(capturedCollapsed), true); await clean();
    console.log('PASS collapsed real log buffering and reopening do not invalidate captured save');

    await consoleToggle.click(); await region.waitFor(); await waitBottom();
    const capturedFollowing = await capture();
    await scroll(0);
    const followed = await load('log-followed-measured');
    await waitLog(followed); await waitDrained(); await waitBottom();
    assert.equal(await acknowledge(capturedFollowing), true); await clean();
    console.log('PASS real automatic following preserves captured save');
  }

  for (const intent of values['remaining-scroll-cases'] ? ['pointer'] : ['wheel', 'keyboard', 'pointer']) {
    await ensureFollowing();
    const capturedIntent = await capture();
    if (intent === 'wheel') {
      await region.hover(); await page.mouse.wheel(0, -350);
    } else if (intent === 'keyboard') {
      await region.focus(); await page.keyboard.press('PageUp');
    } else {
      const geometry = await region.evaluate(element => ({
        rect: element.getBoundingClientRect().toJSON(), clientHeight: element.clientHeight,
        thumb: element.clientHeight ** 2 / element.scrollHeight,
        scrollbar: element.offsetWidth - element.clientWidth,
      }));
      if (geometry.scrollbar > 0) {
        const x = geometry.rect.right - geometry.scrollbar / 2;
        const y = geometry.rect.bottom - geometry.thumb / 2;
        await page.mouse.move(x, y); await page.mouse.down();
        await page.mouse.move(x, geometry.rect.top + geometry.thumb / 2 + 5, { steps: 10 });
        await page.mouse.up();
      } else {
        // macOS headless Chrome uses an overlay scrollbar with no track in
        // layout. Reproduce the component's pointer-held viewport transition
        // with a genuine browser pointer and a real scrolling DOM element.
        await page.mouse.move(geometry.rect.right - 20, geometry.rect.top + 30);
        await page.mouse.down();
        try {
          await region.evaluate(element => element.scrollTo({ top: 0, behavior: 'instant' }));
        } finally { await page.mouse.up(); }
      }
    }
    await page.waitForFunction(() => window.stingrayLogQualification.snapshot().following === false);
    assert.equal(await acknowledge(capturedIntent), false);
    assert.equal((await snapshot()).changes.dirty, true);
    console.log(`PASS real ${intent} scrolling persists following intent and protects unsaved presentation edit`);
  }

  await ensureFollowing();
  for (const intent of ['wheel', 'keyboard']) {
    await scroll(0);
    const capturedBoundary = await capture();
    if (intent === 'wheel') { await region.hover(); await page.mouse.wheel(0, -350); }
    else { await region.focus(); await page.keyboard.press('Home'); }
    await page.waitForTimeout(300);
    await scroll(await target());
    assert.equal(await acknowledge(capturedBoundary), true); await clean();
  }
  console.log('PASS actual boundary gestures expire before later smooth scrolling');

  const capturedEdit = await capture();
  const edited = await load('log-draft-edited-measured');
  await waitLog(edited); await waitDrained();
  await page.getByRole('textbox', { name: 'Analysis segment size' }).fill('24');
  await scroll(0); await scroll(await target());
  assert.equal((await snapshot()).workspace.fields['LogPanelRegression:segmentSize'], '24');
  assert.equal(await acknowledge(capturedEdit), false);
  assert.equal((await snapshot()).changes.dirty, true);
  console.log('PASS actual analysis draft remains unsaved while console scrolls');

  await page.evaluate(() => window.stingrayLogQualification.unmount());
  await page.waitForFunction(async () => (await (await fetch('/api/logs/status')).json()).data.active_connections === 0);
  console.log('PASS actual log stream closes on unmount');
} finally {
  await page?.close();
  await browser?.close();
  await server?.close();
  if (backend && exited) {
    backend.stdin.end();
    const [code] = await exited;
    if (code !== 0) console.error(`Actual backend exited with ${code}`);
  }
  await rm(scratch, { recursive: true, force: true });
}
