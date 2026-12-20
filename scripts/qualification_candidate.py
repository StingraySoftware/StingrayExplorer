"""Build and verify an isolated native release candidate and its frozen checks."""

from __future__ import annotations

import argparse
from datetime import datetime
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path, PurePosixPath
import platform
import plistlib
import shutil
import stat
import subprocess
import sys
import tarfile
import zipfile

from build_backend import (
    PUBLIC_CA_STORES,
    PYINSTALLER_VERSION,
    bundle_digest,
    is_public_ca_store,
    linux_elf_architecture,
    runtime_architecture,
    runtime_distributions,
    source_digest,
    validate_frozen_architecture,
)
from qualification_evidence import clean_environment, path_identity, process_passed

ROOT = Path(__file__).resolve().parents[1]
HERE = Path(__file__).resolve()
FROZEN_CHECKS = {
    "core": ("backend", 7, 1),
    "modeling": ("modeling", 12, 2),
    "posterior": ("posterior", 15, 2),
    "assessment": ("assessment", 17, 2),
    "simulator": ("simulator", 20, 2),
    "pulsar": ("pulsar", 19, 2),
}
APPLICATION_REPORT = "application.json"
ARCHIVE_REPORT = "archive.json"
FROZEN_SCHEMAS = {
    kind: f"stingray-explorer.packaged-{checker}-smoke.v1"
    for kind, (checker, _, _) in FROZEN_CHECKS.items()
}
SIMULATOR_FROZEN_CHECK_NAMES = {
    "frozen simulator routes retain authenticated-session protection",
    "measured RXTE M82 rates condition the declared simulator and faint control",
    "actual frozen generation atomically publishes native counts, arrivals and averaged PSD",
    "full frozen observation independently replays all seeded rate, count and event streams",
    "the generated native PSD remains usable by the ordinary four-free-parameter fitter",
    "a real frozen recovery retains disjoint calibration, held-out null and injected trial trajectories",
    "zero-count complete segments preserve counts and warnings without publishing a biased PSD",
    "failed zero-count trials retain every requested denominator and withhold point decisions",
    "cancelling the actual frozen recovery publishes no partial replacement",
    "cancelling actual frozen generation publishes none of its atomic native outputs",
    "full generated and recovery products save with native outputs and a separate unsent draft",
    "original server and children quit cleanly",
    "a fresh frozen server restores exact bounded views, identities and drafts with no jobs",
    "fresh reopen preserves native light-curve, event and PSD identities",
    "fresh-reopened observation preserves every full row and independent replay across ECSV, JSON and FITS",
    "fresh-reopened recovery preserves every full row and independent replay across ECSV, JSON and FITS",
    "fresh-reopened zero_observation preserves every full row and independent replay across ECSV, JSON and FITS",
    "fresh-reopened zero_recovery preserves every full row and independent replay across ECSV, JSON and FITS",
    "reopen and exports submit no scientific work and leave the saved project bytes unchanged",
    "reopened server and children quit cleanly",
}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def object_digest(value):
    return hashlib.sha256(
        json.dumps(
            value, ensure_ascii=True, sort_keys=True, separators=(",", ":")
        ).encode()
    ).hexdigest()


def read_json(path):
    return json.loads(path.read_text())


def write_json(path, value):
    with path.open("x") as stream:
        json.dump(value, stream, indent=2)
        stream.write("\n")


def executable_path(value):
    # A venv's symlink must be invoked via the venv, not its real target.
    candidate = shutil.which(str(value))
    require(candidate is not None, f"Executable not available: {value}")
    return Path(candidate).absolute()


def native_platform():
    system, machine = sys.platform, platform.machine()
    require(
        (system, machine)
        in {
            ("darwin", "arm64"),
            ("darwin", "x86_64"),
            ("linux", "x86_64"),
            ("linux", "aarch64"),
        },
        f"Candidate qualification supports native macOS and Linux x64/arm64, got {system}/{machine}",
    )
    if system == "darwin":
        from qualification_native import native_macos_architecture

        require(
            native_macos_architecture() == machine, "Native macOS architecture changed"
        )
    return system, machine


def app_paths(app, system):
    resources = app / ("Contents/Resources" if system == "darwin" else "resources")
    executable = app / (
        "Contents/MacOS/Stingray Explorer"
        if system == "darwin"
        else "stingray-explorer"
    )
    return executable, resources / "app.asar", resources / "python-backend"


def application_manifest(app):
    """Cover the application root, bytes, modes and contained symlink targets."""
    require(
        app.is_dir() and not app.is_symlink(), f"Expected application directory: {app}"
    )
    app = app.resolve(strict=True)
    entries = []
    for path in [app, *sorted(app.rglob("*"))]:
        relative = path.relative_to(app).as_posix()
        status = path.lstat()
        row = {"path": relative, "mode": stat.S_IMODE(status.st_mode)}
        if stat.S_ISLNK(status.st_mode):
            target = os.readlink(path)
            require(
                not Path(target).is_absolute(),
                f"Non-relocatable application symlink: {relative}",
            )
            require(
                path.resolve(strict=True).is_relative_to(app),
                f"Application symlink escapes: {relative}",
            )
            row.update(kind="symlink", target=target)
        elif stat.S_ISDIR(status.st_mode):
            row.update(kind="directory")
        elif stat.S_ISREG(status.st_mode):
            row.update(kind="file", size=status.st_size)
            if path.suffix.lower() in {".pem", ".key", ".p12", ".pfx"}:
                _, _, backend = app_paths(
                    app, "darwin" if app.suffix == ".app" else "linux"
                )
                known = path.is_relative_to(backend) and is_public_ca_store(
                    path, backend
                )
                require(known, f"Unexpected PEM or key file in application: {relative}")
                # These public dependency resources are verified by the macOS
                # resource seal. Do not directly open PEM files.
                row["resource"] = "public-ca-store"
            else:
                require(
                    path.name != ".env" and not path.name.startswith(".env."),
                    f"Unexpected environment file in application: {relative}",
                )
                row["sha256"] = sha256(path)
        else:
            raise ValueError(f"Unsupported application entry: {relative}")
        entries.append(row)
    return {"sha256": object_digest(entries), "entries": entries}


