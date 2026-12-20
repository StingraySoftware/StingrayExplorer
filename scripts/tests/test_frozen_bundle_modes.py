"""Reproduce distribution permission normalization on actual files."""

import os
from pathlib import Path
import shutil
import stat
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
from build_backend import bundle_digest, normalize_frozen_bundle_modes  # noqa: E402


pytestmark = pytest.mark.skipif(os.name != "posix", reason="POSIX distribution modes")
OBSERVATION = ROOT / "files/data/xte_gx_test.evt.gz"


def _actual_bundle(directory: Path, data_mode: int) -> Path:
    directory.mkdir()
    data = directory / OBSERVATION.name
    shutil.copyfile(OBSERVATION, data)
    data.chmod(data_mode)
    launcher = directory / "python"
    shutil.copyfile(Path(sys.executable).resolve(), launcher)
    launcher.chmod(0o755)
    (directory / "observation.evt.gz").symlink_to(data.name)
    return directory


def test_restrictive_generated_modes_match_standard_distribution(tmp_path):
    restrictive = _actual_bundle(tmp_path / "restrictive", 0o600)
    standard = _actual_bundle(tmp_path / "standard", 0o644)
    expected = bundle_digest(standard)
    assert bundle_digest(restrictive) != expected
    normalize_frozen_bundle_modes(restrictive)
    assert bundle_digest(restrictive) == expected
    assert stat.S_IMODE((restrictive / "python").stat().st_mode) == 0o755
    assert (restrictive / "observation.evt.gz").is_symlink()
    normalize_frozen_bundle_modes(standard)
    assert bundle_digest(standard) == expected


def test_unsafe_distribution_mode_is_refused(tmp_path):
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    data = bundle / OBSERVATION.name
    shutil.copyfile(OBSERVATION, data)
    data.chmod(0o666)
    with pytest.raises(ValueError, match="Unsafe generated frozen file mode"):
        normalize_frozen_bundle_modes(bundle)
    assert stat.S_IMODE(data.stat().st_mode) == 0o666
    assert data.read_bytes() == OBSERVATION.read_bytes()


def test_restrictive_hardlink_cannot_change_the_original_file_mode(tmp_path):
    original = tmp_path / OBSERVATION.name
    shutil.copyfile(OBSERVATION, original)
    original.chmod(0o600)
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    os.link(original, bundle / original.name)
    with pytest.raises(ValueError, match="Cannot normalize a hardlinked frozen file"):
        normalize_frozen_bundle_modes(bundle)
    assert stat.S_IMODE(original.stat().st_mode) == 0o600
    assert original.read_bytes() == OBSERVATION.read_bytes()
