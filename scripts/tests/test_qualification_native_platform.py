"""Exercise the Windows package inventory with real locked SDK model data."""

from pathlib import Path
import shutil
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from qualification_native_platform import package_inventory  # noqa: E402


def test_native_inventory_admits_only_public_bundled_sdk_model(tmp_path):
    runtime = Path(__file__).resolve().parents[2] / ".pixi/envs/default"
    site_packages = [*runtime.glob("lib/python3*/site-packages"), runtime / "Lib/site-packages"]
    model_path = Path("botocore/data/secretsmanager/2017-10-17")
    model = next((site / model_path for site in site_packages if (site / model_path).is_dir()), None)
    if model is None:
        pytest.skip("Requires the actual locked Botocore service model")

    expected = {
        "endpoint-rule-set-1.json": "b720ff541322f2e9e7c52a7a548132fad9fbb7d3e425cef4ae10d313e227703d",
        "examples-1.json": "dcb298c7fb9ce3ca970c5c7b9bc714da5f17072ab5c2edbc8797ce820ae60c22",
        "paginators-1.json": "c05a045ba9bf8d148002df03d6be786bd5d75a765eae4167f37b078f8d77fb0c",
        "service-2.json": "238bf56f013ca1a54e8a4288dcef0ea39d371d56dc3a6d7dafd128ec84661402",
        "service-2.sdk-extras.json": "204037bb1b633d8f08d689feab65bdfada331c72159a7790c81ea00937184eba",
    }
    assert {file.name for file in model.iterdir()} == expected.keys()
    backend = tmp_path / "resources/python-backend"
    destination = backend / "_internal" / model_path
    destination.mkdir(parents=True)
    for name in expected:
        original = model / name
        assert original.is_file() and not original.is_symlink()
        shutil.copyfile(original, destination / name)

    entries = package_inventory(tmp_path, backend)
    for name, digest in expected.items():
        entry = entries[(destination / name).relative_to(tmp_path).as_posix()]
        assert entry["kind"] == "file" and entry["sha256"] == digest

    # The same authentic public model is only admitted at the exact bundled path.
    shutil.move(str(destination.parent), tmp_path / "secretsmanager")
    with pytest.raises(ValueError, match="Unexpected restricted directory"):
        package_inventory(tmp_path, backend)
