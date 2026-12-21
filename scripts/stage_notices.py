"""Stage the third-party notices that every packaged build carries.

The packaged application bundles Electron and Chromium, a frozen CPython
runtime with its conda packages and native libraries, the compiled renderer
dependencies and Stingray sample data. This script copies each component's
own licence and notice files into one directory with an index,
THIRD_PARTY_NOTICES.md. electron-builder ships that directory as the
``licenses`` resource folder.

Run it with the locked scientific runtime, after ``npm ci`` and before
electron-builder. scripts/package.mjs does this for every build.
"""

import argparse
from email import policy
from email.parser import BytesParser
import hashlib
import json
from pathlib import Path
import re
import shutil
import sys

from macos_distribution_inventory import is_notice, walk_files


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT = ROOT / "build" / "notices"
# Run with the locked runtime: its prefix is the runtime being documented.
DEFAULT_RUNTIME = Path(sys.prefix)
ELECTRON_NOTICES = ("LICENSE", "LICENSES.chromium.html")
SAMPLE_SOURCE = "Stingray"
SAFE_NAME = re.compile(r"[^A-Za-z0-9._@+-]+")
NOTICE_RESOURCES = Path(__file__).resolve().with_name("notice_resources")
RESOURCE_HASHES = {
    "gcc-16.2.0/COPYING3": "8ceb4b9ee5adedde47b31e975c1d90c73ad27b6b165a1dcd80c7c545eb65b903",
    "gcc-16.2.0/COPYING.RUNTIME": "9d6b43ce4d8de0c878bf16b54d8e7a10d9bd42b75178153e3af6a815bdc90f74",
    "upstream/abs-svg-path-0.1.1-LICENSE.txt": "2d5ffdfe09268750ba687a149db8392038772e7f156db3a98b615a7de0cab76e",
    "upstream/array-bounds-1.0.1-COPYRIGHT.txt": "d262d1a9f1043c31f7695c64166d3e3ca00ab47a5a32b21185e435aac11f0917",
    "upstream/hsluv-0.0.3-COPYRIGHT.txt": "21c1a314a96af8f5e154d5132aa96f8a195fbe7ea5e4d89011b090903ebdb90f",
    "standard/Apache-2.0.txt": "cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30",
    "standard/MIT-terms.txt": "f9c4c77baa3828004ee54b8a4f2db2e88ed44a6237a493965bf551fac0fcb62d",
}
FREETYPE_REVIEW = "Review the credit clause or other terms of the selected FreeType licence before distribution."
GCC_REVIEW = "Review corresponding-source obligations and additional notices for the distributed GCC runtime binaries."


class NoticeError(RuntimeError):
    """A notice that every build must carry is unavailable."""


def safe(name):
    return SAFE_NAME.sub("_", name).strip("._") or "component"


def copy_file(source, target):
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, target)
    return target


def copy_reviewed_resource(relative, target):
    source = NOTICE_RESOURCES / relative
    if relative not in RESOURCE_HASHES or not source.is_file() or hashlib.sha256(source.read_bytes()).hexdigest() != RESOURCE_HASHES[relative]:
        raise NoticeError(f"The reviewed licence text {relative} is missing or has changed")
    return copy_file(source, target)


def write_excerpt(data, target):
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    return target


def runtime_site_packages(runtime):
    candidates = sorted(runtime.glob("lib/python3*/site-packages")) + [
        runtime / "Lib" / "site-packages"
    ]
    for candidate in candidates:
        if candidate.is_dir():
            return candidate
    raise NoticeError(f"No site-packages directory in the runtime {runtime}")


def python_licence(runtime):
    for candidate in [*sorted(runtime.glob("lib/python3*/LICENSE.txt")), runtime / "LICENSE_PYTHON.txt"]:
        if candidate.is_file():
            return candidate
    raise NoticeError(f"The CPython licence is missing from the runtime {runtime}")


