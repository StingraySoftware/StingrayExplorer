"""Real ZIP64 round trips crossing the former 128 MiB project limit."""

import json
import zipfile

import numpy as np
import pytest
import stingray

from tests.mission_rxte import load_observation, reference_events
from tests.mission_session import grant, grant_session as grant_session
from services.project_service import ProjectService, SCHEMA, encode
from services.state_manager import StateManager


def _large_roundtrip(tmp_path):
    from services.lightcurve_service import LightcurveService
    from services.spectrum_service import SpectrumService

    state = StateManager()
    events = load_observation(state)
    raw = reference_events()
    origin = raw.gti[0, 0]
    stop = origin + 17
    dt = raw.dt
    assert dt == 2**-20 and stop < raw.gti[0, 1]
    interval = events.apply_mask(
        (events.time >= origin) & (events.time < stop), inplace=False
    )
    interval.gti = np.array([[origin, stop]])
    state.add_event_data("first17", interval)
    result = LightcurveService(state).create_lightcurve_from_event_list(
        "first17", dt, "native", expected_dataset_id=state.get_event_identity("first17")
    )
    assert result["success"], result["message"]
    lc = state.get_lightcurve_data("native")
    assert lc.time.nbytes > 128 * 1024**2
    assert len(lc.time) == 17 * 2**20

    # Check every occupied cell independently, including simultaneous photons.
    selected = raw.time[(raw.time >= origin) & (raw.time < stop)]
    bins, counts = np.unique(
        np.floor((selected - origin) / dt).astype(np.int64), return_counts=True
    )
    np.testing.assert_array_equal(np.flatnonzero(lc.counts), bins)
    np.testing.assert_array_equal(lc.counts[bins], counts)
    np.testing.assert_array_equal(lc.time[bins], origin + (bins + 0.5) * dt)
    assert lc.counts.sum() == len(selected)
    for name, mask in (("soft", events.pi < 64), ("hard", events.pi >= 64)):
        state.add_event_data(name, events.apply_mask(mask, inplace=False))
    cross = SpectrumService(state).create_cross_spectrum(
        "soft", "hard", 0.125, output_name="complex"
    )
    assert cross["success"], cross["message"]
    spectrum = state.get_spectrum_data("complex")
    assert np.iscomplexobj(spectrum.power)
    renderer = {
        "Cross Spectrum": {
            "result": cross["data"],
            "resultInputs": {"name1": "soft", "name2": "hard", "dt": 0.125},
            "warnings": cross["warnings"],
            "stale": False,
        }
    }
    workspace = {"version": 1, "fields": {"draft": "unfinished."}}
    path = tmp_path / "large.srproj"
    saved = ProjectService(state).save(
        str(path), grant(path, "write"), renderer, workspace
    )
    assert saved["success"], saved["message"]
    assert path.stat().st_size > 128 * 1024**2
    assert saved["data"]["bytes"] == path.stat().st_size
    target = StateManager()
    opened = ProjectService(target).reopen(str(path), grant(path, "read"))
    assert opened["success"], opened["message"]
    np.testing.assert_array_equal(target.get_event_data("m82").time, raw.time)
    np.testing.assert_array_equal(target.get_event_data("first17").time, selected)
    restored = target.get_lightcurve_data("native")
    for field in ("time", "counts"):
        expected = getattr(lc, field)
        actual = getattr(restored, field)
        assert expected.dtype == actual.dtype and expected.shape == actual.shape
        for start in range(0, len(expected), 2**18):
            chunk = slice(start, start + 2**18)
            np.testing.assert_array_equal(actual[chunk], expected[chunk])
    assert restored.result_identity == lc.result_identity
    restored_cross = target.get_spectrum_data("complex")
    np.testing.assert_array_equal(restored_cross.power, spectrum.power)
    np.testing.assert_array_equal(restored_cross.power_err, spectrum.power_err)
    assert restored_cross.result_identity == spectrum.result_identity
    assert state._event_identities == target._event_identities
    assert opened["data"]["renderer"] == renderer
    assert opened["data"]["workspace"] == workspace
    print(
        f"Verified {len(selected)} photons, {len(bins)} occupied bins, "
        f"{len(lc.time)} samples, {path.stat().st_size} bytes"
    )


