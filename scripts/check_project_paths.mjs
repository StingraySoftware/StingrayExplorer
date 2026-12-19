/** Probe native path and Web Storage behavior with a measured platform exchange. */
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { constants, copyFileSync, mkdtempSync, readFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { basename, join, relative, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { projectArgument, projectFileHint } from '../electron/projectFile.ts';
import { clearRecentProjects, recentProjects, rememberProject } from '../src/api/recentProjects.ts';

const digest = file => createHash('sha256').update(readFileSync(file)).digest('hex');
const source = resolve(process.argv[2]);
assert.ok(source.endsWith('.srproj'));
const identity = JSON.parse(readFileSync(source + '.json', 'utf8'));
assert.equal(identity.observation_sha256, '34fe9cbfe71bf89b5bec24e93adc113557c3a09349e90f51476beb8a24bfbf6d');
assert.equal(digest(source), identity.sha256);
const paths = root => Array.from({ length: 12 }, (_, i) => join(root, 'RXTE M82 ' + (i + 1) + '.SRPROJ'));

if (process.argv.length === 3) {
  const root = mkdtempSync(join(tmpdir(), 'stingray-history-'));
  try {
    for (const file of paths(root)) copyFileSync(source, file, constants.COPYFILE_EXCL);
    for (const action of ['populate', 'restore', 'cleared']) {
      execFileSync(process.execPath, [
        '--experimental-webstorage', '--localstorage-file=' + join(root, 'history.sqlite'),
        fileURLToPath(import.meta.url), source, root, action,
      ], { stdio: 'inherit' });
    }
    for (const file of paths(root)) assert.equal(digest(file), identity.sha256);
    assert.equal(digest(source), identity.sha256);
    console.log(process.platform, process.arch, process.version, 'Verified path hints, history and 12 intact copies');
  } finally {
    rmSync(root, { recursive: true, maxRetries: 3 });
  }
} else {
  const [, , , root, action] = process.argv;
  assert.ok(basename(root).startsWith('stingray-history-'));
  assert.ok(process.execArgv.includes('--localstorage-file=' + join(root, 'history.sqlite')));
  const files = paths(root);
  if (action === 'populate') {
    assert.deepEqual(recentProjects(), []);
    for (const file of files) {
      assert.equal(projectArgument([process.execPath, '--disable-gpu', file]), file);
      assert.equal(projectFileHint(relative(root, file)), undefined);
      rememberProject(file);
    }
    for (const bad of [source + '.json', source + '\0.srproj', '//remote/' + basename(source), null]) {
      assert.equal(projectFileHint(bad), undefined);
    }
    rememberProject(files[5]);
    rememberProject(source + '.npz');
    assert.equal(recentProjects().length, 10);
  } else if (action === 'restore') {
    const newest = files.slice(2).reverse().filter(file => file !== files[5]);
    assert.deepEqual(recentProjects(), [files[5], ...newest]);
    assert.equal(clearRecentProjects(), true);
  } else {
    assert.equal(action, 'cleared');
    assert.deepEqual(recentProjects(), []);
  }
}
