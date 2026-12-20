/** Verify the native renderer-build launcher without invoking packaging or publishing. */
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { nativeTarget, npmRunCommand } from './package.mjs';

const root = fileURLToPath(new URL('../', import.meta.url));
const pkg = JSON.parse(readFileSync(new URL('../package.json', import.meta.url), 'utf8'));
// Electron uses desktopName (without the suffix) for its Linux window class.
// The builder must associate that same class with the installed desktop file.
assert.equal(pkg.desktopName, `${pkg.name}.desktop`);
assert.equal(pkg.build.linux.syncDesktopName, true);
// The legacy AppImage desktop-entry default explicitly disables Chromium sandboxing.
assert.deepEqual(pkg.build.appImage.executableArgs, []);
for (const platform of ['mac', 'linux']) {
  assert.ok(pkg.build[platform].fileAssociations.some(({ ext, name, role, mimeType }) =>
    ext === 'srproj' && name === 'Stingray project' && role === 'Editor' &&
    mimeType === 'application/x-stingray-project'));
}
// Windows registers the same ProgID through the NSIS hook. The electron-builder
// global macro would overwrite existing defaults and leave dangling extensions.
assert.equal(pkg.build.fileAssociations, undefined);
assert.equal(pkg.build.win.fileAssociations, undefined);
assert.equal(pkg.build.nsis.include, 'resources/installer.nsh');
const nativeAssociation = readFileSync(new URL('../' + pkg.build.nsis.include, import.meta.url), 'utf8');
assert.match(nativeAssociation, /!define SRPROJECT_CLASS "Stingray project"/);
assert.match(nativeAssociation, /!macro registerFileAssociations/);
assert.match(nativeAssociation, /!macro unregisterFileAssociations/);
assert.match(nativeAssociation, /AssocQueryStringW/);
// The legacy all-formats command must reach the native target instead of
// being rejected as an unsupported operating system.
assert.equal(pkg.scripts['package:all'], 'node scripts/package.mjs all');
for (const [platform, architecture, expected] of [
  ['darwin', 'arm64', 'mac'], ['darwin', 'x64', 'mac'],
  ['linux', 'arm64', 'linux'], ['linux', 'x64', 'linux'],
  ['win32', 'arm64', 'win'], ['win32', 'x64', 'win'],
]) {
  assert.deepEqual(nativeTarget('all', architecture, platform, architecture), { target: expected, architecture });
}
assert.throws(() => nativeTarget('all', 'x64', 'linux', 'arm64'), /native build architecture/);
assert.throws(() => nativeTarget('win', 'arm64', 'linux', 'arm64'), /native platform/);
assert.throws(() => nativeTarget('all', 'x64', 'freebsd', 'x64'), /native platform/);
const [command, prefix] = npmRunCommand();
const available = execFileSync(command, [
  ...prefix, '--json', '--offline', '--no-update-notifier', '--logs-max=0',
], { cwd: root, encoding: 'utf8' });
assert.ok(pkg.scripts.build);
assert.deepEqual(JSON.parse(available), pkg.scripts);
console.log(process.platform, process.arch, process.version, 'Renderer script found:', pkg.scripts.build);