def log_command(command, *, cwd, env=None):
    print("Executing:", json.dumps([str(part) for part in command]), flush=True)
    subprocess.run(command, cwd=cwd, env=clean_environment(env), check=True)


def codesign(app, cwd, *, verify=True):
    if verify:
        log_command(
            ["/usr/bin/codesign", "--verify", "--deep", "--strict", "--verbose=2", app],
            cwd=cwd,
        )
    detail = subprocess.run(
        ["/usr/bin/codesign", "-dv", "--verbose=4", app],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
        env=clean_environment(),
    ).stderr
    fields = dict(line.split("=", 1) for line in detail.splitlines() if "=" in line)
    require(
        fields.get("Signature") == "adhoc" and not fields.get("Authority"),
        "Candidate must be signed ad-hoc",
    )
    require(fields.get("CDHash"), "Missing code directory hash")
    with (app / "Contents/_CodeSignature/CodeResources").open("rb") as stream:
        resources = plistlib.load(stream)["files2"]
    stores = []
    for relative in sorted(PUBLIC_CA_STORES):
        resource = f"Resources/python-backend/{relative}"
        if (app / "Contents" / resource).exists():
            require(
                isinstance(resources.get(resource, {}).get("hash2"), bytes),
                f"Public CA store is missing the signature's SHA-256 resource seal: {relative}",
            )
            stores.append(relative)
    return {
        "type": "ad-hoc",
        "cdhash": fields["CDHash"],
        "deep_strict_verified": verify,
        "sealed_public_ca_stores": stores,
    }


def validate_reused_backend(raw, receipt_sha):
    """Verify an existing raw scientific bundle without falling back to freezing."""
    from packaging_capabilities import optional_native_capabilities

    raw = raw.resolve(strict=True)
    require(
        raw.is_dir()
        and raw.name == "stingray-backend"
        and not raw.is_relative_to(ROOT),
        "Reuse requires an existing isolated raw scientific bundle",
    )
    receipt_path = raw / "build-receipt.json"
    require(
        receipt_path.is_file()
        and not receipt_path.is_symlink()
        and sha256(receipt_path) == receipt_sha,
        "Raw backend receipt differs from the accepted original receipt",
    )
    receipt = read_json(receipt_path)
    executable = raw / "stingray-backend"
    require(
        executable.is_file() and not executable.is_symlink(),
        "Raw frozen launcher is missing",
    )
    pinned_tools = {
        line.split("==", 1)[0]: line.split("==", 1)[1]
        for line in (ROOT / "python-backend/requirements-build.txt")
        .read_text()
        .splitlines()
        if "==" in line and not line.startswith("#")
    }
    expected = {
        "schema": "stingray-explorer.frozen-backend.v1",
        "stage": "PyInstaller bundle before Electron signing",
        "source_sha256": source_digest(),
        "python": platform.python_version(),
        "platform": sys.platform,
        "architecture": runtime_architecture(),
        "versions": {
            name: importlib.metadata.version(name) for name in receipt["versions"]
        },
        "runtime_distributions": runtime_distributions(),
        "pyinstaller": PYINSTALLER_VERSION,
        "build_tools": pinned_tools,
        "optional_native_capabilities": optional_native_capabilities(),
        "entry": "frozen_main.py",
        "layout": "onedir/_internal",
        "context_aware_warnings": True,
    }
    require(
        all(receipt.get(key) == value for key, value in expected.items()),
        "Reused raw bundle differs from the current locked scientific runtime or source",
    )
    validate_frozen_architecture(receipt, executable)
    require(
        receipt["executable_sha256"] == sha256(executable)
        and receipt["bundle_sha256"] == bundle_digest(raw),
        "Reused raw scientific executable or bundle bytes changed",
    )
    if sys.platform == "darwin":
        from audit_frozen_bundle import audit_macos_bundle

        require(
            receipt.get("macho_closure") == audit_macos_bundle(raw),
            "Reused raw Mach-O dependency closure differs from the accepted receipt",
        )
    print(f"Verified unchanged raw backend: {raw}", flush=True)


