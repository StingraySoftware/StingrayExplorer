"""Verify that every frozen macOS binary loads only bundled or OS libraries."""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import json
from pathlib import Path, PurePosixPath
import platform
import posixpath
import re
import subprocess

MACHO_MAGICS = {
    bytes.fromhex(value)
    for value in (
        "feedface",
        "cefaedfe",
        "feedfacf",
        "cffaedfe",
        "cafebabe",
        "bebafeca",
        "cafebabf",
        "bfbafeca",
    )
}
DEPENDENCY_COMMANDS = {
    "LC_LOAD_DYLIB",
    "LC_LOAD_WEAK_DYLIB",
    "LC_REEXPORT_DYLIB",
    "LC_LOAD_UPWARD_DYLIB",
    "LC_LAZY_LOAD_DYLIB",
}
SYSTEM_ROOTS = (PurePosixPath("/usr/lib"), PurePosixPath("/System/Library"))


@dataclass(frozen=True)
class BinaryImage:
    path: Path
    dependencies: tuple[str, ...]
    rpaths: tuple[str, ...]
    architectures: tuple[str, ...]
    is_dylib: bool


def parse_load_commands(text):
    dependencies = []
    rpaths = []
    is_dylib = False
    for block in re.split(r"Load command \d+\n", text):
        command = re.search(r"\bcmd (LC_\w+)", block)
        if not command:
            continue
        kind = command.group(1)
        is_dylib = is_dylib or kind == "LC_ID_DYLIB"
        if kind not in DEPENDENCY_COMMANDS | {"LC_RPATH"}:
            continue
        value = re.search(r"^\s+(?:name|path) (.+) \(offset \d+\)", block, re.M)
        if value is None:
            raise ValueError(f"Malformed Mach-O {kind} command")
        (rpaths if kind == "LC_RPATH" else dependencies).append(value.group(1))
    return tuple(dependencies), tuple(rpaths), is_dylib


def is_system_path(path):
    # Mach-O install names always use POSIX syntax, even when the lexical
    # dependency audit is exercised on another host.
    path = PurePosixPath(posixpath.normpath(str(path)))
    return path.is_absolute() and any(
        path.is_relative_to(root) for root in SYSTEM_ROOTS
    )


def _contained(path, bundle, *, required):
    try:
        resolved = path.resolve(strict=required)
    except (OSError, RuntimeError) as error:
        raise ValueError(f"Missing or invalid bundled library: {path}") from error
    if not resolved.is_relative_to(bundle):
        raise ValueError(f"Mach-O path leaves the frozen bundle: {path}")
    return resolved


def resolve_rpath(value, image, executable, bundle):
    if value == "@loader_path" or value.startswith("@loader_path/"):
        path = image.parent / value.removeprefix("@loader_path").lstrip("/")
    elif value == "@executable_path" or value.startswith("@executable_path/"):
        path = executable.parent / value.removeprefix("@executable_path").lstrip("/")
    elif is_system_path(value):
        # Shared-cache paths are install-name metadata, not disk lookups.
        return PurePosixPath(value)
    else:
        # Even an absolute path inside today's bundle would break relocation.
        raise ValueError(f"Non-relocatable or unsupported Mach-O RPATH: {value}")
    return _contained(path, bundle, required=False)


def resolve_dependency(value, image, executable, bundle, rpaths):
    if is_system_path(value):
        # macOS may supply this from the dyld shared cache without a disk file.
        return None
    if value.startswith("@loader_path/"):
        candidate = image.parent / value.removeprefix("@loader_path/")
    elif value.startswith("@executable_path/"):
        candidate = executable.parent / value.removeprefix("@executable_path/")
    elif value.startswith("@rpath/"):
        suffix = value.removeprefix("@rpath/")
        for directory in rpaths:
            if is_system_path(directory):
                continue
            candidate = _contained(directory / suffix, bundle, required=False)
            if candidate.is_file():
                return _contained(candidate, bundle, required=True)
        raise ValueError(f"Unresolved Mach-O dependency {value} in {image}")
    else:
        raise ValueError(f"Non-relocatable or unsupported Mach-O dependency: {value}")
    candidate = _contained(candidate, bundle, required=True)
    if not candidate.is_file():
        raise ValueError(f"Bundled dependency is not a file: {candidate}")
    return candidate


