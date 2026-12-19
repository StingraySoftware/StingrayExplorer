"""Plan and verify inside-out signing of a staged macOS arm64 application."""

from __future__ import annotations

import argparse
import hashlib
import os
from pathlib import Path
import platform
import plistlib
import re
import struct
import subprocess
import sys
import tempfile

from audit_frozen_bundle import MACHO_MAGICS
from build_backend import PUBLIC_CA_STORES
from qualification_candidate import (
    application_manifest,
    codesign,
    object_digest,
    require,
    write_json,
)
from qualification_evidence import clean_environment, utc_now
from release_version import macos_application_version


SCHEMA = "stingray-explorer.macos-distribution-signing.v1"
BUNDLE_IDENTIFIER = "com.stingray.explorer"
BACKEND_PATH = Path("Contents/Resources/python-backend/stingray-backend")
REHEARSAL = "ad-hoc-rehearsal"
DEVELOPER_ID = "developer-id-application"
TEAM_RE = re.compile(r"[A-Z0-9]{10}")
SHA256_RE = re.compile(r"[0-9a-f]{64}")
SIGNATURE = "_CodeSignature"
JIT = "com.apple.security.cs.allow-jit"
UNSIGNED_EXECUTABLE_MEMORY = "com.apple.security.cs.allow-unsigned-executable-memory"
DISABLE_LIBRARY_VALIDATION = "com.apple.security.cs.disable-library-validation"
PREPEND_CA = Path("Contents/Resources/python-backend")
APPLE_APPLICATION_REQUIREMENT = (
    "anchor apple generic and certificate 1[field.1.2.840.113635.100.6.2.6] exists "
    "and certificate leaf[field.1.2.840.113635.100.6.1.13] exists "
    'and certificate leaf[subject.OU] = "{team_id}"'
)


def native_host():
    require(
        sys.platform == "darwin" and platform.machine() == "arm64",
        "Distribution signing requires a native macOS arm64 process",
    )


def assert_team(team_id):
    require(
        isinstance(team_id, str) and TEAM_RE.fullmatch(team_id),
        "Expected a ten-character Apple Team ID",
    )


def stage_path(path):
    require(not os.path.lexists(path), f"Output already exists: {path}")
    return path.resolve()


def app_root(app):
    app = Path(app)
    require(
        app.suffix == ".app" and app.is_dir() and not app.is_symlink(),
        f"Expected a real macOS .app directory: {app}",
    )
    return app.resolve(strict=True)


def app_paths_for_signing(app):
    """Reject unsafe paths before handing the bundle to native utilities."""
    paths = sorted(app.rglob("*"))
    for path in paths:
        relative = path.relative_to(app)
        lower = path.name.lower()
        sensitive = (
            lower == ".env"
            or lower.startswith(".env.")
            or re.match(r"(?:credentials?|secrets?|private[_-]key)(?:[._-]|$)", lower)
            or path.suffix.lower() in {".p8", ".p12", ".pfx", ".pem", ".key"}
        )
        allowed_ca = (
            path.is_relative_to(app / PREPEND_CA)
            and (path.relative_to(app / PREPEND_CA).as_posix() in PUBLIC_CA_STORES)
            and not path.is_symlink()
        )
        require(not sensitive or allowed_ca, f"Unexpected restricted entry: {relative}")
        if path.is_symlink():
            require(
                not Path(os.readlink(path)).is_absolute()
                and path.resolve(strict=True).is_relative_to(app),
                f"Application symlink escapes or is non-relocatable: {relative}",
            )
            continue
        require(
            path.is_dir() or path.is_file(),
            f"Unsupported application entry: {relative}",
        )
    return [
        path
        for path in paths
        if not (
            path.is_relative_to(app / PREPEND_CA)
            and path.relative_to(app / PREPEND_CA).as_posix() in PUBLIC_CA_STORES
        )
    ]


