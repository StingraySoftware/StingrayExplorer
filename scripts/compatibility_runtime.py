"""Provision and identify the scientific runtimes used by the release matrix."""

import hashlib
from importlib import metadata, util
import json
import os
from pathlib import Path
import platform
import shutil
import sys
import warnings


WHEEL_INDEX = "https://pypi.org/simple"
WHEEL_LOCK = "ci/stingray-release-wheels.json"
RUNTIME_MARKER = "STINGRAY_COMPATIBILITY_RUNTIME "


def sha256(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"Expected a regular file: {path}")
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def runtime_paths(root):
    lock = json.loads((root / WHEEL_LOCK).read_text(encoding="utf-8"))
    if not lock or any(
        not isinstance(value, str)
        or len(value) != 64
        or any(letter not in "0123456789abcdef" for letter in value)
        for value in lock.values()
    ):
        raise ValueError("The Stingray release-wheel lock is invalid")
    return lock


def validate_target(target):
    """Reject release targets that could shadow checkout or shared dependencies."""
    children = list(target.iterdir())
    names = {path.name for path in children}
    if (
        target.is_symlink()
        or len(names) != 2
        or "stingray" not in names
        or not any(
            name.startswith("stingray-") and name.endswith(".dist-info")
            for name in names
        )
        or any(path.is_symlink() or not path.is_dir() for path in children)
    ):
        raise ValueError(
            f"Expected a no-dependency Stingray wheel installation: {target}"
        )


def isolated_environment(python, directory, *, target=None, backend=None):
    environment = {
        name: os.environ[name]
        for name in ("PATH", "SystemRoot", "WINDIR", "COMSPEC", "PATHEXT")
        if name in os.environ
    }
    environment.update(
        PATH=str(python.parent) + os.pathsep + environment.get("PATH", os.defpath),
        PYTHONPATH=os.pathsep.join(str(path) for path in (target, backend) if path),
        PYTHONWARNINGS="default",
        PYTHONDONTWRITEBYTECODE="1",
        PYTHONNOUSERSITE="1",
        MPLBACKEND="Agg",
        MPL_IGNORE_SYSTEM_FONTS="1",
        MPLCONFIGDIR=str(directory / "matplotlib"),
        NUMBA_CACHE_DIR=str(directory / "numba-cache"),
        OPENBLAS_NUM_THREADS="1",
        OMP_NUM_THREADS="1",
        TMPDIR=str(directory / "tmp"),
        TMP=str(directory / "tmp"),
        TEMP=str(directory / "tmp"),
    )
    if os.getenv("STINGRAY_REQUIRE_WINDOWS_SECURE_EXPORT") == "1":
        environment["STINGRAY_REQUIRE_WINDOWS_SECURE_EXPORT"] = "1"
    return environment


def install_runtime(python, version, digest, target, work, run_process, timeout):
    target.mkdir()
    requirements = work / "wheel-requirement.txt"
    requirements.write_text(
        f"stingray=={version} --hash=sha256:{digest}\n", encoding="utf-8"
    )
    log = work / "install.log"
    environment = isolated_environment(python, work)
    environment["PIP_CONFIG_FILE"] = os.devnull
    command = [
        str(python),
        "-m",
        "pip",
        "--disable-pip-version-check",
        "install",
        "--index-url",
        WHEEL_INDEX,
        "--no-deps",
        "--only-binary",
        ":all:",
        "--require-hashes",
        "--no-compile",
        "--no-cache-dir",
        "--no-input",
        "--target",
        str(target),
        "-r",
        str(requirements),
    ]
    result = run_process(command, cwd=work, env=environment, log=log, timeout=timeout)
    return {
        "command": command,
        "target": str(target),
        "wheel_sha256": digest,
        "requirements_sha256": sha256(requirements),
        "log_sha256": sha256(log),
        "process": result,
    }


def stingray_fingerprint(origin):
    """Hash the distribution's declared files, excluding Python bytecode caches."""
    origin = Path(origin).resolve(strict=True)
    base = origin.parents[1]
    candidates = [
        distribution
        for distribution in metadata.distributions(path=[str(base)])
        if distribution.metadata["Name"].lower() == "stingray"
    ]
    if len(candidates) != 1 or origin != base / "stingray" / "__init__.py":
        raise ValueError(f"Stingray metadata and imported package disagree: {origin}")
    distribution = candidates[0]
    files = distribution.files
    if not files:
        raise ValueError("The Stingray distribution does not declare installed files")
    entries = {}
    for item in files:
        relative = Path(item)
        # A pre-existing installation can record a private distribution source.
        if (
            relative.name == "direct_url.json"
            or relative.suffix == ".pyc"
            or "__pycache__" in relative.parts
        ):
            continue
        if (
            relative.is_absolute()
            or ".." in relative.parts
            or any(
                part.startswith(".env")
                or part.lower() in {"credentials", "secrets"}
                or part.lower().endswith((".pem", ".key"))
                for part in relative.parts
            )
        ):
            raise ValueError(f"Unexpected Stingray distribution file: {relative}")
        path = base / relative
        if not path.is_file() or path.resolve() != path:
            raise ValueError(f"Stingray distribution file missing or linked: {path}")
        entries[relative.as_posix()] = sha256(path)
    if "stingray/__init__.py" not in entries:
        raise ValueError("Stingray distribution fingerprint omits its entry point")
    actual_package_files = set()
    for directory, names, filenames in os.walk(base / "stingray", followlinks=False):
        names[:] = [name for name in names if name != "__pycache__"]
        if any((Path(directory) / name).is_symlink() for name in names):
            raise ValueError("Stingray package contains a linked directory")
        actual_package_files.update(
            (Path(directory) / filename).relative_to(base).as_posix()
            for filename in filenames
            if not filename.endswith(".pyc")
        )
    if actual_package_files != {
        name for name in entries if name.startswith("stingray/")
    }:
        raise ValueError(
            "Installed Stingray package differs from its distribution file list"
        )
    digest = hashlib.sha256()
    for name, value in sorted(entries.items()):
        digest.update(f"{name}\0{value}\n".encode())
    return {"sha256": digest.hexdigest(), "files": len(entries)}


