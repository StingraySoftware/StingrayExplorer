"""Independent integrity checks for native scientific packaging inputs."""

import hashlib
import importlib.util
import os
import subprocess
import sys
import sysconfig
from pathlib import Path

import pytest


path = Path(__file__).resolve().parents[2] / "scripts" / "build_backend.py"
spec = importlib.util.spec_from_file_location("build_backend", path)
build_backend = importlib.util.module_from_spec(spec)
spec.loader.exec_module(build_backend)
capability_path = path.with_name("packaging_capabilities.py")
capability_spec = importlib.util.spec_from_file_location(
    "packaging_capabilities", capability_path
)
capabilities = importlib.util.module_from_spec(capability_spec)
capability_spec.loader.exec_module(capabilities)


def test_bundle_integrity_covers_library_mutation_and_removal(tmp_path):
    (tmp_path / "stingray-backend").write_bytes(b"launcher unchanged")
    internal = tmp_path / "_internal"
    internal.mkdir()
    library = internal / "libpython3.14.dylib"
    library.write_bytes(b"original scientific dependency")
    before = build_backend.bundle_digest(tmp_path)
    library.write_bytes(b"tampered scientific dependency")
    assert build_backend.bundle_digest(tmp_path) != before
    library.write_bytes(b"original scientific dependency")
    assert build_backend.bundle_digest(tmp_path) == before
    library.unlink()
    assert build_backend.bundle_digest(tmp_path) != before


@pytest.mark.skipif(os.name == "nt", reason="Windows symlinks require extra privileges")
def test_bundle_integrity_covers_symlink_target_but_excludes_own_receipt(tmp_path):
    first = tmp_path / "first"
    second = tmp_path / "second"
    first.write_bytes(b"same")
    second.write_bytes(b"same")
    link = tmp_path / "current"
    link.symlink_to("first")
    before = build_backend.bundle_digest(tmp_path)
    (tmp_path / "build-receipt.json").write_text('{"self": "excluded"}')
    assert build_backend.bundle_digest(tmp_path) == before
    nested = tmp_path / "_internal"
    nested.mkdir()
    (nested / "build-receipt.json").write_text('{"runtime": "included"}')
    assert build_backend.bundle_digest(tmp_path) != before
    (nested / "build-receipt.json").unlink()
    nested.rmdir()
    link.unlink()
    link.symlink_to("second")
    assert build_backend.bundle_digest(tmp_path) != before


@pytest.mark.skipif(
    os.name == "nt", reason="Windows does not expose POSIX executable modes"
)
def test_bundle_integrity_covers_lost_executable_permissions(tmp_path):
    launcher = tmp_path / "stingray-backend"
    launcher.write_bytes(b"same launcher")
    launcher.chmod(0o755)
    before = build_backend.bundle_digest(tmp_path)
    launcher.chmod(0o644)
    assert build_backend.bundle_digest(tmp_path) != before


@pytest.mark.parametrize("kind", ["external", "dangling", "chain"])
@pytest.mark.skipif(os.name == "nt", reason="Windows symlinks require extra privileges")
def test_frozen_bundle_must_own_every_resolved_symlink(tmp_path, kind):
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    external = tmp_path / "external"
    external.write_bytes(b"not part of the application")
    link = bundle / "library"
    if kind == "dangling":
        link.symlink_to("missing")
    elif kind == "chain":
        (bundle / "middle").symlink_to("../external")
        link.symlink_to("middle")
    else:
        link.symlink_to("../external")
    with pytest.raises(ValueError, match="symlink"):
        build_backend.bundle_digest(bundle)


def test_freeze_inputs_include_build_logic_and_runtime_lock():
    sources = build_backend.backend_sources()
    assert path in sources
    assert path.parents[1] / "pixi.lock" in sources
    assert path.parents[1] / "python-backend" / "frozen_main.py" in sources
    assert not any("tests" in source.parts for source in sources)


def test_optional_plugin_filter_preserves_available_native_providers():
    available = {
        module: {"available": True} for module in capabilities.OPTIONAL_PLUGINS
    }
    entries = [
        "pyarrow/_flight.cpython-314-darwin.so",
        "pyarrow/libarrow_python_flight.2600.dylib",
        "pyarrow/gandiva.cpython-314-darwin.so",
        "numba/np/ufunc/tbbpool.cpython-314-darwin.so",
    ]
    assert not any(
        capabilities.omitted_plugin_entry(entry, available) for entry in entries
    )