def inspect_macho(stream, path):
    """Read a bundled thin ARM64 header before attempting to sign the image."""
    header = stream.read(32)
    magic = header[:4]
    if magic not in MACHO_MAGICS:
        return None
    require(
        magic == bytes.fromhex("cffaedfe") and len(header) == 32,
        f"Distribution requires a thin ARM64 Mach-O image: {path}",
    )
    _, cpu, subtype, kind, count, command_size, _, _ = struct.unpack("<8I", header)
    require(
        cpu == 0x0100000C and subtype & 0x00FFFFFF == 0 and kind in {2, 6, 8},
        f"Unsupported ARM64 Mach-O CPU subtype or file type: {path}",
    )
    require(
        count > 0 and 0 < command_size <= 16 * 1024 * 1024,
        f"Unexpected Mach-O load command dimensions: {path}",
    )
    return header, kind, count, command_size


def unsigned_content_sha256(path):
    """Hash a previously signed image, masking the signature's LinkEdit bookkeeping."""
    with path.open("rb") as stream:
        image = inspect_macho(stream, path)
        if image is None:
            raise ValueError(f"Expected a Mach-O image: {path}")
        header, _, count, command_size = image
        commands = bytearray(stream.read(command_size))
        require(len(commands) == command_size, f"Truncated Mach-O commands: {path}")
        signature = None
        linkedit = None
        offset = 0
        for _ in range(count):
            require(offset + 8 <= command_size, f"Missing Mach-O command: {path}")
            command, size = struct.unpack_from("<II", commands, offset)
            require(
                size >= 8 and offset + size <= command_size,
                f"Invalid Mach-O command length: {path}",
            )
            if command == 0x1D:  # LC_CODE_SIGNATURE
                require(
                    size == 16 and signature is None,
                    f"Invalid or duplicate Mach-O code signature command: {path}",
                )
                signature = struct.unpack_from("<II", commands, offset + 8)
                # Keep dataoff. Only the signature blob length is expected to change.
                struct.pack_into("<I", commands, offset + 12, 0)
            elif (
                command == 0x19
                and commands[offset + 8 : offset + 24].rstrip(b"\0") == b"__LINKEDIT"
            ):
                require(
                    size >= 72 and linkedit is None, f"Invalid Mach-O LinkEdit: {path}"
                )
                linkedit = struct.unpack_from("<QQ", commands, offset + 40)
                struct.pack_into("<Q", commands, offset + 32, 0)  # virtual size
                struct.pack_into("<Q", commands, offset + 48, 0)  # file size
            offset += size
        require(
            offset == command_size and signature is not None and linkedit is not None,
            f"Mach-O image lacks terminal signature bookkeeping: {path}",
        )
        data_start, data_size = signature
        link_start, link_size = linkedit
        file_size = os.fstat(stream.fileno()).st_size
        require(
            32 + command_size <= link_start <= data_start
            and data_size > 0
            and data_start + data_size == link_start + link_size == file_size,
            f"Mach-O signature is outside its terminal LinkEdit segment: {path}",
        )
        # A real embedded code signature starts with CSMAGIC_EMBEDDED_SIGNATURE.
        stream.seek(data_start)
        require(
            stream.read(4) == bytes.fromhex("fade0cc0"),
            f"Unexpected terminal Mach-O signature data: {path}",
        )
        stream.seek(32 + command_size)
        digest = hashlib.sha256(header + commands)
        remaining = data_start - stream.tell()
        while remaining:
            chunk = stream.read(min(1024 * 1024, remaining))
            require(bool(chunk), f"Truncated Mach-O payload: {path}")
            digest.update(chunk)
            remaining -= len(chunk)
        return digest.hexdigest()


