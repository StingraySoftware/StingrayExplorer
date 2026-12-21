"""Native one-directory scientific runtime embedded in the Electron resources."""

from pathlib import Path
import sys

from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs, collect_submodules, copy_metadata

backend = Path(SPECPATH)
sys.path.insert(0, str(backend.parent / "scripts"))
from packaging_capabilities import OPTIONAL_PLUGINS, omitted_plugin_entry, optional_native_capabilities

optional_capabilities = optional_native_capabilities()
unavailable_plugins = [name for name in OPTIONAL_PLUGINS if not optional_capabilities[name]["available"]]


def production_module(name):
    return not any(part in {"tests", "test"} for part in name.split("."))


hiddenimports = ["main", "h5py", "astroquery.heasarc"]
for package in ("services", "routes", "models", "utils", "stingray", "uvicorn"):
    hiddenimports += collect_submodules(package, filter=production_module)

# Stingray uses package data and Numba caches need original source locations.
datas = collect_data_files("stingray", include_py_files=True, excludes=["**/tests/**"])
# Ship the same standalone reader used by General I/O for offline exchange.
datas.append((str(backend / "services" / "explorer_tables.py"), "services"))
for distribution in (
    "stingray", "numpy", "scipy", "emcee", "astropy", "numba", "llvmlite", "pandas",
    "tables", "h5py", "fastapi", "pydantic", "psutil", "matplotlib", "uvicorn",
):
    datas += copy_metadata(distribution)

analysis = Analysis(
    [str(backend / "frozen_main.py")],
    pathex=[str(backend)],
    # PyArrow's optional native adapters can otherwise be copied as data,
    # leaving their transitive Flight/Parquet libraries out of the bundle.
    binaries=collect_dynamic_libs("pyarrow"),
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={"matplotlib": {"backends": ["Agg"]}},
    runtime_hooks=[],
    excludes=["pytest", "IPython", "tkinter", "PyQt5", "PyQt6", "PySide2", "PySide6", *unavailable_plugins, *[name.replace(".flight", "._flight") for name in unavailable_plugins]],
    noarchive=False,
)
# Conda can install optional plugin stubs without their native provider. Do not
# turn those already-unavailable source capabilities into dangling dylibs.
# Available Flight/Gandiva/TBB and MPI-specific plugins are retained. The generic
# MKL libraries and NumPy/Numba JIT remain on.
analysis.binaries = [entry for entry in analysis.binaries if not omitted_plugin_entry(entry[0], optional_capabilities, entry[1])]
analysis.datas = [entry for entry in analysis.datas if not omitted_plugin_entry(entry[0], optional_capabilities, entry[1])]
archive = PYZ(analysis.pure)
executable = EXE(
    archive,
    analysis.scripts,
    [("u", None, "OPTION"), ("X context_aware_warnings=1", None, "OPTION")],
    exclude_binaries=True,
    name="stingray-backend",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
    contents_directory="_internal",
    codesign_identity=None,
)
bundle = COLLECT(
    executable,
    analysis.binaries,
    analysis.datas,
    strip=False,
    upx=False,
    name="stingray-backend",
)