def _inspect_binary(path):
    commands = subprocess.check_output(["/usr/bin/otool", "-l", str(path)], text=True)
    architectures = subprocess.check_output(
        ["/usr/bin/lipo", "-archs", str(path)], text=True
    )
    dependencies, rpaths, is_dylib = parse_load_commands(commands)
    return BinaryImage(
        path, dependencies, rpaths, tuple(architectures.split()), is_dylib
    )


def audit_macos_bundle(directory: Path):
    """Check every Mach-O slice and each loader's inherited run-path stack.

    Python extension modules are independent dlopen roots. Dylib dependencies
    inherit the run-path stack of their importing loader. Unreferenced dylibs
    are audited as additional ctypes/dlopen roots rather than silently skipped.
    """
    bundle = directory.resolve(strict=True)
    executable = bundle / "stingray-backend"
    if not executable.is_file():
        raise ValueError("Frozen backend executable is missing")
    expected_architecture = {"aarch64": "arm64", "AMD64": "x86_64"}.get(
        platform.machine(), platform.machine()
    )
    candidates = []
    for path in bundle.rglob("*"):
        if (
            not path.is_file()
            or path.is_symlink()
            or path.suffix.lower() in {".pem", ".key", ".p12", ".pfx"}
            or path.name == ".env"
            or path.name.startswith(".env.")
        ):
            continue
        with path.open("rb") as stream:
            if stream.read(4) in MACHO_MAGICS:
                candidates.append(path)
    with ThreadPoolExecutor(max_workers=4) as pool:
        images = {image.path: image for image in pool.map(_inspect_binary, candidates)}
    if executable not in images:
        raise ValueError("Frozen backend launcher is not Mach-O")
    own_rpaths = {}
    for image in images.values():
        if expected_architecture not in image.architectures:
            raise ValueError(
                f"Wrong native architecture in {image.path}: {image.architectures}"
            )
        own_rpaths[image.path] = tuple(
            resolve_rpath(value, image.path, executable, bundle)
            for value in image.rpaths
        )

    visited = set()
    visited_images = set()
    main_rpaths = own_rpaths[executable]

    def visit(path, inherited):
        stack = tuple(dict.fromkeys((*own_rpaths[path], *inherited)))
        context = (path, stack)
        if context in visited:
            return
        if len(visited) > 20_000:
            raise ValueError("Mach-O loader graph exceeds supported complexity")
        visited.add(context)
        visited_images.add(path)
        image = images[path]
        for value in image.dependencies:
            dependency = resolve_dependency(value, path, executable, bundle, stack)
            if dependency is not None:
                if dependency not in images:
                    raise ValueError(
                        f"Bundled dependency is not a Mach-O image: {dependency}"
                    )
                visit(dependency, stack)

    for image in images.values():
        if not image.is_dylib:
            visit(image.path, main_rpaths)
    for path in images:
        if path not in visited_images:
            visit(path, main_rpaths)

    system_dependencies = sum(
        is_system_path(value)
        for image in images.values()
        for value in image.dependencies
    )
    dependencies = sum(len(image.dependencies) for image in images.values())
    return {
        "status": "passed",
        "architecture": expected_architecture,
        "mach_o_files": len(images),
        "dependency_edges": dependencies,
        "system_dependency_edges": system_dependencies,
        "bundled_dependency_edges": dependencies - system_dependencies,
        "rpaths": sum(len(image.rpaths) for image in images.values()),
        "loader_contexts": len(visited),
        "host_absolute_references": 0,
        "unresolved_references": 0,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--output", type=Path)
    arguments = parser.parse_args()
    report = audit_macos_bundle(arguments.directory)
    text = json.dumps(report, indent=2) + "\n"
    if arguments.output:
        arguments.output.write_text(text)
    print(text, end="")


if __name__ == "__main__":
    main()
