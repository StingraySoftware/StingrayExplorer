"""Verify executable identity using actual native images and mission bytes."""

import ctypes
from hashlib import sha256
from pathlib import Path
import platform
import struct
import sys
import sysconfig

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
from build_backend import (  # noqa: E402
    linux_elf_architecture,
    runtime_architecture,
    validate_frozen_architecture,
    windows_pe_architecture,
)


def test_actual_executable_matches_the_scientific_process_architecture():
    executable = Path(sys.executable)
    expected = platform.machine()
    if sys.platform == "win32":
        # CPython's build platform is independent of the PE parser and
        # describes the interpreter ABI even on an ARM64 Windows host.
        expected = {"win-amd64": "AMD64", "win-arm64": "ARM64"}[
            sysconfig.get_platform()
        ]
        assert windows_pe_architecture(executable) == expected
    elif sys.platform == "linux":
        expected = {"linux-x86_64": "x86_64", "linux-aarch64": "aarch64"}[
            sysconfig.get_platform()
        ]
        assert linux_elf_architecture(executable) == expected
        assert linux_elf_architecture(Path("/bin/true")) == expected
    assert runtime_architecture() == expected
    receipt = {"platform": sys.platform, "architecture": expected}
    validate_frozen_architecture(receipt, executable)


def test_real_mission_fits_is_not_a_pe_image():
    observed = ROOT / "files/data/xte_gx_test.evt.gz"
    assert sha256(observed.read_bytes()).hexdigest() == (
        "34fe9cbfe71bf89b5bec24e93adc113557c3a09349e90f51476beb8a24bfbf6d"
    )
    with pytest.raises(ValueError, match="Invalid DOS executable header"):
        windows_pe_architecture(observed)


def test_real_mission_fits_is_not_an_elf_image():
    observed = ROOT / "files/data/xte_gx_test.evt.gz"
    assert sha256(observed.read_bytes()).hexdigest() == (
        "34fe9cbfe71bf89b5bec24e93adc113557c3a09349e90f51476beb8a24bfbf6d"
    )
    with pytest.raises(ValueError, match="Invalid little-endian 64-bit ELF header"):
        linux_elf_architecture(observed)


@pytest.mark.skipif(
    sys.platform != "win32", reason="Requires an actual Windows executable"
)
def test_truncated_copy_of_actual_windows_pe_image_is_refused(tmp_path):
    executable = Path(sys.executable)
    truncated = tmp_path / "truncated.exe"
    with executable.open("rb") as stream:
        dos_header = stream.read(64)
        truncated.write_bytes(dos_header)
        pe_offset = struct.unpack_from("<I", dos_header, 60)[0]
        stream.seek(0)
        short_optional_header = stream.read(pe_offset + 25)
    with pytest.raises(ValueError, match="Invalid PE executable header"):
        windows_pe_architecture(truncated)
    truncated.write_bytes(short_optional_header)
    receipt = {"platform": sys.platform, "architecture": runtime_architecture()}
    with pytest.raises(ValueError, match="Invalid 64-bit PE image headers"):
        validate_frozen_architecture(receipt, truncated)
    assert windows_pe_architecture(executable) == runtime_architecture()


@pytest.mark.skipif(sys.platform != "win32", reason="Requires actual Windows emulation")
def test_emulated_process_rejects_an_actual_native_host_executable():
    process = runtime_architecture()
    native = platform.machine().upper()
    if process == native:
        pytest.skip("Requires an actual executable of a different native Windows ABI")
    buffer = ctypes.create_unicode_buffer(32768)
    size = ctypes.windll.kernel32.GetWindowsDirectoryW(buffer, len(buffer))
    assert 0 < size < len(buffer)
    actual_native = Path(buffer.value) / "System32/cmd.exe"
    assert windows_pe_architecture(actual_native) == native
    receipt = {"platform": sys.platform, "architecture": runtime_architecture()}
    with pytest.raises(ValueError, match="launcher reports"):
        validate_frozen_architecture(receipt, actual_native)
