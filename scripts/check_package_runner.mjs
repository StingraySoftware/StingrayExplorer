/** Verify the native renderer-build launcher without invoking packaging or publishing. */
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { npmRunCommand } from './package.mjs';

const root = fileURLToPath(new URL('../', import.meta.url));
const pkg = JSON.parse(readFileSync(new URL('../package.json', import.meta.url), 'utf8'));
// Electron uses desktopName (without the suffix) for its Linux window class.
// The builder must associate that same class with the installed desktop file.
assert.equal(pkg.desktopName, `${pkg.name}.desktop`);
assert.equal(pkg.build.linux.syncDesktopName, true);
assert.ok(pkg.build.fileAssociations.some(({ ext, mimeType }) =>
  ext === 'srproj' && mimeType === 'application/x-stingray-project'));
const [command, prefix] = npmRunCommand();
const available = execFileSync(command, [
  ...prefix, '--json', '--offline', '--no-update-notifier', '--logs-max=0',
], { cwd: root, encoding: 'utf8' });
assert.ok(pkg.scripts.build);
assert.deepEqual(JSON.parse(available), pkg.scripts);
console.log(process.platform, process.arch, process.version, 'Renderer script found:', pkg.scripts.build);
