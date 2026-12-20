"""Check the prerequisites for a qualification profile in an owned work directory."""

import argparse
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys

from qualification_evidence import (
    clean_environment,
    load_json,
    process_passed,
    save_json,
)
from qualification_native import PLAYWRIGHT_VERSION, native_macos_architecture


SCHEMA = "stingray-explorer.qualification-preflight.v1"
PROFILE_OPTIONS = (
    "python",
    "runtime",
    "node",
    "npm",
    "docs_python",
    "ruff",
    "actionlint",
    "tools_dir",
    "runtime_root",
)
SCIENTIFIC_PACKAGES = (
    "numpy",
    "scipy",
    "astropy",
    "stingray",
    "emcee",
    "fastapi",
    "uvicorn",
    "psutil",
)
PROBE_PYTHON = """
import importlib
from importlib.metadata import version
import json, platform, sys

packages = sys.argv[1:]
for package in packages:
    importlib.import_module(package)
print(json.dumps({
    "executable": sys.executable,
    "python": platform.python_version(),
    "architecture": platform.machine(),
    "packages": {package: version(package.replace('_', '-')) for package in packages},
}))
"""
PROBE_PLAYWRIGHT = """
const path = require('node:path');
const modules = path.resolve(process.argv[1], 'node_modules');
const version = process.argv[2];
for (const name of ['playwright', 'playwright-core']) {
  const metadata = require(path.join(modules, name, 'package.json'));
  if (metadata.version !== version) {
    throw new Error(`Expected ${name} ${version}; found ${metadata.version}`);
  }
}
if (typeof require(path.join(modules, 'playwright'))._electron?.launch !== 'function') {
  throw new Error('Installed Playwright does not expose Electron launch');
}
console.log(version);
"""