def optional_evidence_capabilities():
    """Probe the actual test inputs and optional reader/encoder installations."""
    fixtures = Path(__file__).resolve().parents[1] / "python-backend/tests/fixtures"
    nas_mount = Path("/Volumes/data")
    default_nas = nas_mount / "StingrayExplorer"
    explicit_root = os.getenv("STINGRAY_TEST_NAS_ROOT")
    nas = Path(explicit_root).resolve(strict=True) if explicit_root else default_nas
    if explicit_root and not nas.is_dir():
        raise ValueError(f"Mission fixture root is not a directory: {nas}")
    observations = nas / "mission-observations"
    nustar = observations / "nustar/30001023002"
    vela = observations / "nustar/10002007001"
    xrism = observations / "xrism/201114010-jaxa-rev3"
    response = xrism / "xa201114010rsl_p0px1000.rmf"
    spectrum = xrism / "xa201114010rsl_p0px1000_src.pi.gz"
    workspace = (
        nas / "validation-evidence/q7-linux-workspace-98e12ac-2026-12-20/native-ui2"
    )
    smb = False
    if (
        sys.platform == "darwin"
        and nas_mount.is_mount()
        and default_nas.is_dir()
        and not default_nas.is_symlink()
    ):
        import psutil

        candidates = [
            mount
            for mount in psutil.disk_partitions(all=True)
            if default_nas.resolve().is_relative_to(Path(mount.mountpoint))
        ]
        if candidates:
            mount = max(candidates, key=lambda item: len(Path(item.mountpoint).parts))
            smb = (
                mount.fstype == "smbfs"
                and default_nas.stat().st_dev == Path(mount.mountpoint).stat().st_dev
            )
    return {
        **({"mission_fixture_root": str(nas)} if explicit_root else {}),
        "nicer_tutorial": (
            observations / "nicer/1200120106-zenodo-v1/ni1200120106_0mpu7_cl_bary.evt"
        ).is_file(),
        "nustar_a": any(
            (directory / "nu30001023002A01_cl.evt.gz").is_file()
            for directory in (fixtures, nustar)
        ),
        "nustar_b": any(
            (directory / "nu30001023002B01_cl.evt.gz").is_file()
            for directory in (fixtures, nustar)
        ),
        "nustar_a_nas": (nustar / "nu30001023002A01_cl.evt.gz").is_file(),
        "vela_pair": all(
            (vela / f"nu10002007001{module}01_cl.evt.gz").is_file()
            for module in ("A", "B")
        ),
        "xrism_native": response.is_file() and spectrum.is_file(),
        "xrism_compressed": all(
            path.is_file()
            for path in (response, spectrum, response.with_suffix(".rmf.gz"))
        ),
        "native_linux_workspace_a": any(
            (directory / "project-a.srproj").is_file()
            for directory in (workspace, fixtures / "native-linux-workspace")
        ),
        "native_linux_workspace_b": any(
            (directory / "project-b.srproj").is_file()
            for directory in (workspace, fixtures / "native-linux-workspace")
        ),
        "darwin_smb": smb,
        "compress_encoder": shutil.which("compress") is not None,
        "uncompresspy": util.find_spec("uncompresspy") is not None,
        "hendrics": util.find_spec("hendrics") is not None,
        "xarray": util.find_spec("xarray") is not None,
        "lightkurve": util.find_spec("lightkurve") is not None,
    }


