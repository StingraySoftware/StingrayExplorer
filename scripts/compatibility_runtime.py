"""Provision and identify the scientific runtimes used by the release matrix."""

import hashlib
from importlib import metadata
import json
import os
from pathlib import Path
import platform
import shutil
import sys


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
        "platform": platform.platform(),
        "machine": platform.machine(),
        "dependencies": distributions,
        "shared_module_origins": shared_origins,
        "shared_module_versions": shared_versions,
        "numba_enabled": bool(stingray.utils.HAS_NUMBA),
        "git_available": shutil.which("git") is not None,
        "longdouble_mantissa": int(numpy.finfo(numpy.longdouble).nmant),
        "float64_mantissa": int(numpy.finfo(numpy.float64).nmant),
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
