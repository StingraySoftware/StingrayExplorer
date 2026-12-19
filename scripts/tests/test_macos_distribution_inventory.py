"""Exercise sample-data inventory and containment with actual bundled observations."""

from email import policy
from email.parser import BytesParser
import json
from pathlib import Path
import shutil
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import macos_distribution_inventory as inventory  # noqa: E402


@pytest.fixture
def data(tmp_path):
    source = inventory.ROOT.resolve()
    runtime = source / ".pixi/envs/default"
    sites = sorted(runtime.glob("lib/python3*/site-packages")) + [runtime / "Lib/site-packages"]
    installed = next((site for site in sites if (site / "stingray/tests/data").is_dir()), None)
    if installed is None:
        pytest.skip("Requires the locked Stingray runtime with its original test-data files")
    metadata_files = list(installed.glob("stingray-*.dist-info/METADATA"))
    if len(metadata_files) != 1:
        pytest.skip("Requires the installed Stingray distribution metadata")
    version = BytesParser(policy=policy.default).parsebytes(metadata_files[0].read_bytes())["Version"]
    config = json.loads((source / "package.json").read_bytes())
    allowlist = next(entry["filter"] for entry in config["build"]["extraResources"] if entry["to"] == "files")
    app = tmp_path.resolve() / "Stingray Explorer.app"
    bundled = app / inventory.RESOURCE_PATH / "files/data"
    bundled.mkdir(parents=True)
    for relative in allowlist:
        original = source / "files" / relative
        assert original.is_file(), f"Missing declared bundled data {relative}"
        shutil.copyfile(original, app / inventory.RESOURCE_PATH / "files" / relative)
    return app, source, installed, bundled, version


def test_exact_fixture_match_does_not_grant_redistribution(data):
    app, source, installed, _, version = data
    evidence = inventory.sample_inventory(app, source, {"versions": {"stingray": version}}, installed)
    fixtures = {name: entry for name, entry in evidence.items() if entry["kind"] == "scientific-sample"}
    assert len(fixtures) == 9
    for name, fixture in fixtures.items():
        assert fixture["installed_stingray_test_fixture"]["matches_sha256"], name
        assert fixture["installed_stingray_test_fixture"]["version"] == version
        assert fixture["redistribution"] == "review-required"
    assert evidence["DATA_README.txt"]["kind"] == "project-provenance-readme"


def test_unknown_bundle_sample_is_rejected(data):
    app, source, _, bundled, _ = data
    shutil.copyfile(source / "files/data/lcurve_new.fits", bundled / "extra.fits")
    with pytest.raises(ValueError, match="Unexpected.*data/extra.fits"):
        inventory.sample_inventory(app, source, {})


def test_symlinked_bundle_sample_is_rejected(data):
    app, source, _, bundled, _ = data
    target = bundled / "xte_gx_test.evt.gz"
    target.unlink()
    target.symlink_to(source / "files/data/xte_gx_test.evt.gz")
    with pytest.raises(ValueError, match="contains a symlink"):
        inventory.sample_inventory(app, source, {})


def test_modified_bundle_sample_is_rejected(data):
    app, source, _, bundled, _ = data
    target = bundled / "xte_gx_test.evt.gz"
    with target.open("r+b") as stream:
        original = stream.read(1)
        assert original
        stream.seek(0)
        stream.write(bytes([original[0] ^ 1]))
    with pytest.raises(ValueError, match="differs from checkout bytes"):
        inventory.sample_inventory(app, source, {})