def bundle_executable(info, executable_dir, app):
    require(
        info.is_file() and not info.is_symlink(),
        f"Expected a regular bundle Info.plist: {info.relative_to(app)}",
    )
    with info.open("rb") as stream:
        metadata = plistlib.load(stream)
    name = metadata.get("CFBundleExecutable")
    require(
        isinstance(name, str)
        and name
        and Path(name).parts == (name,)
        and name not in {".", ".."},
        f"Invalid CFBundleExecutable: {info.relative_to(app)}",
    )
    executable = executable_dir / name
    require(
        executable.is_file() and not executable.is_symlink(),
        f"Bundle executable missing: {executable.relative_to(app)}",
    )
    return executable, metadata


def signing_plan(app):
    """Inventory every code target exactly once and order children before containers."""
    app = app_root(app)
    paths = app_paths_for_signing(app)
    machos = {}
    for path in paths:
        if path.is_symlink() or not path.is_file():
            continue
        with path.open("rb") as stream:
            image = inspect_macho(stream, path)
        if image:
            require(
                path.stat().st_nlink == 1,
                f"Signing would mutate a hardlinked code image: {path.relative_to(app)}",
            )
            machos[path] = image[1]
    require(machos.get(app / BACKEND_PATH) == 2, "Missing frozen backend executable")

    covered = set()
    items = []

    def add(target, executable, role):
        require(
            executable in machos and executable not in covered,
            f"Missing or duplicate bundled code image: {executable.relative_to(app)}",
        )
        covered.add(executable)
        entitlements = {
            "electron": [JIT],
            "renderer": [JIT],
            "backend": [JIT, UNSIGNED_EXECUTABLE_MEMORY],
        }.get(role, [])
        items.append(
            {
                "path": target.relative_to(app).as_posix(),
                "executable": executable.relative_to(app).as_posix(),
                "role": role,
                "entitlements": entitlements,
                "hardened_runtime": machos[executable] == 2,
            }
        )

    for bundle in [
        app,
        *(path for path in paths if path.is_dir() and not path.is_symlink()),
    ]:
        if bundle.suffix in {".app", ".xpc", ".plugin", ".bundle", ".appex"}:
            contents = bundle / "Contents"
            executable, metadata = bundle_executable(
                contents / "Info.plist", contents / "MacOS", app
            )
            if bundle == app:
                require(
                    metadata.get("CFBundleIdentifier") == BUNDLE_IDENTIFIER,
                    "Application bundle identifier is not Stingray Explorer's",
                )
                version = macos_application_version(metadata)
                minimum_macos = metadata.get("LSMinimumSystemVersion")
                role = "electron"
            elif bundle.name.endswith(" Helper (Renderer).app"):
                role = "renderer"
            else:
                role = "nested-app"
            require(
                machos.get(executable) == 2,
                f"Bundle launcher is not runnable: {executable}",
            )
            add(bundle, executable, role)
        if bundle.suffix == ".framework":
            versions_dir = bundle / "Versions"
            require(
                versions_dir.is_dir() and not versions_dir.is_symlink(),
                f"Expected a versioned framework: {bundle.relative_to(app)}",
            )
            versions = [
                path
                for path in versions_dir.iterdir()
                if not path.is_symlink() and path.is_dir()
            ]
            require(bool(versions), f"No framework versions: {bundle.relative_to(app)}")
            for directory in sorted(versions):
                executable, _ = bundle_executable(
                    directory / "Resources/Info.plist", directory, app
                )
                require(
                    machos.get(executable) == 6,
                    f"Framework binary is not a dynamic library: {executable}",
                )
                add(directory, executable, "framework")

    for executable, kind in machos.items():
        if executable not in covered:
            role = (
                "backend"
                if executable == app / BACKEND_PATH
                else "native-helper"
                if kind == 2
                else "native-library"
            )
            add(executable, executable, role)
    items.sort(
        key=lambda item: (
            -len(Path(item["path"]).parts) if item["path"] != "." else 0,
            item["path"],
        )
    )
    require(items[-1]["path"] == ".", "Application signature must be produced last")
    return {
        "schema": "stingray-explorer.macos-signing-plan.v1",
        "architecture": "arm64",
        "bundle_id": BUNDLE_IDENTIFIER,
        "version": version,
        "minimum_macos_declared": minimum_macos,
        "targets": items,
    }


