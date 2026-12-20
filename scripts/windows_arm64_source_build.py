"""Build required official source wheels using actual native Windows ARM64 tools."""

import argparse
from pathlib import Path, PurePosixPath
import hashlib
import os
import re
import shutil
import subprocess
import sys

import json
import tarfile
import zipfile

from windows_arm64_runtime import (
    CACHE,
    FREEZE_TOOL_LOCK,
    PREFIX,
    ROOT,
    SOURCE_ARCHIVES,
    SOURCE_BUILD_LOCK,
    SOURCE_TOOLCHAIN_RECEIPT,
    SOURCE_NOTICE_RECEIPT,
    SOURCE_NATIVE_LAYOUT_RECEIPT,
    SOURCE_HDF5_TREE_RECEIPT,
    SOURCE_HDF5_INSTALL_RECEIPT,
    WHEELS,
    BUILT_WHEELS,
    native_image,
    official_sources,
    require_native_interpreter,
    sha256,
    verify_no_ancillary_imports,
)


def run(command):
    subprocess.run([str(x) for x in command], check=True)


def one_wheel(directory, project):
    [wheel] = sorted(directory.glob(project + "-*-win_arm64.whl"))
    return wheel


def record_toolchain(tools):
    compiler_tools = {}
    for name, path in tools.items():
        compiler_tools[name] = {
            **native_image(path, path.parent),
            "absolute_path": str(path.resolve(strict=True)),
        }
    sdk_resource = shutil.which("rc.exe")
    if sdk_resource is None:
        raise ValueError(
            "Activate the native ARM64 Visual Studio developer command prompt with Windows SDK"
        )
    resource = Path(sdk_resource).resolve(strict=True)
    sdk = resource.parents[3]
    version = resource.parents[1].name
    library = sdk / "Lib" / version
    sdk_files = {
        name: sha256(library / name)
        for name in ("um/arm64/kernel32.lib", "ucrt/arm64/ucrt.lib")
    }
    document = {
        "schema": "stingray-explorer.windows-arm64-toolchain.v1",
        "native_tools": compiler_tools,
        "windows_sdk": {
            "version": version,
            "resource_compiler": str(resource),
            "resource_compiler_sha256": sha256(resource),
            "arm64_import_libraries": sdk_files,
        },
        "official_sources": official_sources(),
        "source_build_lock_sha256": sha256(SOURCE_BUILD_LOCK),
    }
    CACHE.mkdir(parents=True, exist_ok=True)
    if SOURCE_TOOLCHAIN_RECEIPT.exists():
        if json.loads(SOURCE_TOOLCHAIN_RECEIPT.read_text(encoding="utf-8")) != document:
            raise ValueError(
                "Native source compiler, SDK or locked inputs changed during source builds"
            )
    else:
        with SOURCE_TOOLCHAIN_RECEIPT.open("x", encoding="utf-8") as stream:
            json.dump(document, stream, indent=2)
            stream.write("\n")


def compression_library_identity(linker):
    """Verify actual locked Conda compression development files before PyTables."""
    result = {}
    for name, header, stem in (
        ("lzo", "lzo/lzo1x.h", "lzo2"),
        ("bzip2", "bzlib.h", "bz2"),
    ):
        [record_path] = sorted((PREFIX / "conda-meta").glob(f"{name}-*.json"))
        record = json.loads(record_path.read_text(encoding="utf-8"))
        owned = {Path(item).as_posix().casefold() for item in record["files"]}
        # Conda's Windows bzip2 uses libbz2; PyTables accepts both lzo2
        # and liblzo2 (in this order), matching its documented DLL search.
        stems = (f"lib{stem}", stem) if name == "bzip2" else (stem, f"lib{stem}")
        header_path = f"Library/include/{header}"
        import_path = next(
            f"Library/lib/{candidate}.lib"
            for candidate in stems
            if f"library/lib/{candidate}.lib" in owned
        )
        dll_path = next(
            f"Library/bin/{candidate}.dll"
            for candidate in stems
            if f"library/bin/{candidate}.dll" in owned
        )
        if header_path.casefold() not in owned:
            raise ValueError(f"Locked native {name} development header is missing")
        report = subprocess.check_output(
            [str(linker), "/dump", "/headers", str(PREFIX / import_path)],
            text=True,
            errors="replace",
        )
        machine_rows = re.findall(
            r"\b([0-9A-Fa-f]{3,4}) machine\b|\bMachine\s*:\s*([0-9A-Fa-f]{3,4})\b",
            report,
            re.IGNORECASE,
        )
        machines = sorted(
            {f"{int(first or second, 16):04X}" for first, second in machine_rows}
        )
        if machines != ["AA64"]:
            raise ValueError(
                f"Native {name} import library lacks exact ARM64 machine proof: {machines}"
            )
        dll_names = re.findall(r"DLL name\s*:\s*(\S+)", report, re.IGNORECASE)
        if name == "lzo":
            if dll_names:
                raise ValueError("The exact official LZO static library classification changed")
            linkage = "static"
        else:
            if not dll_names or set(dll_names) != {Path(dll_path).name}:
                raise ValueError("The official BZip2 import library DLL binding changed")
            linkage = "dynamic-import"
        result[name] = {
            "package_url": record["url"],
            "package_sha256": record["sha256"],
            "header": {"path": header_path, "sha256": sha256(PREFIX / header_path)},
            "official_link_library": {
                "path": import_path,
                "sha256": sha256(PREFIX / import_path),
                "machines": machines,
                "linkage": linkage,
                "native_members": len(machine_rows),
                "dll_import_members": len(dll_names),
            },
            "runtime": native_image(PREFIX / dll_path, PREFIX),
        }
    return result


