/**
 * Check a release tag against package.json and name the release assets.
 *
 * The tag workflow runs this before building. A release tag is "v" followed by
 * the exact package.json version, so the version the application reports, the
 * tag and the asset names cannot disagree.
 */
import { appendFileSync, readFileSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const root = resolve(dirname(fileURLToPath(import.meta.url)), '..');
// Semantic Versioning 2.0.0, without build metadata, which tags cannot order.
const SEMVER = /^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(?:-((?:0|[1-9]\d*|\d*[A-Za-z-][0-9A-Za-z-]*)(?:\.(?:0|[1-9]\d*|\d*[A-Za-z-][0-9A-Za-z-]*))*))?$/;

export function releaseFromTag(tag, packageVersion) {
  if (typeof tag !== 'string' || !tag.startsWith('v')) throw new Error(`Release tags start with "v": ${tag}`);
  const version = tag.slice(1);
  if (!SEMVER.test(version)) throw new Error(`The tag ${tag} is not v followed by a semantic version.`);
  if (version !== packageVersion) {
    throw new Error(`The tag ${tag} does not match the package.json version ${packageVersion}. Update package.json, commit, then tag that commit.`);
  }
  return { version, prerelease: version.includes('-'), archivePrefix: `stingray-explorer-${version}` };
}

export function main(arguments_ = process.argv.slice(2)) {
  const [tag] = arguments_;
  const packageVersion = JSON.parse(readFileSync(join(root, 'package.json'), 'utf8')).version;
  const release = releaseFromTag(tag, packageVersion);
  const lines = [
    `version=${release.version}`,
    `prerelease=${release.prerelease}`,
    `archive_prefix=${release.archivePrefix}`,
  ];
  if (process.env.GITHUB_OUTPUT) appendFileSync(process.env.GITHUB_OUTPUT, `${lines.join('\n')}\n`);
  console.log(lines.join('\n'));
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  try {
    main();
  } catch (error) {
    console.error(`error: ${error.message}`);
    process.exitCode = 1;
  }
}
