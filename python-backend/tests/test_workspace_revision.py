"""Unsaved-work guards observe published state, not reads or stale save acks."""

from concurrent.futures import ThreadPoolExecutor
import asyncio
import json
import sys
import threading
import time
import weakref
import zipfile

import httpx
import numpy as np
import pytest
from stingray import Powerspectrum

from main import create_app
from models.job import JobStatus
from services.data_service import DataService
from services.job_manager import JobManager
from services.io_utility_service import IOUtilityService
from services.project_service import ProjectService, decode, encode
from services.spectrum_service import SpectrumService
from services.spectrum_products import spectrum_projection
from services.state_manager import StateManager
from tests.backend_auth import TEST_BACKEND_AUTH_HEADERS, TEST_BACKEND_SESSION_SECRET
from tests.mission_rxte import OBSERVATION, observed_window, reference_events
from tests.mission_session import grant, grant_session as grant_session, run_async


def _events(offset=0):
    return observed_window(((offset, offset + 8),))


def _lightcurve():
    return _events().to_lc(dt=1)


def _statistics():
    curve = _lightcurve()
    return {"value": curve.counts.tolist()}


def _revision(state):
    return state.workspace_status()["state_revision"]


@pytest.mark.parametrize(
    "kind,factory",
    [
        ("event_data", _events),
        ("lightcurve_data", _lightcurve),
        ("spectrum_data", lambda: Powerspectrum(_lightcurve(), norm="leahy")),
        ("analysis_result", _statistics),
    ],
)
def test_only_successful_publications_and_deletions_advance_revision(kind, factory):
    state = StateManager()
    add = getattr(state, "add_" + kind)
    add_if_absent = getattr(state, "add_" + kind + "_if_absent")
    remove = getattr(state, "remove_" + kind)
    get = getattr(state, "get_" + kind)
    assert _revision(state) == 0
    assert not remove("missing")
    assert _revision(state) == 0
    add("one", factory())
    assert _revision(state) == 1
    assert get("one") is not None
    assert state.get_summary()
    assert _revision(state) == 1
    assert not add_if_absent("one", factory())
    assert _revision(state) == 1
    add("one", factory())
    assert _revision(state) == 2
    assert add_if_absent("two", factory())
    assert _revision(state) == 3
    assert remove("one")
    assert _revision(state) == 4
    state.clear_all()
    assert _revision(state) == 5
    assert not state.workspace_status()["has_data"]
    state.clear_all()
    assert _revision(state) == 5


def test_event_clear_and_preserved_identity_publication_are_counted_once():
    state = StateManager()
    events = _events()
    expected = events.time.copy()
    state.add_event_data_with_identity("restored", events, "existing-dataset-id")
    assert _revision(state) == 1
    assert state.get_event_identity("restored") == "existing-dataset-id"
    assert state.clear_event_data() == 1
    assert _revision(state) == 2
    np.testing.assert_array_equal(events.time, expected)
    assert state.clear_event_data() == 0
    assert _revision(state) == 2


@pytest.mark.parametrize("view", ["spectra", "exportable"])
def test_catalogue_reader_keeps_coherent_measurements_during_clear(view):
    state = StateManager()
    events = _events()
    curve = events.to_lc(dt=1)
    state.add_event_data("input", events)
    state.add_lightcurve_data("curve", curve)
    service = SpectrumService(state)
    saved = service.create_power_spectrum("input", dt=1 / 16, output_name="power")
    assert saved["success"], saved
    expected_rows = {
        "input": len(events.time), "curve": len(curve.time),
        "power": len(state.get_spectrum_data("power").freq),
    }

    def clear_after_snapshot(frame, event, result):
        if event == "return" and frame.f_code is StateManager.get_spectrum_data.__code__:
            state.clear_all()

    previous = sys.getprofile()
    try:
        sys.setprofile(clear_after_snapshot)
        if view == "spectra":
            response = service.list_spectra()
        else:
            response = IOUtilityService(state).list_exportable_objects()
    finally:
        sys.setprofile(previous)
    assert response["success"], response["message"]
    assert not state.workspace_status()["has_data"]
    if view == "spectra":
        entry, = response["data"]
        assert entry["n_freq"] == expected_rows["power"]
        assert entry["result_id"] == saved["data"]["result_id"]
    else:
        entries = response["data"]["objects"]
        assert {item["name"]: item["row_count"] for item in entries} == expected_rows
        assert all(item["exportable"] for item in entries)


