"""Inventory notices, native libraries and sample data in a macOS release App."""

import argparse
from collections import defaultdict
from email import policy
from email.parser import BytesParser
import json
import os
from pathlib import Path, PurePosixPath
import plistlib
import re
import shutil
import subprocess

from qualification_evidence import clean_environment, file_identity, load_json
from release_version import macos_application_version


ROOT = Path(__file__).resolve().parents[1]
SCHEMA = "stingray-explorer.macos-distribution-inventory.v1"
RESOURCE_PATH = Path("Contents/Resources")
BACKEND_PATH = RESOURCE_PATH / "python-backend"
ELECTRON_PLIST = Path(
    "Contents/Frameworks/Electron Framework.framework/Versions/A/Resources/Info.plist"
)
ELECTRON_NOTICES = ("LICENSE", "LICENSES.chromium.html")
FONT_PACKAGES = {
    "ibm-plex-mono": "@fontsource/ibm-plex-mono",
    "ibm-plex-sans": "@fontsource/ibm-plex-sans",
    "jetbrains-mono": "@fontsource/jetbrains-mono",
}
NOTICE_NAME = re.compile(
    r"(^|[_. -])(licen[cs]es?|notices?|copying|copyright|ofl)([_. -]|$)",
    re.I,
)
SOURCE_DOC = "DATA_README.txt"

INSPECT_ASAR = r"""
const [modulePath, archive] = process.argv.slice(1);
const asar = require(modulePath);
const crypto = require("node:crypto");
const names = asar.listPackage(archive).map(name => name.replace(/^\//, ""));
const packageInfo = JSON.parse(asar.extractFile(archive, "package.json"));
const publicResource = name => !name.split("/").some(part =>
  /^\.env(?:\.|$)|credentials?|secrets?/i.test(part));
const result = {
  package: {
    name: packageInfo.name,
    version: packageInfo.version,
    license: packageInfo.license,
    dependencies: packageInfo.dependencies,
  },
  names,
  fonts: names.filter(name => publicResource(name) &&
    /^dist\/assets\/[^/]+\.woff2?$/.test(name)).map(name => ({
    name,
    sha256: crypto.createHash("sha256").update(asar.extractFile(archive, name)).digest("hex"),
  })),
  code: names.filter(name => publicResource(name) &&
    /^dist(?:-electron)?\/[^.].*\.[cm]?js$/.test(name)).map(name => {
    const bytes = asar.extractFile(archive, name);
    const legalComments = (bytes.toString("utf8").match(/\/\*![\s\S]*?\*\//g) || [])
      .filter(comment => /license|copyright|\(c\)/i.test(comment));
    return { name, sha256: crypto.createHash("sha256").update(bytes).digest("hex"),
             bytes: bytes.length, legal_comment_count: legalComments.length };
  }),
};
console.log(JSON.stringify(result));
"""


def data_file(path, root):
    """Identify a regular file without following links outside its supplied root."""
    if not path.is_relative_to(root):
        raise ValueError(f"Inventory path escapes its root: {path}")
    rel = path.relative_to(root)
    if path.resolve() != root / rel:
        raise ValueError(f"Inventory input contains a symlink: {path}")
    if re.search(
        r"^\.env(?:\.|$)|credentials?|secrets?", path.name, re.I
    ) or path.suffix.lower() in {".pem", ".key", ".p8", ".p12", ".pfx"}:
        raise ValueError(f"Inventory refuses restricted file type: {path.name}")
    identity = file_identity(path)
    return {"path": rel.as_posix(), **identity}


def is_notice(name):
    return NOTICE_NAME.search(name) is not None


def walk_files(root):
    for directory, subdirectories, filenames in os.walk(root, followlinks=False):
        subdirectories[:] = sorted(subdirectories)
        base = Path(directory)
        for filename in sorted(filenames):
            path = base / filename
            if not path.is_symlink() and path.is_file():
                yield path


def plist(path, root):
    data_file(path, root)
    with path.open("rb") as stream:
        return plistlib.load(stream)


def inspect_asar(node, node_modules, archive):
    asar_module = node_modules / "@electron/asar"
    if asar_module.resolve() != asar_module or not asar_module.is_dir():
        raise ValueError(
            "Missing installed @electron/asar for read-only archive inspection"
        )
    completed = subprocess.run(
        [node, "-e", INSPECT_ASAR, str(asar_module), str(archive)],
        env=clean_environment(),
        text=True,
        capture_output=True,
        check=True,
    )
    result = json.loads(completed.stdout)
    result["notice_members"] = sorted(
        name for name in result.pop("names") if is_notice(PurePosixPath(name).name)
    )
    return result