def build_application(args):
    system, architecture = native_platform()
    work = args.work_directory
    work.mkdir(parents=True, exist_ok=False)
    require(not os.path.lexists(args.app), f"Candidate already exists: {args.app}")
    if system == "darwin":
        require(args.app.suffix == ".app", "macOS candidate directory must end in .app")
    project = work / "packaging-input"
    project.mkdir()
    package = read_json(ROOT / "package.json")
    config = package.pop("build")
    frozen_dist = work / "frozen-dist"
    raw = frozen_dist / "stingray-backend"
    runtime = executable_path(args.runtime)
    node = executable_path(args.node)
    npm = executable_path(args.npm)
    npm_user = work / "npm-user"
    npm_global = work / "npm-global"
    npm_user.touch(exist_ok=False)
    npm_global.touch(exist_ok=False)
    npm_environment = {
        "NPM_CONFIG_USERCONFIG": str(npm_user),
        "NPM_CONFIG_GLOBALCONFIG": str(npm_global),
        "PATH": os.pathsep.join((str(node.parent), str(npm.parent), os.defpath)),
    }
    npm_version = subprocess.check_output(
        [npm, "--version"],
        cwd=project,
        text=True,
        env=clean_environment(npm_environment),
    ).strip()
    node_architecture = "x64" if architecture == "x86_64" else "arm64"
    host = subprocess.check_output(
        [
            node,
            "-p",
            "JSON.stringify([process.platform, process.arch, process.version])",
        ],
        cwd=work,
        text=True,
        env=clean_environment(),
    )
    node_system, node_arch, node_version = json.loads(host)
    require(
        (node_system, node_arch) == (system, node_architecture), "Node is not native"
    )
    reused_receipt_sha = args.reuse_raw_receipt_sha256
    require(
        bool(args.reuse_raw_backend) == bool(reused_receipt_sha),
        "Provide both an accepted raw backend and its original receipt digest",
    )
    if args.reuse_raw_backend:
        raw = args.reuse_raw_backend.resolve(strict=True)
        require(
            not raw.is_relative_to(work),
            "Reused raw bundle must be outside the new build area",
        )
        log_command(
            [
                runtime,
                "-B",
                HERE,
                "verify-raw",
                "--reuse-raw-backend",
                raw,
                "--reuse-raw-receipt-sha256",
                reused_receipt_sha,
            ],
            cwd=work,
        )
    else:
        log_command(
            [
                runtime,
                "-X",
                "context_aware_warnings=1",
                ROOT / "scripts/build_backend.py",
                "--tools-directory",
                work / "freeze-tools",
                "--work-directory",
                work / "freeze-work",
                "--dist-directory",
                frozen_dist,
                "--force",
            ],
            cwd=work,
        )
    receipt_path = raw / "build-receipt.json"
    receipt = read_json(receipt_path)
    require(
        (receipt["platform"], receipt["architecture"]) == (system, architecture),
        "Frozen Python must match native Node",
    )
    require(receipt["source_sha256"] == source_digest(), "Raw backend source changed")
    require(
        receipt["executable_sha256"] == sha256(raw / "stingray-backend"),
        "Raw backend executable does not match its receipt",
    )
    require(
        receipt["bundle_sha256"] == bundle_digest(raw),
        "Raw backend receipt disagrees with bundle",
    )
    receipt_sha = sha256(receipt_path)
    if reused_receipt_sha:
        require(receipt_sha == reused_receipt_sha, "Reused raw backend receipt changed")
    notices = work / "notices"
    log_command(
        [
            runtime,
            ROOT / "scripts/stage_notices.py",
            "--output",
            notices,
            "--node-modules",
            ROOT / "node_modules",
        ],
        cwd=work,
    )

    env = {"STINGRAY_EXPLORER_BUILD_DIRECTORY": str(project)}
    log_command(
        [node, ROOT / "node_modules/electron-vite/dist/cli.js", "build"],
        cwd=ROOT,
        env=env,
    )
    require(
        (project / package["main"]).is_file(),
        "Staged Electron build missing entrypoint",
    )
    require(
        (project / "dist/index.html").is_file(),
        "Staged render build missing entrypoint",
    )
    config["directories"]["output"] = str(work / "builder-output")
    config["directories"]["buildResources"] = str(
        ROOT / config["directories"]["buildResources"]
    )
    config["electronDist"] = str(ROOT / config["electronDist"])
    config["electronVersion"] = read_json(ROOT / "node_modules/electron/package.json")[
        "version"
    ]
    # The configured app files are compiled assets and exclude node_modules.
    config["npmRebuild"] = False
    staged = {"python-backend": raw, "licenses": notices}
    for item in config["extraResources"]:
        item["from"] = str(staged.get(item["to"], ROOT / item["from"]))
    for name in ("icon", "entitlements", "entitlementsInherit"):
        config["mac"][name] = str(ROOT / config["mac"][name])
    config["mac"]["identity"] = "-"
    config["linux"]["icon"] = str(ROOT / config["linux"]["icon"])
    write_json(project / "package.json", package)
    (project / "node_modules").symlink_to(
        ROOT / "node_modules", target_is_directory=True
    )
    shutil.copyfile(ROOT / "package-lock.json", project / "package-lock.json")
    config_path = project / "builder.json"
    write_json(config_path, config)
    target = "mac" if system == "darwin" else "linux"
    log_command(
        [
            node,
            ROOT / "node_modules/electron-builder/cli.js",
            f"--{target}",
            f"--{node_architecture}",
            "--dir",
            "--publish",
            "never",
            "--config",
            config_path,
        ],
        cwd=project,
        env=npm_environment,
    )
    built = (
        work
        / "builder-output"
        / (
            ("mac" if node_architecture == "x64" else "mac-arm64")
            + "/Stingray Explorer.app"
            if system == "darwin"
            else (
                "linux-arm64-unpacked"
                if architecture == "aarch64"
                else "linux-unpacked"
            )
        )
    )
    require(built.is_dir(), f"Electron builder did not produce {built}")
    args.app.parent.mkdir(parents=True, exist_ok=True)
    require(not os.path.lexists(args.app), f"Candidate already exists: {args.app}")
    shutil.move(str(built), str(args.app))
    launcher, asar, backend = app_paths(args.app, system)
    frozen = backend / "stingray-backend"
    require(
        launcher.is_file() and os.access(launcher, os.X_OK),
        "Application launcher not executable",
    )
    require(
        frozen.is_file() and os.access(frozen, os.X_OK),
        "Bundled backend not executable",
    )
    require(
        sha256(backend / "build-receipt.json") == receipt_sha,
        "Application's embedded receipt differs from the checked raw receipt",
    )
    signature = None
    if system == "darwin":
        for path in (launcher, frozen):
            architecture_text = subprocess.check_output(
                ["/usr/bin/lipo", "-archs", path],
                cwd=work,
                text=True,
                env=clean_environment(),
            ).split()
            require(
                architecture_text == [architecture],
                f"Unexpected architectures in {path}: {architecture_text}",
            )
        signature = codesign(args.app, work)
    else:
        for path in (launcher, frozen):
            require(
                linux_elf_architecture(path) == architecture,
                f"Unexpected ELF architecture in {path}",
            )
        require(
            bundle_digest(backend) == receipt["bundle_sha256"],
            "Embedded Linux backend differs from the raw PyInstaller bundle",
        )
    manifest = application_manifest(args.app)
    shutil.copyfile(receipt_path, args.report_dir / "build-receipt.json")
    write_json(args.report_dir / "application-tree.json", manifest)
    report = {
        "schema": "stingray-explorer.qualification-candidate.v1",
        "app": str(args.app),
        "manifest_sha256": manifest["sha256"],
        "launcher_sha256": sha256(launcher),
        "asar_sha256": sha256(asar),
        "backend_executable_sha256": sha256(frozen),
        "backend_receipt_sha256": receipt_sha,
        "backend_source_sha256": receipt["source_sha256"],
        "backend_versions": receipt["versions"],
        "raw_backend": str(raw),
        "raw_bundle_sha256": receipt["bundle_sha256"],
        "runtime": str(runtime),
        "node": str(node),
        "node_version": node_version,
        "npm": str(npm),
        "npm_version": npm_version,
        "electron": config["electronVersion"],
        "platform": system,
        "architecture": architecture,
        "signature": signature,
    }
    if reused_receipt_sha:
        report["reused_raw_receipt_sha256"] = reused_receipt_sha
    write_json(args.report_dir / APPLICATION_REPORT, report)