def payload_identity(app, plan=None, *, stapled=False):
    """Identify the executable payload and ordinary resources across re-signing."""
    app = app_root(app)
    plan = plan or signing_plan(app)
    executable_paths = {item["executable"] for item in plan["targets"]}
    expected_signature_dirs = {
        "Contents/_CodeSignature",
        *(
            f"{item['path']}/Contents/_CodeSignature"
            for item in plan["targets"]
            if item["role"] in {"renderer", "nested-app"}
        ),
        *(
            f"{item['path']}/_CodeSignature"
            for item in plan["targets"]
            if item["role"] == "framework"
        ),
    }
    resources = app / "Contents/_CodeSignature/CodeResources"
    require(
        resources.is_file() and not resources.is_symlink(), "Missing app resource seal"
    )
    with resources.open("rb") as stream:
        signed_resources = plistlib.load(stream)["files2"]
    evidence = []
    for row in application_manifest(app)["entries"]:
        relative = row["path"]
        if any(
            relative == path or relative == f"{path}/CodeResources"
            for path in expected_signature_dirs
        ):
            continue
        if relative == "Contents/CodeResources" and stapled:
            require(row["kind"] == "file", "Expected a regular stapled ticket")
            continue
        if relative in executable_paths:
            row = {**row, "sha256": unsigned_content_sha256(app / relative)}
            row.pop("size")
        if row.get("resource") == "public-ca-store":
            resource = Path(relative).relative_to("Contents").as_posix()
            sealed_hash = signed_resources.get(resource, {}).get("hash2")
            require(
                isinstance(sealed_hash, bytes) and len(sealed_hash) == 32,
                f"Public CA store is missing the signature's resource hash: {relative}",
            )
            row = {**row, "sha256": sealed_hash.hex()}
        evidence.append(row)
    return evidence


def payload_sha256(app, plan=None, *, stapled=False):
    return object_digest(payload_identity(app, plan, stapled=stapled))


def command_result(arguments, *, cwd, timeout=180):
    return subprocess.run(
        arguments,
        cwd=cwd,
        env=clean_environment(),
        check=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=timeout,
    )


def signature_details(target):
    raw = command_result(
        ["/usr/bin/codesign", "-d", "--verbose=4", target], cwd=target.parent
    )
    fields = {}
    for line in raw.stderr.decode("utf-8", errors="replace").splitlines():
        if "=" in line:
            key, value = line.split("=", 1)
            fields.setdefault(key, value)
    require(
        bool(re.fullmatch(r"[0-9a-f]{40}", fields.get("CDHash", ""))),
        f"Missing signed CodeDirectory hash: {target}",
    )
    return fields


def read_entitlements(target):
    result = command_result(
        ["/usr/bin/codesign", "-d", "--xml", "--entitlements", "-", target],
        cwd=target.parent,
    )
    entitlements = plistlib.loads(result.stdout) if result.stdout else {}
    require(isinstance(entitlements, dict), f"Malformed entitlements: {target}")
    return entitlements


def expected_entitlements(item, rehearsal=False):
    entitlements = {name: True for name in item["entitlements"]}
    if rehearsal and item["hardened_runtime"]:
        # Ad-hoc code has no signing team for hardened-runtime library validation.
        entitlements[DISABLE_LIBRARY_VALIDATION] = True
    return entitlements


