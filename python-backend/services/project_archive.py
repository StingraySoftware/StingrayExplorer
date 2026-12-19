"""Streaming ZIP64 project arrays, bounded metadata, and verified manifests."""

import hashlib
import json
import math
import platform
import re
import zipfile

import numpy as np

SCHEMA = "stingray-explorer.project.v2"
MANIFEST_LIMIT = 64 * 1024**2
CHUNK = 1024**2


def floating_format(dtype):
    """Describe the floating ABI: f16 can mean x87 or IEEE quad."""
    info = np.finfo(dtype)
    return {"mantissa": info.nmant, "maxexp": info.maxexp}


def compatible_numeric_dtype(record):
    try:
        dtype = np.dtype(record["numeric_dtype"])
        if floating_format(dtype) == record["numeric_format"]:
            return dtype
    except (TypeError, ValueError):
        pass
    return None


def exact_portable_dtype(array):
    """Check in bounded chunks, including each complex component separately."""
    dtype = np.dtype("complex128" if array.dtype.kind == "c" else "float64")
    block = max(1, CHUNK // array.dtype.itemsize)
    with np.errstate(over="ignore", invalid="ignore", under="ignore"):
        for start in range(0, array.size, block):
            original = array.flat[start : start + block]
            restored = original.astype(dtype).astype(array.dtype)
            components = ("real", "imag") if array.dtype.kind == "c" else ("real",)
            if any(
                not np.array_equal(
                    getattr(original, part), getattr(restored, part), equal_nan=True
                )
                for part in components
            ):
                return None
    return dtype


class HashWriter:
    def __init__(self, stream):
        self.stream = stream
        self.digest = hashlib.sha256()
        self.size = 0

    def write(self, data):
        self.digest.update(data)
        self.size += len(data)
        return self.stream.write(data)

    def flush(self):
        self.stream.flush()


def _write_x87(writer, array, descriptor):
    """Preserve each 80-bit payload without serializing unused storage."""
    header = np.lib.format.header_data_from_array_1_0(array)
    np.lib.format.write_array_header_2_0(writer, header)
    # The array is already a void view. Copy bounded blocks in NPY order
    # without any floating-point conversion, including for complex values.
    values = array.T if header["fortran_order"] else array
    width = array.itemsize // (2 if descriptor[1] == "c" else 1)
    padding = slice(10, None) if descriptor[0] == "<" else slice(0, width - 10)
    block = max(1, CHUNK // array.itemsize)
    for start in range(0, values.size, block):
        chunk = values.flat[start : start + block]
        chunk.view(np.uint8).reshape(-1, width)[:, padding] = 0
        writer.write(chunk.tobytes())


class ArrayWriter:
    def __init__(self, archive):
        self.archive = archive
        self.records = {}
        self.seen = {}

    def __call__(self, value):
        identity = id(value)
        if identity in self.seen:
            return self.seen[identity][1]
        array = np.asarray(value)
        if array.dtype.hasobject:
            raise ValueError("Object arrays cannot be saved in a project")
        numeric_record = {}
        stored = array
        if array.dtype.kind in "fc" and array.dtype.itemsize > (
            16 if array.dtype.kind == "c" else 8
        ):
            # Keep the original bytes readable even on NumPy builds without
            # this dtype. A void array has a portable, non-executable header.
            stored = array.view(f"V{array.dtype.itemsize}")
            numeric_record = {
                "numeric_dtype": array.dtype.str,
                "numeric_format": floating_format(array.dtype),
            }
            portable_dtype = exact_portable_dtype(array)
            if portable_dtype is not None:
                numeric_record["portable_file"] = self.write_array(
                    array, cast_dtype=portable_dtype
                )
        name = self.write_array(stored, numeric_record)
        reference = {"$array_file": name, "scalar": isinstance(value, np.generic)}
        if numeric_record:
            # Older application readers reject this reference instead of
            # accidentally importing the opaque raw bytes as scientific data.
            reference["numeric"] = True
        # Retain the object while writing so Python cannot reuse an identifier.
        self.seen[identity] = (value, reference)
        return reference

    def write_array(self, array, metadata=None, *, cast_dtype=None):
        name = f"arrays/{len(self.records):08d}.npy"
        with self.archive.open(name, "w", force_zip64=True) as stream:
            writer = HashWriter(stream)
            if (
                metadata
                and metadata.get("numeric_format") == {"mantissa": 63, "maxexp": 16384}
                and platform.machine().lower() in {"x86_64", "amd64", "i386", "i686"}
            ):
                _write_x87(writer, array, metadata["numeric_dtype"])
            elif cast_dtype is None:
                np.lib.format.write_array(writer, array, allow_pickle=False)
            else:
                np.lib.format.write_array_header_2_0(
                    writer,
                    {
                        "descr": np.lib.format.dtype_to_descr(cast_dtype),
                        "fortran_order": False,
                        "shape": array.shape,
                    },
                )
                block = max(1, CHUNK // array.dtype.itemsize)
                for start in range(0, array.size, block):
                    writer.write(
                        array.flat[start : start + block].astype(cast_dtype).tobytes()
                    )
        self.records[name] = {
            "sha256": writer.digest.hexdigest(),
            "size": writer.size,
            **(metadata or {}),
        }
        return name


def _array_header(stream):
    version = np.lib.format.read_magic(stream)
    if version == (1, 0):
        return np.lib.format.read_array_header_1_0(stream)
    if version == (2, 0):
        return np.lib.format.read_array_header_2_0(stream)
    raise ValueError("Unsupported project array encoding")


def _require_memory(total, archive_budget_bytes):
    import psutil

    available = psutil.virtual_memory().available
    if total > available * 0.75:
        raise ValueError("Not enough available memory to reopen this project safely")
    if archive_budget_bytes is not None:
        if type(archive_budget_bytes) is not int or archive_budget_bytes < 0:
            raise ValueError("Invalid project archive memory budget")
        if total > archive_budget_bytes:
            raise ValueError("Project arrays exceed the requested memory budget")


def verify(archive, *, allocating=False, archive_budget_bytes=None):
    """Check all headers before streaming the bodies or allocating arrays.

    An optional caller budget can only lower the memory ceiling. Always
    recheck available memory after the potentially long checksum pass.
    """
    infos = archive.infolist()
    names = [info.filename for info in infos]
    if len(names) != len(set(names)) or "manifest.json" not in names:
        raise ValueError("Invalid or duplicate project archive entries")
    info = archive.getinfo("manifest.json")
    if info.file_size > MANIFEST_LIMIT:
        raise ValueError("Project metadata exceeds the 64 MiB limit")

    def reject(value):
        raise ValueError("Non-finite project JSON constant")

    payload = json.loads(archive.read(info), parse_constant=reject)
    if payload.get("schema") != SCHEMA or not isinstance(payload.get("arrays"), dict):
        raise ValueError("Unsupported project archive schema")
    if set(names) != {"manifest.json", *payload["arrays"]}:
        raise ValueError("Project archive entries do not match its manifest")
    total = 0
    for name, record in payload["arrays"].items():
        if not name.startswith("arrays/") or not name.endswith(".npy") or ".." in name:
            raise ValueError("Invalid project array reference")
        info = archive.getinfo(name)
        if info.compress_type != zipfile.ZIP_STORED or info.file_size != record["size"]:
            raise ValueError("Invalid project array size or compression")
        with archive.open(info) as stream:
            shape, _, dtype = _array_header(stream)
            size = math.prod(shape) * dtype.itemsize
            if (
                dtype.hasobject
                or any(dimension < 0 for dimension in shape)
                or size != info.file_size - stream.tell()
            ):
                raise ValueError("Invalid project array dimensions or dtype")
            total += size
            if "numeric_dtype" in record:
                descriptor = record["numeric_dtype"]
                if (
                    not isinstance(descriptor, str)
                    or re.fullmatch(r"[<>][fc](12|16|24|32)", descriptor) is None
                    or dtype.kind != "V"
                    or dtype.itemsize != int(descriptor[2:])
                    or not isinstance(record.get("numeric_format"), dict)
                    or set(record["numeric_format"]) != {"mantissa", "maxexp"}
                ):
                    raise ValueError("Invalid extended floating project array")
                portable = record.get("portable_file")
                if portable is not None and (
                    portable == name or portable not in payload["arrays"]
                ):
                    raise ValueError("Invalid portable project array reference")
                if compatible_numeric_dtype(record) is None and portable is None:
                    raise ValueError(
                        "This project's extended floating values cannot be represented exactly on this platform; reopen it on the original platform"
                    )
    if allocating:
        _require_memory(total, archive_budget_bytes)
    for name, record in payload["arrays"].items():
        with archive.open(name) as stream:
            digest = hashlib.sha256()
            while chunk := stream.read(CHUNK):
                digest.update(chunk)
            if digest.hexdigest() != record["sha256"]:
                raise ValueError("Project array checksum mismatch")
    if allocating:
        _require_memory(total, archive_budget_bytes)
    return payload


class ArrayReader:
    def __init__(self, archive, manifest):
        self.archive = archive
        self.manifest = manifest
        self.cache = {}

    def _read_portable(self, name, record):
        # verify() has already hashed both members. Only the original header
        # is needed here, never a full allocation of the incompatible bytes.
        portable_name = record["portable_file"]
        if "numeric_dtype" in self.manifest["arrays"][portable_name]:
            raise ValueError("Invalid nested portable array reference")
        with self.archive.open(name) as stream:
            shape, _, _ = _array_header(stream)
        expected = np.dtype(
            "complex128" if record["numeric_dtype"][1] == "c" else "float64"
        )
        with self.archive.open(portable_name) as stream:
            portable_shape, _, dtype = _array_header(stream)
        if portable_shape != shape or dtype != expected:
            raise ValueError("Invalid portable array shape or dtype")
        with self.archive.open(portable_name) as stream:
            return np.lib.format.read_array(stream, allow_pickle=False)

    def __call__(self, reference):
        name = reference["$array_file"]
        if (
            set(reference)
            not in ({"$array_file", "scalar"}, {"$array_file", "scalar", "numeric"})
            or not isinstance(reference["scalar"], bool)
            or name not in self.manifest["arrays"]
        ):
            raise ValueError("Invalid project array reference")
        record = self.manifest["arrays"][name]
        if ("numeric_dtype" in record) != (reference.get("numeric") is True):
            raise ValueError("Invalid project numeric array reference")
        if name not in self.cache:
            extended = "numeric_dtype" in record
            dtype = compatible_numeric_dtype(record) if extended else None
            if extended and dtype is None:
                array = self._read_portable(name, record)
            else:
                with self.archive.open(name) as stream:
                    array = np.lib.format.read_array(stream, allow_pickle=False)
                if extended:
                    array = array.view(dtype)
            self.cache[name] = array
        array = self.cache[name]
        if reference["scalar"] and array.shape != ():
            raise ValueError("Invalid project scalar shape")
        return array[()] if reference["scalar"] else array