def runtime_python_version(runtime):
    for record_path in sorted((runtime / "conda-meta").glob("python-3*.json")):
        record = json.loads(record_path.read_text(encoding="utf-8"))
        if record.get("name") == "python":
            return record["version"]
    raise NoticeError(f"The runtime {runtime} has no conda record for Python")


def supplemental_conda_notices(record, records, extracted, target):
    name, version = record["name"], record["version"]
    licence = record.get("license")
    if name in ("libfreetype", "libfreetype6") and version == "2.14.3" and licence == "GPL-2.0-only OR FTL":
        parent = records.get("freetype", {})
        dependency = f"{name} {version} {record.get('build', '')}"
        if parent.get("version") == version and parent.get("license") == licence and dependency in parent.get("depends", []):
            parent_root = Path(parent.get("extracted_package_dir") or "")
            parent_licences = parent_root / "info" / "licenses"
            paths = [parent_licences / relative for relative in ("docs/FTL.TXT", "docs/GPLv2.TXT")]
            source_hash = "e61b31ab26358b946e767ed7eb7f4bb2e507da1cfefeb7a8861ace7fd5c899a1"
            recipes = [directory / "info" / "recipe" / "meta.yaml" for directory in (parent_root, extracted)]
            same_source = all(path.is_file() and source_hash in path.read_text(encoding="utf-8") for path in recipes)
            if same_source and all(path.is_file() and not path.is_symlink() for path in paths):
                return {
                    "files": [copy_file(path, target / path.relative_to(parent_licences)) for path in paths],
                    "provenance": f"The locked freetype {version} parent explicitly requires {dependency}. Both conda recipes declare the same source archive SHA-256 {source_hash}. Its conda licence files accompany these split packages. https://freetype.org/license.html",
                    "review": FREETYPE_REVIEW,
                }
        return {"review": "The matching FreeType split-package licence source could not be verified. " + FREETYPE_REVIEW}
    if name in ("libgcc", "libgfortran", "libgfortran5") and version == "16.2.0" and licence == "GPL-3.0-only WITH GCC-exception-3.1":
        recipe = extracted / "info" / "recipe" / "meta.yaml"
        source_hash = "071d00a097579e5ef7ce97fc4a9e58e73fd3503c0a013c765c970370a5a53b9b"
        if not recipe.is_file() or source_hash not in recipe.read_text(encoding="utf-8"):
            return {"review": "The reviewed GCC recipe source could not be verified. " + GCC_REVIEW}
        return {
            "files": [copy_reviewed_resource(f"gcc-16.2.0/{file}", target / file) for file in ("COPYING3", "COPYING.RUNTIME")],
            "provenance": f"GCC 16.2.0 release licence and runtime exception, verified against the tagged upstream files in the supplementary sources. The conda recipe build {record['build']} declares this combination and the GCC source archive SHA-256 {source_hash}. https://github.com/gcc-mirror/gcc/tree/releases/gcc-16.2.0",
            "review": GCC_REVIEW,
        }
    if name == "libsqlite" and version == "3.54.1" and licence == "blessing":
        for relative in ("include/sqlite3.h", "Library/include/sqlite3.h"):
            header = extracted / relative
            if header.is_file() and not header.is_symlink():
                notice = b"".join(header.read_bytes().splitlines(keepends=True)[:9])
                if hashlib.sha256(notice).hexdigest() == "fa1f26185c2210e7b6e333829a03b8ca6a4180b36381d4b1b6dc1c09077c2f87":
                    return {
                        "files": [write_excerpt(notice, target / "sqlite3.h-notice.txt")],
                        "provenance": "Unmodified nine-line copyright and blessing excerpt from the installed SQLite 3.54.1 source header, SHA-256 verified. https://sqlite.org/copyright.html",
                    }
        return {"review": "The reviewed SQLite header notice was unavailable."}
    return {}