def native_dll_exports(dll, linker):
    """Independently agree the exact native DLL export table with MSVC."""
    lines = FREEZE_TOOL_LOCK.read_text(encoding="utf-8").splitlines()
    [index] = [i for i, line in enumerate(lines) if line.startswith("pefile==")]
    wheel = WHEELS / lines[index - 1].removeprefix("# ")
    expected = lines[index + 1].strip().removeprefix("--hash=sha256:")
    if not wheel.name.startswith("pefile-") or sha256(wheel) != expected:
        raise ValueError("Verified native PE audit tool wheel changed")
    sys.path.insert(0, str(wheel))
    try:
        import pefile

        if not Path(pefile.__file__).is_relative_to(wheel):
            raise ValueError("The native PE audit did not use its locked official wheel")
        with pefile.PE(str(dll), fast_load=True) as image:
            if image.FILE_HEADER.Machine != 0xAA64:
                raise ValueError("Companion DLL is not classic ARM64")
            image.parse_data_directories(
                directories=[pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_EXPORT"]]
            )
            exports = {}
            for symbol in image.DIRECTORY_ENTRY_EXPORT.symbols:
                section = image.get_section_by_rva(symbol.address)
                if (symbol.name is None or symbol.forwarder or section is None
                        or not section.Characteristics & 0x20000000):
                    raise ValueError("Unexpected non-function or forwarded native DLL export")
                name = symbol.name.decode("ascii")
                if not re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]*", name) or name in exports:
                    raise ValueError("Unexpected native DLL export name")
                exports[name] = (symbol.ordinal, symbol.address)
    finally:
        sys.path.pop(0)
    report = subprocess.check_output(
        [str(linker), "/dump", "/exports", str(dll)], text=True, errors="replace"
    )
    msvc = {
        name: (int(ordinal), int(rva, 16))
        for ordinal, rva, name in re.findall(
            r"^\s+(\d+)\s+[0-9A-F]+\s+([0-9A-F]{8})\s+(\w+)\s*$",
            report, re.MULTILINE,
        )
    }
    if not exports or msvc != exports:
        raise ValueError("MSVC and independent official native DLL export tables differ")
    return sorted(((name, ordinal) for name, (ordinal, _) in exports.items()), key=lambda pair: pair[1])


def verify_dll_import_archive(path, exports, dll_name):
    """Require the generated COFF library to import every exact native export."""
    archive = path.read_bytes()
    if not archive.startswith(b"!<arch>\n"):
        raise ValueError("Generated native DLL import library is not a COFF archive")
    offset = 8
    imports = {}
    descriptors = 0
    while offset < len(archive):
        header = archive[offset : offset + 60]
        if len(header) != 60 or header[58:60] != b"`\n":
            raise ValueError("Invalid native DLL COFF archive member header")
        size = int(header[48:58])
        body = archive[offset + 60 : offset + 60 + size]
        if len(body) != size:
            raise ValueError("Truncated native DLL COFF archive member")
        name = header[:16].strip()
        if name not in {b"/", b"//", b"/SYM64/"}:
            if len(body) < 20:
                raise ValueError("Invalid native DLL COFF member size")
            if body[:4] == b"\0\0\xff\xff":
                machine = int.from_bytes(body[6:8], "little")
                data_size = int.from_bytes(body[12:16], "little")
                ordinal = int.from_bytes(body[16:18], "little")
                kind = int.from_bytes(body[18:20], "little")
                strings = body[20 : 20 + data_size].split(b"\0")
                if (machine != 0xAA64 or kind != 0 or len(strings) != 3
                        or strings[1] != dll_name.encode("ascii") or strings[2]
                        or strings[0].decode("ascii") in imports):
                    raise ValueError("Import header differs from the native DLL")
                imports[strings[0].decode("ascii")] = ordinal
            else:
                if int.from_bytes(body[:2], "little") != 0xAA64:
                    raise ValueError("Non-ARM64 native DLL import descriptor")
                descriptors += 1
        offset += 60 + size + size % 2
    if offset != len(archive) or imports != dict(exports) or descriptors != 3:
        raise ValueError("Generated native DLL import library export binding differs")
    return {"native_import_members": len(imports), "native_descriptor_members": descriptors}


