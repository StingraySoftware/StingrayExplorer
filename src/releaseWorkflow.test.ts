import { execFileSync } from 'node:child_process';
import { readFileSync } from 'node:fs';
import { pathToFileURL } from 'node:url';
import { resolve } from 'node:path';
import { describe, expect, it } from 'vitest';

const moduleUrl = pathToFileURL(resolve('scripts/release_tag.mjs')).href;

function release(tag: string, version: string) {
  const output = execFileSync(process.execPath, ['--input-type=module', '-e', `
    import { releaseFromTag } from ${JSON.stringify(moduleUrl)};
    try { console.log(JSON.stringify({ value: releaseFromTag(${JSON.stringify(tag)}, ${JSON.stringify(version)}) })); }
    catch (error) { console.log(JSON.stringify({ error: error.message })); }
  `], { encoding: 'utf8' });
  return JSON.parse(output) as { value?: { version: string; prerelease: boolean; archivePrefix: string }; error?: string };
}

/** The lines of one top-level job, up to the next job or the end of the file. */
function job(workflow: string, name: string) {
  const start = workflow.indexOf(`\n  ${name}:\n`);
  expect(start).toBeGreaterThan(-1);
  const rest = workflow.slice(start + 1);
  const next = rest.slice(1).search(/\n {2}[a-z_-]+:\n/);
  return next === -1 ? rest : rest.slice(0, next + 1);
}

describe('release tags', () => {
  it('accepts v followed by the exact package.json version', () => {
    expect(release('v2.0.0', '2.0.0').value).toEqual({
      version: '2.0.0', prerelease: false, archivePrefix: 'stingray-explorer-2.0.0',
    });
    expect(release('v2.1.0-alpha.1', '2.1.0-alpha.1').value).toMatchObject({ prerelease: true });
  });

  it('refuses a tag that disagrees with package.json or is not a semantic version', () => {
    expect(release('v2.0.1', '2.0.0').error).toMatch(/does not match the package.json version 2.0.0/);
    expect(release('2.0.0', '2.0.0').error).toMatch(/start with "v"/);
    expect(release('v2.0', '2.0').error).toMatch(/not v followed by a semantic version/);
    expect(release('v02.0.0', '02.0.0').error).toMatch(/not v followed by a semantic version/);
    expect(release('v2.0.0+build.1', '2.0.0+build.1').error).toMatch(/not v followed by a semantic version/);
  });

  it('matches the declared release, lockfile, archived ZIP name and numeric macOS metadata', () => {
    const manifest = JSON.parse(readFileSync('package.json', 'utf8'));
    const lock = JSON.parse(readFileSync('package-lock.json', 'utf8'));
    const notes = readFileSync('docs/source/macos_release_notes.rst', 'utf8');
    const version = manifest.version;
    const parsed = release(`v${version}`, version).value;
    expect(parsed).toMatchObject({ version, prerelease: version.includes('-') });
    expect(lock.version).toBe(version);
    expect(lock.packages[''].version).toBe(version);
    expect(notes).toContain(`${parsed?.archivePrefix}-mac-arm64.zip`);
    expect(manifest.build.mac.bundleShortVersion).toBe(version.split('-')[0]);
    expect(manifest.build.mac.bundleVersion).toMatch(/^\d+\.\d+\.\d+$/);
    expect(manifest.build.mac.extendInfo.StingrayExplorerVersion).toBe(version);
  });
});

