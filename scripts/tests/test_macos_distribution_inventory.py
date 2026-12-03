"""Test local sample-data inventory review and containment checks."""

import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import macos_distribution_inventory as inventory  # noqa: E402


@pytest.fixture
def data(tmp_path):
    source = tmp_path / "source"
    app = tmp_path / "Stingray Explorer.app"
    bundled = app / inventory.RESOURCE_PATH / "files/data"
    original = source / "files/data"
    upstream = tmp_path / "installed/stingray/tests/data"
    for parent in (bundled, original, upstream):
        parent.mkdir(parents=True)
        (parent / "example.evt").write_bytes(b"exact test fixture")
    for parent in (bundled, original):
        (parent / "DATA_README.txt").write_text("Fixture reference")
    (source / "package.json").write_text(
        json.dumps(
            {
                "build": {
                    "extraResources": [
                        {
                            "to": "files",
                            "filter": ["data/DATA_README.txt", "data/example.evt"],
                        },
                    ]
                },
            }
        )
    )
    return app, source, upstream.parents[2], bundled


def test_exact_fixture_match_does_not_grant_redistribution(data):
    app, source, installed, _ = data
    evidence = inventory.sample_inventory(
        app, source, {"versions": {"stingray": "2.3.2"}}, installed
    )
    fixture = evidence["example.evt"]
    assert fixture["installed_stingray_test_fixture"]["matches_sha256"]
    assert fixture["redistribution"] == "review-required"
    assert evidence["DATA_README.txt"]["kind"] == "project-provenance-readme"


def test_unknown_bundle_sample_is_rejected(data):
    app, source, _, bundled = data
    (bundled / "extra.fits").write_bytes(b"unexpected")
    with pytest.raises(ValueError, match="Unexpected.*data/extra.fits"):
        inventory.sample_inventory(app, source, {})


def test_symlinked_bundle_sample_is_rejected(data):
    app, source, _, bundled = data
    target = bundled / "example.evt"
    target.unlink()
    target.symlink_to(source / "files/data/example.evt")
    with pytest.raises(ValueError, match="contains a symlink"):
        inventory.sample_inventory(app, source, {})


def test_modified_bundle_sample_is_rejected(data):
    app, source, _, bundled = data
    (bundled / "example.evt").write_bytes(b"wrong test fixture")
    with pytest.raises(ValueError, match="differs from checkout bytes"):
        inventory.sample_inventory(app, source, {})
