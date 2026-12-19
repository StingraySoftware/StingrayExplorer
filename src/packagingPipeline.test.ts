import { execFileSync } from 'node:child_process';
import { readFileSync } from 'node:fs';
import { pathToFileURL } from 'node:url';
import { resolve } from 'node:path';
import { describe, expect, it } from 'vitest';

const moduleUrl = pathToFileURL(resolve('scripts/package.mjs')).href;

function targetProbe(expression: string) {
  return execFileSync(process.execPath, ['--input-type=module', '-e', `
    import { nativeTarget, validateBackendReceipt } from ${JSON.stringify(moduleUrl)};
    try { console.log(JSON.stringify({ value: ${expression} })); }
    catch (error) { console.log(JSON.stringify({ error: error.message })); }
  `], { encoding: 'utf8' });
}

describe('native packaged beta pipeline', () => {
  it('validates the complete configuration against the installed builder schema', () => {
    const output = execFileSync(process.execPath, ['-e', `
      const { validateConfiguration } = require('app-builder-lib/out/util/config/config');
      validateConfiguration(require('./package.json').build, { isEnabled: false })
        .then(() => console.log('valid')).catch((error) => { console.error(error.message); process.exitCode = 1; });
    `], { encoding: 'utf8' });
    expect(output.trim()).toBe('valid');
  });

  it('ships only documented samples and cannot copy ignored or newly added user observations', () => {
    const output = execFileSync(process.execPath, ['-e', `
      const { Minimatch } = require('minimatch');
      const resource = require('./package.json').build.extraResources.find(item => item.from === 'files/');
      const matches = name => resource.filter.some(pattern => new Minimatch(pattern).match(name));
      console.log(JSON.stringify(['data/nomission.evt', 'loaded-data/private.evt', 'data/private.evt', 'data/.env', '.env'].map(matches)));
    `], { encoding: 'utf8' });
    expect(JSON.parse(output)).toEqual([true, false, false, false, false]);
  });

  it('keeps scientific binaries on their actual native platform and architecture', () => {
    expect(JSON.parse(targetProbe("nativeTarget('mac', 'arm64', 'darwin', 'arm64')"))).toEqual({ value: { target: 'mac', architecture: 'arm64' } });
    expect(JSON.parse(targetProbe("nativeTarget('linux', 'x64', 'linux', 'x64')"))).toEqual({ value: { target: 'linux', architecture: 'x64' } });
    expect(JSON.parse(targetProbe("nativeTarget('win', 'x64', 'win32', 'x64')"))).toEqual({ value: { target: 'win', architecture: 'x64' } });
    expect(JSON.parse(targetProbe("nativeTarget('linux', 'arm64', 'darwin', 'arm64')")).error).toMatch(/native platform/);
    expect(JSON.parse(targetProbe("nativeTarget('mac', 'x64', 'darwin', 'arm64')")).error).toMatch(/native build architecture/);
  });

  it('refuses a Rosetta or foreign Python bundle in a native Electron package', () => {
    expect(JSON.parse(targetProbe("validateBackendReceipt({platform:'darwin',architecture:'x86_64'},'darwin','arm64')")).error).toMatch(/does not match Electron/);
    expect(JSON.parse(targetProbe("validateBackendReceipt({platform:'linux',architecture:'arm64'},'darwin','arm64')")).error).toMatch(/does not match Electron/);
    expect(JSON.parse(targetProbe("validateBackendReceipt({platform:'darwin',architecture:'arm64'},'darwin','arm64')"))).toEqual({});
  });

  it('builds the backend through every packaging command and includes its onedir contents', () => {
    const package_ = JSON.parse(readFileSync('package.json', 'utf8'));
    for (const command of ['package', 'package:mac', 'package:win', 'package:linux', 'package:all']) {
      expect(package_.scripts[command]).toContain('node scripts/package.mjs');
    }
    expect(package_.build.extraResources).toContainEqual({
      from: 'python-backend/dist/stingray-backend/', to: 'python-backend', filter: ['**/*'],
    });
    expect(package_.build.files).toContain('!node_modules/**/*');
  });

  it('stages third-party notices into every build', () => {
    const package_ = JSON.parse(readFileSync('package.json', 'utf8'));
    expect(package_.build.extraResources).toContainEqual({ from: 'build/notices/', to: 'licenses', filter: ['**/*'] });
    const script = readFileSync('scripts/package.mjs', 'utf8');
    const staging = script.indexOf('stage_notices.py');
    const launcher = script.indexOf('const [npm, prefix] = npmRunCommand()');
    const build = script.indexOf("run(npm, [...prefix, 'build'])");
    expect(launcher).toBeGreaterThan(-1);
    expect(build).toBeGreaterThan(launcher);
    expect(staging).toBeGreaterThan(build);
    expect(staging).toBeLessThan(script.indexOf('electron-builder'));
  });
});
