"""Prepare the explicit native Windows ARM64 scientific runtime from official locked inputs."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import urllib.request
import zipfile

from windows_arm64_runtime import (
    BINARY_LOCK,
    BUILT_WHEELS,
    CACHE,
    DEV_LOCK,
    FREEZE_TOOL_LOCK,
    FREEZE_TOOLS,
    RECEIPT,
    ROOT,
    SOURCE_ARCHIVES,
    SOURCE_BUILD_LOCK,
    WHEELS,
    built_wheels,
    freeze_tooling_identity,
    official_sources,
    official_wheels,
    receipt_document,
    require_native_interpreter,
    sha256,
    source_manifest,
    verify_native_runtime,
)

SOURCE_STAGES = ("pyerfa", "hdf5", "tables", "repair", "notices")


def run(command):
    subprocess.run([str(value) for value in command], check=True)


def pip(*arguments):
    run(
        [
            sys.executable,
            "-m",
            "pip",
            "--isolated",
            "--disable-pip-version-check",
            "--no-input",
            "--no-cache-dir",
            "--keyring-provider",
            "disabled",
            *arguments,
        ]
    )


def acquire_sources():
    for item in source_manifest().values():
        path = SOURCE_ARCHIVES / item["filename"]
        if path.exists():
            if sha256(path) != item["sha256"]:
                raise ValueError(
                    f"Preserved official source archive changed: {path.name}"
                )
            continue
        # All URLs and hashes are part of the checked-in native recipe. Never
        # fall back to another index or source when an upstream input fails.
        with tempfile.NamedTemporaryFile(
            dir=SOURCE_ARCHIVES, suffix=".part", delete=False
        ) as temporary:
            part = Path(temporary.name)
            try:
                with urllib.request.urlopen(item["url"], timeout=120) as response:
                    shutil.copyfileobj(response, temporary)
            except BaseException:
                temporary.close()
                part.unlink(missing_ok=True)
                raise
        try:
            if sha256(part) != item["sha256"]:
                raise ValueError(
                    f"Official upstream source checksum mismatch: {path.name}"
                )
            # This setup command is Windows-native; rename refuses overwrite
            # there, retaining any independently preserved source archive.
            part.rename(path)
        finally:
            part.unlink(missing_ok=True)


def prepare():
    for directory in (WHEELS, SOURCE_ARCHIVES):
        directory.mkdir(parents=True, exist_ok=True)
    acquire_sources()
    download = [
        "download",
        "--index-url",
        "https://pypi.org/simple",
        "--require-hashes",
        "--no-deps",
        "--only-binary=:all:",
        "--dest",
        WHEELS,
    ]

    def acquire_wheels(*locks):
        filenames = {
            line.removeprefix("# ")
            for lock in locks
            for line in lock.read_text(encoding="utf-8").splitlines()
            if line.startswith("# ") and line.endswith(".whl")
        }
        if not filenames:
            raise ValueError("Exact native wheel filenames are missing from the locks")
        if any(not (WHEELS / filename).is_file() for filename in filenames):
            pip(*download, *(value for lock in locks for value in ("-r", lock)))

    acquire_wheels(BINARY_LOCK, SOURCE_BUILD_LOCK, DEV_LOCK)
    # The independent freeze tooling intentionally pins a different packaging
    # version from the scientific runtime, so resolve its lock independently.
    acquire_wheels(FREEZE_TOOL_LOCK)
    pip(
        "install",
        "--force-reinstall",
        "--no-index",
        "--find-links",
        WHEELS,
        "--require-hashes",
        "--no-deps",
        "--only-binary=:all:",
        "-r",
        BINARY_LOCK,
    )
    official_wheels()


def verify_source_wheel_architecture(path):
    native_extensions = 0
    with zipfile.ZipFile(path) as wheel:
        for member in wheel.infolist():
            suffix = Path(member.filename).suffix.lower()
            if suffix not in {".pyd", ".dll", ".exe"}:
                continue
            with wheel.open(member) as stream:
                dos = stream.read(64)
                if len(dos) != 64 or dos[:2] != b"MZ":
                    raise ValueError(
                        f"Invalid native source-wheel DOS header: {member.filename}"
                    )
                stream.seek(struct.unpack_from("<I", dos, 60)[0])
                pe = stream.read(26)
            if (
                len(pe) != 26
                or pe[:4] != b"PE\0\0"
                or struct.unpack_from("<H", pe, 4)[0] != 0xAA64
                or struct.unpack_from("<H", pe, 24)[0] != 0x20B
            ):
                raise ValueError(f"Source-wheel image is not ARM64: {member.filename}")
            native_extensions += suffix == ".pyd"
    if not native_extensions:
        raise ValueError(f"No native ARM64 extension in source wheel {path.name}")


def complete():
    official_sources()
    requirements = []
    for item in built_wheels().values():
        path = BUILT_WHEELS / item["filename"]
        verify_source_wheel_architecture(path)
        requirements.append(f"{path.as_uri()} --hash=sha256:{item['sha256']}")
    local_lock = CACHE / "source-wheels.lock"
    content = "\n".join(requirements) + "\n"
    if local_lock.exists():
        if local_lock.read_text(encoding="utf-8") != content:
            raise ValueError("Preserved local source-wheel lock changed")
    else:
        with local_lock.open("x", encoding="utf-8") as stream:
            stream.write(content)
    pip(
        "install",
        "--force-reinstall",
        "--no-index",
        "--no-deps",
        "--require-hashes",
        "--only-binary=:all:",
        "-r",
        local_lock,
    )
    pip("check")
    if FREEZE_TOOLS.exists():
        freeze_tooling_identity()
    else:
        pip(
            "install",
            "--no-index",
            "--find-links",
            WHEELS,
            "--require-hashes",
            "--no-deps",
            "--only-binary=:all:",
            "--target",
            FREEZE_TOOLS,
            "-r",
            FREEZE_TOOL_LOCK,
        )
    document = receipt_document()
    with RECEIPT.open("x", encoding="utf-8") as stream:
        json.dump(document, stream, indent=2)
        stream.write("\n")
    print(f"Verified native Windows ARM64 runtime: {RECEIPT}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "stage",
        nargs="?",
        choices=("all", "prepare", *SOURCE_STAGES, "complete", "verify"),
        default="all",
    )
    stage = parser.parse_args().stage
    require_native_interpreter()
    os.environ["PIP_CONFIG_FILE"] = os.devnull
    if RECEIPT.exists() or stage == "verify":
        if stage not in {"all", "complete", "verify"}:
            raise ValueError(
                "The native Windows ARM64 setup is already sealed; use verify"
            )
        print(f"Verified Windows ARM64 setup receipt {verify_native_runtime()}")
        return
    if stage == "all":
        stages = ("prepare", *SOURCE_STAGES, "complete")
    else:
        stages = (stage,)
    for selected in stages:
        if selected == "prepare":
            prepare()
        elif selected == "complete":
            complete()
        else:
            run(
                [
                    sys.executable,
                    "-B",
                    ROOT / "scripts" / "windows_arm64_source_build.py",
                    selected,
                ]
            )


if __name__ == "__main__":
    main()