def verify_application(report_dir):
    report = read_json(report_dir / APPLICATION_REPORT)
    require(
        report["schema"] == "stingray-explorer.qualification-candidate.v1",
        "Unrecognized application evidence",
    )
    require(
        (report["platform"], report["architecture"]) == native_platform(),
        "Candidate platform/architecture differs from host",
    )
    system = report["platform"]
    app = Path(report["app"])
    manifest = application_manifest(app)
    require(
        read_json(report_dir / "application-tree.json") == manifest
        and manifest["sha256"] == report["manifest_sha256"],
        "Application tree changed",
    )
    launcher, asar, backend = app_paths(app, system)
    for file, key in (
        (launcher, "launcher_sha256"),
        (asar, "asar_sha256"),
        (backend / "stingray-backend", "backend_executable_sha256"),
        (backend / "build-receipt.json", "backend_receipt_sha256"),
        (Path(report["raw_backend"]) / "build-receipt.json", "backend_receipt_sha256"),
        (report_dir / "build-receipt.json", "backend_receipt_sha256"),
    ):
        require(sha256(file) == report[key], f"Application binding differs: {key}")
    receipt = read_json(backend / "build-receipt.json")
    require(
        receipt["schema"] == "stingray-explorer.frozen-backend.v1",
        "Unexpected backend receipt schema",
    )
    require(
        (receipt["platform"], receipt["architecture"])
        == (system, report["architecture"]),
        "Embedded backend receipt differs from the native candidate architecture",
    )
    for path in (launcher, backend / "stingray-backend"):
        if system == "darwin":
            architectures = subprocess.check_output(
                ["/usr/bin/lipo", "-archs", path],
                cwd=report_dir,
                text=True,
                env=clean_environment(),
            ).split()
            require(
                architectures == [report["architecture"]],
                f"Unexpected architectures in {path}: {architectures}",
            )
        else:
            require(
                linux_elf_architecture(path) == report["architecture"],
                f"Unexpected ELF architecture in {path}",
            )
    require(
        receipt["source_sha256"] == source_digest() == report["backend_source_sha256"],
        "Frozen backend source differs from current source",
    )
    require(
        receipt["versions"] == report["backend_versions"]
        and receipt["bundle_sha256"] == report["raw_bundle_sha256"],
        "Backend version or raw bundle binding mismatch",
    )
    raw = Path(report["raw_backend"])
    require(
        receipt["bundle_sha256"] == bundle_digest(raw)
        and receipt["executable_sha256"] == sha256(raw / "stingray-backend"),
        "Raw frozen backend no longer matches its receipt",
    )
    if system == "darwin":
        require(
            codesign(app, report_dir) == report["signature"],
            "Application signature changed",
        )
    else:
        require(report["signature"] is None, "Unexpected Linux signature claim")
    return report


