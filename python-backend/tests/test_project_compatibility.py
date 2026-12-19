"""Compatibility policy, lossless migration, and persisted origin regressions."""

import stingray
import json
import sys
import zipfile
from copy import deepcopy

import numpy as np
import pytest
from tests.mission_rxte import OBSERVATION, load_observation, reference_events
from tests.mission_session import grant, grant_session as grant_session
from services.project_compatibility import (
    compatibility,
    checked_version,
    migrate_defaults,
)
from services.project_service import ProjectService, CLASSES
from services.state_manager import StateManager
from services.spectrum_service import SpectrumService


@pytest.mark.parametrize(
    "version", ["2.2", "2.2.0", "2.2.7", "2.2.10", "2.3", "2.3.1", "2.3.2"]
)
def test_supported_versions_have_explicit_bidirectional_policy(version):
    assert compatibility(version, "2.2.10")["source_stingray_version"] == version
    assert compatibility("2.2.10", version)["runtime_stingray_version"] == version


@pytest.mark.parametrize(
    "version",
    [
        None,
        "",
        "nonsense",
        "2.1",
        "2.2.8",
        "2.3.3",
        "3.0",
        "2.4.0",
        "2.3.2rc1",
        "2.3.2+custom",
    ],
)
def test_unknown_or_untested_releases_are_rejected(version):
    with pytest.raises(ValueError):
        checked_version(version)


def test_runtime_default_migration_never_rewrites_saved_data_or_identity():
    state = StateManager()
    load_observation(state, "a")
    created = SpectrumService(state_manager=state).create_power_spectrum(
        "a", 0.125, output_name="power"
    )
    assert created["success"]
    spectrum = state.get_spectrum_data("power")
    original = deepcopy(spectrum.result_identity)
    power = spectrum.power.copy()
    # Exercise the serialized missing-field case without altering the source.
    from services.project_service import encode, decode

    saved = encode(spectrum)
    del saved["attributes"]["$dict"]["k"]
    restored = decode(json.loads(json.dumps(saved)))
    report = migrate_defaults(
        {"power": restored}, compatibility(stingray.__version__), CLASSES
    )
    assert spectrum.k == restored.k == 1
    assert restored.result_identity == original
    np.testing.assert_array_equal(restored.power, power)
    assert restored.norm == spectrum.norm == original["parameters"]["norm"]
    assert report["actions"]
    assert spectrum.result_identity == original
    np.testing.assert_array_equal(spectrum.power, power)


