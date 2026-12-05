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


class NoticeError(RuntimeError):
    """A notice that every build must carry is unavailable."""


def safe(name):
    return SAFE_NAME.sub("_", name).strip("._") or "component"


def copy_file(source, target):
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, target)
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


def conda_components(runtime, output):
    """Copy the licence files of every conda package in the locked runtime."""
    components = []
    for record_path in sorted((runtime / "conda-meta").glob("*.json")):
        record = json.loads(record_path.read_text(encoding="utf-8"))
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
        components.append(
            {
                "group": "Python runtime (conda-forge)",
                "name": name,
                "version": version,
                "licence": record.get("license") or "not declared",
                "files": files,
            }
        )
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


def npm_components(source, output):
    """Copy the notices of every production renderer dependency in the lockfile."""
    lock = json.loads((source / "package-lock.json").read_text(encoding="utf-8"))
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
            if path.is_file() and is_notice(path.name)
        ]
        licence = manifest.get("license")
        if isinstance(licence, dict):
            licence = licence.get("type")
        components.append(
            {"group": "Renderer (npm)", "name": name, "version": manifest.get("version", ""),
             "licence": licence or "not declared", "files": files}
        )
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
    """Stingray's licence covers the bundled samples, which come from its test data."""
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
             "licence": "MIT (Stingray project licence)", "files": files}]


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
        "the Stingray test suite and is redistributed under the Stingray",
        "licence in `sample-data/`. `files/data/DATA_README.txt` describes",
        "each file and its origin.",
        "",
        "Entries marked *declared licence only* ship no licence file of their",
        "own. Their licence is the one the package metadata declares.",
        "",
    ]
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
    return {
        "components": len(components),
        "declared_only": sorted(f"{item['name']} {item['version']}" for item in components if not item["files"]),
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
    return 0


if __name__ == "__main__":
    sys.exit(main())
