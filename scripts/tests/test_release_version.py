"""Check release version evidence against the actual source manifest."""

import json
from pathlib import Path
import sys

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
from release_version import macos_application_version, require_release_version  # noqa: E402


def test_preview_and_historical_numeric_bundle_versions():
    source = json.loads((SCRIPTS.parent / "package.json").read_text())
    mac = source["build"]["mac"]
    info = {
        "CFBundleShortVersionString": mac["bundleShortVersion"],
        "StingrayExplorerVersion": mac["extendInfo"]["StingrayExplorerVersion"],
    }
    assert macos_application_version(info) == source["version"]
    assert require_release_version(source["version"]) == source["version"]
    # The preserved stable rehearsal records the original numeric version only.
    legacy = {"CFBundleShortVersionString": mac["bundleShortVersion"]}
    assert macos_application_version(legacy) == mac["bundleShortVersion"]
    with pytest.raises(ValueError, match="disagrees"):
        macos_application_version({**info, "CFBundleShortVersionString": "99.0.0"})
    with pytest.raises(ValueError, match="Invalid application version"):
        require_release_version(source["version"] + "/private")