def native_import_linker_library(layout, dll, linker, stem):
    """Generate a genuine native import library for the exact official DLL."""
    exports = native_dll_exports(dll, linker)
    lib_tool = linker.with_name("lib.exe")
    tool_identity = native_image(lib_tool, linker.parent)
    generated = layout / f"{stem}-import-library"
    generated.mkdir(exist_ok=True)
    definition = generated / f"{stem}.def"
    import_library = generated / f"{stem}.lib"
    definition_bytes = "\r\n".join(
        [f"LIBRARY {dll.name}", "EXPORTS", *(
            f"    {name} @{ordinal}" for name, ordinal in exports
        ), ""]
    ).encode("ascii")
    if not definition.exists():
        with definition.open("xb") as stream:
            stream.write(definition_bytes)
    if definition.read_bytes() != definition_bytes:
        raise ValueError("Native DLL import library definition differs from its official DLL")
    if not import_library.exists():
        run([lib_tool, "/nologo", "/machine:ARM64", f"/def:{definition}", f"/out:{import_library}"])
    members = verify_dll_import_archive(import_library, exports, dll.name)
    alias = layout / "lib" / f"{stem}.lib"
    alias.parent.mkdir(parents=True, exist_ok=True)
    if not alias.exists():
        with alias.open("xb") as stream:
            stream.write(import_library.read_bytes())
    if sha256(alias) != sha256(import_library):
        raise ValueError("Native native DLL linker library differs from the generated import library")
    return {
        "layout_path": alias.relative_to(layout).as_posix(),
        "sha256": sha256(alias),
        "official_dll_sha256": sha256(dll),
        "definition_sha256": sha256(definition),
        "native_lib_tool": tool_identity,
        "native_link_tool_sha256": sha256(linker),
        "linkage": "dynamic-import",
        **members,
    }


def native_compression_layout(owned, compression, linker):
    """Use isolated exact native headers, DLLs and dynamic link libraries."""
    layouts = {}
    receipts = {}
    for name, identity in compression.items():
        layout = owned / f"{name}-native-layout"
        layout.mkdir(exist_ok=True)
        [record_path] = sorted((PREFIX / "conda-meta").glob(f"{name}-*.json"))
        record = json.loads(record_path.read_text(encoding="utf-8"))
        header_paths = [identity["header"]["path"]]
        if name == "lzo":
            header_paths = sorted(
                path for item in record["files"]
                if (path := Path(item).as_posix()).startswith("Library/include/lzo/")
                and path.endswith(".h")
            )
        if identity["header"]["path"] not in header_paths:
            raise ValueError(f"Official native {name} development headers are missing")
        files = [*header_paths, identity["runtime"]["path"]]
        if name == "bzip2":
            files.append(identity["official_link_library"]["path"])
        staged = {}
        for item in files:
            source = PREFIX / item
            relative = PurePosixPath(item).relative_to("Library")
            if ".." in relative.parts or relative.is_absolute():
                raise ValueError(f"Unexpected native compression layout path: {item}")
            destination = layout.joinpath(*relative.parts)
            destination.parent.mkdir(parents=True, exist_ok=True)
            digest = sha256(source)
            if not destination.exists():
                with destination.open("xb") as stream:
                    stream.write(source.read_bytes())
            if sha256(destination) != digest:
                raise ValueError(f"Native compression development file changed: {item}")
            staged[item] = {"layout_path": relative.as_posix(), "sha256": digest}
        dll_path = layout / identity["runtime"]["path"].removeprefix("Library/")
        runtime = native_image(dll_path, layout)
        if runtime["sha256"] != identity["runtime"]["sha256"]:
            raise ValueError("Native compression runtime differs from its official package")
        if name == "lzo":
            # The official lzo2.lib is static. PyTables' upstream wheel
            # design keeps LZO as a separately supplied dynamic dependency.
            link = native_import_linker_library(layout, dll_path, linker, "lzo2")
        else:
            link = staged[identity["official_link_library"]["path"]]
        layouts[name] = layout
        receipts[name] = {"files": staged, "native_layout_runtime": runtime, "linker_import_library": link}
    return layouts, receipts