@pytest.mark.parametrize("kind,factory,field", [
    ("event_data", _events, "time"),
    ("lightcurve_data", _lightcurve, "counts"),
    ("spectrum_data", lambda: Powerspectrum(_lightcurve(), norm="leahy"), "power"),
])
def test_deletion_releases_unreferenced_products_without_erasing_readers(kind, factory, field):
    state = StateManager()
    product = factory()
    expected = getattr(product, field).copy()
    add = getattr(state, "add_" + kind)
    remove = getattr(state, "remove_" + kind)
    add("held", product)
    assert remove("held")
    np.testing.assert_array_equal(getattr(product, field), expected)
    ref = weakref.ref(product)
    add("unreferenced", product)
    del product
    assert remove("unreferenced")
    assert ref() is None


def test_invalid_publication_does_not_advance_revision():
    state = StateManager()
    with pytest.raises(TypeError):
        state.add_event_data("invalid", object())
    assert _revision(state) == 0
    assert not state.workspace_status()["has_data"]


def test_concurrent_publications_have_one_monotonic_revision_per_acceptance():
    state = StateManager()
    channels = _events().pi
    assert len(channels) >= 80
    with ThreadPoolExecutor(max_workers=8) as executor:
        accepted = list(
            executor.map(
                lambda index: state.add_analysis_result_if_absent("same", {"v": int(channels[index])}),
                range(40),
            )
        )
    assert sum(accepted) == 1
    assert _revision(state) == 1
    with ThreadPoolExecutor(max_workers=8) as executor:
        accepted = list(
            executor.map(
                lambda index: state.add_analysis_result_if_absent(
                    f"result-{index}", {"v": int(channels[index])}
                ),
                range(80),
            )
        )
    assert all(accepted)
    assert _revision(state) == 81
    assert state.workspace_status()["counts"]["analysis_results"] == 81


def test_save_receipt_names_snapshot_revision_despite_later_mutation(
    tmp_path, grant_session
):
    grant_session.submit(_save_receipt, tmp_path).result(timeout=60)


def _save_receipt(tmp_path):
    """A real writer publishes after another thread changes live state.

    The verification barrier changes scheduling only: the original archive
    verifier still checks every saved array and the actual secure publisher is
    used. A receipt must describe those saved bytes, not live state at return.
    """
    from services import project_archive

    state = StateManager()
    state.add_event_data("before", _events())
    snapshot_revision = _revision(state)
    verifying = threading.Event()
    changed = threading.Event()
    def observe_verified_archive(frame, event, result):
        if event == "return" and frame.f_code is project_archive.verify.__code__:
            verifying.set()
            assert changed.wait(15), "concurrent mutation did not finish after snapshot"

    def mutate():
        assert verifying.wait(15), "writer did not reach archive verification"
        state.add_event_data("after", _events(10))
        changed.set()

    thread = threading.Thread(target=mutate)
    destination = tmp_path / "snapshot.srproj"
    thread.start()
    previous = sys.getprofile()
    try:
        sys.setprofile(observe_verified_archive)
        saved = ProjectService(state).save(
            str(destination), grant(destination, "write"), {}
        )
    finally:
        sys.setprofile(previous)
        thread.join(timeout=15)
    assert not thread.is_alive()
    assert saved["success"], saved
    assert saved["data"]["backend_session_id"] == state.session_id
    assert saved["data"]["state_revision"] == snapshot_revision
    assert _revision(state) == snapshot_revision + 1
    restored = StateManager()
    reopened = ProjectService(restored).reopen(
        str(destination), grant(destination, "read")
    )
    assert reopened["success"], reopened
    assert restored.list_event_names() == ["before"]
    before = state.get_event_data("before")
    for field in ("time", "pi", "energy", "gti"):
        np.testing.assert_array_equal(getattr(restored.get_event_data("before"), field), getattr(before, field))
    assert reopened["data"]["state_revision"] == 1
    assert reopened["data"]["was_empty"] is True
    assert reopened["data"]["merged"] is False