def check_profile(args):
    checks = []
    local = args.profile == "local-release"
    source = args.profile in {"local-release", "source"}
    desktop = source or args.profile == "ci-desktop"
    build = local or args.profile == "ci-frozen"

    def record(name, passed, detail, **extra):
        checks.append({"name": name, "passed": bool(passed), "detail": detail, **extra})
        print(f"{'PASS' if passed else 'FAIL'} {name}: {detail}", flush=True)

    def command(name, program, *arguments, environment=None):
        executable = shutil.which(program) if program else None
        if not executable:
            record(name, False, f"Executable unavailable: {program or '<unspecified>'}")
            return
        try:
            result = subprocess.run(
                [executable, *arguments],
                env=environment,
                timeout=30,
                check=False,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            record(name, False, str(error), executable=executable)
            return
        record(
            name,
            result.returncode == 0,
            result.stdout.strip(),
            executable=executable,
            exit_code=result.returncode,
        )

    def file(name, path, *, executable=False):
        present = path.is_file() and (not executable or os.access(path, os.X_OK))
        record(name, present, str(path))

    command("process-monitor", args.python, "-B", "-c", PROBE_PYTHON, "psutil")
    if source or args.profile == "ci-backend":
        command(
            "scientific-tests",
            args.python,
            "-B",
            "-c",
            PROBE_PYTHON,
            *SCIENTIFIC_PACKAGES,
            "pytest",
            "pytest_asyncio",
        )
    if desktop or build:
        command(
            "node",
            args.node,
            "-p",
            "JSON.stringify({ platform: process.platform, "
            "architecture: process.arch, versions: process.versions })",
        )
        command(
            "npm",
            args.npm,
            "--version",
            environment=clean_environment(
                {
                    "npm_config_userconfig": os.devnull,
                    "npm_config_globalconfig": str(
                        args.report.parent / "no-npm-global-config"
                    ),
                }
            ),
        )
        file(
            "electron-vite",
            args.root / "node_modules/electron-vite/bin/electron-vite.js",
        )
    if desktop:
        for name, relative in {
            "vitest": "vitest/vitest.mjs",
            "typescript": "typescript/bin/tsc",
            "eslint": "eslint/bin/eslint.js",
        }.items():
            file(name, args.root / "node_modules" / relative)
    if source:
        python_path = shutil.which(args.python) if args.python else None
        sibling = (
            Path(python_path).with_name("ruff.exe" if os.name == "nt" else "ruff")
            if python_path
            else None
        )
        command(
            "ruff",
            args.ruff or (sibling if sibling and sibling.is_file() else "ruff"),
            "--version",
        )
        command(
            "sphinx",
            args.docs_python or args.python,
            "-B",
            "-c",
            PROBE_PYTHON,
            "sphinx",
            "sphinx_rtd_theme",
        )
        command("actionlint", args.actionlint or "actionlint", "-version")
    if build:
        system, architecture = platform.system(), platform.machine()
        supported = {("Darwin", "arm64"), ("Darwin", "x86_64")}
        if not local:
            supported.update({("Linux", "x86_64"), ("Linux", "aarch64")})
        native_host = (system, architecture) in supported
        detail = f"{system} {architecture}"
        if native_host and system == "Darwin":
            try:
                native_macos_architecture()
            except ValueError as error:
                native_host = False
                detail = str(error)
        record("native-host", native_host, detail)
        command(
            "freezing-runtime",
            args.runtime or args.python,
            "-B",
            "-c",
            PROBE_PYTHON,
            *SCIENTIFIC_PACKAGES,
            "pip",
        )
        file("electron-builder", args.root / "node_modules/electron-builder/cli.js")
        electron_dist = args.root / "node_modules/electron/dist"
        electron_binary = (
            "Electron.app/Contents/MacOS/Electron" if system == "Darwin" else "electron"
        )
        file("electron-runtime", electron_dist / electron_binary, executable=True)
        for utility in (
            ("codesign", "ditto", "lipo") if system == "Darwin" else ("tar",)
        ):
            available = shutil.which(utility)
            record(utility, bool(available), available or "Executable unavailable")
    if local:
        if args.tools_dir:
            command(
                "playwright",
                args.node,
                "-e",
                PROBE_PLAYWRIGHT,
                args.tools_dir,
                PLAYWRIGHT_VERSION,
            )
        else:
            record("playwright", False, "An explicit --tools-dir is required")
        if args.runtime_root:
            from scientific_compatibility import SUPPORTED_RELEASES

            missing = [
                release
                for release in SUPPORTED_RELEASES
                if not (
                    args.runtime_root / release / "stingray" / "__init__.py"
                ).is_file()
            ]
            record(
                "matrix-runtimes",
                not missing,
                f"Missing Stingray installations: {', '.join(missing)}"
                if missing
                else str(args.runtime_root),
            )

    return {"schema": SCHEMA, "profile": args.profile, "checks": checks}


def run_preflight(run, args):
    def command(attempt):
        arguments = [
            sys.executable,
            "-B",
            Path(__file__).resolve(),
            "--profile",
            args.profile,
            "--root",
            run.root,
            "--report",
            attempt / "preflight.json",
        ]
        for name in PROFILE_OPTIONS:
            value = getattr(args, name, None)
            if value is not None:
                # Preserve interpreter symlinks, which can identify virtual environments.
                value = Path(value).absolute() if Path(value).exists() else value
                arguments.extend(("--" + name.replace("_", "-"), value))
        return arguments

    print(
        f"Source {run.metadata['source']['sha256']} ({len(run.metadata['source']['entries'])} files)"
    )
    print(f"Preservation baseline {run.metadata['preservation']['sha256']}")
    print(f"Host {platform.system()} {platform.machine()}")
    print(f"Work directory {run.workdir}")
    print(f"Evidence directory {run.output}", flush=True)
    receipt = run.execute("preflight", command, cwd=run.workdir, timeout=300)
    if not process_passed(receipt):
        raise ValueError("Preflight failed. See " + receipt["attempt_dir"])
    return verify_preflight("preflight", receipt, run)


def verify_preflight(gate_id, attempt, run):
    report = load_json(Path(attempt["attempt_dir"]) / "preflight.json")
    if (
        gate_id != "preflight"
        or report.get("schema") != SCHEMA
        or not report.get("checks")
    ):
        raise ValueError("Missing or invalid preflight report")
    if not all(check["passed"] is True for check in report["checks"]):
        raise ValueError("A preflight prerequisite failed")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", required=True)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    for name in PROFILE_OPTIONS:
        path_type = Path if name in {"tools_dir", "runtime_root"} else str
        parser.add_argument("--" + name.replace("_", "-"), type=path_type)
    args = parser.parse_args()
    report = check_profile(args)
    save_json(args.report, report)
    return int(any(not check["passed"] for check in report["checks"]))


if __name__ == "__main__":
    sys.exit(main())
