/**
 * Prepare the actual Windows native PythonManager overlap/console test.
 * Run with the checkout's locked Node on Windows, using an immutable previously
 * verified AMD64 Windows unpacked application and a new private output folder.
 * Usage: node e2e/prepare-packaged-win32-manager.mjs PACKAGE_ROOT OUTPUT APP_SHA BACKEND_SHA ASAR_SHA
 * Then launch the generated OUTPUT/observe.py with the real guest's pythonw.exe
 * from its active interactive desktop (not a service session). The observer
 * runs the private packaged harness and writes observer-evidence.json and
 * manager-evidence.json; both must report success. No installation or policy
 * changes are required. Preserve evidence and remove private OUTPUT afterward.
 */
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { createReadStream } from 'node:fs';
import { copyFile, mkdir, writeFile } from 'node:fs/promises';
import { dirname, isAbsolute, join, relative, resolve, sep } from 'node:path';
import { fileURLToPath } from 'node:url';
import { execFileSync, spawnSync } from 'node:child_process';

const [, , packageRoot, outputArg, appSha, backendSha, asarSha] = process.argv;
assert.equal(process.platform, 'win32');
assert.ok(packageRoot && outputArg && [appSha, backendSha, asarSha].every(value => /^[a-f0-9]{64}$/.test(value ?? '')));
const source = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const original = resolve(packageRoot);
const output = resolve(outputArg);
const copy = join(output, 'package');
function contains(root, child) {
  const distance = relative(root, child);
  return distance === '' || (!distance.startsWith(`..${sep}`) && distance !== '..' && !isAbsolute(distance));
}
assert.ok(!contains(original, output) && !contains(output, original) && !contains(source, output),
  'Use a new private output outside the checkout and original package.');
const appRelative = 'Stingray Explorer.exe';
const backendRelative = join('resources', 'python-backend', 'stingray-backend.exe');
const asarRelative = join('resources', 'app.asar');
async function digest(path) {
  const hash = createHash('sha256');
  for await (const chunk of createReadStream(path)) hash.update(chunk);
  return hash.digest('hex');
}
async function verifyOriginal() {
  assert.deepEqual(await Promise.all([appRelative,backendRelative,asarRelative].map(file => digest(join(original,file)))), [appSha,backendSha,asarSha]);
}
await verifyOriginal();
const observation = join(output, 'observation.evt.gz');
const observationSource = join(source,'files','data','xte_gx_test.evt.gz');
const observationSha = '34fe9cbfe71bf89b5bec24e93adc113557c3a09349e90f51476beb8a24bfbf6d';
assert.equal(await digest(observationSource),observationSha);
await mkdir(output);
// The real app/backend executables and runtime are copied to a new test-only
// package. Exclude the production renderer archive before copying; leave the
// original app intact. The small test application imports only actual compiled
// production manager code and performs no substitutions for its dependencies.
const staged = spawnSync('robocopy',[original,copy,'/E','/XF','app.asar','/XD','app.asar.unpacked',
  '/COPY:DAT','/R:1','/W:1','/NFL','/NDL','/NJH','/NJS','/NP'],{stdio:'inherit',windowsHide:true});
assert.ok(!staged.error && staged.status !== null && staged.status >= 0 && staged.status <= 7, 'Native private package copy failed');
assert.deepEqual(await Promise.all([appRelative,backendRelative].map(file=>digest(join(copy,file)))),[appSha,backendSha]);
const app = join(copy,'resources','app');
const compiled = join(app,'compiled');
await mkdir(app);
await mkdir(compiled);
const managerSource = join(source,'electron','pythonManager.ts');
const grantSource = join(source,'electron','fileGrantResponse.ts');
execFileSync(process.execPath,[join(source,'node_modules','typescript','bin','tsc'),
  '--ignoreConfig','--target','es2022','--module','commonjs','--moduleResolution','node',
  '--ignoreDeprecations','6.0','--esModuleInterop','--skipLibCheck','--outDir',compiled,
  managerSource,grantSource],{cwd:source,stdio:'inherit',windowsHide:true});
await copyFile(join(source,'e2e','packaged-native-win32-manager.cjs'),join(app,'manager.cjs'));
await copyFile(join(source,'e2e','native-win32-manager-observer.py'),join(output,'observe.py'));
await copyFile(observationSource,observation);
assert.equal(await digest(observation),observationSha);
await writeFile(join(app,'package.json'),JSON.stringify({name:'stingray-native-manager-test',productName:'Stingray native manager test',version:'0.1.0',main:'manager.cjs',type:'commonjs'},null,2));
await writeFile(join(output,'control.json'),JSON.stringify({observation,backendSha256:backendSha}));
await verifyOriginal();
await writeFile(join(output,'stage-evidence.json'),JSON.stringify({originalPackage:original,appSha256:appSha,backendSha256:backendSha,asarSha256:asarSha,
  observationSha256:observationSha,managerSourceSha256:await digest(managerSource),fileGrantSourceSha256:await digest(grantSource),
  compiledProductionManagerSha256:await digest(join(compiled,'pythonManager.js')),compiledFileGrantSha256:await digest(join(compiled,'fileGrantResponse.js'))},null,2));
console.log(`Prepared private actual Windows runtime at ${output}. Launch observe.py with pythonw.exe in the active interactive desktop.`);
