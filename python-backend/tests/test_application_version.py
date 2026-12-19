"""package.json is the single source of the application version."""

import json
from pathlib import Path
import shutil
import subprocess
import sys
import tomllib

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "python-backend"


def _package_version():
    return json.loads((ROOT / "package.json").read_text(encoding="utf-8"))["version"]


def _reported_versions(entrypoint=BACKEND / "main.py", passed_version=None):
    """Load the real entrypoint in a disposable process with explicit app version."""
    code = """
import importlib.util
import json
import os
import secrets
import sys

entrypoint, backend, passed_version = sys.argv[1:]
sys.path.insert(0, backend)
if passed_version:
    os.environ['STINGRAY_EXPLORER_VERSION'] = passed_version
else:
    os.environ.pop('STINGRAY_EXPLORER_VERSION', None)
spec = importlib.util.spec_from_file_location('version_check_backend', entrypoint)
module = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = module
spec.loader.exec_module(module)
app = module.create_app(session_secret=secrets.token_urlsafe(48))
print(json.dumps([module.application_version(), app.openapi()['info']['version']]))
"""
    completed = subprocess.run(
        [sys.executable, "-B", "-c", code, str(entrypoint), str(BACKEND), passed_version or ""],
        cwd=BACKEND, capture_output=True, text=True, timeout=60, check=True,
    )
    return json.loads(completed.stdout.strip().splitlines()[-1])


def test_api_reports_the_package_json_version():
    version = _package_version()
    assert _reported_versions() == [version, version]


def test_version_passed_by_electron_wins():
    # The packaged renderer passes the app version explicitly, including the
    # exact prerelease part. Use the actual declared version's numeric base as
    # a distinct historical release for this precedence check.
    older = _package_version().partition("-")[0]
    if older == _package_version():
        older = "2.0.0-alpha.1"  # previous documented preview version
    assert _reported_versions(passed_version=older) == [older, older]


def test_unknown_version_without_package_json_or_environment(tmp_path):
    # A frozen backend has no source-checkout package.json beside its entrypoint.
    # Execute the unchanged source file from an isolated equivalent layout.
    isolated = tmp_path / "python-backend"
    isolated.mkdir()
    entrypoint = isolated / "main.py"
    shutil.copyfile(BACKEND / "main.py", entrypoint)
    assert _reported_versions(entrypoint) == ["0+unknown", "0+unknown"]


def test_no_other_manifest_declares_an_application_version():
    pixi = tomllib.loads((ROOT / "pixi.toml").read_text(encoding="utf-8"))
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))

    assert "version" not in pixi["workspace"]
    assert "project" not in pyproject
    assert not (ROOT / "setup.py").exists()