def blosc2_native_layout(builder, owned, linker):
    """Use PyTables' supported BLOSC2_DIR with exact official wheel data."""
    lines = SOURCE_BUILD_LOCK.read_text(encoding="utf-8").splitlines()
    [index] = [i for i, line in enumerate(lines) if line.startswith("blosc2==")]
    filename = lines[index - 1].removeprefix("# ")
    expected = lines[index + 1].strip().removeprefix("--hash=sha256:")
    if not filename.startswith("blosc2-") or not filename.endswith("-win_arm64.whl"):
        raise ValueError(
            "Exact official native Blosc2 wheel is missing from source lock"
        )
    wheel = WHEELS / filename
    if sha256(wheel) != expected:
        raise ValueError("Official native Blosc2 source-build wheel changed")
    installed = builder / "Lib" / "site-packages"
    layout = owned / "blosc2-native-layout"
    staged = {}
    with zipfile.ZipFile(wheel) as archive:
        for member in archive.infolist():
            if member.is_dir():
                continue
            name = member.filename
            if name.startswith("blosc2/include/"):
                relative = PurePosixPath(name).relative_to("blosc2")
            elif name == "blosc2/lib/libblosc2.lib":
                relative = PurePosixPath("lib/libblosc2.lib")
            elif name == "blosc2/lib/libblosc2.dll":
                # PyTables' Windows wheel stage uses libdir.parent/bin.
                relative = PurePosixPath("bin/libblosc2.dll")
            else:
                continue
            if ".." in relative.parts or relative.is_absolute():
                raise ValueError(f"Unexpected native Blosc2 wheel path: {name}")
            data = archive.read(member)
            digest = hashlib.sha256(data).hexdigest()
            if sha256(installed / name) != digest:
                raise ValueError(
                    f"Installed native Blosc2 development file changed: {name}"
                )
            destination = layout.joinpath(*relative.parts)
            destination.parent.mkdir(parents=True, exist_ok=True)
            if not destination.exists():
                with destination.open("xb") as stream:
                    stream.write(data)
            if sha256(destination) != digest:
                raise ValueError(
                    f"Native Blosc2 development layout changed: {destination}"
                )
            staged[name] = {"layout_path": relative.as_posix(), "sha256": digest}
    for name in (
        "blosc2/include/blosc2.h",
        "blosc2/lib/libblosc2.lib",
        "blosc2/lib/libblosc2.dll",
    ):
        if name not in staged:
            raise ValueError(
                f"Official native Blosc2 wheel development file missing: {name}"
            )
    # The official wheel contains a static archive and the separate DLL.
    # PyTables also has internal c-blosc symbols, so link the exact DLL.
    dll = layout / "bin" / "libblosc2.dll"
    runtime = native_image(dll, layout)
    import_linker = native_import_linker_library(layout, dll, linker, "blosc2")
    prefix_dll = PREFIX / "Library" / "bin" / "libblosc2.dll"
    if prefix_dll.exists() and sha256(prefix_dll) != runtime["sha256"]:
        raise ValueError("Native prefix already contains a different Blosc2 DLL")
    return layout, {
        "official_wheel": filename,
        "official_wheel_sha256": expected,
        "files": staged,
        "native_layout_runtime": runtime,
        "linker_import_library": import_linker,
    }