def test_unavailable_optional_plugins_do_not_remove_jit_or_data_formats():
    unavailable = {
        module: {"available": False} for module in capabilities.OPTIONAL_PLUGINS
    }
    omitted = [
        "pyarrow/_flight.cpython-314-darwin.so",
        "pyarrow/libarrow_python_flight.2600.dylib",
        "pyarrow/gandiva.cpython-314-darwin.so",
        "numba/np/ufunc/tbbpool.cpython-314-darwin.so",
    ]
    retained = [
        "pyarrow/_parquet.cpython-314-darwin.so",
        "pyarrow/libarrow_python_parquet_encryption.2600.dylib",
        "numba/np/ufunc/omppool.cpython-314-darwin.so",
        "numba/np/ufunc/workqueue.cpython-314-darwin.so",
        "llvmlite/binding/libllvmlite.dylib",
    ]
    assert all(
        capabilities.omitted_plugin_entry(entry, unavailable) for entry in omitted
    )
    assert not any(
        capabilities.omitted_plugin_entry(entry, unavailable) for entry in retained
    )


def test_native_optional_plugin_filter_matches_real_installed_files():
    actual = capabilities.optional_native_capabilities()

    def installed_matching(prefix):
        package = prefix.split("/", 1)[0]
        installed = importlib.util.find_spec(package)
        if installed is None or installed.origin is None:
            return []
        base = Path(installed.origin).parent.parent
        target = base / prefix
        return [
            (file.relative_to(base).as_posix(), file)
            for file in target.parent.glob(target.name + "*")
            if file.is_file()
        ]

    for module, prefixes in capabilities.OPTIONAL_PLUGINS.items():
        for prefix in prefixes:
            for destination, source in installed_matching(prefix):
                assert capabilities.omitted_plugin_entry(destination, actual, source) == (
                    not actual[module]["available"]
                )

    retained = [
        item
        for prefix in ("pyarrow/_parquet", "numba/np/ufunc/workqueue", "llvmlite/binding/libllvmlite")
        for item in installed_matching(prefix)
    ]
    assert retained, "Expected real installed scientific data-format or JIT extensions"
    assert not any(
        capabilities.omitted_plugin_entry(destination, actual, source)
        for destination, source in retained
    )

    if sys.platform != "win32" or sysconfig.get_platform() != "win-amd64":
        assert set(actual) == set(capabilities.OPTIONAL_PLUGINS)
        return

    library_directory = Path(sys.prefix) / "Library" / "bin"
    present = {
        filename
        for filename in capabilities.WINDOWS_OPTIONAL_DLLS
        if (library_directory / filename).is_file()
    }
    flight = Path(sys.prefix) / "Lib" / "site-packages" / capabilities.WINDOWS_FLIGHT_ADAPTER
    expected_native = present | ({capabilities.WINDOWS_FLIGHT_ADAPTER} if flight.is_file() else set())
    assert set(actual) == set(capabilities.OPTIONAL_PLUGINS) | expected_native
    for filename in present:
        source = library_directory / filename
        record = actual[filename]
        with source.open("rb") as stream:
            assert record["source_sha256"] == hashlib.file_digest(stream, "sha256").hexdigest()
        if not record["available"]:
            assert record["missing_provider"] == capabilities.WINDOWS_OPTIONAL_DLLS[filename]
            assert not (library_directory / record["missing_provider"]).exists()
        assert capabilities.omitted_plugin_entry(filename, actual, source) == (
            not record["available"]
        )

    for filename in ("mkl_blacs_lp64.2.dll", "mkl_blacs_ilp64.2.dll", "mkl_rt.2.dll"):
        source = library_directory / filename
        if source.is_file():
            subprocess.run(
                [sys.executable, "-c", "import ctypes,sys; ctypes.WinDLL(sys.argv[1])", str(source)],
                check=True, capture_output=True,
            )
            assert not capabilities.omitted_plugin_entry(filename, actual, source)

    if flight.is_file():
        record = actual[capabilities.WINDOWS_FLIGHT_ADAPTER]
        with flight.open("rb") as stream:
            assert record["source_sha256"] == hashlib.file_digest(stream, "sha256").hexdigest()
        if not record["available"]:
            assert record["missing_provider"] == capabilities.WINDOWS_FLIGHT_PROVIDER
            for directory in (flight.parent, library_directory):
                assert not (directory / record["missing_provider"]).exists()
        assert capabilities.omitted_plugin_entry(
            capabilities.WINDOWS_FLIGHT_ADAPTER, actual, flight
        ) == (not actual["pyarrow.flight"]["available"] and not record["available"])