def bundled_distributions(app, internal, all_notices):
    records = []
    for metadata_file in sorted(internal.glob("*.dist-info/METADATA")):
        identity = data_file(metadata_file, app)
        metadata = BytesParser(policy=policy.default).parsebytes(
            metadata_file.read_bytes()
        )
        name, version = metadata["Name"], metadata["Version"]
        if not name or not version:
            raise ValueError(f"Missing name or version in {identity['path']}")
        legacy = metadata["License"]
        notice_files = [
            evidence
            for path, evidence in all_notices
            if path.is_relative_to(metadata_file.parent)
        ]
        records.append(
            {
                "name": str(name),
                "version": str(version),
                "license_expression": str(metadata["License-Expression"] or ""),
                "license_classifiers": [
                    str(value)
                    for value in metadata.get_all("Classifier", [])
                    if str(value).startswith("License ::")
                ],
                "short_license_field": (
                    str(legacy)
                    if legacy and len(str(legacy)) < 128 and "\n" not in str(legacy)
                    else None
                ),
                "license_files_declared": [
                    str(value) for value in metadata.get_all("License-File", [])
                ],
                "metadata": identity,
                "notice_files_present": notice_files,
            }
        )
    return sorted(records, key=lambda record: record["name"].casefold())


def sample_inventory(app, source, receipt, runtime_data=None):
    data_directory = app / RESOURCE_PATH / "files"
    recipe_path = source / "package.json"
    data_file(recipe_path, source)
    config = load_json(recipe_path)
    data_recipes = [
        entry for entry in config["build"]["extraResources"] if entry["to"] == "files"
    ]
    if len(data_recipes) != 1:
        raise ValueError("Expected exactly one sample-data copy rule")
    allowlist = data_recipes[0]["filter"]
    if not isinstance(allowlist, list) or any(
        not re.fullmatch(
            r"data/(?:DATA_README\.txt|[A-Za-z0-9_.-]+\.(?:evt|fits)(?:\.gz)?)", path
        )
        for path in allowlist
    ):
        raise ValueError("Sample review expects explicit filenames, without globs")
    discovered = {
        child.relative_to(data_directory).as_posix(): child
        for child in sorted(data_directory.rglob("*"))
        if child.is_file() or child.is_symlink()
    }
    if set(discovered) != set(allowlist):
        raise ValueError(
            f"Bundled sample allowlist differs. Missing {sorted(set(allowlist) - set(discovered))}. "
            f"Unexpected {sorted(set(discovered) - set(allowlist))}."
        )
    records = {}
    for rel, path in sorted(discovered.items()):
        evidence = data_file(path, app)
        source_path = source / "files" / rel
        reference = data_file(source_path, source)
        if reference["sha256"] != evidence["sha256"]:
            raise ValueError(f"Sample file differs from checkout bytes: {path.name}")
        row = {
            "bundled": evidence,
            "checkout": reference,
            "redistribution": "review-required",
        }
        if path.name == SOURCE_DOC:
            row["kind"] = "project-provenance-readme"
            row["review"] = "Review this guide with the approved included sample set."
        else:
            row["kind"] = "scientific-sample"
            row["review"] = "Confirm file-level terms and any required attribution."
            if runtime_data:
                upstream = runtime_data / "stingray/tests/data" / path.name
                if upstream.is_file():
                    upstream_identity = data_file(upstream, runtime_data)
                    row["installed_stingray_test_fixture"] = {
                        "version": receipt["versions"]["stingray"],
                        "file": upstream_identity,
                        "matches_sha256": upstream_identity["sha256"]
                        == evidence["sha256"],
                    }
        records[path.name] = row
    return records


