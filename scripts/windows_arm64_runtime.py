"""Identity and provenance of the separately locked native Windows ARM64 runtime."""

from __future__ import annotations

import base64
import hashlib
import importlib.metadata
import json
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import sysconfig
import tomllib

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "platforms" / "windows-arm64"
PREFIX = MANIFEST / ".pixi" / "envs" / "default"
CACHE = MANIFEST / ".pixi" / "native-build"
WHEELS = CACHE / "wheelhouse-official"
SOURCE_ARCHIVES = CACHE / "upstream"
BUILT_WHEELS = CACHE / "wheelhouse-built"
FREEZE_TOOLS = CACHE / "freeze-tools"
RECEIPT = CACHE / "runtime-receipt.json"
SOURCE_TOOLCHAIN_RECEIPT = CACHE / "source-toolchain.json"
SOURCE_NOTICE_RECEIPT = CACHE / "source-wheel-notices.json"
SOURCE_NATIVE_LAYOUT_RECEIPT = CACHE / "source-native-layout.json"
SOURCE_HDF5_TREE_RECEIPT = CACHE / "source-hdf5-tree.json"
SOURCE_HDF5_INSTALL_RECEIPT = CACHE / "source-hdf5-install.json"
BINARY_LOCK = MANIFEST / "requirements-binary.lock"
SOURCE_BUILD_LOCK = MANIFEST / "requirements-source-build.lock"
FREEZE_TOOL_LOCK = MANIFEST / "requirements-freeze-tooling.lock"
DEV_LOCK = MANIFEST / "requirements-dev.lock"
SOURCES = MANIFEST / "sources.json"
SCHEMA = "stingray-explorer.windows-arm64-runtime.v1"

# The exact official win-arm64 VC redistributable includes these signed,
# unused x64/ARM64EC auxiliaries at two specific paths. Native import scans
# and the current process check below must prove they remain unused.
VC_RUNTIME_RECORD = {
    "name": "vc14_runtime",
    "version": "14.52.37029",
    "build": "h4411fb7_46",
    "subdir": "win-arm64",
    "url": "https://conda.anaconda.org/conda-forge/win-arm64/vc14_runtime-14.52.37029-h4411fb7_46.conda",
    "sha256": "945fc8eb77badc267bc0d0d557fd5c4d57f18b659c31cfb9f55f22563c502a95",
}
VC_ANCILLARY_FILES = {
    "mfcm140.dll": {
        "sha256": "26102d81b1760235108a784a350754390b892aa05720c9f305902fbefb5c62ea",
        "bytes": 96112,
        "code_class": "x64",
        "verified_microsoft_signer_thumbprint": "FD696F80D310D74E24DCE1F5120B8C00C67DE42A",
    },
    "mfcm140u.dll": {
        "sha256": "42746459eebed5182c756ab538c9f48074fc593c4024c2f90aa97bbace6357f5",
        "bytes": 96184,
        "code_class": "x64",
        "verified_microsoft_signer_thumbprint": "2650247AC56048BC7928663C02733D25898A1D6E",
    },
    "vcruntime140_1.dll": {
        "sha256": "8aff83cdb6989d2ab849429c9b08d9af0623d7c403149a7d4393ac559a4d741e",
        "bytes": 53600,
        "code_class": "ARM64EC and x64 (no classic ARM64 code range)",
        "verified_microsoft_signer_thumbprint": "21CA9DD6DA7C57C3A599880D17317D7BDA31899C",
    },
}
VC_ANCILLARY_PATHS = {
    path.casefold(): details
    for name, details in VC_ANCILLARY_FILES.items()
    for path in (name, f"Library/bin/{name}")
}


def declared_inputs():
    """The exact tracked inputs which define this native scientific runtime."""
    return (
        MANIFEST / "pixi.toml",
        MANIFEST / "pixi.lock",
        MANIFEST / "requirements-runtime.in",
        BINARY_LOCK,
        SOURCE_BUILD_LOCK,
        FREEZE_TOOL_LOCK,
        DEV_LOCK,
        SOURCES,
        ROOT / "pixi.toml",
        ROOT / "python-backend" / "requirements-build.txt",
        ROOT / "scripts" / "windows_arm64_runtime.py",
        ROOT / "scripts" / "setup_windows_arm64.py",
        ROOT / "scripts" / "windows_arm64_source_build.py",
    )


def sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def source_manifest():
    return json.loads(SOURCES.read_text(encoding="utf-8"))


def canonical_name(name):
    return re.sub(r"[-_.]+", "-", name).lower()