def test_reopen_is_one_atomic_mutation_and_conflicts_and_failures_are_not(
    tmp_path, grant_session
):
    grant_session.submit(_atomic_reopen, tmp_path).result(timeout=60)


def _atomic_reopen(tmp_path):
    source = StateManager()
    source.add_event_data("observation", _events())
    source.add_analysis_result("statistics", _statistics())
    path = tmp_path / "saved.srproj"
    save = ProjectService(source).save(str(path), grant(path, "write"), {})
    assert save["success"], save
    assert save["data"]["state_revision"] == 2
    assert _revision(source) == 2
    duplicate = ProjectService(source).save(str(path), grant(path, "write"), {})
    assert not duplicate["success"]
    assert _revision(source) == 2

    target = StateManager()
    target.add_analysis_result("prior", {"value": int(_events(10).pi[0])})
    opened = ProjectService(target).reopen(str(path), grant(path, "read"))
    assert opened["success"], opened
    assert opened["data"]["state_revision"] == 2
    assert opened["data"]["backend_session_id"] == target.session_id
    assert opened["data"]["was_empty"] is False
    assert opened["data"]["merged"] is True
    assert _revision(target) == 2
    conflict = ProjectService(target).reopen(str(path), grant(path, "read"))
    assert not conflict["success"]
    assert _revision(target) == 2
    np.testing.assert_array_equal(
        target.get_event_data("observation").time,
        source.get_event_data("observation").time,
    )

    invalid = tmp_path / "invalid.srproj"
    invalid.write_text('{"schema":"unsupported"}')
    rejected = ProjectService(target).reopen(str(invalid), grant(invalid, "read"))
    assert not rejected["success"]
    assert _revision(target) == 2


def _renderer_archive(tmp_path, renderer, *, source=None):
    """Write real scientific arrays, then alter only unchecked renderer metadata."""
    if source is None:
        source = StateManager()
        source.add_event_data("incoming", _events())
    original = tmp_path / "original.srproj"
    saved = ProjectService(source).save(
        str(original), grant(original, "write"), {}
    )
    assert saved["success"], saved
    changed = tmp_path / "changed.srproj"
    with zipfile.ZipFile(original) as archive, zipfile.ZipFile(changed, "w") as output:
        for name in archive.namelist():
            data = archive.read(name)
            if name == "manifest.json":
                payload = json.loads(data)
                payload["renderer"] = encode(renderer)
                data = json.dumps(payload, allow_nan=False).encode()
            output.writestr(name, data)
    # Every array's recorded checksum remains valid: rejection must be due to
    # the renderer metadata, before the all-or-nothing scientific publication.
    from services.project_archive import verify

    with zipfile.ZipFile(changed) as archive:
        payload = verify(archive)
        assert decode(payload["renderer"]) == renderer
    return changed


def _assert_renderer_rejected_atomically(path):
    target = StateManager()
    original = _events(20)
    target.add_event_data("existing", original)
    original_times = original.time.copy()
    original_id = target.get_event_identity("existing")
    original_status = target.workspace_status()
    opened = ProjectService(target).reopen(str(path), grant(path, "read"))
    assert not opened["success"], opened
    assert "Invalid saved" in opened["message"], opened
    assert target.workspace_status() == original_status
    assert target.list_event_names() == ["existing"]
    assert target.get_event_identity("existing") == original_id
    np.testing.assert_array_equal(
        target.get_event_data("existing").time, original_times
    )


@pytest.mark.parametrize(
    "metadata",
    [
        {"warnings": [{}]},
        {"warnings": None},
        {"resultInputs": []},
        {"resultInputs": "invalid"},
        {"resultIdentity": []},
        {"resultIdentity": {"resultId": {}}},
        {"resultIdentity": {"backendSessionId": []}},
        {"resultIdentity": {"backendGeneration": -1}},
        {"resultIdentity": {"backendGeneration": 0.5}},
        {"resultIdentity": {"backendGeneration": True}},
        {"resultIdentity": {"backendGeneration": 2**53}},
        {"resultIdentity": {"completedAt": {}}},
        {"resultIdentity": {"completedAt": None}},
        {"stale": "no"},
        {"stale": None},
    ],
)
def test_checksum_valid_bad_analysis_metadata_cannot_publish_backend_state(
    tmp_path, grant_session, metadata
):
    grant_session.submit(_bad_analysis_metadata, tmp_path, metadata).result(timeout=60)


