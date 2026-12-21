"""Freeze the active, locked scientific runtime without changing that runtime."""

from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import platform
import stat
import struct
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "python-backend"
PYINSTALLER_VERSION = "6.22.3"
PUBLIC_CA_STORES = {
    "_internal/botocore/cacert.pem",
    "_internal/certifi/cacert.pem",
}


def windows_pe_architecture(executable: Path) -> str:
    """Read the actual 64-bit Windows image machine, including in emulation."""
    with executable.open("rb") as stream:
        dos_header = stream.read(64)
        if len(dos_header) != 64 or dos_header[:2] != b"MZ":
            raise ValueError(f"Invalid DOS executable header: {executable}")
        pe_offset = struct.unpack_from("<I", dos_header, 60)[0]
        if pe_offset < len(dos_header):
            raise ValueError(f"Invalid PE header offset: {executable}")
        stream.seek(pe_offset)
        pe_header = stream.read(24)
        if len(pe_header) != 24 or pe_header[:4] != b"PE\0\0":
            raise ValueError(f"Invalid PE executable header: {executable}")
        machine, sections, _, _, _, optional_size, _ = struct.unpack_from(
            "<HHIIIHH", pe_header, 4
        )
        architecture = {0x8664: "AMD64", 0xAA64: "ARM64"}.get(machine)
        if architecture is None:
            raise ValueError(
                f"Unsupported Windows PE machine 0x{machine:04x}: {executable}"
            )
        optional_header = stream.read(optional_size)
        if (
            sections == 0
            or optional_size < 2
            or len(optional_header) != optional_size
            or struct.unpack_from("<H", optional_header)[0] != 0x20B
            or stream.tell() + sections * 40 > executable.stat().st_size
        ):
            raise ValueError(f"Invalid 64-bit PE image headers: {executable}")
    return architecture


def linux_elf_architecture(executable: Path) -> str:
    """Read the actual native 64-bit Linux executable machine."""
    with executable.open("rb") as stream:
        header = stream.read(64)
        size = os.fstat(stream.fileno()).st_size
    if len(header) != 64 or header[:7] != b"\x7fELF\x02\x01\x01":
        raise ValueError(f"Invalid little-endian 64-bit ELF header: {executable}")
    image_type, machine, version = struct.unpack_from("<HHI", header, 16)
    architecture = {62: "x86_64", 183: "aarch64"}.get(machine)
    if architecture is None:
        raise ValueError(f"Unsupported Linux ELF machine {machine}: {executable}")
    program_offset = struct.unpack_from("<Q", header, 32)[0]
    header_size, program_entry_size, program_count = struct.unpack_from(
        "<HHH", header, 52
    )
    if (
        image_type not in {2, 3}  # Executable or position-independent executable.
        or version != 1
        or header_size != 64
        or program_entry_size != 56
        or program_count == 0
        or program_offset < header_size
        or program_offset + program_entry_size * program_count > size
    ):
        raise ValueError(f"Invalid 64-bit ELF executable headers: {executable}")
    return architecture


def runtime_architecture(executable: Path | None = None) -> str:
    """Identify the scientific process ABI, rather than an emulation host."""
    if sys.platform == "win32":
        return windows_pe_architecture(executable or Path(sys.executable))
    if sys.platform == "linux":
        return linux_elf_architecture(executable or Path(sys.executable))
    return platform.machine()


def validate_frozen_architecture(receipt, executable: Path) -> None:
    """Require the receipt, active interpreter and frozen launcher to agree."""
    expected = runtime_architecture()
    actual = runtime_architecture(executable)
    if (
        receipt.get("platform") != sys.platform
        or receipt.get("architecture") != expected
        or actual != expected
    ):
        raise ValueError(
            f"Frozen platform/architecture must match the active scientific runtime "
            f"({sys.platform}/{expected}); receipt reports "
            f"{receipt.get('platform')}/{receipt.get('architecture')}, "
            f"launcher reports {actual}"
        )
    if sys.platform == "win32" and expected == "ARM64":
        from windows_arm64_runtime import validate_native_frozen_images

        validate_native_frozen_images(executable.parent)


def normalize_frozen_bundle_modes(directory: Path) -> None:
    """Match the public distribution modes for newly generated POSIX files."""
    if os.name != "posix":
        return
    for path in directory.rglob("*"):
        information = path.lstat()
        if (
            not stat.S_ISREG(information.st_mode)
            or path == directory / "build-receipt.json"
        ):
            continue
        mode = stat.S_IMODE(information.st_mode)
        if mode & 0o7022 or not mode & stat.S_IRUSR:
            raise ValueError(f"Unsafe generated frozen file mode {mode:o}: {path}")
        if mode & 0o111 or mode == 0o644:
            continue
        # Electron's resource copy assigns public read permissions to these
        # nonexecutable files. A restrictive build umask must not produce a
        # receipt for different permissions. Never chmod a linked source.
        if information.st_nlink != 1:
            raise ValueError(f"Cannot normalize a hardlinked frozen file: {path}")
        path.chmod(0o644, follow_symlinks=False)