def locked_versions(path):
    versions = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        match = re.match(r"^([\w.-]+)(?:\[[^]]+\])?==([^\s\\]+)", line)
        if match:
            name, version = match.groups()
            versions[canonical_name(name)] = version
    if not versions:
        raise ValueError(f"Empty native wheel lock: {path}")
    return versions


def distribution_versions(path=None):
    distributions = (
        importlib.metadata.distributions()
        if path is None
        else importlib.metadata.distributions(path=[str(path)])
    )
    return {
        canonical_name(dist.metadata["Name"]): dist.version
        for dist in distributions
        if dist.metadata["Name"]
    }


def installed_wheel_integrity(versions, base, distribution_path=None):
    """Verify installed wheel RECORD hashes without opening secret-shaped files."""
    distributions = (
        importlib.metadata.distributions()
        if distribution_path is None
        else importlib.metadata.distributions(path=[str(distribution_path)])
    )
    installed = {}
    for dist in distributions:
        name = canonical_name(dist.metadata["Name"])
        if name in versions:
            if name in installed or dist.version != versions[name]:
                raise ValueError(
                    f"Duplicated or changed native wheel distribution: {name}"
                )
            installed[name] = dist
    if installed.keys() != versions.keys():
        raise ValueError(
            f"Missing installed native wheel distributions: {sorted(versions.keys() - installed.keys())}"
        )
    records = {}
    for name, dist in installed.items():
        files = dist.files
        if files is None:
            raise ValueError(f"Native wheel RECORD unavailable: {name}")
        # Some official tools include nested metadata files as test assets.
        # Only the owning wheel's top-level .dist-info/RECORD is its manifest.
        [record] = [
            entry
            for entry in files
            if len(entry.parts) == 2
            and entry.name == "RECORD"
            and entry.parent.name.endswith(".dist-info")
        ]
        owner, version = record.parent.name.removesuffix(".dist-info").rsplit("-", 1)
        if canonical_name(owner) != name or version != dist.version:
            raise ValueError(f"Native wheel RECORD owner differs: {name}")
        for entry in files:
            if entry.hash is None:
                continue
            # pip --target flattens the package location but moves generated
            # console scripts to the target's own Scripts directory. RECORD
            # retains the original two-parent relative path. Restrict this
            # relocation to that exact generated-script shape.
            if (
                distribution_path is not None
                and len(entry.parts) == 4
                and entry.parts[:2] == ("..", "..")
                and entry.parts[2].casefold() == "scripts"
            ):
                path = (base / "Scripts" / entry.parts[3]).resolve(strict=True)
            else:
                path = Path(entry.locate()).resolve(strict=True)
            if not path.is_relative_to(base.resolve(strict=True)):
                raise ValueError(
                    f"Installed native wheel file leaves its runtime: {entry}"
                )
            filename = path.name.lower()
            if (
                filename.startswith(".env")
                or path.suffix.lower() in {".key", ".p12", ".pfx"}
                or any(
                    word in filename
                    for word in (
                        "credentials",
                        "private_key",
                        "secrets",
                        "credentialstore",
                    )
                )
                or path.suffix.lower() == ".pem"
            ):
                # Preserve the recorded metadata for the exact upstream public
                # modules/CA store without opening credential-shaped files.
                public_metadata_only = {
                    ("certifi", "cacert.pem"),
                    ("keyring", "credentials.py"),
                    ("keyring", "secretservice.py"),
                    ("pyvo", "credentialstore.py"),
                }
                if (
                    name,
                    filename,
                ) not in public_metadata_only or path.stat().st_size != entry.size:
                    raise ValueError(
                        f"Unexpected secret-shaped native wheel file: {entry}"
                    )
                continue
            if entry.hash.mode != "sha256":
                raise ValueError(f"Unexpected native wheel hash mode: {entry}")
            actual = (
                base64.urlsafe_b64encode(bytes.fromhex(sha256(path)))
                .decode("ascii")
                .rstrip("=")
            )
            if actual != entry.hash.value:
                raise ValueError(f"Installed native wheel file changed: {entry}")
        record_path = Path(record.locate()).resolve(strict=True)
        if not record_path.is_relative_to(base.resolve(strict=True)):
            raise ValueError(f"Native wheel RECORD leaves its runtime: {name}")
        records[name] = sha256(record_path)
    return records