def installed_font_material(node_modules, assets):
    families = defaultdict(list)
    for item in assets:
        filename = PurePosixPath(item["name"]).name
        matches = [
            family for family in FONT_PACKAGES if filename.startswith(family + "-")
        ]
        family = matches[0] if matches else "unidentified"
        families[family].append(item)
    findings, selected = {}, []
    for family, files in sorted(families.items()):
        package_name = FONT_PACKAGES.get(family)
        result = {"asar_assets": files, "matching_installed_asset_hashes": 0}
        if package_name:
            package = node_modules / package_name
            metadata_path = package / "package.json"
            if metadata_path.is_file():
                data_file(metadata_path, node_modules)
                metadata = load_json(metadata_path)
                if metadata.get("name") != package_name:
                    raise ValueError(f"Font package identity mismatch: {package_name}")
                source_assets = {
                    data_file(path, node_modules)["sha256"]
                    for path in walk_files(package / "files")
                    if path.suffix in {".woff", ".woff2"}
                }
                matches = sum(item["sha256"] in source_assets for item in files)
                result.update(
                    {
                        "source_package": package_name,
                        "source_package_version": metadata["version"],
                        "source_license_declaration": metadata["license"],
                        "matching_installed_asset_hashes": matches,
                    }
                )
                license_path = package / "LICENSE"
                if matches == len(files) and license_path.is_file():
                    result["source_license"] = data_file(license_path, node_modules)
                    selected.append(
                        (
                            f"fonts/{family}/LICENSE",
                            license_path,
                            result["source_license"],
                        )
                    )
        findings[family] = result
    return findings, selected


def copy_selected_notices(notices_dir, selections):
    if notices_dir is None:
        return
    notices_dir.mkdir()
    for rel, original, identity in selections:
        target = notices_dir / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        with original.open("rb") as source, target.open("xb") as output:
            shutil.copyfileobj(source, output)
        if data_file(target, notices_dir)["sha256"] != identity["sha256"]:
            raise ValueError(f"Notice changed while copying: {rel}")