def test_installed_project_writer_and_reader(tmp_path):
    """The multi-release matrix runs these same workers for each ordered pair."""
    from pathlib import Path
    import subprocess
    import sys

    version = stingray.__version__
    runner = Path(__file__).with_name("run_project_compatibility_matrix.py")
    output = tmp_path / "exchange"
    run = subprocess.run(
        [
            sys.executable,
            str(runner.resolve()),
            "--runtime",
            f"{version}={Path(stingray.__file__).resolve().parents[1]}",
            "--directory",
            str(output),
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    assert run.returncode == 0, (run.stdout, run.stderr)
    assert f"PASS write {version} {version}.srproj" in run.stdout
    assert f"PASS read {version} {version}.srproj" in run.stdout


def test_unsupported_runtime_fails_without_publishing(tmp_path, grant_session):
    """Run separately with a genuine unsupported Stingray development build."""
    try:
        checked_version(stingray.__version__)
    except ValueError:
        pass
    else:
        pytest.skip("This check requires an actual unsupported Stingray installation")
    grant_session.submit(_unsupported_runtime_fails_without_publishing, tmp_path).result(timeout=60)


def _unsupported_runtime_fails_without_publishing(tmp_path):
    from services.secure_publication import open_secure_publication
    from services.data_service import DataService

    state = StateManager()
    result = DataService(state).load_event_list(
        str(OBSERVATION), "m82", file_grant=grant(OBSERVATION, "read")
    )
    assert result["success"], result
    events = state.get_event_data("m82")
    original_times = events.time.copy()
    original_gti = events.gti.copy()
    before = state.workspace_status()
    identity = state.get_event_identity("m82")
    np.testing.assert_array_equal(original_times, reference_events().time)
    with pytest.raises(ValueError, match="Unsupported Stingray version"):
        checked_version(stingray.__version__)
    path = tmp_path / "unsupported.srproj"
    destination_grant = grant(path, "write")
    publication_calls = []

    def observe(frame, event, _):
        if event == "call" and frame.f_code is open_secure_publication.__wrapped__.__code__:
            publication_calls.append(event)

    previous = sys.getprofile()
    sys.setprofile(observe)
    try:
        result = ProjectService(state).save(str(path), destination_grant, {})
    finally:
        sys.setprofile(previous)
    assert not result["success"], result
    assert "Unsupported Stingray version" in result["error"]
    assert not publication_calls
    assert not list(tmp_path.iterdir())
    assert state.workspace_status() == before
    assert state.get_event_identity("m82") == identity
    assert state.get_event_data("m82") is events
    np.testing.assert_array_equal(events.time, original_times)
    np.testing.assert_array_equal(events.gti, original_gti)


def _check_producer_rejection(tmp_path):
    source = StateManager()
    load_observation(source)
    original = tmp_path / "source.srproj"
    assert ProjectService(source).save(
        str(original), grant(original, "write"), {}
    )["success"]

    state = StateManager()
    events = load_observation(state, "keep")
    identity = state.get_event_identity("keep")
    before = state.workspace_status()
    # Corrupt the first serialized array reference in two copies. With
    # a supported producer we must reach the reader's reference error.
    # An unqualified local release must be rejected before that point.
    for local in (False, True):
        path = tmp_path / ("local.srproj" if local else "broken.srproj")
        with zipfile.ZipFile(original) as src, zipfile.ZipFile(path, "x") as target:
            for name in src.namelist():
                value = src.read(name)
                if name == "manifest.json":
                    metadata = json.loads(value)
                    if local:
                        metadata["stingray_version"] += "+local"
                    attrs = metadata["state"]["$dict"]["event_data"]["$dict"]["m82"][
                        "attributes"
                    ]["$dict"]
                    reference = next(
                        v for v in attrs.values()
                        if isinstance(v, dict) and "$array_file" in v
                    )
                    del reference["scalar"]
                    value = json.dumps(metadata).encode()
                target.writestr(name, value)

        result = ProjectService(state).reopen(str(path), grant(path, "read"))
        assert not result["success"]
        message = "Unsupported Stingray version" if local else "Invalid project array reference"
        assert message in result["error"], result
        assert state.workspace_status() == before
        assert state.get_event_identity("keep") == identity
        assert state.get_event_data("keep") is events
        np.testing.assert_array_equal(events.time, reference_events().time)


def test_unsupported_producer_rejected_before_decode_and_without_state_change(
    tmp_path, grant_session
):
    grant_session.submit(_check_producer_rejection, tmp_path).result()


def _declared_stingray_ranges():
    """Every Stingray range a checkout or pip installation can resolve against."""
    import re
    import tomllib
    from pathlib import Path

    from packaging.specifiers import SpecifierSet

    root = Path(__file__).resolve().parents[2]
    pixi = tomllib.loads((root / "pixi.toml").read_text(encoding="utf-8"))
    requirements = (root / "python-backend/requirements.txt").read_text(
        encoding="utf-8"
    )
    pip = re.search(r"^stingray([^#\n]*)", requirements, re.M)
    assert pip, "python-backend/requirements.txt must declare stingray"
    return {
        "pixi.toml": SpecifierSet(pixi["dependencies"]["stingray"]),
        "python-backend/requirements.txt": SpecifierSet(pip[1].strip()),
    }


def _untested_neighbours():
    """Releases next to the supported set, which the policy rejects."""
    from packaging.version import Version

    from services.project_compatibility import SUPPORTED

    candidates = {Version("2.0.0"), Version("2.1.0"), Version("3.0.0")}
    for version in SUPPORTED:
        major, minor, patch = (*version.release, 0, 0)[:3]
        candidates |= {
            Version(f"{major}.{minor}.{patch + 1}"),
            Version(f"{major}.{minor + 1}.0"),
        }
    return {version for version in candidates if version not in SUPPORTED}


@pytest.mark.parametrize("source", ["pixi.toml", "python-backend/requirements.txt"])
def test_dependency_ranges_cannot_install_a_release_projects_refuse(source):
    """An upgrade must never reach a Stingray that cannot save the project."""
    from services.project_compatibility import SUPPORTED

    allowed = _declared_stingray_ranges()[source]
    admitted = sorted(str(v) for v in _untested_neighbours() if v in allowed)
    assert not admitted, (
        f"{source} allows untested Stingray {admitted}; widen SUPPORTED, the CI "
        "matrix and the documentation together, or narrow the range"
    )
    assert max(SUPPORTED) in allowed


def _ci_install_lines(workflow_text):
    """Every pip install command in a workflow, with the Stingray it pins."""
    import re

    return [
        (line, match[1])
        for line in workflow_text.splitlines()
        if "pip install" in line
        and (match := re.search(r'"stingray==([^"]+)"', line))
    ]


def _requirement_lines(path, root, *, without_stingray_pin_of=None):
    """The requirement lines pip reads from ``path``, following ``-r`` includes."""
    import re

    lines = []
    text = path.read_text(encoding="utf-8")
    if without_stingray_pin_of is not None and path == without_stingray_pin_of:
        # The workflow removes this line with the same pattern before installing.
        text = "\n".join(
            line
            for line in text.splitlines()
            if not re.match(r"^stingray([^A-Za-z0-9_.-]|$)", line)
        )
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if line.startswith("-r "):
            lines += _requirement_lines(
                (path.parent / line[3:].strip()).resolve(),
                root,
                without_stingray_pin_of=without_stingray_pin_of,
            )
        elif line:
            lines.append(line)
    return lines


def test_ci_requirements_admit_every_release_in_the_matrix():
    """Each backend job installs its own release next to the shared requirements.

    The installation range in python-backend/requirements.txt admits only the
    newest release, so the jobs strip it. If they stopped doing so, pip would
    refuse every older release before a single test ran.
    """
    import re
    from pathlib import Path

    from packaging.requirements import Requirement
    from packaging.version import Version

    root = Path(__file__).resolve().parents[2]
    workflow = (root / ".github/workflows/cross-platform.yml").read_text(
        encoding="utf-8"
    )
    matrix = re.search(r"^\s*stingray:\s*\[([^\]]+)\]", workflow, re.M)
    assert matrix, "the cross-platform workflow must list its Stingray matrix"
    releases = {Version(v.strip().strip("'\"")) for v in matrix[1].split(",")}
    assert releases, "the Stingray matrix is empty"

    installs = _ci_install_lines(workflow)
    assert installs, "no CI step installs a selected Stingray release"
    backend = (root / "python-backend/requirements.txt").resolve()
    for line, pinned in installs:
        strips_pin = "backend-requirements.txt" in line
        files = [
            name.strip('"') for name in re.findall(r'-r\s+("[^"]+"|\S+)', line)
        ]
        requirements = []
        for name in files:
            if "backend-requirements.txt" in name:
                requirements += _requirement_lines(
                    backend, root, without_stingray_pin_of=backend
                )
            else:
                requirements += _requirement_lines(
                    (root / name).resolve(),
                    root,
                    without_stingray_pin_of=backend if strips_pin else None,
                )
        stingray = [
            Requirement(r) for r in requirements if Requirement(r).name == "stingray"
        ]
        wanted = releases if "matrix.stingray" in pinned else {Version(pinned)}
        refused = sorted(
            str(v)
            for v in wanted
            for requirement in stingray
            if not requirement.specifier.contains(v, prereleases=True)
        )
        assert not refused, (
            f"CI installs a Stingray range that refuses {refused}: {line.strip()}"
        )