def is_public_ca_store(path, directory):
    if path.suffix.lower() not in {".pem", ".key"}:
        return False
    if path.relative_to(directory).as_posix() not in PUBLIC_CA_STORES:
        raise ValueError(f"Unexpected PEM or key file in frozen bundle: {path}")
    return True


def runtime_distributions():
    return sorted(
        [distribution.metadata["Name"], distribution.version]
        for distribution in importlib.metadata.distributions()
        if distribution.metadata["Name"]
    )


def backend_sources():
    sources = [
        BACKEND / "stingray-backend.spec",
        BACKEND / "requirements-build.txt",
        ROOT / "scripts" / "build_backend.py",
        ROOT / "scripts" / "audit_frozen_bundle.py",
        ROOT / "scripts" / "packaging_capabilities.py",
        ROOT / "pixi.lock",
    ]
    sources.extend(
        path
        for path in BACKEND.rglob("*.py")
        if not {"build", "dist", "tests", "__pycache__"}.intersection(
            path.relative_to(BACKEND).parts
        )
    )
    if sys.platform == "win32" and runtime_architecture() == "ARM64":
        from windows_arm64_runtime import declared_inputs

        sources.extend(path for path in declared_inputs() if path not in sources)
    return sorted(sources)


def source_digest():
    digest = hashlib.sha256()
    for path in backend_sources():
        digest.update(path.relative_to(ROOT).as_posix().encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()


def bundle_digest(directory):
    """Cover supporting libraries and symlinks as well as the launcher."""
    digest = hashlib.sha256()
    bundle_root = directory.resolve()
    for path in sorted(directory.rglob("*")):
        if path == directory / "build-receipt.json" or not (
            path.is_file() or path.is_symlink()
        ):
            continue
        digest.update(path.relative_to(directory).as_posix().encode())
        digest.update(str(stat.S_IMODE(path.lstat().st_mode)).encode())
        if path.is_symlink():
            try:
                target = path.resolve(strict=True)
            except (OSError, RuntimeError) as error:
                raise ValueError(f"Invalid frozen bundle symlink: {path}") from error
            if not target.is_relative_to(bundle_root):
                raise ValueError(f"Frozen bundle symlink leaves the bundle: {path}")
            digest.update(b"symlink:")
            digest.update(os.readlink(path).encode())
        elif is_public_ca_store(path, directory):
            # Public CA stores are copied by PyInstaller and sealed by macOS
            # signing. Keep their entries without opening PEM files.
            digest.update(f"public-ca-store:{path.stat().st_size}".encode())
        else:
            if (
                path.name == ".env"
                or path.name.startswith(".env.")
                or path.suffix.lower() in {".p12", ".pfx"}
            ):
                raise ValueError(
                    f"Unexpected environment file in frozen bundle: {path}"
                )
            digest.update(path.read_bytes())
    return digest.hexdigest()


def build_backend(
    tools_directory: Path,
    force=False,
    dist_directory: Path = BACKEND / "dist",
    work_directory: Path = BACKEND / "build" / "pyinstaller",
):
    from packaging_capabilities import optional_native_capabilities

    executable = (
        dist_directory
        / "stingray-backend"
        / ("stingray-backend.exe" if sys.platform == "win32" else "stingray-backend")
    )
    receipt_path = executable.parent / "build-receipt.json"
    native_runtime_sha256 = None
    if sys.platform == "win32" and runtime_architecture() == "ARM64":
        from windows_arm64_runtime import FREEZE_TOOLS, verify_native_runtime

        native_runtime_sha256 = verify_native_runtime()
        if tools_directory.resolve() != FREEZE_TOOLS.resolve(strict=True):
            raise ValueError(
                "Use the verified native Windows ARM64 freeze-tool directory"
            )
    digest = source_digest()
    versions = {
        name: importlib.metadata.version(name)
        for name in (
            "stingray",
            "numpy",
            "scipy",
            "emcee",
            "astropy",
            "numba",
            "llvmlite",
            "pandas",
            "tables",
            "h5py",
            "fastapi",
            "pydantic",
            "psutil",
        )
    }
    pinned_tools = {
        line.split("==", 1)[0]: line.split("==", 1)[1]
        for line in (BACKEND / "requirements-build.txt").read_text().splitlines()
        if "==" in line and not line.startswith("#")
    }
    expected = {
        "schema": "stingray-explorer.frozen-backend.v1",
        "stage": "PyInstaller bundle before Electron signing",
        "source_sha256": digest,
        "python": platform.python_version(),
        "platform": sys.platform,
        "architecture": runtime_architecture(),
        "versions": versions,
        "runtime_distributions": runtime_distributions(),
        "pyinstaller": PYINSTALLER_VERSION,
        "build_tools": pinned_tools,
        "optional_native_capabilities": optional_native_capabilities(),
        "entry": "frozen_main.py",
        "layout": "onedir/_internal",
        "context_aware_warnings": True,
    }
    if sys.platform == "win32":
        expected["host_architecture"] = platform.machine()
    if native_runtime_sha256 is not None:
        expected["windows_arm64_runtime_sha256"] = native_runtime_sha256
    if not force and executable.is_file() and receipt_path.is_file():
        existing = json.loads(receipt_path.read_text())
        if all(existing.get(key) == value for key, value in expected.items()):
            actual = hashlib.sha256(executable.read_bytes()).hexdigest()
            if existing.get("executable_sha256") == actual and existing.get(
                "bundle_sha256"
            ) == bundle_digest(executable.parent):
                validate_frozen_architecture(existing, executable)
                print(f"Frozen backend is current: {executable}", flush=True)
                return executable

    tools_directory.mkdir(parents=True, exist_ok=True)
    environment = dict(os.environ)
    # Do not inherit an unrelated PYTHONPATH into analysis or read environment files.
    environment["PYTHONPATH"] = str(tools_directory)
    probe_code = (
        "import importlib.metadata,json; "
        f"print(json.dumps({{name:importlib.metadata.version(name) for name in {list(pinned_tools)!r}}}))"
    )
    tool_probe = subprocess.run(
        [sys.executable, "-c", probe_code],
        env=environment,
        text=True,
        capture_output=True,
        check=False,
    )
    if tool_probe.returncode or json.loads(tool_probe.stdout) != pinned_tools:
        if native_runtime_sha256 is not None:
            raise RuntimeError(
                "The verified native Windows ARM64 freeze tools changed during setup"
            )
        subprocess.run(
            [
                sys.executable,
                "-m",
                "pip",
                "install",
                "--disable-pip-version-check",
                "--no-input",
                "--keyring-provider",
                "disabled",
                "--upgrade",
                "--target",
                str(tools_directory),
                "-r",
                str(BACKEND / "requirements-build.txt"),
            ],
            check=True,
            env=dict(os.environ, PIP_CONFIG_FILE=os.devnull),
        )
    print(
        f"Freezing {sys.executable} for {sys.platform}/{expected['architecture']}",
        flush=True,
    )
    subprocess.run(
        [
            sys.executable,
            "-m",
            "PyInstaller",
            "--noconfirm",
            "--distpath",
            str(dist_directory),
            "--workpath",
            str(work_directory),
            str(BACKEND / "stingray-backend.spec"),
        ],
        cwd=BACKEND,
        env=environment,
        check=True,
    )
    if source_digest() != digest:
        raise RuntimeError(
            "Backend sources changed while freezing. Re-run the build before packaging."
        )
    if runtime_distributions() != expected["runtime_distributions"]:
        raise RuntimeError("Scientific runtime dependencies changed while freezing.")
    if (
        sys.platform == "win32"
        and expected["architecture"] == "AMD64"
        and optional_native_capabilities() != expected["optional_native_capabilities"]
    ):
        raise RuntimeError("Native Windows AMD64 optional capabilities changed while freezing.")
    if (
        native_runtime_sha256 is not None
        and verify_native_runtime() != native_runtime_sha256
    ):
        raise RuntimeError(
            "Native Windows ARM64 runtime provenance changed while freezing."
        )
    normalize_frozen_bundle_modes(executable.parent)
    validate_frozen_architecture(expected, executable)
    if sys.platform == "darwin":
        from audit_frozen_bundle import audit_macos_bundle

        expected["macho_closure"] = audit_macos_bundle(executable.parent)
    expected["executable_sha256"] = hashlib.sha256(executable.read_bytes()).hexdigest()
    expected["bundle_sha256"] = bundle_digest(executable.parent)
    expected["file_count"] = sum(
        path.is_file() for path in executable.parent.rglob("*")
    )
    expected["bundle_bytes"] = sum(
        path.stat().st_size for path in executable.parent.rglob("*") if path.is_file()
    )
    receipt_path.write_text(json.dumps(expected, indent=2) + "\n")
    print(f"Frozen backend receipt: {receipt_path}", flush=True)
    return executable


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--tools-directory", type=Path, default=BACKEND / "build" / "tooling"
    )
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--dist-directory", type=Path, default=BACKEND / "dist")
    parser.add_argument(
        "--work-directory", type=Path, default=BACKEND / "build" / "pyinstaller"
    )
    arguments = parser.parse_args()
    build_backend(
        arguments.tools_directory.resolve(),
        arguments.force,
        arguments.dist_directory.resolve(),
        arguments.work_directory.resolve(),
    )


if __name__ == "__main__":
    main()