def collect_inventory(
    app, *, node, node_modules, source=ROOT, runtime_prefix=None, notices_dir=None
):
    app = app.resolve(strict=True)
    source = source.resolve(strict=True)
    node_modules = node_modules.resolve(strict=True)
    if notices_dir is not None:
        notices_dir = notices_dir.resolve()
        if notices_dir.is_relative_to(app) or notices_dir.is_relative_to(source):
            raise ValueError("Notice staging must be outside the app and checkout")
    app_info = plist(app / "Contents/Info.plist", app)
    if app_info.get("CFBundleIdentifier") != "com.stingray.explorer":
        raise ValueError("Expected the Stingray Explorer application bundle")
    release = macos_application_version(app_info)
    electron = plist(app / ELECTRON_PLIST, app)["CFBundleVersion"]
    archive = app / RESOURCE_PATH / "app.asar"
    archive_identity = data_file(archive, app)
    asar = inspect_asar(node, node_modules, archive)
    if asar["package"].get("version") != release:
        raise ValueError("App version does not match the packaged JavaScript metadata")
    receipt_path = app / BACKEND_PATH / "build-receipt.json"
    receipt_identity = data_file(receipt_path, app)
    receipt = load_json(receipt_path)
    if receipt.get("platform") != "darwin" or receipt.get("architecture") != "arm64":
        raise ValueError("Expected a native macOS arm64 frozen receipt")
    internal = app / BACKEND_PATH / "_internal"
    if not internal.is_dir():
        raise ValueError("Missing bundled Python runtime")
    all_notices = [
        (path, data_file(path, app))
        for path in walk_files(app)
        if is_notice(path.name)
        and path.suffix.lower() not in {".pem", ".key", ".p8", ".p12", ".pfx"}
        and not path.name.lower().startswith(".env")
    ]
    distributions = bundled_distributions(app, internal, all_notices)
    selections = [
        ("project/LICENSE", source / "LICENSE", data_file(source / "LICENSE", source))
    ]
    fonts, font_notices = installed_font_material(node_modules, asar.pop("fonts"))
    selections.extend(font_notices)

    electron_dist = node_modules / "electron/dist"
    electron_version = electron_dist / "version"
    if electron_version.is_file():
        data_file(electron_version, node_modules)
        if electron_version.read_text(encoding="utf-8").strip() == electron:
            for filename in ELECTRON_NOTICES:
                notice = electron_dist / filename
                if notice.is_file():
                    selections.append(
                        (
                            f"electron/{filename}",
                            notice,
                            data_file(notice, node_modules),
                        )
                    )

    runtime_data = None
    if runtime_prefix:
        runtime_prefix = runtime_prefix.resolve(strict=True)
        python_version = receipt["python"]
        python_root = (
            runtime_prefix / "lib" / f"python{'.'.join(python_version.split('.')[:2])}"
        )
        candidate_data = python_root / "site-packages"
        stingray_metadata = (
            candidate_data
            / f"stingray-{receipt['versions']['stingray']}.dist-info/METADATA"
        )
        if stingray_metadata.is_file():
            data_file(stingray_metadata, runtime_prefix)
            local_metadata = BytesParser(policy=policy.default).parsebytes(
                stingray_metadata.read_bytes()
            )
            if local_metadata["Version"] == receipt["versions"]["stingray"]:
                runtime_data = candidate_data
        python_licence = python_root / "LICENSE.txt"
        # Verify the supplied interpreter version without importing its startup site code.
        version = subprocess.run(
            [str(runtime_prefix / "bin/python"), "-I", "-S", "--version"],
            env=clean_environment(),
            text=True,
            capture_output=True,
            check=True,
        ).stdout.strip()
        if version == f"Python {python_version}" and python_licence.is_file():
            selections.append(
                (
                    "python/LICENSE.txt",
                    python_licence,
                    data_file(python_licence, runtime_prefix),
                )
            )

    samples = sample_inventory(app, source, receipt, runtime_data)
    native_libraries = []
    for directory, _, files in os.walk(internal, followlinks=False):
        for filename in sorted(files):
            path = Path(directory) / filename
            if path.suffix not in {".so", ".dylib"}:
                continue
            row = {
                "path": path.relative_to(app).as_posix(),
                "ownership": "review-required",
            }
            if path.is_symlink():
                row["symlink"] = os.readlink(path)
            else:
                row.update(data_file(path, app))
            native_libraries.append(row)

    sources = {
        target: {
            "source": evidence,
            "staged": notices_dir is not None,
            "matching_notice_paths_in_app": [
                item["path"]
                for _, item in all_notices
                if item["sha256"] == evidence["sha256"]
            ],
        }
        for target, _, evidence in selections
    }
    inventory = {
        "schema": SCHEMA,
        "status": "review-required",
        "application": {
            "bundle_id": app_info["CFBundleIdentifier"],
            "version": release,
            "bundle_short_version": app_info["CFBundleShortVersionString"],
            "declared_minimum_macos": app_info.get("LSMinimumSystemVersion"),
            "architecture_from_backend_receipt": receipt["architecture"],
            "asar": archive_identity,
            "electron_version": electron,
            "python_version": receipt["python"],
            "backend_receipt": receipt_identity,
        },
        "python": {
            "bundled_distribution_metadata": distributions,
            "build_environment_distributions": receipt["runtime_distributions"],
        },
        "native_libraries": sorted(native_libraries, key=lambda item: item["path"]),
        "renderer": {**asar, "fonts": fonts},
        "notices_present_in_app": [item for _, item in all_notices],
        "source_notice_material": sources,
        "sample_data": samples,
        "open_review": [
            "Review the final distribution of project, Electron/Chromium, Python and font notices.",
            "Identify licenses and obligations for bundled native libraries, including transitive components.",
            "Review the exact compiled JavaScript dependencies and their full notice obligations.",
            "Confirm the license applicability and any attribution for each bundled scientific sample.",
        ],
    }
    copy_selected_notices(notices_dir, selections)
    return inventory


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--app", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--node", default="node")
    parser.add_argument("--node-modules", type=Path, default=ROOT / "node_modules")
    parser.add_argument("--source", type=Path, default=ROOT)
    parser.add_argument("--runtime-prefix", type=Path)
    parser.add_argument("--notices-dir", type=Path)
    args = parser.parse_args()
    try:
        app = args.app.resolve(strict=True)
        source = args.source.resolve(strict=True)
        output = args.output.resolve()
        notices_dir = args.notices_dir.resolve() if args.notices_dir else None
        for path in [output, *([notices_dir] if notices_dir else [])]:
            if path.is_relative_to(app) or path.is_relative_to(source) or path.exists():
                raise ValueError(
                    f"Choose a fresh inventory output outside the app and checkout: {path}"
                )
        if notices_dir and output.is_relative_to(notices_dir):
            raise ValueError(
                "Choose a report path separate from the notice staging directory"
            )
        inventory = collect_inventory(
            app,
            node=args.node,
            node_modules=args.node_modules,
            source=source,
            runtime_prefix=args.runtime_prefix,
            notices_dir=notices_dir,
        )
        with output.open("x", encoding="utf-8") as stream:
            json.dump(inventory, stream, indent=2, sort_keys=True)
            stream.write("\n")
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"Inventory failed: {error}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