def signature_report(app, plan, team_id=None):
    requirement = (
        None
        if team_id is None
        else APPLE_APPLICATION_REQUIREMENT.format(team_id=team_id)
    )
    command_result(
        [
            "/usr/bin/codesign",
            "--verify",
            "--deep",
            "--strict",
            "--all-architectures",
            app,
        ],
        cwd=app.parent,
    )
    rows = []
    for item in plan["targets"]:
        target = app / item["path"]
        check = ["/usr/bin/codesign", "--verify", "--strict", "--all-architectures"]
        if requirement is not None:
            check.append(f"-R={requirement}")
        command_result([*check, target], cwd=app.parent)
        fields = signature_details(target)
        if team_id is None:
            require(
                fields.get("Signature") == "adhoc",
                f"Rehearsal unexpectedly used a Developer ID identity: {item['path']}",
            )
        else:
            require(
                fields.get("TeamIdentifier") == team_id
                and fields.get("Authority", "").startswith("Developer ID Application:")
                and fields.get("Timestamp")
                and fields.get("Timestamp") != "none",
                f"Missing expected Developer ID issuer, team or secure timestamp: {item['path']}",
            )
        flags = fields.get("CodeDirectory v", "")
        require(
            not item["hardened_runtime"]
            or re.search(r"\([^)]*\bruntime\b[^)]*\)", flags),
            f"Missing hardened runtime: {item['path']}",
        )
        entitlements = read_entitlements(target)
        require(
            entitlements == expected_entitlements(item, rehearsal=team_id is None),
            f"Unexpected entitlements on {item['path']}: {sorted(entitlements)}",
        )
        rows.append(
            {
                "path": item["path"],
                "role": item["role"],
                "cdhash": fields["CDHash"],
                "secure_timestamp": fields.get("Timestamp"),
                "entitlements": sorted(entitlements),
            }
        )
    return {
        "type": DEVELOPER_ID if team_id is not None else REHEARSAL,
        "team_id": team_id,
        "cdhash": rows[-1]["cdhash"],
        "deep_strict_verified": True,
        "targets": rows,
    }


def verify_developer_signature(app, team_id):
    native_host()
    assert_team(team_id)
    app = app_root(app)
    return signature_report(app, signing_plan(app), team_id)


def sign_copy(args):
    rehearsal = args.command == "rehearse"
    if not rehearsal:
        require(
            args.authorize_credential_use,
            "Developer ID signing requires --authorize-credential-use",
        )
        assert_team(args.team_id)
        require(
            args.identity.startswith("Developer ID Application: ")
            and args.identity.endswith(f" ({args.team_id})"),
            "Pass an explicit Developer ID Application identity for the selected team",
        )
    native_host()
    require(
        SHA256_RE.fullmatch(args.source_tree_sha256),
        "Expected source application tree SHA-256",
    )
    source = app_root(args.source_app)
    destination = stage_path(args.output_app)
    report = stage_path(args.report)
    require(
        destination.suffix == ".app" and not destination.is_relative_to(source.parent),
        "Use a fresh .app path outside the source application's directory",
    )
    require(
        not report.is_relative_to(source.parent)
        and not report.is_relative_to(destination)
        and report != destination
        and not destination.is_relative_to(report),
        "Signing report must use a fresh separate output outside both app directories",
    )
    original_plan = signing_plan(source)
    before = application_manifest(source)
    require(
        before["sha256"] == args.source_tree_sha256,
        "Source application tree differs from the pinned baseline",
    )
    codesign(source, source.parent)
    payload = payload_identity(source, original_plan)

    destination.parent.mkdir(parents=True, exist_ok=True)
    report.parent.mkdir(parents=True, exist_ok=True)
    destination.mkdir()
    command_result(["/usr/bin/ditto", source, destination], cwd=destination.parent)
    require(
        application_manifest(destination) == before,
        "Staged copy differs from the source app",
    )
    team_id = None if rehearsal else args.team_id
    identity = "-" if rehearsal else args.identity
    with tempfile.TemporaryDirectory(
        prefix="stingray-entitlements-", dir=destination.parent
    ) as temporary:
        for item in original_plan["targets"]:
            command = [
                "/usr/bin/codesign",
                "--force",
                "--sign",
                identity,
                "--timestamp=none" if rehearsal else "--timestamp",
            ]
            if item["hardened_runtime"]:
                command.extend(["--options", "runtime"])
            entitlements = expected_entitlements(item, rehearsal)
            if entitlements:
                plist = Path(temporary) / "entitlements.plist"
                with plist.open("wb") as stream:
                    plistlib.dump(entitlements, stream)
                command.extend(["--entitlements", plist])
            command_result(
                [*command, destination / item["path"]], cwd=destination.parent
            )

    final_plan = signing_plan(destination)
    require(
        final_plan == original_plan
        and payload_identity(destination, final_plan) == payload,
        "Signing changed code payload, ordinary resources or executable modes",
    )
    signature = signature_report(destination, final_plan, team_id)
    require(
        application_manifest(source) == before,
        "Source app changed while signing the copy",
    )
    signed_tree = application_manifest(destination)
    write_json(
        report,
        {
            "schema": SCHEMA,
            "kind": "ad-hoc-rehearsal" if rehearsal else "developer-id",
            "source_app": str(source),
            "source_tree_sha256": before["sha256"],
            "app": str(destination),
            "app_tree_sha256": signed_tree["sha256"],
            "payload_sha256": object_digest(payload),
            "signature": signature,
            "finished_at": utc_now(),
        },
    )