def test_large_session_roundtrip_preserves_arrays_results_and_workspace(
    tmp_path, grant_session
):
    grant_session.submit(_large_roundtrip, tmp_path).result()


def make_project(tmp_path):
    state = StateManager()
    load_observation(state, "input")
    path = tmp_path / "source.srproj"
    result = ProjectService(state).save(str(path), grant(path, "write"), {})
    assert result["success"], result
    return path


@pytest.mark.parametrize("corruption", ["checksum", "missing", "shape", "duplicate"])
def test_corrupt_archives_do_not_publish_partial_state(
    tmp_path, grant_session, corruption
):
    grant_session.submit(_corrupt_archive, tmp_path, corruption).result()


def _corrupt_archive(tmp_path, corruption):
    original = make_project(tmp_path)
    path = tmp_path / "corrupt.srproj"
    with zipfile.ZipFile(original) as source, zipfile.ZipFile(path, "x") as target:
        manifest = json.loads(source.read("manifest.json"))
        event = manifest["state"]["$dict"]["event_data"]["$dict"]["input"]
        array = event["attributes"]["$dict"]["_time"]["$array_file"]
        for name in source.namelist():
            value = source.read(name)
            if name == array:
                if corruption == "missing":
                    continue
                if corruption == "checksum":
                    value = value[:-1] + bytes([value[-1] ^ 1])
                if corruption == "shape":
                    # Retain the payload length while declaring one extra row.
                    assert b"(3518,)" in value[:256]
                    value = value.replace(b"(3518,)", b"(3519,)", 1)
            target.writestr(name, value)
        if corruption == "duplicate":
            with pytest.warns(UserWarning, match="Duplicate name"):
                target.writestr(array, source.read(array))
    state = StateManager()
    events = load_observation(state, "keep")
    previous = state.workspace_status()
    identity = state.get_event_identity("keep")
    opened = ProjectService(state).reopen(str(path), grant(path, "read"))
    assert not opened["success"]
    reason = {
        "checksum": "checksum mismatch",
        "missing": "do not match",
        "shape": "dimensions or dtype",
        "duplicate": "duplicate project archive",
    }
    assert reason[corruption] in opened["message"], opened["message"]
    assert state.workspace_status() == previous
    assert state.list_event_names() == ["keep"]
    assert state.get_event_identity("keep") == identity
    assert state.get_event_data("keep") is events
    np.testing.assert_array_equal(events.time, reference_events().time)


def test_original_json_projects_remain_readable(tmp_path, grant_session):
    grant_session.submit(_legacy_project, tmp_path).result()


def _legacy_project(tmp_path):
    from services.project_service import GROUPS

    state = StateManager()
    load_observation(state, "legacy")
    payload = {
        "schema": SCHEMA,
        "stingray_version": stingray.__version__,
        "state": encode({group: getattr(state, "_" + group) for group in GROUPS}),
        "event_ids": state._event_identities,
        "lightcurve_ids": {},
        "renderer": encode({}),
    }
    path = tmp_path / "legacy.srproj"
    with path.open("x", encoding="utf-8") as file:
        json.dump(payload, file, allow_nan=False)
    restored = StateManager()
    result = ProjectService(restored).reopen(str(path), grant(path, "read"))
    assert result["success"], result
    assert restored.get_event_identity("legacy") == state.get_event_identity("legacy")
    raw = reference_events()
    for field in ("time", "gti", "energy", "pi", "detector_id", "mjdref"):
        np.testing.assert_array_equal(
            getattr(restored.get_event_data("legacy"), field), getattr(raw, field)
        )


def test_memory_preflight_rejects_before_array_allocation(tmp_path, grant_session):
    grant_session.submit(_preflight, tmp_path).result()