def archive_path(name, app_name):
    value = PurePosixPath(name)
    require(
        not value.is_absolute()
        and ".." not in value.parts
        and value.as_posix() == name.rstrip("/"),
        f"Non-canonical native archive member: {name}",
    )
    require(
        value.parts and value.parts[0] == app_name, f"Unexpected archive root: {name}"
    )
    return value.relative_to(app_name).as_posix()


def verify_archive_members(archive, app_name, entries, system):
    """Read this archive's members independently of any retained extraction."""
    expected = {row["path"]: row for row in entries}
    observed = set()

    def verify(name, mode, kind, size=None, open_member=None, link=None):
        relative = archive_path(name, app_name)
        require(
            relative not in observed and relative in expected,
            f"Unexpected archive member: {name}",
        )
        observed.add(relative)
        row = expected[relative]
        require(
            row["kind"] == kind and row["mode"] == mode,
            f"Archive kind or mode differs: {name}",
        )
        if kind == "symlink":
            require(link == row["target"], f"Archive symlink differs: {name}")
        elif kind == "file":
            require(size == row["size"], f"Archive size differs: {name}")
            if "sha256" in row:
                with open_member() as member:
                    digest = hashlib.file_digest(member, "sha256").hexdigest()
                require(digest == row["sha256"], f"Archived data differs: {name}")

    if system == "darwin":
        apple_double = set()
        with zipfile.ZipFile(archive) as document:
            for item in document.infolist():
                name = item.filename
                raw_mode = item.external_attr >> 16
                mode = stat.S_IMODE(raw_mode)
                if name == "__MACOSX/" or name.startswith("__MACOSX/"):
                    require(
                        name not in apple_double,
                        f"Duplicate AppleDouble member: {name}",
                    )
                    apple_double.add(name)
                    # Ditto stores metadata in extra AppleDouble records. Accept only
                    # metadata corresponding to one of the declared app members.
                    if name != "__MACOSX/":
                        suffix = name.removeprefix("__MACOSX/")
                        target = PurePosixPath(suffix)
                        if stat.S_ISREG(raw_mode) and target.name.startswith("._"):
                            target = target.with_name(target.name[2:])
                            relative = archive_path(str(target), app_name)
                        else:
                            require(
                                stat.S_ISDIR(raw_mode),
                                f"Unexpected AppleDouble member: {name}",
                            )
                            relative = archive_path(suffix, app_name)
                        require(
                            relative in expected, f"Unbound AppleDouble member: {name}"
                        )
                    continue
                if stat.S_ISLNK(raw_mode):
                    require(
                        item.file_size <= 4096, f"Oversized archived symlink: {name}"
                    )
                    verify(name, mode, "symlink", link=os.fsdecode(document.read(item)))
                elif stat.S_ISDIR(raw_mode):
                    verify(name, mode, "directory")
                else:
                    require(
                        stat.S_ISREG(raw_mode), f"Unexpected ZIP member kind: {name}"
                    )
                    verify(
                        name, mode, "file", item.file_size, lambda: document.open(item)
                    )
    else:
        with tarfile.open(archive, "r|gz") as document:
            for item in document:
                if item.issym():
                    verify(item.name, item.mode, "symlink", link=item.linkname)
                elif item.isdir():
                    verify(item.name, item.mode, "directory")
                else:
                    require(item.isfile(), f"Unexpected tar member kind: {item.name}")
                    verify(
                        item.name,
                        item.mode,
                        "file",
                        item.size,
                        lambda: document.extractfile(item),
                    )
    require(observed == set(expected), "Archive omits application entries")


def build_archive(args):
    work = args.work_directory
    work.mkdir(parents=True, exist_ok=False)
    app = args.app
    system, architecture = native_platform()
    suffix = ".zip" if system == "darwin" else ".tar.gz"
    require(
        args.archive.name.endswith(suffix),
        f"Native archive name must end with {suffix}",
    )
    require(
        not os.path.lexists(args.archive), f"Archive already exists: {args.archive}"
    )
    require(
        not args.archive.is_relative_to(app), "Archive cannot be inside the application"
    )
    require(
        not work.is_relative_to(ROOT),
        "Extraction directory must be outside the checkout",
    )
    args.archive.parent.mkdir(parents=True, exist_ok=True)
    original = application_manifest(app)
    require(
        original["sha256"] == args.manifest_sha256,
        "Application changed before archiving",
    )
    extracted_dir = work / "extracted"
    extracted_dir.mkdir()
    extracted = extracted_dir / app.name
    if system == "darwin":
        log_command(
            [
                "/usr/bin/ditto",
                "-c",
                "-k",
                "--sequesterRsrc",
                "--keepParent",
                app,
                args.archive,
            ],
            cwd=work,
        )
        verify_archive_members(args.archive, app.name, original["entries"], system)
        log_command(
            ["/usr/bin/ditto", "-x", "-k", args.archive, extracted_dir], cwd=work
        )
        signature = codesign(extracted, work)
        require(
            signature == codesign(app, work),
            "Extracted signature differs from original",
        )
    else:
        log_command(
            [
                "tar",
                "--hard-dereference",
                "-czf",
                args.archive,
                "-C",
                app.parent,
                app.name,
            ],
            cwd=work,
        )
        verify_archive_members(args.archive, app.name, original["entries"], system)
        log_command(
            ["tar", "--same-permissions", "-xzf", args.archive, "-C", extracted_dir],
            cwd=work,
        )
        signature = None
    require(
        application_manifest(extracted) == original,
        "Extracted application bytes, modes or links differ from original",
    )
    require(
        application_manifest(app) == original,
        "Original application changed during archiving",
    )
    write_json(
        args.report_dir / ARCHIVE_REPORT,
        {
            "schema": "stingray-explorer.qualification-archive.v1",
            "archive": str(args.archive),
            "sha256": sha256(args.archive),
            "size": args.archive.stat().st_size,
            "app": str(app),
            "manifest_sha256": original["sha256"],
            "extracted_app": str(extracted),
            "platform": system,
            "architecture": architecture,
            "signature": signature,
        },
    )