def _bad_analysis_metadata(tmp_path, metadata):
    spectrum = Powerspectrum(_lightcurve(), norm="leahy")
    renderer = {
        "valid-first": {"result": {"power": spectrum.power.tolist()}},
        "invalid": {"result": {"power": spectrum.power[:2].tolist()}, **metadata},
    }
    path = _renderer_archive(tmp_path, renderer)
    _assert_renderer_rejected_atomically(path)


def _diagnostic():
    source = StateManager()
    events = observed_window()
    source.add_event_data("incoming", events)
    service = SpectrumService(source)
    parent = "observation-é"
    created = service.create_averaged_power_spectrum(
        "incoming", dt=1 / 64, segment_size=16.0, norm="frac", output_name="observation"
    )
    assert created["success"], created["message"]
    # Older project files may have Unicode names that the current
    # destination-name validator no longer accepts for new products.
    source.add_spectrum_data(parent, source.copy_spectrum_data("observation"))
    assert source.remove_spectrum_data("observation")
    measured = service.band_rms(parent, 4, 6)
    assert measured["success"], measured["message"]
    data = measured["data"]
    spectrum = source.get_spectrum_data(parent)
    rms, error = spectrum.compute_rms(4, 6)
    np.testing.assert_allclose([data["rms"], data["rms_err"]], [rms, error], rtol=2e-13)
    result = {
        "schema": "stingray-explorer.diagnostic.v1",
        "workspaceKey": "QuickLook/PowerSpectrum/index.tsx",
        "kind": "band-rms",
        "parentName": parent,
        "parentResultId": data["result_id"],
        "inputs": {"min_freq": 4, "max_freq": 6},
        "data": data,
        "completedAt": "2026-11-12T12:00:00.000Z",
    }
    key = "__diagnostic__:" + json.dumps(
        [
            result[name]
            for name in ("workspaceKey", "kind", "parentName", "parentResultId")
        ],
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return source, key, {"result": result, "warnings": measured["warnings"], "stale": False}


@pytest.mark.parametrize(
    "field,value",
    [
        ("schema", "future"),
        ("workspaceKey", None),
        ("kind", "unknown"),
        ("kind", {}),
        ("parentName", None),
        ("parentResultId", ""),
        ("inputs", []),
        ("data", {}),
        ("data", {"name": "wrong", "result_id": "saved-parent"}),
        ("data", {"name": "observation-é", "result_id": "wrong-parent"}),
        ("completedAt", None),
    ],
)
def test_checksum_valid_bad_diagnostic_cannot_publish_backend_state(
    tmp_path, grant_session, field, value
):
    grant_session.submit(_bad_diagnostic, tmp_path, field, value).result(timeout=60)


def _bad_diagnostic(tmp_path, field, value):
    source, key, record = _diagnostic()
    if field == "data" and value:
        value = {**record["result"]["data"], **value}
        if value["result_id"] == "saved-parent":
            value["result_id"] = record["result"]["parentResultId"]
    record["result"][field] = value
    path = _renderer_archive(tmp_path, {key: record}, source=source)
    _assert_renderer_rejected_atomically(path)


@pytest.mark.parametrize("change", ["key", "missing-warnings", "warning-value"])
def test_checksum_valid_bad_diagnostic_wrapper_is_rejected(
    tmp_path, grant_session, change
):
    grant_session.submit(_bad_wrapper, tmp_path, change).result(timeout=60)


def _bad_wrapper(tmp_path, change):
    source, key, record = _diagnostic()
    if change == "key":
        key += " "
    elif change == "missing-warnings":
        record.pop("warnings")
    else:
        record["warnings"] = [42]
    path = _renderer_archive(tmp_path, {key: record}, source=source)
    _assert_renderer_rejected_atomically(path)


def test_legacy_analysis_defaults_and_unicode_diagnostic_remain_readable(
    tmp_path, grant_session
):
    grant_session.submit(_legacy_diagnostic, tmp_path).result(timeout=60)


def _legacy_diagnostic(tmp_path):
    source, key, diagnostic = _diagnostic()
    spectrum = source.get_spectrum_data("observation-é")
    # The renderer has always stored JSON numbers, while the paired backend
    # spectrum retains its native scientific array (including binary128).
    # Use the actual service's renderer projection and independently verify
    # its wire representation before crafting the historical wrapper.
    wire_power = spectrum_projection(spectrum)["power"]
    np.testing.assert_array_equal(wire_power, np.asarray(spectrum.power, dtype=np.float64))
    assert all(type(value) is float for value in wire_power)
    renderer = {
        "Legacy": {"result": {"power": wire_power}, "settings": {"dt": 1 / 64}},
        "Legacy identity": {
            "result": None,
            "resultIdentity": {
                "resultId": None,
                "backendSessionId": None,
                "backendGeneration": 1.0,
            },
        },
        key: diagnostic,
    }
    expected = json.loads(json.dumps(renderer, allow_nan=False))
    assert expected == renderer
    path = _renderer_archive(tmp_path, renderer, source=source)
    target = StateManager()
    opened = ProjectService(target).reopen(str(path), grant(path, "read"))
    assert opened["success"], opened
    assert opened["data"]["renderer"] == expected
    assert target.list_event_names() == ["incoming"]
    restored = target.get_spectrum_data("observation-é")
    np.testing.assert_array_equal(restored.power, spectrum.power)
    assert restored.result_identity == spectrum.result_identity
    assert _revision(target) == 1


def test_authenticated_status_tracks_imported_data_and_active_jobs(grant_session):
    grant_session.submit(run_async, _actual_job_status).result(timeout=60)


async def _actual_job_status():
    app = create_app(session_secret=TEST_BACKEND_SESSION_SECRET)
    state = StateManager()
    app.state.state_manager = state
    app.state.performance_monitor = None
    manager = JobManager(state_manager=state, data_service=DataService(state))
    app.state.job_manager = manager
    loading = threading.Event()
    release = threading.Event()

    def observe_load(frame, event, result):
        if event == "call" and frame.f_code is DataService.load_event_list.__code__:
            loading.set()
            assert release.wait(20), "status check did not release the actual load"

    previous = threading.getprofile()
    threading.setprofile(observe_load)
    try:
        job = manager.submit_load_job(
            str(OBSERVATION), "private-observation-name",
            file_grant=grant(OBSERVATION, "read"),
        )
        assert await asyncio.to_thread(loading.wait, 20)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            denied = await client.get("/api/projects/status")
            assert denied.status_code == 401
            initial = await client.get(
                "/api/projects/status", headers=TEST_BACKEND_AUTH_HEADERS
            )
            assert initial.status_code == 200
            assert initial.json()["data"] == {
                "backend_session_id": state.session_id,
                "state_revision": 0,
                "has_data": False,
                "counts": {
                    "event_lists": 0,
                    "lightcurves": 0,
                    "spectra": 0,
                    "analysis_results": 0,
                },
                "active_jobs": 1,
            }
            # Loading alone must make the backend revision observably dirty,
            # even before a renderer analysis record has been created.
            release.set()
            deadline = time.monotonic() + 20
            while job.status not in {JobStatus.COMPLETED, JobStatus.FAILED, JobStatus.CANCELLED}:
                assert time.monotonic() < deadline
                await asyncio.sleep(0.01)
            assert job.status == JobStatus.COMPLETED, job.error
            response = await client.get(
                "/api/projects/status", headers=TEST_BACKEND_AUTH_HEADERS
            )
            assert response.json()["data"]["state_revision"] == 1
            assert response.json()["data"]["has_data"] is True
            assert response.json()["data"]["active_jobs"] == 0
            assert "private-observation-name" not in response.text
            assert _revision(state) == 1
            source = reference_events()
            restored = state.get_event_data("private-observation-name")
            for field in ("time", "pi", "energy", "gti"):
                np.testing.assert_array_equal(getattr(restored, field), getattr(source, field))
    finally:
        release.set()
        threading.setprofile(previous)
        manager.shutdown()