def require_native_interpreter():
    from build_backend import windows_pe_architecture

    if (
        sys.platform != "win32"
        or sysconfig.get_platform() != "win-arm64"
        or platform.machine().upper() != "ARM64"
        or Path(sys.executable).resolve(strict=True)
        != (PREFIX / "python.exe").resolve(strict=True)
        or windows_pe_architecture(Path(sys.executable)) != "ARM64"
    ):
        raise ValueError(
            "Run the dedicated locked native Windows ARM64 Pixi interpreter"
        )
    candidate = shutil.which("node.exe")
    if candidate is None:
        raise ValueError("The locked native Node.js runtime is missing")
    node = Path(candidate).resolve(strict=True)
    if (
        node != (PREFIX / "node.exe").resolve(strict=True)
        or windows_pe_architecture(node) != "ARM64"
    ):
        raise ValueError(
            "The active Node.js executable is outside the native ARM64 runtime"
        )
    details = json.loads(
        subprocess.check_output(
            [
                str(node),
                "-p",
                "JSON.stringify({platform:process.platform,arch:process.arch,version:process.version})",
            ],
            text=True,
        )
    )
    if (details["platform"], details["arch"]) != ("win32", "arm64"):
        raise ValueError("The active Node.js process is not native Windows ARM64")
    return node, details


def native_image(path, base):
    from build_backend import windows_pe_architecture

    if not path.resolve(strict=True).is_relative_to(base.resolve(strict=True)):
        raise ValueError(f"Native runtime image leaves its verified prefix: {path}")
    if windows_pe_architecture(path) != "ARM64":
        raise ValueError(f"Non-ARM64 runtime image: {path}")
    return {"path": path.relative_to(base).as_posix(), "sha256": sha256(path)}


def verified_ancillary_image(path):
    relative = path.relative_to(PREFIX).as_posix()
    details = VC_ANCILLARY_PATHS.get(relative.casefold())
    if (
        details is None
        or sha256(path) != details["sha256"]
        or path.stat().st_size != details["bytes"]
    ):
        raise ValueError(f"Unexpected non-ARM64 runtime image: {path}")
    record_path = PREFIX / "conda-meta" / "vc14_runtime-14.52.37029-h4411fb7_46.json"
    record = json.loads(record_path.read_text(encoding="utf-8"))
    if any(record.get(key) != value for key, value in VC_RUNTIME_RECORD.items()):
        raise ValueError("Official native VC runtime package identity changed")
    owned = {Path(name).as_posix().casefold() for name in record["files"]}
    if relative.casefold() not in owned:
        raise ValueError(
            f"Official VC runtime no longer owns ancillary image: {relative}"
        )
    return {
        "path": relative,
        "machine": "AMD64",
        **details,
        "conda_package": VC_RUNTIME_RECORD,
    }


def verify_no_ancillary_imports(paths):
    import ctypes
    from ctypes import wintypes

    # Use the exact existing official pure audit wheel read-only; it is not
    # installed into the scientific runtime or added as a new dependency.
    lines = FREEZE_TOOL_LOCK.read_text(encoding="utf-8").splitlines()
    [index] = [i for i, line in enumerate(lines) if line.startswith("pefile==")]
    filename = lines[index - 1].removeprefix("# ")
    expected = lines[index + 1].strip().removeprefix("--hash=sha256:")
    wheel = WHEELS / filename
    if not filename.startswith("pefile-") or sha256(wheel) != expected:
        raise ValueError("Verified native PE audit tool wheel changed")
    sys.path.insert(0, str(wheel))
    try:
        import pefile

        if not Path(pefile.__file__).is_relative_to(wheel):
            raise ValueError(
                "The native PE audit did not import its locked official wheel"
            )
        for path in paths:
            with pefile.PE(str(path), fast_load=True) as image:
                image.parse_data_directories(
                    directories=[
                        pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_IMPORT"],
                        pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_DELAY_IMPORT"],
                    ]
                )
                names = {
                    entry.dll.decode("ascii").casefold()
                    for directory in (
                        "DIRECTORY_ENTRY_IMPORT",
                        "DIRECTORY_ENTRY_DELAY_IMPORT",
                    )
                    for entry in getattr(image, directory, ())
                }
                unexpected = names.intersection(VC_ANCILLARY_FILES)
                if unexpected:
                    raise ValueError(
                        f"Native PE imports non-classic VC auxiliary: {path}: {sorted(unexpected)}"
                    )
    finally:
        sys.path.pop(0)

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
    kernel32.GetModuleHandleW.restype = wintypes.HMODULE
    if any(kernel32.GetModuleHandleW(name) for name in VC_ANCILLARY_FILES):
        raise ValueError(
            "A non-classic VC auxiliary is loaded in the native build process"
        )