def verify_archive(report_dir, app_report):
    report = read_json(report_dir / ARCHIVE_REPORT)
    require(
        report["schema"] == "stingray-explorer.qualification-archive.v1",
        "Unrecognized archive evidence",
    )
    for key in ("app", "platform", "architecture", "manifest_sha256", "signature"):
        require(
            report[key] == app_report[key],
            f"Application/archive binding differs: {key}",
        )
    archive = Path(report["archive"])
    require(
        archive.stat().st_size == report["size"]
        and sha256(archive) == report["sha256"],
        "Archive bytes changed",
    )
    extracted = Path(report["extracted_app"])
    require(
        not extracted.resolve().is_relative_to(ROOT),
        "Extraction must be outside the checkout",
    )
    manifest = application_manifest(extracted)
    require(
        manifest["sha256"] == report["manifest_sha256"],
        "Extracted application tree differs from original",
    )
    verify_archive_members(
        archive, Path(report["app"]).name, manifest["entries"], report["platform"]
    )
    if report["platform"] == "darwin":
        require(
            codesign(extracted, report_dir) == report["signature"],
            "Extracted application signature changed",
        )
    return report


def work_for(run, gate_id, attempt_dir):
    return run.workdir / gate_id / attempt_dir.name


def verify_gate_attempt(run, gate_id, attempt):
    require(
        attempt is not None and process_passed(attempt),
        f"{gate_id}: missing or failed process",
    )
    source = run.metadata["source"]["sha256"]
    require(
        attempt["source_before"] == attempt["source_after"] == source,
        f"{gate_id}: source changed",
    )
    require(
        attempt["inputs_before"] == attempt["inputs_after"],
        f"{gate_id}: inputs changed",
    )
    for item, identity in attempt["inputs_before"].items():
        require(
            path_identity(Path(item)) == identity, f"{gate_id}: changed input {item}"
        )
    return Path(attempt["attempt_dir"])


def app_report_for(run, args=None):
    attempt = run.latest("candidate-build")
    report_dir = verify_gate_attempt(run, "candidate-build", attempt)
    report = verify_application(report_dir)
    build_command = [
        str(HERE),
        "build",
        "--runtime",
        report["runtime"],
        "--node",
        report["node"],
        "--npm",
        report["npm"],
        "--app",
        report["app"],
        "--report-dir",
        str(report_dir),
        "--work-directory",
        str(work_for(run, "candidate-build", report_dir)),
    ]
    if report.get("reused_raw_receipt_sha256"):
        require(
            report["reused_raw_receipt_sha256"] == report["backend_receipt_sha256"]
            and report["raw_backend"] in attempt["inputs_before"],
            "Reused raw backend is not bound to the accepted watched build inputs",
        )
        build_command += [
            "--reuse-raw-backend",
            report["raw_backend"],
            "--reuse-raw-receipt-sha256",
            report["reused_raw_receipt_sha256"],
        ]
    require(
        attempt["command"][1:] == build_command,
        "App evidence disagrees with build command",
    )
    app = Path(report["app"])
    if args is not None and args.app is not None:
        require(app == args.app, "Explicit application differs from candidate build")
    return report


def archive_report_for(run, app_report, args=None):
    attempt = run.latest("candidate-archive")
    report_dir = verify_gate_attempt(run, "candidate-archive", attempt)
    report = verify_archive(report_dir, app_report)
    archive_command = [
        str(HERE),
        "archive",
        "--app",
        report["app"],
        "--archive",
        report["archive"],
        "--manifest-sha256",
        report["manifest_sha256"],
        "--report-dir",
        str(report_dir),
        "--work-directory",
        str(work_for(run, "candidate-archive", report_dir)),
    ]
    require(
        attempt["command"][1:] == archive_command,
        "Archive evidence disagrees with command",
    )
    if args is not None and args.archive is not None:
        require(
            Path(report["archive"]) == args.archive,
            "Explicit archive differs from candidate archive",
        )
    return report


def candidate_application(run, args=None):
    report = app_report_for(run, args)
    return Path(report["app"]), report["manifest_sha256"]


