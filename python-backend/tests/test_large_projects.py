"""Real ZIP64 round trips crossing the former 128 MiB project limit."""

import json
import zipfile

import numpy as np
import pytest
import stingray
from stingray import EventList
from tests.mission_rxte import load_observation, reference_events
from tests.mission_session import grant, grant_session as grant_session
from services.project_service import ProjectService, SCHEMA, encode
from services.state_manager import StateManager
from tests.test_io_utility_service import TEST_SECRET, make_grant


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
    saved = ProjectService(state).save(str(path), grant(path, "write"), renderer, workspace)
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
    print(f"Verified {len(selected)} photons, {len(bins)} occupied bins, "
          f"{len(lc.time)} samples, {path.stat().st_size} bytes")


def test_large_session_roundtrip_preserves_arrays_results_and_workspace(
    tmp_path, grant_session
):
    grant_session.submit(_large_roundtrip, tmp_path).result()


def make_project(tmp_path, monkeypatch):
    monkeypatch.setenv("STINGRAY_FILE_GRANT_SECRET", TEST_SECRET)
    state = StateManager()
    state.add_event_data("input", EventList(time=[1.0, 2.0, 3.0], gti=[[0, 4]]))
    path = tmp_path / "source.srproj"
    result = ProjectService(state_manager=state).save(
        str(path), make_grant(path, "write"), {}
    )
    assert result["success"], result
    return path


@pytest.mark.parametrize("corruption", ["checksum", "missing", "shape", "duplicate"])
def test_corrupt_archives_do_not_publish_partial_state(
    tmp_path, monkeypatch, corruption
):
    original = make_project(tmp_path, monkeypatch)
    path = tmp_path / "corrupt.srproj"
    with zipfile.ZipFile(original) as source, zipfile.ZipFile(path, "w") as target:
        names = source.namelist()
        array = next(
            name
            for name in names
            if name.endswith(".npy") and b"(3,)" in source.read(name)
        )
        for name in names:
            value = source.read(name)
            if name == array:
                if corruption == "missing":
                    continue
                if corruption == "checksum":
                    value = value[:-1] + bytes([value[-1] ^ 1])
                if corruption == "shape":
                    value = value.replace(b"(3,)", b"(9,)", 1)
            target.writestr(name, value)
        if corruption == "duplicate":
            target.writestr(array, source.read(array))
    state = StateManager()
    state.add_analysis_result("keep", {"value": 42})
    opened = ProjectService(state_manager=state).reopen(
        str(path), make_grant(path, "read")
    )
    assert not opened["success"]
    assert state.list_event_names() == []
    assert state.get_analysis_result("keep") == {"value": 42}


def test_original_json_projects_remain_readable(tmp_path, monkeypatch):
    monkeypatch.setenv("STINGRAY_FILE_GRANT_SECRET", TEST_SECRET)
    state = StateManager()
    state.add_event_data("legacy", EventList(time=[1.0, 2.0], gti=[[0, 3]]))
    payload = {
        "schema": SCHEMA,
        "stingray_version": stingray.__version__,
        "state": encode(
            {
                group: getattr(state, "_" + group)
                for group in (
                    "event_data",
                    "lightcurve_data",
                    "spectrum_data",
                    "analysis_results",
                )
            }
        ),
        "event_ids": state._event_identities,
        "lightcurve_ids": {},
        "renderer": encode({}),
    }
    path = tmp_path / "legacy.srproj"
    path.write_text(json.dumps(payload))
    restored = StateManager()
    result = ProjectService(state_manager=restored).reopen(
        str(path), make_grant(path, "read")
    )
    assert result["success"], result
    np.testing.assert_array_equal(restored.get_event_data("legacy").time, [1, 2])


def test_memory_preflight_rejects_before_array_allocation(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from services import project_archive

    path = make_project(tmp_path, monkeypatch)
    monkeypatch.setattr(
        project_archive.psutil, "virtual_memory", lambda: SimpleNamespace(available=1)
    )

    def forbidden(*args, **kwargs):
        raise AssertionError("Arrays must not be allocated before the memory preflight")

    monkeypatch.setattr(project_archive.np.lib.format, "read_array", forbidden)
    state = StateManager()
    result = ProjectService(state_manager=state).reopen(
        str(path), make_grant(path, "read")
    )
    assert not result["success"]
    assert "memory" in result["error"].lower()
    assert state.list_event_names() == []


@pytest.mark.asyncio
@pytest.mark.parametrize("declared", [True, False])
async def test_larger_metadata_body_allowance_applies_only_to_project_save(declared):
    from main import RequestBodyLimitMiddleware

    async def app(scope, receive, send):
        await receive()
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    middleware = RequestBodyLimitMiddleware(app, max_body_size=8, project_body_size=64)
    for path, size, expected in [
        ("/api/projects/save", 32, 200),
        ("/api/projects/save", 65, 413),
        ("/api/data/load", 32, 413),
    ]:
        messages = []

        async def receive():
            return {"type": "http.request", "body": b"x" * size, "more_body": False}

        async def send(message):
            messages.append(message)

        await middleware(
            {
                "type": "http",
                "path": path,
                "method": "POST",
                "headers": [(b"content-length", str(size).encode())]
                if declared
                else [],
            },
            receive,
            send,
        )
        assert messages[0]["status"] == expected