def parser_for_signing():
    from macos_distribution_notary import add_notary_commands

    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(required=True, dest="command")
    for name in ("plan", "verify-signature"):
        command = commands.add_parser(name)
        command.add_argument("--app", required=True, type=Path)
        command.add_argument("--report", required=True, type=Path)
        if name == "verify-signature":
            command.add_argument("--team-id", required=True)
    for name in ("rehearse", "sign"):
        command = commands.add_parser(name)
        command.add_argument("--source-app", required=True, type=Path)
        command.add_argument("--source-tree-sha256", required=True)
        command.add_argument("--output-app", required=True, type=Path)
        command.add_argument("--report", required=True, type=Path)
        if name == "sign":
            command.add_argument("--identity", required=True)
            command.add_argument("--team-id", required=True)
            command.add_argument("--authorize-credential-use", action="store_true")
    add_notary_commands(commands)
    return parser


def main(argv=None):
    from macos_distribution_notary import run_notary_command

    parser = parser_for_signing()
    args = parser.parse_args(argv)
    try:
        if args.command in {"sign", "rehearse"}:
            sign_copy(args)
        elif args.command in {"plan", "verify-signature"}:
            report = stage_path(args.report)
            app = app_root(args.app)
            require(
                not report.is_relative_to(app.parent),
                "Use a report path outside the app's directory",
            )
            if args.command == "plan":
                native_host()
                evidence = signing_plan(app)
                evidence["app_tree_sha256"] = application_manifest(app)["sha256"]
            else:
                evidence = verify_developer_signature(app, args.team_id)
            report.parent.mkdir(parents=True, exist_ok=True)
            write_json(report, evidence)
        else:
            run_notary_command(args)
    except subprocess.CalledProcessError as error:
        # Do not echo argv or unreviewed stdout from credentialed Apple tools.
        detail = (
            error.stderr.decode("utf-8", errors="replace").strip()
            if isinstance(error.stderr, bytes)
            else ""
        )
        if args.command in {"rehearse", "verify-signature"} and detail:
            parser.exit(
                1, f"{args.command}: native tool exited {error.returncode}\n{detail}\n"
            )
        parser.exit(1, f"{args.command}: native tool exited {error.returncode}\n")
    except subprocess.TimeoutExpired:
        parser.exit(1, f"{args.command}: native tool timed out\n")
    except (OSError, ValueError) as error:
        parser.exit(1, f"{args.command}: {error}\n")


if __name__ == "__main__":
    main()