describe('tag-triggered release workflow', () => {
  const workflow = readFileSync('.github/workflows/release.yml', 'utf8');
  const beta = readFileSync('.github/workflows/packaged-beta.yml', 'utf8');

  it('runs only for version tags and checks the tag before building', () => {
    expect(workflow).toMatch(/on:\n {2}push:\n {4}tags:\n {6}- 'v\*'\n/);
    expect(workflow).not.toMatch(/branches:|pull_request|workflow_dispatch/);
    const version = job(workflow, 'version');
    expect(version).toContain('node scripts/release_tag.mjs "$GITHUB_REF_NAME"');
    expect(version).toContain('git merge-base --is-ancestor "$GITHUB_SHA" origin/main');
    expect(job(workflow, 'build')).toContain('needs: version');
  });

  it('builds with the same qualified packaged-beta pipeline', () => {
    expect(job(workflow, 'build')).toContain('uses: ./.github/workflows/packaged-beta.yml');
    expect(beta).toMatch(/\n {2}workflow_call:\n {4}inputs:\n {6}include_linux:/);
    expect(beta).toContain('retention_days:');
    expect(beta).toContain('scripts/qualify_release.py candidate');
    expect(beta).toContain('scripts/qualify_release.py frozen');
  });

  it('grants write access only to the job that drafts the release', () => {
    expect(workflow).toMatch(/\npermissions:\n {2}contents: read\n/);
    expect(workflow.match(/contents: write/g)).toHaveLength(1);
    const publish = job(workflow, 'publish');
    expect(publish).toContain('contents: write');
    expect(publish).toContain('environment: release');
    expect(publish).toContain('needs: [version, build]');
  });

  it('creates a draft with checksums and never publishes or replaces a published release', () => {
    const publish = job(workflow, 'publish');
    expect(publish).toContain('sha256sum');
    expect(publish).toContain('SHA256SUMS.txt');
    expect(publish).toContain('--draft');
    expect(publish).toContain('--verify-tag');
    expect(publish).toContain('is already published');
    expect(publish).not.toMatch(/--draft=false|--latest|gh release edit/);
  });

  it('checks draft provenance before replacing any archives and writes checksums last', () => {
    const publish = job(workflow, 'publish');
    const notes = publish.indexOf('cat > notes.md');
    const guard = publish.indexOf('cmp -s notes.md');
    const upload = publish.indexOf('gh release upload');
    expect(notes).toBeGreaterThan(0);
    expect(guard).toBeGreaterThan(notes);
    expect(upload).toBeGreaterThan(guard);
    expect(publish.indexOf('gh release upload "$TAG" SHA256SUMS.txt')).toBeGreaterThan(upload);
  });

  it('asks for a signed build and describes the signature it actually got', () => {
    const build = job(workflow, 'build');
    expect(build).toContain('sign: true');
    expect(build).toContain('secrets: inherit');
    const publish = job(workflow, 'publish');
    expect(publish).toContain('SIGNED: ${{ needs.build.outputs.signed }}');
    expect(publish).toContain('signed with a Developer ID and notarized by Apple');
    expect(publish).toContain('ad-hoc signed and not notarized');
  });

  it('signs only on request, only on macOS, and gives the secrets to the signing step alone', () => {
    expect(beta).toMatch(/\n {6}sign:\n {8}description:[^\n]*\n {8}type: boolean\n {8}default: false\n/);
    expect(beta).toContain('value: ${{ jobs.native-beta.outputs.signed }}');
    const signStep = beta.slice(beta.indexOf('- name: Sign, notarize and staple'), beta.indexOf('- name: Report an unsigned build'));
    expect(signStep).toContain("if: inputs.sign && matrix.platform == 'mac' && env.SIGNING_CONFIGURED == 'true'");
    expect(signStep).toContain('bash scripts/ci_sign_macos.sh');
    const secretValues = [...beta.matchAll(/: \$\{\{ secrets\.([A-Z0-9_]+) \}\}/g)].map((match) => match[1]);
    expect(secretValues.sort()).toEqual([
      'APPLE_API_ISSUER_ID', 'APPLE_API_KEY_ID', 'APPLE_API_KEY_P8', 'APPLE_TEAM_ID',
      'MACOS_CERTIFICATE_P12', 'MACOS_CERTIFICATE_PASSWORD',
    ]);
    for (const name of secretValues) expect(signStep).toContain(`${name}: \${{ secrets.${name} }}`);
    // The frozen checks run on the qualified candidate before signing.
    expect(beta.indexOf('scripts/qualify_release.py frozen')).toBeLessThan(beta.indexOf('scripts/ci_sign_macos.sh'));
  });

  it('keeps signing credentials in a temporary keychain that is always removed', () => {
    const script = readFileSync('scripts/ci_sign_macos.sh', 'utf8');
    expect(script).toContain('trap cleanup EXIT');
    const cleanup = script.slice(script.indexOf('cleanup() {'), script.indexOf('\n}\n', script.indexOf('cleanup() {')));
    expect(cleanup).toContain('security delete-keychain "$keychain"');
    expect(cleanup).toContain('rm -rf "$work/keychain"');
    expect(script).toContain('umask 077');
    expect(script).toContain('--keychain "$keychain"');
    expect(script).not.toMatch(/set -x|echo "\$MACOS|echo "\$APPLE/);
    for (const step of ['plan', 'sign', 'notarize-submit', 'staple', 'verify-signature']) {
      expect(script).toContain(`"\${signing[@]}" ${step} `);
    }
    expect(script).toContain('xcrun stapler validate');
    expect(script).toContain('spctl --assess');
  });

  it('pins every action to a full commit', () => {
    for (const text of [workflow, beta]) {
      for (const [, reference] of text.matchAll(/uses: ([^\s#]+)/g)) {
        if (reference.startsWith('./')) continue;
        expect(reference).toMatch(/@[0-9a-f]{40}$/);
      }
    }
  });
});