def conda_components(runtime, output):
    """Copy the licence files of every conda package in the locked runtime."""
    components = []
    records = [json.loads(path.read_text(encoding="utf-8")) for path in sorted((runtime / "conda-meta").glob("*.json"))]
    by_name = {record["name"]: record for record in records}
    for record in records:
        name, version = record["name"], record["version"]
        target = output / "conda" / safe(f"{name}-{version}")
        extracted = Path(record.get("extracted_package_dir") or "")
        if not extracted.is_dir():
            raise NoticeError(
                f"The package cache no longer holds {name} {version}. "
                "Run pixi install so the licences of the locked packages are available."
            )
        licences = extracted / "info" / "licenses"
        files = []
        if licences.is_dir():
            for path in walk_files(licences):
                files.append(copy_file(path, target / path.relative_to(licences)))
        else:
            # A few packages install their notices instead of declaring them.
            for relative in record.get("files", []):
                path = runtime / relative
                if is_notice(Path(relative).name) and path.is_file():
                    files.append(copy_file(path, target / safe(relative)))
        component = {"group": "Python runtime (conda-forge)", "name": name, "version": version,
                     "licence": record.get("license") or "not declared", "files": files}
        if not files:
            component.update(supplemental_conda_notices(record, by_name, extracted, target))
        if name == "freetype" and component["licence"] == "GPL-2.0-only OR FTL":
            component["review"] = FREETYPE_REVIEW
        components.append(component)
    return components


def pip_components(site_packages, output):
    """Copy licences of Python distributions that conda did not install."""
    components = []
    for metadata_path in sorted(site_packages.glob("*.dist-info/METADATA")):
        dist_info = metadata_path.parent
        installer = dist_info / "INSTALLER"
        if installer.is_file() and installer.read_text(encoding="utf-8").strip() == "conda":
            continue
        metadata = BytesParser(policy=policy.default).parsebytes(metadata_path.read_bytes())
        name, version = str(metadata["Name"]), str(metadata["Version"])
        target = output / "python" / safe(f"{name}-{version}")
        files = [
            copy_file(path, target / path.relative_to(dist_info))
            for path in walk_files(dist_info)
            if is_notice(path.name) or "licenses" in path.relative_to(dist_info).parts
        ]
        declared = metadata["License-Expression"] or metadata["License"]
        licence = str(declared) if declared and len(str(declared)) < 128 else "see files"
        components.append(
            {"group": "Python runtime (other installers)", "name": name, "version": version,
             "licence": licence, "files": files}
        )
    return components


def supplemental_npm_notices(package, key, entry, component, rule, output, target):
    if (entry.get("version") != component["version"] or entry.get("integrity") != rule["integrity"] or
            component["licence"] != rule["license"]):
        return {"review": "The reviewed package identity no longer matches the installed lockfile."}
    details = [f"Locked npm entry {key}, integrity {rule['integrity']}."]
    files = []
    if "file" in rule:
        source = package / rule["file"]
        if (not source.is_file() or source.is_symlink() or not source.resolve().is_relative_to(package.resolve())):
            return {"review": "The reviewed package notice source is unavailable."}
        data = source.read_bytes()
        if hashlib.sha256(data).hexdigest() != rule["sha256"]:
            return {"review": "The reviewed package notice source has changed."}
        details.append(f"Installed {rule['file']} SHA-256 {rule['sha256']}.")
        if "resource" not in rule:
            if "lines" in rule:
                first, last = rule["lines"]
                files.append(write_excerpt(b"".join(data.splitlines(keepends=True)[first - 1:last]), target / f"{source.name}-notice.txt"))
                details.append(f"Copied the original notice at lines {first}–{last}.")
            else:
                files.append(copy_file(source, target / source.name))
    if "resource" in rule:
        resource = rule["resource"]
        files.append(copy_reviewed_resource(resource, target / Path(resource).name))
        details.append(rule["evidence"])
    if "terms" in rule:
        terms = rule["terms"]
        files.append(copy_reviewed_resource(f"standard/{terms}", output / "standard-licence-terms" / terms))
        details.append("The complete standard terms accompany the source attribution separately.")
    if "source" in rule:
        details.append(rule["source"])
    return {"files": files, "provenance": " ".join(details), **({"review": rule["review"]} if "review" in rule else {})}