def runtime_images(node):
    from build_backend import windows_pe_architecture

    images = {Path(sys.executable), node}
    for directory in (PREFIX, PREFIX / "DLLs", PREFIX / "Library" / "bin"):
        if directory.is_dir():
            images.update(
                path
                for path in directory.iterdir()
                if path.is_file() and path.suffix.lower() in {".dll", ".pyd"}
            )
    site = PREFIX / "Lib" / "site-packages"
    images.update(
        path
        for path in site.rglob("*")
        if path.suffix.lower() in {".dll", ".pyd"} and path.is_file()
    )
    native = []
    ancillary = []
    for path in sorted(images):
        if not path.resolve(strict=True).is_relative_to(PREFIX.resolve(strict=True)):
            raise ValueError(f"PE image leaves the verified native prefix: {path}")
        architecture = windows_pe_architecture(path)
        if architecture == "ARM64":
            native.append(path)
        elif architecture == "AMD64":
            ancillary.append(verified_ancillary_image(path))
        else:
            raise ValueError(f"Unexpected runtime image architecture: {path}")
    if {item["path"].casefold() for item in ancillary} != VC_ANCILLARY_PATHS.keys():
        raise ValueError("Exact known official ancillary VC image inventory changed")
    verify_no_ancillary_imports(native)
    return [native_image(path, PREFIX) for path in native], ancillary


def validate_native_frozen_images(directory):
    from build_backend import windows_pe_architecture

    directory = directory.resolve(strict=True)
    images = [
        path
        for path in sorted(directory.rglob("*"))
        if path.suffix.lower() in {".dll", ".pyd", ".exe"} and path.is_file()
    ]
    for path in images:
        if (
            not path.resolve(strict=True).is_relative_to(directory)
            or windows_pe_architecture(path) != "ARM64"
        ):
            raise ValueError(
                f"Native Windows ARM64 frozen bundle contains a non-native PE image: {path}"
            )
    verify_no_ancillary_imports(images)


def verify_runtime_versions(node_details):
    from packaging.specifiers import SpecifierSet

    expected = locked_versions(BINARY_LOCK)
    expected.update(
        {name: source_manifest()[name]["version"] for name in ("pyerfa", "tables")}
    )
    current = distribution_versions()
    for name, version in expected.items():
        if current.get(name) != version:
            raise ValueError(
                f"Native runtime distribution must be {name}=={version}, got {current.get(name)}"
            )
    # The alternate official wheel graph must continue to satisfy the project's
    # own direct dependency requirements; never loosen them for this target.
    project = tomllib.loads((ROOT / "pixi.toml").read_text(encoding="utf-8"))[
        "dependencies"
    ]
    actual = dict(
        current,
        python=platform.python_version(),
        nodejs=node_details["version"].removeprefix("v"),
    )
    for name, bound in project.items():
        name = canonical_name("tables" if name == "pytables" else name)
        version = actual.get(name)
        if version is None or (bound != "*" and version not in SpecifierSet(bound)):
            raise ValueError(
                f"Native dependency {name} {version} does not meet project requirement {bound}"
            )
    return current, installed_wheel_integrity(expected, PREFIX)


def official_wheels():
    from packaging.tags import sys_tags
    from packaging.utils import parse_wheel_filename

    locks = (BINARY_LOCK, SOURCE_BUILD_LOCK, FREEZE_TOOL_LOCK, DEV_LOCK)
    # Each architecture-specific lock pins the exact official wheel hash.
    # Require the declared package/version and a compatible actual wheel.
    wanted = {}
    for lock in locks:
        current = None
        for line in lock.read_text(encoding="utf-8").splitlines():
            match = re.match(r"^([\w.-]+)(?:\[[^]]+\])?==([^\s\\]+)", line)
            if match:
                current = (canonical_name(match[1]), match[2])
                wanted.setdefault(current, set())
            elif current:
                wanted[current].update(
                    re.findall(r"--hash=sha256:([a-f0-9]{64})", line)
                )
    compatible = set(sys_tags())
    selected = {}
    for path in sorted(WHEELS.glob("*.whl")):
        name, version, _, tags = parse_wheel_filename(path.name)
        identity = (canonical_name(name), str(version))
        if identity not in wanted:
            continue
        digest = sha256(path)
        if (
            digest not in wanted[identity]
            or not compatible.intersection(tags)
            or identity in selected
        ):
            raise ValueError(f"Unverified or duplicate native wheel: {path.name}")
        selected[identity] = {"name": path.name, "sha256": digest}
    if selected.keys() != wanted.keys():
        raise ValueError(
            f"Missing locked native wheels: {sorted(wanted.keys() - selected.keys())}"
        )
    return [selected[key] for key in sorted(selected)]


