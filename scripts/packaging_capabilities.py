"""Preserve source capabilities while omitting unusable optional native plugins."""

import hashlib
import json
from pathlib import Path
import subprocess
import sys
import sysconfig

OPTIONAL_PLUGINS = {
    "pyarrow.flight": ("pyarrow/_flight", "pyarrow/libarrow_python_flight"),
    "pyarrow.gandiva": ("pyarrow/gandiva",),
    "numba.np.ufunc.tbbpool": ("numba/np/ufunc/tbbpool",),
}


# Conda's Windows AMD64 MKL package includes MPI-specific BLACS frontends,
# even when neither MPI provider is installed. The generic MKL libraries
# remain part of the scientific runtime.
WINDOWS_OPTIONAL_DLLS = {
    "mkl_blacs_intelmpi_ilp64.2.dll": "impi.dll",
    "mkl_blacs_intelmpi_lp64.2.dll": "impi.dll",
    "mkl_blacs_msmpi_ilp64.2.dll": "msmpi.dll",
    "mkl_blacs_msmpi_lp64.2.dll": "msmpi.dll",
}
WINDOWS_FLIGHT_ADAPTER = "pyarrow/arrow_python_flight.dll"
WINDOWS_FLIGHT_PROVIDER = "arrow_flight.dll"


def _windows_amd64():
    return sys.platform == "win32" and sysconfig.get_platform() == "win-amd64"


def _file_sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _same_locked_file(source, locked):
    """Match the actual TOC source, never just a shared DLL basename."""
    if source is None or not locked.is_file():
        return False
    try:
        actual = locked.resolve(strict=True)
        return actual.is_relative_to(Path(sys.prefix).resolve(strict=True)) and (
            Path(source).resolve(strict=True) == actual
        )
    except OSError:
        return False


WINDOWS_DLL_PROBE = """
import ctypes
import json
from pathlib import Path
import sys

library = Path(sys.argv[1])
provider = sys.argv[2]
provider_directory = Path(sys.argv[3])

def missing_dependency(error):
    # ctypes may raise FileNotFoundError with no numeric winerror when a
    # dependency of an existing full-path library is missing.
    return isinstance(error, FileNotFoundError) or getattr(error, "winerror", None) == 126

try:
    ctypes.WinDLL(str(library))
except OSError as error:
    if not missing_dependency(error) or any(
        (directory / provider).exists() for directory in (library.parent, provider_directory)
    ):
        raise
    try:
        ctypes.WinDLL(provider)
    except OSError as provider_error:
        if not missing_dependency(provider_error):
            raise
    else:
        raise error
    print(json.dumps({"available": False, "failure_type": type(error).__name__,
                      "missing_provider": provider}))
else:
    print(json.dumps({"available": True, "failure_type": None}))
"""


def _windows_optional_dll_capabilities():
    capabilities = {}
    library_directory = Path(sys.prefix) / "Library" / "bin"
    libraries = {
        filename: (library_directory / filename, provider)
        for filename, provider in WINDOWS_OPTIONAL_DLLS.items()
    }
    libraries[WINDOWS_FLIGHT_ADAPTER] = (
        Path(sys.prefix) / "Lib" / "site-packages" / WINDOWS_FLIGHT_ADAPTER,
        WINDOWS_FLIGHT_PROVIDER,
    )
    for filename, (library, provider) in libraries.items():
        if not library.is_file():
            continue
        if not _same_locked_file(library, library):
            raise ValueError(f"Optional native DLL leaves the locked runtime: {library}")
        source_sha256 = _file_sha256(library)
        probe = subprocess.run(
            [
                sys.executable, "-c", WINDOWS_DLL_PROBE,
                str(library.resolve(strict=True)), provider, str(library_directory),
            ],
            text=True, capture_output=True, check=True, timeout=60,
        )
        if _file_sha256(library) != source_sha256:
            raise ValueError(f"Optional native DLL changed during its loader probe: {library}")
        capabilities[filename] = {
            **json.loads(probe.stdout.splitlines()[-1]),
            "source_sha256": source_sha256,
        }
    return capabilities


def optional_native_capabilities():
    capabilities = {}
    for module in OPTIONAL_PLUGINS:
        code = (
            "import importlib,json\n"
            "try:\n"
            f" importlib.import_module({module!r})\n"
            "except Exception as error:\n"
            " print(json.dumps({'available':False,'failure_type':type(error).__name__}))\n"
            "else:\n"
            " print(json.dumps({'available':True,'failure_type':None}))\n"
        )
        probe = subprocess.run(
            [sys.executable, "-c", code], text=True, capture_output=True, check=True
        )
        capabilities[module] = json.loads(probe.stdout.splitlines()[-1])
    if _windows_amd64():
        capabilities.update(_windows_optional_dll_capabilities())
    return capabilities


def _unavailable_locked_dll(source, locked, capability, provider):
    return bool(
        capability
        and not capability["available"]
        and capability.get("missing_provider") == provider
        and _same_locked_file(source, locked)
        and _file_sha256(locked) == capability["source_sha256"]
    )


def omitted_plugin_entry(name, capabilities, source=None):
    normalized = name.replace("\\", "/")
    if _windows_amd64():
        destination = normalized.casefold()
        if destination == WINDOWS_FLIGHT_ADAPTER:
            locked = Path(sys.prefix) / "Lib" / "site-packages" / WINDOWS_FLIGHT_ADAPTER
            return not capabilities["pyarrow.flight"]["available"] and _unavailable_locked_dll(
                source, locked, capabilities.get(destination), WINDOWS_FLIGHT_PROVIDER
            )
        if destination in WINDOWS_OPTIONAL_DLLS:
            locked = Path(sys.prefix) / "Library" / "bin" / destination
            return _unavailable_locked_dll(
                source, locked, capabilities.get(destination), WINDOWS_OPTIONAL_DLLS[destination]
            )
    return any(
        normalized.startswith(prefix)
        for module, prefixes in OPTIONAL_PLUGINS.items()
        if not capabilities[module]["available"]
        for prefix in prefixes
    )