def npm_components(source, output):
    """Copy the notices of every production renderer dependency in the lockfile."""
    lock = json.loads((source / "package-lock.json").read_text(encoding="utf-8"))
    reviewed = json.loads((NOTICE_RESOURCES / "reviewed_npm.json").read_text(encoding="utf-8"))
    components = []
    for key, entry in sorted(lock["packages"].items()):
        if not key or entry.get("dev") or entry.get("devOptional"):
            continue
        package = source / key
        if not package.is_dir():
            continue  # An optional dependency for another platform.
        manifest = json.loads((package / "package.json").read_text(encoding="utf-8"))
        name = manifest.get("name") or key.rsplit("node_modules/", 1)[-1]
        target = output / "npm" / safe(key.replace("node_modules/", "").replace("/", "__"))
        files = [
            copy_file(path, target / path.name)
            for path in sorted(package.iterdir())
            if path.is_file() and (is_notice(path.name) or path.name.casefold() == "unlicense")
        ]
        licence = manifest.get("license")
        if isinstance(licence, dict):
            licence = licence.get("type")
        component = {"group": "Renderer (npm)", "name": name, "version": manifest.get("version", ""),
                     "licence": licence or "not declared", "files": files}
        rule = reviewed.get(f"{name}@{component['version']}")
        if not files and rule:
            component.update(supplemental_npm_notices(package, key, entry, component, rule, output, target))
        elif rule and name == "mumath" and files == [target / "UNLICENSE"]:
            component.update(supplemental_npm_notices(package, key, entry, component, rule, output, target))
        components.append(component)
    return components


def electron_components(node_modules, output):
    electron = node_modules / "electron"
    distribution = electron / "dist"
    version = json.loads((electron / "package.json").read_text(encoding="utf-8"))["version"]
    files = []
    for name in ELECTRON_NOTICES:
        path = distribution / name
        if not path.is_file():
            raise NoticeError(f"The Electron distribution notice {path} is missing. Run npm ci.")
        files.append(copy_file(path, output / "electron" / name))
    return [{"group": "Application shell", "name": "Electron and Chromium", "version": version,
             "licence": "MIT (Electron); Chromium and its components as listed",
             "files": files}]


def sample_data_components(site_packages, output):
    """Stage the upstream Stingray project licence alongside the copied test fixtures."""
    dist_infos = sorted(site_packages.glob("stingray-*.dist-info"))
    if not dist_infos:
        raise NoticeError("Stingray is not installed in the runtime, so the sample-data licence is unavailable")
    dist_info = dist_infos[-1]
    version = dist_info.name.removeprefix("stingray-").removesuffix(".dist-info")
    files = [
        copy_file(path, output / "sample-data" / path.name)
        for path in walk_files(dist_info)
        if is_notice(path.name)
    ]
    if not files:
        raise NoticeError(f"No licence file in {dist_info}")
    return [{"group": "Sample data", "name": f"{SAMPLE_SOURCE} test data", "version": version,
             "licence": "MIT (Stingray project licence; sample-data redistribution review pending)", "files": files}]


