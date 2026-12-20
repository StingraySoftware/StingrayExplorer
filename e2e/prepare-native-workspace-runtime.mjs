/**
 * Prepare a private real Electron test app from the project's actual main/preload modules.
 * Linux reproduction (with real locked Electron and Python dependencies installed):
 *   node e2e/prepare-native-workspace-runtime.mjs SOURCE UNUSED_SCRATCH PIXI_RUNTIME
 *   XDG_RUNTIME_DIR=SCRATCH/runtime-deny xvfb-run -a dbus-run-session -- \
 *     SOURCE/node_modules/electron/dist/electron --ozone-platform=x11 SCRATCH deny
 * Repeat in the isolated runtime-allow and runtime-manager directories with
 * mode allow and manager, respectively. Run mode manager-ready-exit with its
 * private runtime directory for the readiness-notification lifecycle check.
 * Manager needs an unused loopback port 8765 for the hostile-listener admission check. Remove this private
 * scratch after every process has exited. No physical display or global
 * user clipboard is used by this test.
 */
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { mkdir, readFile, readdir, writeFile, copyFile, symlink } from 'node:fs/promises';
import { createRequire } from 'node:module';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const [, , sourceArgument, scratchArgument, runtimeArgument] = process.argv;
assert.ok(sourceArgument && scratchArgument && runtimeArgument, 'Usage: node prepare-native-workspace-runtime.mjs SOURCE UNUSED_SCRATCH PIXI_RUNTIME');
const source = resolve(sourceArgument);
const scratch = resolve(scratchArgument);
const runtime = resolve(runtimeArgument);
const requireProject = createRequire(join(source, 'package.json'));
const ts = requireProject('typescript');
const observation = join(source, 'files/data/xte_gx_test.evt.gz');
const digest = createHash('sha256').update(await readFile(observation)).digest('hex');
assert.equal(digest, '34fe9cbfe71bf89b5bec24e93adc113557c3a09349e90f51476beb8a24bfbf6d');
const { version } = JSON.parse(await readFile(join(source, 'package.json'), 'utf8'));
await mkdir(scratch);
const compiled = join(scratch, 'compiled');
await mkdir(compiled);
for (const mode of ['deny', 'allow', 'manager', 'protocol', 'manager-races', 'manager-ready-exit', 'watchdog']) {
  await mkdir(join(scratch, `profile-${mode}`), { mode: 0o700 });
  await mkdir(join(scratch, `crashes-${mode}`), { mode: 0o700 });
  await mkdir(join(scratch, `runtime-${mode}`), { mode: 0o700 });
}
for (const name of await readdir(join(source, 'electron'))) {
  if (!name.endsWith('.ts') || name.endsWith('.d.ts')) continue;
  const input = await readFile(join(source, 'electron', name), 'utf8');
  const output = ts.transpileModule(input, {
    fileName: name,
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, esModuleInterop: true },
    reportDiagnostics: true,
  });
  assert.ok(!output.diagnostics?.some(issue => issue.category === ts.DiagnosticCategory.Error), `Could not transpile ${name}`);
  await writeFile(join(compiled, name.replace(/\.ts$/, '.js')), output.outputText);
}
await copyFile(join(dirname(fileURLToPath(import.meta.url)), 'native-workspace-runtime.cjs'), join(scratch, 'native-workspace-runtime.cjs'));
await writeFile(join(scratch, 'package.json'), JSON.stringify({ name: 'stingray-workspace-runtime-verification', version, main: 'native-workspace-runtime.cjs' }));
await writeFile(join(scratch, 'main.html'), `<!doctype html><meta charset="utf-8"><title>M82 RXTE PCA</title><p>Observation digest ${digest}</p><iframe id="child" src="child.html"></iframe>`);
await writeFile(join(scratch, 'child.html'), '<!doctype html><meta charset="utf-8"><title>RXTE mission metadata</title><p>M82 PCA</p>');
await writeFile(join(scratch, 'other.html'), '<!doctype html><meta charset="utf-8"><title>M82 GTI</title><p>Measured common GTI</p>');
await symlink(observation, join(scratch, 'observation.evt.gz'));
await symlink(join(source, 'python-backend'), join(scratch, 'python-backend'));
await symlink(runtime, join(scratch, '.pixi'));