def run_candidate(run, args):
    system, architecture = native_platform()
    require(
        run.root == ROOT,
        "Qualification tooling must run from the selected source checkout",
    )
    require(
        not run.workdir.is_relative_to(ROOT),
        "Candidate work directory must be outside the checkout",
    )
    require(
        all(
            value is None or not value.is_relative_to(ROOT)
            for value in (args.app, args.archive)
        ),
        "Candidate and archive output paths must be outside the checkout",
    )

    reused_raw = getattr(args, "reuse_raw_backend", None)
    reused_receipt_sha = getattr(args, "reuse_raw_receipt_sha256", None)
    require(
        bool(reused_raw) == bool(reused_receipt_sha),
        "Provide both an accepted raw backend and its original receipt digest",
    )
    if reused_raw:
        reused_raw = reused_raw.resolve(strict=True)

    def build(attempt_dir):
        work = work_for(run, "candidate-build", attempt_dir)
        app = args.app or work / (
            "Stingray Explorer.app"
            if system == "darwin"
            else (
                "linux-arm64-unpacked"
                if architecture == "aarch64"
                else "linux-unpacked"
            )
        )
        command = [
            args.python,
            HERE,
            "build",
            "--runtime",
            args.runtime,
            "--node",
            args.node,
            "--npm",
            args.npm,
            "--app",
            app,
            "--report-dir",
            attempt_dir,
            "--work-directory",
            work,
        ]
        if reused_raw:
            command += [
                "--reuse-raw-backend",
                reused_raw,
                "--reuse-raw-receipt-sha256",
                reused_receipt_sha,
            ]
        return command

    attempt = run.execute(
        "candidate-build",
        build,
        timeout=1800,
        watch=(
            executable_path(args.runtime).resolve(),
            executable_path(args.node).resolve(),
            executable_path(args.npm).resolve(),
            ROOT / "node_modules/electron/package.json",
            *((reused_raw,) if reused_raw else ()),
        ),
    )
    verify_gate_attempt(run, "candidate-build", attempt)
    app_report = app_report_for(run, args)
    app = Path(app_report["app"])
    suffix = ".zip" if system == "darwin" else ".tar.gz"
    target = {
        ("darwin", "arm64"): "macos-arm64",
        ("darwin", "x86_64"): "macos-x64",
        ("linux", "x86_64"): "linux-x64",
        ("linux", "aarch64"): "linux-arm64",
    }[(system, architecture)]
    version = read_json(ROOT / "package.json")["version"]

    def archive(attempt_dir):
        work = work_for(run, "candidate-archive", attempt_dir)
        bundle = (
            args.archive or work / f"Stingray-Explorer-{version}-{target}-rc{suffix}"
        )
        return [
            args.python,
            HERE,
            "archive",
            "--app",
            app,
            "--archive",
            bundle,
            "--manifest-sha256",
            app_report["manifest_sha256"],
            "--report-dir",
            attempt_dir,
            "--work-directory",
            work,
        ]

    run.execute("candidate-archive", archive, timeout=480, watch=(app,))


def checker_for(kind):
    return ROOT / "scripts" / f"check_packaged_{FROZEN_CHECKS[kind][0]}.py"


def run_frozen(run, args):
    report = app_report_for(run, args)
    app = Path(report["app"])
    _, _, backend = app_paths(app, report["platform"])
    executable = backend / "stingray-backend"
    for kind in FROZEN_CHECKS:
        run.execute(
            f"frozen-{kind}",
            lambda attempt: [
                args.python,
                "-X",
                "context_aware_warnings=1",
                checker_for(kind),
                "--executable",
                executable,
                "--output",
                attempt / "frozen",
            ],
            timeout=2700,
            watch=(app,),
        )


def run_portable(run, args):
    from qualification_native import fail_if_unavailable, playwright_paths

    app_report = app_report_for(run, args)
    require(
        app_report["platform"] == "darwin",
        "Portable startup requires native macOS",
    )
    archive_report = archive_report_for(run, app_report, args)
    extracted = Path(archive_report["extracted_app"])
    archive = Path(archive_report["archive"])
    require(
        args.tools_dir is not None, "Portable startup requires explicit --tools-dir"
    )
    fail_if_unavailable(args.tools_dir)
    run.execute(
        "portable-startup",
        lambda attempt: [
            args.node,
            ROOT / "e2e/packaged-portability-smoke.mjs",
            "--app",
            extracted,
            "--python",
            args.python,
            "--tools-dir",
            args.tools_dir,
            "--output",
            attempt / "portability",
            "--disconnect-inspector-on-quit",
        ],
        timeout=600,
        watch=(
            extracted,
            archive,
            *playwright_paths(args.tools_dir),
            Path(args.node).resolve(),
            Path(args.python).resolve(),
        ),
    )


def _validated_frozen_checks(kind, report):
    _, count, _ = FROZEN_CHECKS[kind]
    checks = report["checks"]
    names = {check["name"] for check in checks}
    require(
        len(checks) == count
        and len(names) == count
        and all(check["status"] == "passed" for check in checks),
        f"{kind}: expected all {count} distinct frozen checks to pass",
    )
    if kind == "simulator":
        require(
            names == SIMULATOR_FROZEN_CHECK_NAMES,
            "simulator: missing required named frozen checks, including measured RXTE M82 rate conditioning",
        )
    if kind in {"modeling", "posterior", "assessment"}:
        require(
            "measured RXTE M82 frozen parent and ECSV match direct Stingray and independent FFT"
            in names,
            f"{kind}: missing measured RXTE M82 frozen parent verification",
        )
    if kind == "pulsar":
        require(
            {
                "measured phase-selection stress preserves a finite underflowed local probability without a detection claim",
                "measured phase-selection stress remains exact across reopen and all three full export formats",
            }
            <= names,
            "pulsar: missing measured phase-selection stress or reopened export verification",
        )
    return checks