def write_index(output, components):
    lines = [
        "# Third-party notices",
        "",
        "Stingray Explorer bundles the components listed below. Each entry",
        "names the licence the component declares and the notice files",
        "copied from it, relative to this folder. Stingray Explorer's own",
        "licence is in `stingray-explorer/LICENSE`.",
        "",
        "The sample data in the application's `files/data` folder comes from",
        "the Stingray test suite. Its upstream project licence is included in",
        "`sample-data/`. `files/data/DATA_README.txt` describes each copy's",
        "available provenance. Per-file redistribution permissions and",
        "attribution must be confirmed before public release.",
        "",
        "Entries marked *declared licence only* have no copied notice text.",
        "Their licence is the one the package metadata declares. Supplementary",
        "notice sources and outstanding review items are documented in",
        "[NOTICE_PROVENANCE.md](NOTICE_PROVENANCE.md).",
        "",
    ]
    if any(component["name"].casefold() in {"freetype", "libfreetype", "libfreetype6"}
           for component in components):
        lines += ["Stingray Explorer is based in part on the work of the FreeType Team (https://freetype.org/).", ""]
    groups = {}
    for component in components:
        groups.setdefault(component["group"], []).append(component)
    for group, members in groups.items():
        lines += [f"## {group}", "", "| Component | Version | Licence | Notice files |", "|---|---|---|---|"]
        for component in sorted(members, key=lambda item: item["name"].casefold()):
            files = ", ".join(
                f"`{path.relative_to(output).as_posix()}`" for path in component["files"]
            ) or "*declared licence only*"
            licence = str(component["licence"]).replace("|", "\\|")
            lines.append(f"| {component['name']} | {component['version']} | {licence} | {files} |")
        lines.append("")
    (output / "THIRD_PARTY_NOTICES.md").write_text("\n".join(lines), encoding="utf-8")


def write_provenance(output, components):
    lines = ["# Supplementary notice provenance", "",
             "This record identifies recovered package notices, verified upstream texts and supplementary standard terms.",
             "The listed review items remain part of the distribution review.", ""]
    if any(item.get("provenance") for item in components):
        copy_file(NOTICE_RESOURCES / "README.md", output / "SUPPLEMENTARY_NOTICE_SOURCES.md")
        lines += ["[Supplementary source descriptions and checksums](SUPPLEMENTARY_NOTICE_SOURCES.md).", ""]
    for component in components:
        source = component.get("provenance")
        review = component.get("review") or ("The package metadata declares the licence, but no notice text was copied." if not component["files"] else None)
        if not source and not review:
            continue
        lines += [f"## {component['name']} {component['version']}", ""]
        if source:
            lines += [source, ""]
        if review:
            lines += [f"**Review required.** {review}", ""]
    (output / "NOTICE_PROVENANCE.md").write_text("\n".join(lines), encoding="utf-8")


def stage(output, *, runtime, node_modules, source=ROOT):
    output = output.resolve()
    if output == source.resolve() or source.resolve().is_relative_to(output):
        raise NoticeError("Choose a notice directory inside the build area, not the project root")
    if output.exists():
        shutil.rmtree(output)
    output.mkdir(parents=True)
    site_packages = runtime_site_packages(runtime)
    copy_file(source / "LICENSE", output / "stingray-explorer" / "LICENSE")
    components = [
        *electron_components(node_modules, output),
        {"group": "Python runtime (conda-forge)", "name": "CPython", "version": runtime_python_version(runtime),
         "licence": "Python Software Foundation License",
         "files": [copy_file(python_licence(runtime), output / "python" / "LICENSE.txt")]},
        *conda_components(runtime, output),
        *pip_components(site_packages, output),
        *npm_components(source, output),
        *sample_data_components(site_packages, output),
    ]
    write_index(output, components)
    write_provenance(output, components)
    return {
        "components": len(components),
        "declared_only": sorted(f"{item['name']} {item['version']}" for item in components if not item["files"]),
        "review_required": sorted(f"{item['name']} {item['version']}" for item in components if item.get("review") or not item["files"]),
    }


def main(arguments=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--runtime-prefix", type=Path, default=DEFAULT_RUNTIME)
    parser.add_argument("--node-modules", type=Path, default=ROOT / "node_modules")
    args = parser.parse_args(arguments)
    try:
        result = stage(args.output, runtime=args.runtime_prefix.resolve(), node_modules=args.node_modules.resolve())
    except NoticeError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    print(f"Staged notices for {result['components']} components in {args.output}")
    if result["declared_only"]:
        print("Declared licence only: " + ", ".join(result["declared_only"]))
    if result["review_required"]:
        print("Further notice review: " + ", ".join(result["review_required"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
