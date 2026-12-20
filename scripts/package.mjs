/** Build a native beta with its own frozen scientific runtime before Electron. */
import { spawnSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { existsSync, readFileSync, realpathSync } from 'node:fs';
import { dirname, join, relative, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const root = resolve(dirname(fileURLToPath(import.meta.url)), '..');

export function nativeTarget(requested = process.platform, architecture = process.arch, host = process.platform, hostArchitecture = process.arch) {
  const names = { darwin: 'mac', linux: 'linux', win32: 'win' };
  const nativeName = names[host];
  const target = requested === 'all' ? nativeName : names[requested] ?? requested;
  if (!nativeName || target !== nativeName) throw new Error('Scientific binaries must be packaged on their native platform. Build each platform separately.');
  if (architecture !== hostArchitecture) throw new Error('Scientific binaries must match the native build architecture. Cross-architecture packaging is not supported.');
  if (!['arm64', 'x64'].includes(architecture)) throw new Error('Unsupported native architecture.');
  return { target, architecture };
}

export function validateBackendReceipt(receipt, host = process.platform, architecture = process.arch) {
  const architectures = { arm64: 'arm64', ARM64: 'arm64', aarch64: 'arm64', x86_64: 'x64', AMD64: 'x64' };
  if (receipt.platform !== host || architectures[receipt.architecture] !== architecture) {
    throw new Error('The frozen Python architecture/platform does not match Electron. Use a matching native Pixi runtime.');
  }
}

function run(command, arguments_, options = {}) {
  const result = spawnSync(command, arguments_, { cwd: root, stdio: 'inherit', ...options });
  if (result.error) throw result.error;
  if (result.status !== 0) throw new Error(`${command} failed with exit ${result.status ?? result.signal}`);
}

export function npmRunCommand() {
  // Windows cannot spawn a batch file as an executable. Use the same
  // Node runtime as the packager for the bundled npm entry point.
  if (process.platform !== 'win32') return ['npm', ['run']];
  const cli = join(dirname(process.execPath), 'node_modules', 'npm', 'bin', 'npm-cli.js');
  if (existsSync(cli)) return [process.execPath, [cli, 'run']];
  // Standalone Node installations may only have a PATH-provided shim.
  // The caller supplies a fixed script name, never packaging arguments.
  return ['cmd.exe', ['/d', '/s', '/c', 'npm.cmd', 'run']];
}

export function main(arguments_ = process.argv.slice(2)) {
  const [mode = process.platform, ...flags] = arguments_;
  const backendOnly = mode === 'backend';
  const architectureFlag = flags.find((flag) => flag.startsWith('--arch='));
  const architecture = architectureFlag?.slice('--arch='.length) ?? process.arch;
  const accepted = new Set(['--dir', '--force', '--unsigned', architectureFlag].filter(Boolean));
  if (flags.some((flag) => !accepted.has(flag))) throw new Error('Supported options: --dir, --force, --unsigned (Windows only), --arch=arm64|x64.');
  nativeTarget(process.platform, architecture);
  const target = backendOnly ? null : nativeTarget(mode, architecture);
  if (flags.includes('--unsigned') && target?.target !== 'win') throw new Error('--unsigned is supported only for Windows packaging.');
  if (mode === 'all') {
    const formats = flags.includes('--dir') ? 'the unpacked application' : 'all configured formats';
    console.log(`Building ${formats} for native ${target.target}/${target.architecture}. Use a separate native host for each platform.`);
  }
  const nativeWindowsArm64 = process.platform === 'win32' && architecture === 'arm64';
  const runtimeWorkspace = nativeWindowsArm64 ? join(root, 'platforms', 'windows-arm64') : root;
  const runtimePrefix = join(runtimeWorkspace, '.pixi', 'envs', 'default');
  const python = join(runtimePrefix, process.platform === 'win32' ? 'python.exe' : 'bin/python');
  const backendArguments = [join(root, 'scripts/build_backend.py'), ...(flags.includes('--force') ? ['--force'] : [])];
  let nativeSetupReceipt;
  if (nativeWindowsArm64) {
    const nativeCache = join(runtimeWorkspace, '.pixi', 'native-build');
    nativeSetupReceipt = join(nativeCache, 'runtime-receipt.json');
    if (!existsSync(python) || !existsSync(nativeSetupReceipt)) {
      throw new Error('The verified native Windows ARM64 runtime is missing. Run the dedicated native Pixi and source-wheel setup first.');
    }
    const nodePath = realpathSync(process.execPath);
    const nodeRelative = relative(realpathSync(runtimePrefix), nodePath);
    const setup = JSON.parse(readFileSync(nativeSetupReceipt, 'utf8'));
    const nodeImage = setup.native_images?.find(image => image.path.toLowerCase() === 'node.exe');
    if (nodeRelative.toLowerCase() !== 'node.exe' || !nodeImage
      || setup.node?.platform !== process.platform || setup.node?.arch !== process.arch
      || setup.node?.version !== process.version
      || nodeImage.sha256 !== createHash('sha256').update(readFileSync(nodePath)).digest('hex')) {
      throw new Error('Run Windows ARM64 packaging using the exact Node.js executable bound to the verified native setup receipt.');
    }
    backendArguments.push('--tools-directory', join(nativeCache, 'freeze-tools'));
  } else if (!existsSync(python)) {
    throw new Error('The locked scientific runtime is missing. Run pixi install before building.');
  }
  run(python, backendArguments);
  const receipt = JSON.parse(readFileSync(join(root, 'python-backend/dist/stingray-backend/build-receipt.json'), 'utf8'));
  validateBackendReceipt(receipt);
  if (nativeWindowsArm64 && receipt.windows_arm64_runtime_sha256 !== createHash('sha256').update(readFileSync(nativeSetupReceipt)).digest('hex')) {
    throw new Error('The frozen native Windows ARM64 backend is not bound to the verified setup receipt.');
  }
  if (backendOnly) return;
  const [npm, prefix] = npmRunCommand();
  run(npm, [...prefix, 'build']);
  // Every build carries the Electron, Chromium, Python, native-library and
  // renderer notices, staged from the same runtime that was frozen.
  run(python, [join(root, 'scripts/stage_notices.py'), '--output', join(root, 'build', 'notices'),
    ...(nativeWindowsArm64 ? ['--runtime-prefix', runtimePrefix] : []),
  ]);
  const builder = join(root, 'node_modules', 'electron-builder', 'cli.js');
  run(process.execPath, [builder, `--${target.target}`, `--${target.architecture}`,
    ...(flags.includes('--dir') ? ['--dir'] : []), '--publish', 'never',
    ...(target.target === 'mac' ? ['-c.mac.identity=-'] : []),
    ...(target.target === 'win' && flags.includes('--unsigned')
      ? ['-c.win.signExecutable=false', '-c.win.forceCodeSigning=false'] : []),
  ], { env: { ...process.env, CSC_IDENTITY_AUTO_DISCOVERY: 'false' } });
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) main();