def verify_frozen(kind, attempt, app_report):
    report_dir = Path(attempt["attempt_dir"])
    app = Path(app_report["app"])
    _, _, backend = app_paths(app, app_report["platform"])
    executable = backend / "stingray-backend"
    require(
        attempt["command"][1:]
        == [
            "-X",
            "context_aware_warnings=1",
            str(checker_for(kind)),
            "--executable",
            str(executable),
            "--output",
            str(report_dir / "frozen"),
        ],
        f"{kind}: frozen gate command did not run the real checker against the bundled executable",
    )
    require(
        str(app) in attempt["inputs_before"],
        f"{kind}: application bytes were not watched",
    )
    report = read_json(report_dir / "frozen/result.json")
    require(
        report["schema"] == FROZEN_SCHEMAS[kind]
        and report["status"] == "passed"
        and report["remaining_owned_children"] == 0,
        f"{kind}: failed frozen checker or leaked child processes",
    )
    require(
        report["backend_receipt"] == read_json(backend / "build-receipt.json"),
        f"{kind}: mismatched bundled backend receipt",
    )
    _, count, expected_roots = FROZEN_CHECKS[kind]
    checks = _validated_frozen_checks(kind, report)
    shutdowns = [check["shutdown"] for check in checks if "shutdown" in check]
    require(
        len(shutdowns) == expected_roots, f"{kind}: missing observed backend root exits"
    )
    observed = {(item["pid"], item["created"]) for item in attempt["observed_children"]}
    start = datetime.fromisoformat(attempt["started_at"]).timestamp()
    finish = datetime.fromisoformat(attempt["finished_at"]).timestamp()
    roots = {(item["root"]["pid"], item["root"]["created_at"]) for item in shutdowns}
    require(
        len(roots) == expected_roots and roots <= observed,
        f"{kind}: claimed frozen roots do not match observed processes",
    )
    for item in shutdowns:
        require(
            item["root"]["executable"] == str(executable.resolve(strict=True))
            and type(item["exit_code"]) is int
            and item["exit_code"] == 0
            and item["remaining_owned_children"] == []
            and type(item["root"]["pid"]) is int
            and item["root"]["pid"] > 0
            and start <= item["root"]["created_at"] <= finish,
            f"{kind}: missing normal exit or clean shutdown of the exact frozen backend",
        )
    require(
        any(item["captured_owned_children"] for item in shutdowns),
        f"{kind}: no observed frozen worker or resource tracker",
    )
    return {
        "kind": "frozen-backend",
        "checks": count,
        "owned_root_exits": shutdowns,
        "backend_receipt_sha256": app_report["backend_receipt_sha256"],
        "backend_executable_sha256": app_report["backend_executable_sha256"],
        "application_manifest_sha256": app_report["manifest_sha256"],
    }


def verify_candidate(gate_id, attempt, run):
    app_report = app_report_for(run)
    if gate_id == "candidate-build":
        return app_report
    if gate_id.startswith("frozen-"):
        return verify_frozen(gate_id.removeprefix("frozen-"), attempt, app_report)
    archive_report = archive_report_for(run, app_report)
    if gate_id == "candidate-archive":
        return archive_report
    require(gate_id == "portable-startup", f"Unknown candidate gate: {gate_id}")
    extracted = Path(archive_report["extracted_app"])
    require(
        {str(extracted), archive_report["archive"]} <= attempt["inputs_before"].keys(),
        "Portable startup did not watch extracted app and archive",
    )
    from qualification_native import verify_portable

    result = verify_portable(attempt, extracted, run.root)
    return {
        **result,
        "application_manifest_sha256": archive_report["manifest_sha256"],
        "archive_sha256": archive_report["sha256"],
        "signed_application_unchanged": True,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    build = commands.add_parser("build")
    build.add_argument("--runtime", required=True)
    build.add_argument("--node", required=True)
    build.add_argument("--npm", required=True)
    verify_raw = commands.add_parser("verify-raw")
    for command in (build, verify_raw):
        command.add_argument(
            "--reuse-raw-backend", type=Path, required=command is verify_raw
        )
        command.add_argument(
            "--reuse-raw-receipt-sha256", required=command is verify_raw
        )
    archive = commands.add_parser("archive")
    archive.add_argument("--archive", type=Path, required=True)
    archive.add_argument("--manifest-sha256", required=True)
    for command in (build, archive):
        command.add_argument("--app", type=Path, required=True)
        command.add_argument("--work-directory", type=Path, required=True)
        command.add_argument("--report-dir", type=Path, required=True)
    args = parser.parse_args()
    if args.action == "build":
        build_application(args)
    elif args.action == "verify-raw":
        validate_reused_backend(args.reuse_raw_backend, args.reuse_raw_receipt_sha256)
    else:
        build_archive(args)


if __name__ == "__main__":
    main()