def seal_source_native_layout(compression, blosc2, compression_layout, *, create=False):
    installed = PREFIX / "Lib" / "site-packages" / "blosc2" / "lib" / "libblosc2.dll"
    runtime = native_image(installed, PREFIX)
    expected = blosc2["native_layout_runtime"]["sha256"]
    if runtime["sha256"] != expected:
        raise ValueError("Installed official Blosc2 wheel runtime differs from its source layout")
    # PEP 517 builds need not copy this DLL into Library/bin. The official
    # installed wheel remains its owner; a real duplicate must agree exactly.
    prefix_dll = PREFIX / "Library" / "bin" / "libblosc2.dll"
    copied = native_image(prefix_dll, PREFIX) if prefix_dll.exists() else None
    if copied is not None and copied["sha256"] != expected:
        raise ValueError("PyTables copied a different Blosc2 runtime to the native prefix")
    document = {
        "schema": "stingray-explorer.windows-arm64-source-native-layout.v1",
        "compression_libraries": compression,
        "compression_development_layout": compression_layout,
        "blosc2": blosc2,
        "prefix_blosc2_runtime": runtime,
        "prefix_blosc2_optional_copy": copied,
    }
    if SOURCE_NATIVE_LAYOUT_RECEIPT.exists():
        if (
            json.loads(SOURCE_NATIVE_LAYOUT_RECEIPT.read_text(encoding="utf-8"))
            != document
        ):
            raise ValueError("Verified native source-library layout changed")
    else:
        if not create:
            raise ValueError(
                "Verified PyTables native source-library layout receipt is missing"
            )
        with SOURCE_NATIVE_LAYOUT_RECEIPT.open("x", encoding="utf-8") as stream:
            json.dump(document, stream, indent=2)
            stream.write("\n")


def preserve_source_notices(build_python, owned, repaired):
    BUILT_WHEELS.mkdir(exist_ok=True)
    plan = {
        "pyerfa-2.0.1.5": [
            (
                "pyerfa-2.0.1.5.tar.gz",
                "pyerfa-2.0.1.5/liberfa/erfa/LICENSE",
                "ERFA-LICENSE.txt",
            )
        ],
        "tables-3.11.1": [
            ("hdf5-2.2.0.tar.gz", "./hdf5-2.2.0/LICENSE", "HDF5-2.2.0-LICENSE.txt"),
            *[
                (
                    "tables-3.11.1.tar.gz",
                    f"tables-3.11.1/LICENSES/{name}.txt",
                    f"PyTables-{name}.txt",
                )
                for name in (
                    "BLOSC",
                    "HDF5",
                    "H5PY",
                    "LZ4",
                    "SNAPPY",
                    "STDINT",
                    "WIN32PTHREADS",
                    "ZLIB",
                    "ZSTD",
                    "FASTLZ",
                )
            ],
        ],
    }
    receipts = []
    for project, additions in plan.items():
        wheel = one_wheel(repaired, project)
        if list(BUILT_WHEELS.glob(project + "-*-win_arm64.whl")):
            raise FileExistsError(
                f"Preserve the existing final native source wheel: {project}"
            )
        staging = owned / (project + "-notice-staging")
        staging.mkdir(exist_ok=False)
        run([build_python, "-m", "wheel", "unpack", "--dest", staging, wheel])
        [unpacked] = sorted(staging.iterdir())
        [metadata] = unpacked.glob("*.dist-info")
        notices = metadata / "licenses" / "upstream-native-build"
        notices.mkdir(parents=True, exist_ok=False)
        receipt = {
            "original_wheel": wheel.name,
            "original_sha256": sha256(wheel),
            "notices": [],
        }
        for archive, member, name in additions:
            with tarfile.open(SOURCE_ARCHIVES / archive, "r:gz") as source:
                item = source.getmember(member)
                if not item.isfile():
                    raise ValueError(f"Unexpected source licence member: {member}")
                with source.extractfile(item) as licence:
                    data = licence.read()
            output = notices / name
            output.write_bytes(data)
            receipt["notices"].append(
                {
                    "archive": archive,
                    "member": member,
                    "wheel_path": output.relative_to(unpacked).as_posix(),
                    "sha256": sha256(output),
                }
            )
        run([build_python, "-m", "wheel", "pack", "--dest-dir", BUILT_WHEELS, unpacked])
        produced = one_wheel(BUILT_WHEELS, project)
        receipt.update(final_wheel=produced.name, final_sha256=sha256(produced))
        receipts.append(receipt)
    with SOURCE_NOTICE_RECEIPT.open("x", encoding="utf-8") as stream:
        json.dump(receipts, stream, indent=2)
        stream.write("\n")


