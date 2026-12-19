/** Verify the native renderer-build launcher without invoking packaging or publishing. */
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { npmRunCommand } from './package.mjs';

const root = fileURLToPath(new URL('../', import.meta.url));
const pkg = JSON.parse(readFileSync(new URL('../package.json', import.meta.url), 'utf8'));
const [command, prefix] = npmRunCommand();
const available = execFileSync(command, [
  ...prefix, '--json', '--offline', '--no-update-notifier', '--logs-max=0',
], { cwd: root, encoding: 'utf8' });
assert.ok(pkg.scripts.build);
assert.deepEqual(JSON.parse(available), pkg.scripts);
console.log(process.platform, process.arch, process.version, 'Renderer script found:', pkg.scripts.build);