def marked_fit_power_probe():
    """Measure whether this native release's M82 powers need fit projection."""
    import numpy as np

    if np.finfo(np.longdouble).nmant <= np.finfo(np.float64).nmant:
        return None  # The host itself has no wider-than-float64 real dtype.
    from stingray import AveragedPowerspectrum
    from tests.mission_rxte import SHA256, reference_events

    # Same original M82 bytes/GTIs and public scientific operation used by
    # the marked-fit project controls. An actual older producer may return
    # plain float64 powers on an otherwise wider native ABI.
    with warnings.catch_warnings(record=True):
        warnings.simplefilter("always")
        events = reference_events()
        spectrum = AveragedPowerspectrum.from_lightcurve(
            events.to_lc(dt=1 / 16),
            segment_size=8,
            norm="frac",
            silent=True,
        )
    powers = np.asarray(spectrum.power)
    if (
        spectrum.m != 12
        or not np.array_equal(spectrum.freq, np.arange(1, 64) / 8)
        or powers.shape != (63,)
        or powers.dtype.kind != "f"
        or not np.isfinite(powers[:5]).all()
    ):
        raise ValueError(
            "Measured M82 marked-fit probe returned an unexpected scientific grid"
        )
    selected = powers[:5]
    projected = selected.astype(np.float64).astype(selected.dtype)
    if not np.isfinite(projected).all():
        raise ValueError(
            "Measured M82 marked-fit probe exceeded the finite float64 range"
        )
    return {
        "source_sha256": SHA256,
        "power_dtype": str(selected.dtype),
        "selected_power_count": int(selected.size),
        "nonportable_values": int(np.count_nonzero(selected != projected)),
        "averages": int(spectrum.m),
    }


def runtime_identity(expected, target):
    import astropy
    import emcee
    import h5py
    import mpmath
    import numpy
    from packaging.utils import canonicalize_name
    from packaging.version import Version
    import scipy
    from services.project_compatibility import SUPPORTED
    from services.utility_helpers import SECURE_DIR_FD_OPERATIONS_SUPPORTED
    import stingray
    import stingray.power_colors
    from stingray.bispectrum import Bispectrum
    from services.scientific_compatibility import (
        _bispectrum_offers_estimator_choice,
        _original_is_sorted,
        _sort_check_rejects_long_double,
    )
    from services.io_utility_service import _optional_hdf5_runtime

    actual = Version(stingray.__version__)
    if actual != Version(expected) or actual not in SUPPORTED:
        raise ValueError(f"Expected supported Stingray {expected}; imported {actual}")
    origin = Path(stingray.__file__).resolve(strict=True)
    if target and not origin.is_relative_to(target):
        raise ValueError(
            f"Stingray {expected} was imported from {origin}, outside {target}"
        )
    # A filename stamped with the expected version does not establish import or ABI.
    shared_modules = (astropy, emcee, h5py, mpmath, numpy, scipy)
    shared_origins = {
        module.__name__: str(Path(module.__file__).resolve())
        for module in shared_modules
    }
    shared_versions = {module.__name__: module.__version__ for module in shared_modules}
    if target and any(
        Path(path).is_relative_to(target) for path in shared_origins.values()
    ):
        raise ValueError(
            "The Stingray override contains a shared scientific dependency"
        )
    distributions = {}
    for distribution in metadata.distributions():
        package_name = canonicalize_name(distribution.metadata["Name"])
        if package_name != "stingray":
            distributions.setdefault(package_name, distribution.version)
    if any(distributions[name] != value for name, value in shared_versions.items()):
        raise ValueError("Scientific imports and distribution versions differ")
    return {
        "version": stingray.__version__,
        "origin": str(origin),
        "package": stingray_fingerprint(origin),
        "supported": sorted(str(version) for version in SUPPORTED),
        "python": sys.version,
        "python_binary_sha256": sha256(Path(sys.executable).resolve()),
        "os_name": os.name,
        "sys_platform": sys.platform,
        "optional_evidence": optional_evidence_capabilities(),
        "sort_check_requires_fallback": _sort_check_rejects_long_double(
            _original_is_sorted
        ),
        "bispectrum_estimator_choice": _bispectrum_offers_estimator_choice(Bispectrum),
        "hue_from_power_color_available": hasattr(
            stingray.power_colors, "hue_from_power_color"
        ),
        "hdf5_runtime_available": _optional_hdf5_runtime()[0] is not None,
        "longdouble_exceeds_float64_range": bool(
            numpy.finfo(numpy.longdouble).maxexp > numpy.finfo(numpy.float64).maxexp
        ),
        "platform": platform.platform(),
        "machine": platform.machine(),
        "dependencies": distributions,
        "shared_module_origins": shared_origins,
        "shared_module_versions": shared_versions,
        "numba_enabled": bool(stingray.utils.HAS_NUMBA),
        "git_available": shutil.which("git") is not None,
        "longdouble_mantissa": int(numpy.finfo(numpy.longdouble).nmant),
        "float64_mantissa": int(numpy.finfo(numpy.float64).nmant),
        "marked_fit_power_probe": marked_fit_power_probe(),
        "longdouble_itemsize": int(numpy.dtype(numpy.longdouble).itemsize),
        "clongdouble_itemsize": int(numpy.dtype(numpy.clongdouble).itemsize),
        "context_aware_warnings_available": hasattr(
            sys.flags, "context_aware_warnings"
        ),
        "context_aware_warnings_enabled": bool(
            getattr(sys.flags, "context_aware_warnings", 0)
        ),
        "posix_descriptor_publication": SECURE_DIR_FD_OPERATIONS_SUPPORTED,
    }