def official_sources():
    result = {}
    for name, item in source_manifest().items():
        digest = sha256(SOURCE_ARCHIVES / item["filename"])
        if digest != item["sha256"]:
            raise ValueError(f"Official source checksum mismatch: {item['filename']}")
        result[name] = digest
    return result


def built_wheels():
    result = {}
    for name in ("pyerfa", "tables"):
        version = source_manifest()[name]["version"]
        [path] = sorted(BUILT_WHEELS.glob(f"{name}-{version}-*-win_arm64.whl"))
        result[name] = {"filename": path.name, "sha256": sha256(path)}
    producer = json.loads(SOURCE_NOTICE_RECEIPT.read_text(encoding="utf-8"))
    if len(producer) != len(result) or sorted(
        (item["final_wheel"], item["final_sha256"]) for item in producer
    ) != sorted((item["filename"], item["sha256"]) for item in result.values()):
        raise ValueError("Built native source wheels differ from their verified notice-stage receipt")
    return result


def freeze_tooling_identity():
    versions = distribution_versions(FREEZE_TOOLS)
    if versions != locked_versions(FREEZE_TOOL_LOCK):
        raise ValueError(
            "The dedicated Windows ARM64 freeze tools differ from their lock"
        )
    root = FREEZE_TOOLS / "PyInstaller" / "bootloader" / "Windows-64bit-arm"
    bootloaders = [
        native_image(root / name, FREEZE_TOOLS)
        for name in ("run.exe", "run_d.exe", "runw.exe", "runw_d.exe")
    ]
    return {
        "distributions": versions,
        "installed_records": installed_wheel_integrity(
            versions, FREEZE_TOOLS, FREEZE_TOOLS
        ),
        "bootloaders": bootloaders,
    }


def conda_runtime_identity():
    import yaml

    lock = yaml.safe_load((MANIFEST / "pixi.lock").read_text(encoding="utf-8"))
    expected = {
        item["conda"]
        for item in lock["environments"]["default"]["packages"]["win-arm64"]
    }
    hashes = {
        item["conda"]: item["sha256"]
        for item in lock["packages"]
        if item["conda"] in expected
    }
    actual = {}
    for path in sorted((PREFIX / "conda-meta").glob("*.json")):
        item = json.loads(path.read_text(encoding="utf-8"))
        url = item["url"]
        if (
            url in actual
            or item.get("sha256") != hashes.get(url)
            or url not in expected
        ):
            raise ValueError(f"Native Conda package differs from the lock: {path.name}")
        actual[url] = item["sha256"]
    if actual.keys() != expected:
        raise ValueError("The native Conda prefix is missing locked packages")
    return actual


def receipt_document():
    node, details = require_native_interpreter()
    distributions, records = verify_runtime_versions(details)
    native_images, ancillary = runtime_images(node)
    return {
        "schema": SCHEMA,
        "inputs": {
            path.relative_to(ROOT).as_posix(): sha256(path)
            for path in declared_inputs()
        },
        "python": platform.python_version(),
        "node": details,
        "conda_packages": conda_runtime_identity(),
        "official_wheels": official_wheels(),
        "official_sources": official_sources(),
        "source_wheels": built_wheels(),
        "source_toolchain_receipt_sha256": sha256(SOURCE_TOOLCHAIN_RECEIPT),
        "source_notice_receipt_sha256": sha256(SOURCE_NOTICE_RECEIPT),
        "source_native_layout_receipt_sha256": sha256(SOURCE_NATIVE_LAYOUT_RECEIPT),
        "source_hdf5_tree_receipt_sha256": sha256(SOURCE_HDF5_TREE_RECEIPT),
        "source_hdf5_install_receipt_sha256": sha256(SOURCE_HDF5_INSTALL_RECEIPT),
        "distributions": distributions,
        "installed_records": records,
        "native_images": native_images,
        "official_unused_vc_ancillary_images": ancillary,
        "ancillary_import_edges": 0,
        "ancillary_loaded_modules": 0,
        "freeze_tools": freeze_tooling_identity(),
    }


def verify_native_runtime():
    if not RECEIPT.is_file():
        raise ValueError(
            "Native Windows ARM64 setup receipt missing; run the explicit native setup first"
        )
    recorded = json.loads(RECEIPT.read_text(encoding="utf-8"))
    if recorded != receipt_document():
        raise ValueError(
            "Native Windows ARM64 scientific runtime changed since verified setup"
        )
    return sha256(RECEIPT)