def _preflight(tmp_path):
    import sys

    import psutil

    path = make_project(tmp_path)
    with zipfile.ZipFile(path) as archive:
        arrays = json.loads(archive.read("manifest.json"))["arrays"]
        total = 0
        for name in arrays:
            with archive.open(name) as stream:
                total += np.lib.format.read_array(stream, allow_pickle=False).nbytes
    assert total > 0
    # Observe the actual memory sample, checksum scan and NumPy allocations.
    # An admission refusal must stop after the bounded NPY header reads.
    from services.project_archive import CHUNK

    steps = []

    def observe(frame, event, function):
        if event != "call":
            return
        if frame.f_code is psutil.virtual_memory.__code__:
            steps.append("memory")
        elif frame.f_code is np.lib.format.read_array.__code__:
            steps.append("allocate")
        elif frame.f_code is zipfile.ZipExtFile.read.__code__:
            if frame.f_locals.get("n") == CHUNK:
                steps.append("checksum")

    def attempt(**kwargs):
        state = StateManager()
        steps.clear()
        permission = grant(path, "read")
        previous = sys.getprofile()
        sys.setprofile(observe)
        try:
            result = ProjectService(state).reopen(str(path), permission, **kwargs)
        finally:
            sys.setprofile(previous)
        return state, result

    state, result = attempt()
    assert result["success"], result["message"]
    assert steps.index("memory") < steps.index("checksum")
    assert steps.index("checksum") < steps.index("allocate")
    assert steps[steps.index("allocate") - 1] == "memory"
    assert steps.count("checksum") >= len(arrays)
    state, result = attempt(archive_budget_bytes=total - 1)
    assert not result["success"]
    assert "memory" in result["error"].lower()
    assert "allocate" not in steps and "checksum" not in steps
    assert state.list_event_names() == []
    state, result = attempt(archive_budget_bytes=total)
    assert result["success"], result["message"]
    np.testing.assert_array_equal(
        state.get_event_data("input").time, reference_events().time
    )


@pytest.mark.parametrize("declared", [True, False])
def test_larger_metadata_body_allowance_applies_only_to_project_save(
    tmp_path, grant_session, declared
):
    from tests.mission_session import run_async

    grant_session.submit(run_async, _project_http, tmp_path, declared).result()


async def _project_http(folder, declared):
    from main import RequestBodyLimitMiddleware
    from services.spectrum_service import SpectrumService
    from tests.test_modeling_service import app_for, client_for

    state = StateManager()
    events = load_observation(state)
    power = SpectrumService(state).create_power_spectrum(
        "m82", 0.125, output_name="power"
    )
    assert power["success"], power["message"]
    view = {
        "Power Spectrum": {
            "result": power["data"],
            "warnings": power["warnings"],
            "resultInputs": {"name": "m82", "dt": 0.125, "norm": "leahy"},
        }
    }
    target = folder / "power.srproj"
    request = {
        "destination_path": str(target),
        "destination_grant": grant(target, "write"),
        "renderer": view,
    }
    body = json.dumps(request, allow_nan=False).encode()
    app = app_for(state)

    # Stream exactly the same measured request as two chunks or with its
    # declared byte length. Set the bounds around the real message size.
    async def stream():
        yield body[:-1]
        yield body[-1:]

    for route, limit, status in (
        ("/api/data/load", len(body), 413),
        ("/api/projects/save", len(body) - 1, 413),
        ("/api/projects/save", len(body), 200),
    ):
        middleware = RequestBodyLimitMiddleware(
            app, max_body_size=len(body) - 2, project_body_size=limit
        )
        async with client_for(middleware) as client:
            response = await client.post(
                route,
                content=body if declared else stream(),
                headers={"Content-Type": "application/json"},
            )
        assert ("content-length" in response.request.headers) == declared
        assert response.status_code == status
        if status == 413:
            assert not target.exists()
        else:
            assert response.json()["success"]
    restored = StateManager()
    opened = ProjectService(restored).reopen(str(target), grant(target, "read"))
    assert opened["success"], opened["message"]
    assert opened["data"]["renderer"] == view
    np.testing.assert_array_equal(restored.get_event_data("m82").time, events.time)