def verify_hdf_source_tree(archive_path, source, archive_sha256):
    """Require every reused extracted HDF5 public source file to match upstream."""
    source = source.resolve(strict=True)
    files = {}
    directories = set()
    with tarfile.open(archive_path, "r:gz") as archive:
        for member in archive:
            name = PurePosixPath(member.name)
            if name.is_absolute() or ".." in name.parts or not name.parts or name.parts[0] != source.name:
                raise ValueError(f"Unexpected HDF5 upstream source path: {member.name}")
            relative = name.relative_to(source.name)
            if not relative.parts:
                if not member.isdir():
                    raise ValueError("Invalid HDF5 upstream source root")
                continue
            if any(
                part.casefold().startswith(".env")
                or any(word in part.casefold() for word in ("credential", "private_key", "secret"))
                or PurePosixPath(part).suffix.casefold() in {".pem", ".key", ".pfx", ".p12"}
                for part in relative.parts
            ):
                raise ValueError(f"Unexpected private-shaped HDF5 upstream source path: {relative}")
            key = relative.as_posix()
            actual = source.joinpath(*relative.parts)
            if not actual.resolve(strict=True).is_relative_to(source) or actual.is_symlink():
                raise ValueError(f"HDF5 source path leaves its extracted tree: {relative}")
            if member.isdir():
                if not actual.is_dir() or key in directories:
                    raise ValueError(f"HDF5 upstream source directory differs: {relative}")
                directories.add(key)
            elif member.isfile():
                if not actual.is_file() or key in files or actual.stat().st_size != member.size:
                    raise ValueError(f"HDF5 upstream source file differs: {relative}")
                with archive.extractfile(member) as stream:
                    expected = hashlib.file_digest(stream, "sha256").hexdigest()
                if sha256(actual) != expected:
                    raise ValueError(f"HDF5 extracted source checksum differs: {relative}")
                files[key] = {"size": member.size, "sha256": expected}
            else:
                raise ValueError(f"Unexpected HDF5 upstream source member type: {relative}")
    actual_files = {path.relative_to(source).as_posix() for path in source.rglob("*") if path.is_file()}
    actual_directories = {path.relative_to(source).as_posix() for path in source.rglob("*") if path.is_dir()}
    if actual_files != files.keys() or actual_directories != directories:
        raise ValueError("HDF5 extracted source contains unexpected or missing paths")
    receipt = {"official_archive_sha256": archive_sha256, "files": files, "directories": sorted(directories)}
    if SOURCE_HDF5_TREE_RECEIPT.exists():
        if json.loads(SOURCE_HDF5_TREE_RECEIPT.read_text(encoding="utf-8")) != receipt:
            raise ValueError("HDF5 extracted source inventory changed since initial verification")
    else:
        with SOURCE_HDF5_TREE_RECEIPT.open("x", encoding="utf-8") as stream:
            json.dump(receipt, stream, indent=2)
            stream.write("\n")
    return len(files), len(directories)


