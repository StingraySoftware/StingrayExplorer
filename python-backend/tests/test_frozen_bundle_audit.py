"""Portable path fixtures for the macOS native dependency closure audit."""

import importlib.util
import os
from pathlib import Path, PurePosixPath
import sys

import pytest


module_path = Path(__file__).resolve().parents[2] / "scripts" / "audit_frozen_bundle.py"
spec = importlib.util.spec_from_file_location("audit_frozen_bundle", module_path)
audit = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = audit
spec.loader.exec_module(audit)


def test_load_commands_distinguish_install_id_from_actual_dependencies():
    commands = """Load command 0
 cmd LC_ID_DYLIB
 name @rpath/self.dylib (offset 24)
Load command 1
 cmd LC_LOAD_DYLIB
 name @rpath/science.dylib (offset 24)
Load command 2
 cmd LC_LOAD_WEAK_DYLIB
 name /System/Library/Frameworks/Accelerate.framework/Accelerate (offset 24)
Load command 3
 cmd LC_RPATH
 path @loader_path/../lib (offset 12)
"""
    assert audit.parse_load_commands(commands) == (
        (
            "@rpath/science.dylib",
            "/System/Library/Frameworks/Accelerate.framework/Accelerate",
        ),
        ("@loader_path/../lib",),
        True,
    )


@pytest.mark.parametrize(
    "value",
    [
        "/opt/homebrew/lib/science.dylib",
        "/Users/build/.pixi/lib/science.dylib",
        "science.dylib",
    ],
)
def test_host_absolute_and_working_directory_dependencies_are_refused(tmp_path, value):
    with pytest.raises(ValueError, match="Non-relocatable"):
        audit.resolve_dependency(
            value, tmp_path / "module.so", tmp_path / "backend", tmp_path, ()
        )


def test_loader_executable_and_inherited_rpaths_resolve_inside_bundle(tmp_path):
    library_directory = tmp_path / "_internal"
    module_directory = library_directory / "package"
    module_directory.mkdir(parents=True)
    target = library_directory / "science.dylib"
    target.write_bytes(b"fixture")
    module = module_directory / "module.so"
    executable = tmp_path / "backend"
    inherited = audit.resolve_rpath(
        "@loader_path/_internal", executable, executable, tmp_path
    )
    system_rpath = audit.resolve_rpath(
        "/System/Library/Frameworks", module, executable, tmp_path
    )
    assert system_rpath == PurePosixPath("/System/Library/Frameworks")
    assert audit.is_system_path(system_rpath)
    assert (
        audit.resolve_dependency(
            "@loader_path/../science.dylib", module, executable, tmp_path, ()
        )
        == target
    )
    assert (
        audit.resolve_dependency(
            "@executable_path/_internal/science.dylib", module, executable, tmp_path, ()
        )
        == target
    )
    assert (
        audit.resolve_dependency(
            "@rpath/science.dylib", module, executable, tmp_path,
            (system_rpath, inherited),
        )
        == target
    )
    with pytest.raises(ValueError, match="Unresolved"):
        audit.resolve_dependency(
            "@rpath/absent.dylib", module, executable, tmp_path, (inherited,)
        )


@pytest.mark.parametrize(
    "value",
    [
        "/opt/homebrew/lib",
        "/Users/build/.pixi/lib",
        "@loader_path/../outside",
        "../lib",
    ],
)
def test_rpath_cannot_supply_host_libraries_or_escape_bundle(tmp_path, value):
    with pytest.raises(ValueError, match="Non-relocatable|leaves"):
        audit.resolve_rpath(
            value, tmp_path / "module.so", tmp_path / "backend", tmp_path
        )


@pytest.mark.skipif(os.name == "nt", reason="Windows symlinks require extra privileges")
def test_dependency_symlink_cannot_escape_bundle(tmp_path):
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    external = tmp_path / "outside.dylib"
    external.write_bytes(b"host dependency")
    (bundle / "science.dylib").symlink_to(external)
    with pytest.raises(ValueError, match="leaves"):
        audit.resolve_dependency(
            "@loader_path/science.dylib",
            bundle / "module.so",
            bundle / "backend",
            bundle,
            (),
        )


def test_system_frameworks_do_not_require_shared_cache_files_on_disk(tmp_path):
    assert (
        audit.resolve_dependency(
            "/usr/lib/libSystem.B.dylib",
            tmp_path / "module.so",
            tmp_path / "backend",
            tmp_path,
            (),
        )
        is None
    )
    assert (
        audit.resolve_dependency(
            "/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation",
            tmp_path / "module.so",
            tmp_path / "backend",
            tmp_path,
            (),
        )
        is None
    )
    assert not audit.is_system_path("/usr/library/host.dylib")
    assert not audit.is_system_path("/System/LibraryElsewhere/host.dylib")
    assert not audit.is_system_path("/usr/lib/../../opt/homebrew/lib/host.dylib")
    assert not audit.is_system_path("/System/Library/../../Users/build/host.dylib")
    assert not audit.is_system_path(r"C:\System\Library\host.dylib")
    assert not audit.is_system_path(r"\System\Library\host.dylib")