def verify_hdf5_install(hdf_install, *, create=False):
    """Bind staged native HDF5 output bytes before downstream source reuse."""
    hdf_install = hdf_install.resolve(strict=True)
    files = {}
    for path in sorted(hdf_install.rglob("*")):
        if not path.is_file():
            continue
        relative = path.relative_to(hdf_install)
        if path.is_symlink() or not path.resolve(strict=True).is_relative_to(hdf_install) or any(
            part.casefold().startswith(".env")
            or any(word in part.casefold() for word in ("credential", "private_key", "secret"))
            or Path(part).suffix.casefold() in {".pem", ".key", ".pfx", ".p12"}
            for part in relative.parts
        ):
            raise ValueError(f"Unexpected HDF5 development install path: {relative}")
        files[relative.as_posix()] = {"bytes": path.stat().st_size, "sha256": sha256(path)}
    bin_dir = hdf_install / "bin"
    images = sorted(bin_dir.glob("*.dll")) + sorted(bin_dir.glob("*.exe"))
    required = {"bin/pytables_hdf5.dll", "bin/pytables_hdf5_hl.dll", "lib/pytables_hdf5.lib", "include/hdf5.h"}
    if not required.issubset(files):
        raise ValueError("The native HDF5 development install is incomplete")
    for image in images:
        print(native_image(image, bin_dir), flush=True)
    verify_no_ancillary_imports(images)
    receipt = {
        "source_tree_sha256": sha256(SOURCE_HDF5_TREE_RECEIPT),
        "source_toolchain_sha256": sha256(SOURCE_TOOLCHAIN_RECEIPT),
        "files": files,
    }
    if SOURCE_HDF5_INSTALL_RECEIPT.exists():
        if json.loads(SOURCE_HDF5_INSTALL_RECEIPT.read_text(encoding="utf-8")) != receipt:
            raise ValueError("Native HDF5 development install changed since its verified build")
    elif create:
        with SOURCE_HDF5_INSTALL_RECEIPT.open("x", encoding="utf-8") as stream:
            json.dump(receipt, stream, indent=2)
            stream.write("\n")
    else:
        raise ValueError("Native HDF5 development install receipt is missing")
    return receipt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "stage", choices=("hdf5", "pyerfa", "tables", "repair", "notices")
    )
    args = parser.parse_args()
    require_native_interpreter()
    tools = {}
    for name in ("cl.exe", "link.exe", "cmake.exe", "ninja.exe"):
        candidate = shutil.which(name)
        if candidate is None:
            raise RuntimeError(
                f"Official native compiler/build utility unavailable: {name}"
            )
        tools[name] = Path(candidate)
    record_toolchain(tools)
    cmake = tools["cmake.exe"]
    run([cmake, "--version"])
    run([tools["ninja.exe"], "--version"])
    upstream = SOURCE_ARCHIVES
    verified_sources = official_sources()
    owned = CACHE / "source-wheel-build"
    owned.mkdir(exist_ok=True)
    wheelhouse = WHEELS
    library = PREFIX / "Library"
    # pip adds nested cache and wheel paths below TEMP on Windows. Keep
    # this build-only directory close to the checkout to fit Win32 paths.
    temporary = ROOT / ".pixi" / "w"
    temporary.mkdir(parents=True, exist_ok=True)
    os.environ.update(
        {
            "PIP_CONFIG_FILE": os.devnull,
            "PIP_NO_CACHE_DIR": "1",
            "PIP_NO_INDEX": "1",
            "PIP_FIND_LINKS": str(wheelhouse),
            "PIP_KEYRING_PROVIDER": "disabled",
            "TEMP": str(temporary),
            "TMP": str(temporary),
        }
    )
    hdf_source = owned / "hdf5-2.2.0"
    hdf_build = owned / "hdf5-build"
    hdf_install = owned / "hdf5-install"
    hdf_bin = hdf_install / "bin"
    if args.stage == "hdf5":
        archive = upstream / "hdf5-2.2.0.tar.gz"
        if not hdf_source.exists():
            run(["tar.exe", "-xf", archive, "-C", owned])
        verify_hdf_source_tree(archive, hdf_source, verified_sources["hdf5"])
        # Follow upstream PyTables' supported HDF5 basename prefix so the
        # official h5py wheel's unprefixed hdf5.dll remains independent.
        run(
            [
                cmake,
                "-S",
                hdf_source,
                "-B",
                hdf_build,
                "-G",
                "Ninja",
                "-DCMAKE_BUILD_TYPE=Release",
                f"-DCMAKE_INSTALL_PREFIX={hdf_install}",
                f"-DCMAKE_PREFIX_PATH={library}",
                "-DCMAKE_C_COMPILER=cl.exe",
                "-DBUILD_SHARED_LIBS=ON",
                # The locked native prefix owns the compiler runtime; keep the
                # HDF5 development install limited to its actual HDF5 binaries.
                "-DCMAKE_INSTALL_SYSTEM_RUNTIME_LIBS_SKIP=TRUE",
                "-DBUILD_TESTING=OFF",
                "-DHDF5_BUILD_TOOLS=ON",
                "-DHDF5_BUILD_EXAMPLES=OFF",
                "-DHDF5_BUILD_CPP_LIB=OFF",
                "-DHDF5_BUILD_FORTRAN=OFF",
                "-DHDF5_BUILD_JAVA=OFF",
                "-DHDF5_ENABLE_ZLIB_SUPPORT=ON",
                "-DHDF5_ENABLE_SZIP_SUPPORT=ON",
                "-DHDF5_ENABLE_SZIP_ENCODING=ON",
                "-DHDF5_EXTERNAL_LIB_PREFIX=pytables_",
            ]
        )
        run([cmake, "--build", hdf_build, "--parallel", "2"])
        run([cmake, "--install", hdf_build])
    if args.stage not in {"pyerfa", "notices"}:
        verify_hdf5_install(hdf_install, create=args.stage == "hdf5")
    if args.stage == "hdf5":
        return
    builder = owned / "python-tools"
    build_python = builder / "Scripts" / "python.exe"
    if not build_python.is_file():
        run([sys.executable, "-m", "venv", builder])
    run(
        [
            build_python,
            "-m",
            "pip",
            "--isolated",
            "--disable-pip-version-check",
            "--no-input",
            "--no-cache-dir",
            "--keyring-provider",
            "disabled",
            "install",
            "--no-index",
            "--find-links",
            wheelhouse,
            "--require-hashes",
            "--no-deps",
            "--only-binary=:all:",
            "-r",
            SOURCE_BUILD_LOCK,
        ]
    )
    blosc_bin = builder / "Lib" / "site-packages" / "blosc2" / "lib"
    blosc_provenance = None
    compression_provenance = None
    compression_layout_provenance = None
    if args.stage in {"tables", "repair", "notices"}:
        compression_provenance = compression_library_identity(tools["link.exe"])
        compression_layouts, compression_layout_provenance = native_compression_layout(
            owned, compression_provenance, tools["link.exe"]
        )
        blosc_layout, blosc_provenance = blosc2_native_layout(builder, owned, tools["link.exe"])
        blosc_bin = blosc_layout / "bin"
        os.environ.update(
            {
                "CONDA_PREFIX": str(PREFIX),
                "BLOSC2_DIR": str(blosc_layout),
                "LZO_DIR": str(compression_layouts["lzo"]),
                "BZIP2_DIR": str(compression_layouts["bzip2"]),
            }
        )
        if args.stage != "tables":
            seal_source_native_layout(compression_provenance, blosc_provenance, compression_layout_provenance)
    os.environ.update(
        {
            "HDF5_DIR": str(hdf_install),
            "HDF5_USE_PREFIX": "1",
            "PATH": os.pathsep.join(
                (
                    str(hdf_bin),
                    str(blosc_bin),
                    str(library / "bin"),
                    os.environ.get("PATH", ""),
                )
            ),
        }
    )
    raw_wheels = owned / "raw-wheels"
    raw_wheels.mkdir(exist_ok=True)
    repaired = owned / "repaired-wheels"
    repaired.mkdir(exist_ok=True)
    projects = {
        "pyerfa": ("pyerfa-2.0.1.5",),
        "tables": ("tables-3.11.1",),
    }
    if args.stage in projects:
        for project in projects[args.stage]:
            if any(raw_wheels.glob(project + "-*-win_arm64.whl")):
                raise FileExistsError(
                    f"Preserve and inspect the existing native source wheel before rebuilding: {project}"
                )
            if project.startswith("tables-"):
                # Same established compatibility define as the official conda
                # PyTables recipe for modern Blosc2 header versions.
                os.environ["CFLAGS"] = "-DBLOSC2_MAX_DIM=8"
            run(
                [
                    build_python,
                    "-m",
                    "pip",
                    "--isolated",
                    "--disable-pip-version-check",
                    "--no-input",
                    "--no-cache-dir",
                    "--keyring-provider",
                    "disabled",
                    "wheel",
                    "--no-index",
                    "--find-links",
                    wheelhouse,
                    "--no-build-isolation",
                    "--no-deps",
                    "--wheel-dir",
                    raw_wheels,
                    upstream / (project + ".tar.gz"),
                ]
            )
            if project.startswith("tables-"):
                after = compression_library_identity(tools["link.exe"])
                if after != compression_provenance:
                    raise ValueError(
                        "Native compression development files changed while building PyTables"
                    )
                seal_source_native_layout(after, blosc_provenance, compression_layout_provenance, create=True)
    if args.stage == "repair":
        erfa_wheel = one_wheel(raw_wheels, "pyerfa-2.0.1.5")
        tables_wheel = one_wheel(raw_wheels, "tables-3.11.1")
        if any(repaired.glob("tables-3.11.1-*-win_arm64.whl")):
            raise FileExistsError(
                "Preserve the repaired native Tables wheel; use the notices stage"
            )
        erfa_repaired = repaired / erfa_wheel.name
        if erfa_repaired.is_file():
            if erfa_repaired.read_bytes() != erfa_wheel.read_bytes():
                raise ValueError("The preserved PyERFA wheel changed")
        else:
            shutil.copyfile(erfa_wheel, erfa_repaired)
        run(
            [
                build_python,
                "-m",
                "delvewheel",
                "repair",
                "--no-mangle",
                "libblosc2.dll",
                # PyTables' upstream Windows wheel build keeps separately
                # supplied LZO libraries out of the wheel for licensing.
                "--exclude",
                os.pathsep.join(("lzo2.dll", "liblzo2.dll", "lzo1.dll")),
                "--add-path",
                os.pathsep.join((str(hdf_bin), str(blosc_bin), str(library / "bin"))),
                "-w",
                repaired,
                tables_wheel,
            ]
        )
    if args.stage == "notices":
        preserve_source_notices(build_python, owned, repaired)


if __name__ == "__main__":
    main()
