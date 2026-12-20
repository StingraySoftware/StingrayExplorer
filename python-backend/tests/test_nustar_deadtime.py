"""Dead-time correction on independently verified NuSTAR detector pairs."""

import hashlib
import json
import platform
from copy import deepcopy
from pathlib import Path

import numpy as np
import pytest
from astropy import units as u
from astropy.io import fits
from astropy.table import Table
from stingray import AveragedPowerspectrum, EventList, __version__ as stingray_version
from stingray.deadtime.fad import FAD
from stingray.deadtime.model import non_paralyzable_dead_time_model

from models.event_selection import EventSelection
from services.data_service import DataService
from services.deadtime_service import DeadtimeService
from services.derived_events import make_lineage, parent_record
from services.io_utility_service import IOUtilityService
from services.project_service import ProjectService
from services.state_manager import StateManager
from tests.mission_nustar import observation_path
from tests.mission_paths import MISSION_OBSERVATIONS
from tests.mission_session import grant, grant_session as grant_session, run_async
from tests.test_deadtime_mission_clock import _fractional_fad_from_counts
from tests.test_deadtime_service import _client


NAS = MISSION_OBSERVATIONS / "nustar"
RENDERER_CAPTURE = Path(__file__).parents[2] / "src/test/nustarDeadtime.json"
RENDERER_CAPTURE_SHA256 = "ab3954b0f0837a9f17619c27831408b115c7238aa705807f18edf95d08183338"
CASES = {
    "30001023002": {
        "sha256": (
            "16bb367ef24254782b87a1995da1d217be49ad0726f29d54d411467f9948c80a",
            "1ce9a7e73f9f7a322cef97ebd8957f60578a9382a28d0aff97a56717b0f70496",
        ),
        "gti": (133624321.0, 133627821.02499427),
        "radius_arcsec": 60,
        "dt": 1 / 16,
        "segment": 32,
        "sigma": 3,
        "counts": (1700, 1631),
        "segments": 109,
        "fad_delta": -0.0034931718176459273,
    },
    "10002007001": {
        "sha256": (
            "170525f2fa6663de12f654802e13b2d539200ac7d82796b56c142ba4b02ac7b9",
            "00455b52820a81edda2bc40ba563701082cfbfd12cb8e576bf9d7cb7fb019870",
        ),
        "gti": (79560481.25000381, 79560993.25000381),
        "radius_arcsec": 120,
        "dt": 1 / 1024,
        "segment": 16,
        "sigma": 48,
        "counts": (48508, 47312),
        "segments": 32,
        "fad_delta": 0.011890423025647318,
    },
}


def _paths(obs_id):
    if obs_id == "30001023002":
        return [observation_path(module) for module in ("A", "B")]
    directory = NAS / obs_id
    paths = [directory / f"nu{obs_id}{module}01_cl.evt.gz" for module in ("A", "B")]
    if not all(path.is_file() for path in paths):
        pytest.skip(
            "Install the verified Vela X-1 observation from the HEASARC NuSTAR archive"
        )
    return paths


def _load_nustar(state, obs_id, module, path, digest):
    """Load real source data through the application's granted entry points."""
    with path.open("rb") as stream:
        assert hashlib.file_digest(stream, "sha256").hexdigest() == digest
    raw_name = f"FP{module}-original"
    service = DataService(state)
    options = dict(
        file_path=str(path), file_grant=grant(path, "read"), name=raw_name,
        additional_columns=["X", "Y", "PRIOR"],
    )
    if obs_id == "10002007001":
        lower, upper = CASES[obs_id]["gti"]
        response = service.load_event_list_by_time_range(
            **options, start_time=lower, end_time=upper, time_origin="absolute",
        )
    else:
        response = service.load_event_list(**options)
    assert response["success"], response["message"]
    raw = state.get_event_data(raw_name)
    name = f"FP{module}-aperture"
    # The current desktop has energy and time selection, not source-aperture
    # extraction. Prepare the real sky aperture explicitly from the original
    # measured FITS X/Y coordinates and retain its exact parent identity.
    radius = CASES[obs_id]["radius_arcsec"] / 2.45810736
    mask = (raw.x - 500.5)**2 + (raw.y - 500.5)**2 <= radius**2
    aperture = raw.apply_mask(np.asarray(np.ma.filled(mask, False)), inplace=False)
    aperture.gti = raw.gti.copy()
    aperture.event_lineage = make_lineage(
        "external_sky_aperture",
        [parent_record(raw_name, raw, state.get_event_identity(raw_name))],
        {
            "observation_id": obs_id, "archive_sha256": digest,
            "centre_xy": [500.5, 500.5], "radius_arcsec": CASES[obs_id]["radius_arcsec"],
            "pixel_scale_arcsec": 2.45810736,
        },
    )
    state.add_event_data(name, aperture)
    return name, aperture


def _selected_reference(apertures, case):
    lower, upper = case["gti"]
    selected = []
    for aperture in apertures:
        energy = np.asarray(aperture.pi, dtype=float) * 0.04 + 1.62
        mask = (
            (aperture.time >= lower) & (aperture.time < upper)
            & (energy >= 3) & (energy < 79)
        )
        selected.append(np.asarray(aperture.time[mask] - lower, dtype=float))
    assert tuple(len(times) for times in selected) == case["counts"]
    duration = case["segment"]
    dt = case["dt"]
    bins = int(duration / dt)
    segments = case["segments"]
    grid = np.arange(segments * bins + 1) * dt
    counts = [
        np.diff(np.searchsorted(times, grid)).reshape(segments, bins)
        for times in selected
    ]
    expected = _fractional_fad_from_counts(
        np.stack(counts, axis=1), duration, bins, case["sigma"]
    )
    assert expected["n_segments"] == segments
    direct = FAD(
        *[EventList(time=times, gti=[[0, upper - lower]]) for times in selected],
        duration, dt=dt, norm="frac", smoothing_length=case["sigma"], strict=False,
    )
    assert direct.meta["M"] == segments and direct.meta["is_compliant"]
    np.testing.assert_allclose(direct.meta["fad_delta"], expected["fad_delta"], atol=2e-14)
    for field in ("freq", "pds1", "pds2", "ptot", "cs", "cs_real"):
        measured = direct["cs"].real if field == "cs_real" else (
            np.abs(direct["cs"]) if field == "cs" else direct[field]
        )
        np.testing.assert_allclose(measured, expected[field], rtol=2e-12, atol=2e-14)
    return expected, direct, selected


@pytest.mark.parametrize("obs_id", CASES)
def test_nustar_fad_matches_independent_detector_reference(grant_session, obs_id, tmp_path):
    grant_session.submit(
        run_async, _fad_reference, obs_id, _paths(obs_id), tmp_path
    ).result(timeout=300)


async def _fad_reference(obs_id, paths, directory):
    state = StateManager()
    case = CASES[obs_id]
    names, apertures = zip(*[
        _load_nustar(state, obs_id, module, path, digest)
        for module, path, digest in zip(("A", "B"), paths, case["sha256"], strict=True)
    ], strict=True)
    expected, direct, selected = _selected_reference(apertures, case)
    reference_file = NAS / obs_id / "fad-reference.json"
    if reference_file.is_file():
        capture = json.loads(reference_file.read_bytes())
        for field in capture["data"]:
            np.testing.assert_allclose(expected[field], capture["data"][field], rtol=2e-12, atol=2e-14)
    selection = {"energy_range": [3, 79], "time_intervals": [list(case["gti"])]}
    ids = [state.get_event_identity(name) for name in names]
    params = {
        "event_list_1_name": names[0], "event_list_2_name": names[1],
        "expected_dataset_ids": ids, "selection_1": selection, "selection_2": selection,
        "dt": case["dt"], "segment_size": case["segment"], "norm": "frac",
        "smoothing_length": case["sigma"], "output_name": "measured_fad",
    }
    async with _client(state) as client:
        response = await client.post("/api/deadtime/fad-correction", json=params)
        assert response.status_code == 200
        result = response.json()
        assert result["success"], result["message"]
        # A second identical output name must not replace the record.
        conflict = (await client.post("/api/deadtime/fad-correction", json=params)).json()
        assert not conflict["success"]
    data = result["data"]
    for field in ("freq", "pds1", "pds2", "ptot", "cs", "cs_real"):
        np.testing.assert_allclose(data[field], expected[field], rtol=2e-12, atol=2e-14)
    if obs_id == "30001023002":
        captured = json.loads(RENDERER_CAPTURE.read_bytes())["views"]["FAD Correction"]["result"]
        for field in ("freq", "pds1", "pds2", "ptot", "cs", "cs_real"):
            np.testing.assert_allclose(data[field], captured[field], rtol=2e-12, atol=2e-14)
    assert data["n_segments"] == case["segments"]
    assert data["dt"] == case["dt"] and data["segment_size"] == case["segment"]
    assert data["smoothing_length"] == case["sigma"] and data["norm"] == "frac"
    assert data["is_compliant"]
    np.testing.assert_allclose(data["fad_delta"], case["fad_delta"], rtol=0, atol=2e-14)
    for record, times in zip(data["selections"], selected, strict=True):
        assert record["n_events"] == len(times)
        assert record["energy_range_kev"] == [3, 79]
        np.testing.assert_array_equal(np.asarray(record["effective_gti"], dtype=np.longdouble), [case["gti"]])
    assert "pds1_err" not in direct.colnames and "pds1_err" not in data
    record = state.get_analysis_result("measured_fad")
    assert record["provenance"]["result_id"] == result["stored_result"]["result_id"]
    source = record["provenance"]["input_source"]
    assert source["dataset_ids"] == ids
    assert source["selections"] == data["selections"]
    for snapshot, aperture, dataset_id in zip(source["inputs"], apertures, ids, strict=True):
        assert snapshot["dataset_id"] == dataset_id
        assert snapshot["timing"]["mission"].lower() == "nustar"
        assert snapshot["timing"]["instr"].upper() == aperture.instr.upper()
        assert snapshot["timing"]["timesys"].upper() == "TT"
        assert snapshot["timing"]["timeref"].upper() == "LOCAL"
        assert snapshot["lineage"]["operation"] == "external_sky_aperture"
        assert snapshot["lineage"]["parameters"]["radius_arcsec"] == case["radius_arcsec"]
    assert any("TT LOCAL" in item for item in data["warnings"])
    assert any("livetime" in item for item in data["warnings"])
    assert record["warnings"] == data["warnings"]
    destination = directory / "measured_fad.ecsv"
    receipt = IOUtilityService(state).export_object(
        "analysis_result", "measured_fad", "ecsv", str(destination),
        grant(destination, "write"), result["stored_result"]["result_id"],
    )
    assert receipt["success"], receipt["message"]
    exported = Table.read(destination)
    assert exported.meta["provenance"]["result_id"] == result["stored_result"]["result_id"]
    for field in ("freq", "pds1", "pds2", "ptot", "cs", "cs_real"):
        unit = u.Hz if field == "freq" else 1 / u.Hz
        assert exported[field].unit == unit
        np.testing.assert_array_equal(exported[field], data[field])
    await _zhang_reference(state, obs_id, names[0], selected[0], case, selection, directory)


async def _zhang_reference(state, obs_id, name, selected, case, selection, directory):
    """Compare the model and propagated errors with actual detector counts."""
    dt, duration = case["dt"], case["segment"]
    start, stop = case["gti"]
    accepted_duration = duration * case["segments"]
    accepted = selected[selected < accepted_duration]
    rate = len(accepted) / accepted_duration
    raw = state.get_event_data("FPA-original")
    all_accepted = np.count_nonzero(
        (raw.time >= start) & (raw.time < start + accepted_duration)
    )
    background_rate = (all_accepted - len(accepted)) / accepted_duration
    assert background_rate >= 0
    # Treat the other cleaned-module events as a measured additional rate.
    # Untelemetered vetoes are still absent, so this is not a measurement of
    # absolute livetime or a calibration of individual photon processing times.
    dead_time = 0.0025
    limit_k = 200
    direct = AveragedPowerspectrum.from_events(
        EventList(time=selected, gti=[[0, stop - start]]),
        dt=dt, segment_size=duration, norm="leahy",
    )
    assert direct.m == case["segments"]
    corrected = direct.deadtime_correct(
        dead_time=dead_time, rate=rate, background_rate=background_rate, limit_k=limit_k,
    )
    model = non_paralyzable_dead_time_model(
        direct.freq, dead_time, rate, bin_time=dt,
        background_rate=background_rate, limit_k=limit_k,
    )
    if obs_id == "30001023002" and stingray_version == "2.3.0":
        from stingray.utils import HAS_NUMBA
        from stingray.deadtime import model as zhang
        from services.scientific_compatibility import _zhang_coefficient

        if not HAS_NUMBA:
            # The actual selected NuSTAR rates expose cancellation in the
            # high-order coefficients. The compiled compatibility path must
            # retain every installed Python coefficient, including tiny ones.
            detected = rate + background_rate
            tau = 1 / zhang.r_in(dead_time, detected)
            orders = range(min(2 * int(max(direct.freq.max(), 10)), limit_k))
            coefficient = _zhang_coefficient()
            np.testing.assert_array_equal(
                [coefficient(k, detected, dead_time, dt, tau, limit_k=limit_k) for k in orders],
                [zhang.B(k, detected, dead_time, dt, tau, limit_k=limit_k) for k in orders],
            )
    bins = int(duration / dt)
    grid = np.arange(case["segments"] * bins + 1) * dt
    counts = np.diff(np.searchsorted(selected, grid)).reshape(case["segments"], bins)
    fourier = np.fft.rfft(counts, axis=1)[:, 1:-1]
    powers = 2 * np.sum(np.abs(fourier)**2, axis=0) / counts.sum()
    errors = powers / np.sqrt(case["segments"])
    np.testing.assert_allclose(direct.power, powers, rtol=2e-12, atol=2e-14)
    np.testing.assert_allclose(direct.power_err, errors, rtol=2e-12, atol=2e-14)
    np.testing.assert_allclose(corrected.power, 2 * powers / model, rtol=2e-12, atol=2e-14)
    np.testing.assert_allclose(corrected.power_err, 2 * errors / model, rtol=2e-12, atol=2e-14)
    assert np.all(model > 0)  # all power errors have a valid scaling factor
    params = dict(
        event_list_name=name, expected_dataset_id=state.get_event_identity(name),
        selection=selection, dt=dt, segment_size=duration, dead_time=dead_time,
        background_rate=background_rate, limit_k=limit_k, output_name="measured_zhang",
    )
    async with _client(state) as client:
        response = await client.post("/api/deadtime/pds-correction", json=params)
        assert response.status_code == 200
        result = response.json()
    assert result["success"], result["message"]
    data = result["data"]
    assert data["n_segments"] == case["segments"] and data["n_events"] == len(accepted)
    assert data["rate"] == pytest.approx(rate, rel=2e-14)
    expected = {
        "freq": direct.freq, "power_model": model,
        "power_uncorrected": powers, "power_corrected": corrected.power,
        "power_uncorrected_err": errors, "power_corrected_err": corrected.power_err,
    }
    for field, measured in expected.items():
        np.testing.assert_allclose(data[field], measured, rtol=2e-12, atol=2e-14)
    assert any("housekeeping-based livetime" in message for message in data["warnings"])
    assert any("TT LOCAL" in message for message in data["warnings"])
    record = state.get_analysis_result("measured_zhang")
    assert record["metadata"]["units"] == {
        key: str(u.Hz if key == "freq" else u.one) for key in expected
    }
    assert record["provenance"]["input_source"]["inputs"][0]["dataset_id"] == params["expected_dataset_id"]
    identity = result["stored_result"]["result_id"]
    assert record["provenance"]["result_id"] == identity
    destination = directory / "measured_zhang.ecsv"
    receipt = IOUtilityService(state).export_object(
        "analysis_result", "measured_zhang", "ecsv", str(destination),
        grant(destination, "write"), identity,
    )
    assert receipt["success"], receipt["message"]
    exported = Table.read(destination)
    for field in expected:
        assert (u.one if exported[field].unit is None else exported[field].unit) == (
            u.Hz if field == "freq" else u.one
        )
        np.testing.assert_array_equal(exported[field], data[field])
    if obs_id == "30001023002":
        _check_zhang_capture(data, expected, params, case)
        _check_zhang_project(state, record, directory)


def _check_zhang_capture(data, expected, params, case):
    """Validate the immutable 2.3.2 arm64 renderer capture on its own ABI."""
    capture_bytes = RENDERER_CAPTURE.read_bytes()
    assert hashlib.sha256(capture_bytes).hexdigest() == RENDERER_CAPTURE_SHA256
    capture = json.loads(capture_bytes)
    assert capture["observation_id"] == "30001023002"
    view = capture["views"]["Dead-time PDS Correction"]
    inputs = view["resultInputs"]
    assert inputs["operation"] == "pds_correction" and not view["stale"]
    assert view["resultIdentity"]["backendSessionId"] == (
        capture["views"]["FAD Correction"]["resultIdentity"]["backendSessionId"]
    )
    (source,) = (
        event for event in capture["events"]
        if event["dataset_id"] == inputs["expected_dataset_id"]
    )
    lineage = source["lineage"]
    assert source["name"] == inputs["event_list_name"]
    assert lineage["operation"] == "external_sky_aperture"
    assert lineage["parameters"]["archive_sha256"] == case["sha256"][0]
    assert lineage["parameters"]["observation_id"] == capture["observation_id"]
    assert lineage["parameters"]["radius_arcsec"] == case["radius_arcsec"]
    producer = lineage["stingray_version"]
    producers = {
        event["lineage"]["stingray_version"]
        for event in capture["events"] if event["lineage"]
    }
    assert producers == {producer}
    for key in (
        "event_list_name", "selection", "dt", "segment_size", "dead_time",
        "background_rate", "limit_k", "output_name",
    ):
        assert inputs[key] == params[key]

    captured = view["result"]
    assert captured["n_events"] == data["n_events"]
    assert captured["n_segments"] == data["n_segments"]
    assert captured["rate"] == pytest.approx(data["rate"], rel=2e-14)
    for field, measured in expected.items():
        values = np.asarray(captured[field])
        assert values.shape == np.asarray(measured).shape and np.all(np.isfinite(values))
    independent_fields = ("freq", "power_uncorrected", "power_uncorrected_err")
    for field in independent_fields:
        np.testing.assert_allclose(
            captured[field], expected[field], rtol=2e-12, atol=2e-14
        )
    model = np.asarray(captured["power_model"])
    assert np.all(model > 0)
    # Check the measured current capture's own normalization and propagated
    # errors for every release, independently of its binary64 renderer ABI.
    for raw, corrected in (
        ("power_uncorrected", "power_corrected"),
        ("power_uncorrected_err", "power_corrected_err"),
    ):
        np.testing.assert_allclose(
            captured[corrected], 2 * np.asarray(captured[raw]) / model,
            rtol=2e-12, atol=2e-14,
        )

    # The d19cda9 capture was produced on M1 (Darwin arm64, binary64 long
    # double) with the recorded Stingray 2.3.2 lineage. Its model-dependent
    # last digits differ even at the same release on x87. The complete
    # installed-release direct numerical comparison above remains required
    # on every ABI, as do the capture's independent Fourier columns.
    same_producer = (
        stingray_version == producer
        and platform.system() == "Darwin"
        and platform.machine() == "arm64"
        and np.finfo(np.longdouble).nmant == np.finfo(np.float64).nmant
    )
    fields = expected if same_producer else independent_fields
    for field in fields:
        np.testing.assert_allclose(data[field], captured[field], rtol=2e-12, atol=2e-14)


def _check_zhang_project(state, record, directory):
    """A new record and its pre-uncertainty schema preserve real measured arrays."""
    filename = directory / "nustar_deadtime.srproj"
    result = ProjectService(state).save(str(filename), grant(filename, "write"), {})
    assert result["success"], result["message"]
    reopened = StateManager()
    result = ProjectService(reopened).reopen(str(filename), grant(filename, "read"))
    assert result["success"], result["message"]
    restored = reopened.get_analysis_result("measured_zhang")
    assert restored == record
    # Model objects produced before uncertainty fields were introduced kept
    # the measured powers and model only. Use this same real calculation in
    # that schema, and ensure the archive/export do not invent errors.
    legacy = deepcopy(record)
    for field in ("power_uncorrected_err", "power_corrected_err"):
        legacy.pop(field)
        legacy["metadata"]["units"].pop(field)
    legacy_state = StateManager()
    legacy_state.add_analysis_result("measured_zhang", legacy)
    legacy_path = directory / "nustar_deadtime_legacy.srproj"
    result = ProjectService(legacy_state).save(str(legacy_path), grant(legacy_path, "write"), {})
    assert result["success"], result["message"]
    legacy_readback = StateManager()
    result = ProjectService(legacy_readback).reopen(str(legacy_path), grant(legacy_path, "read"))
    assert result["success"], result["message"]
    assert legacy_readback.get_analysis_result("measured_zhang") == legacy
    destination = directory / "measured_zhang_legacy.ecsv"
    receipt = IOUtilityService(legacy_readback).export_object(
        "analysis_result", "measured_zhang", "ecsv", str(destination),
        grant(destination, "write"), legacy["provenance"]["result_id"],
    )
    assert receipt["success"], receipt["message"]
    table = Table.read(destination)
    assert "power_uncorrected_err" not in table.colnames
    assert "power_corrected_err" not in table.colnames
    np.testing.assert_array_equal(table["power_corrected"], legacy["power_corrected"])


def test_nustar_fad_refuses_separate_bands_of_one_focal_plane(grant_session):
    grant_session.submit(_same_module, observation_path("A")).result(timeout=90)


def _same_module(path):
    case = CASES["30001023002"]
    state = StateManager()
    name, aperture = _load_nustar(state, "30001023002", "A", path, case["sha256"][0])
    alias = aperture.apply_mask(aperture.energy >= 10, inplace=False)
    state.add_event_data("same-fpma-hard", alias)
    selection = EventSelection(energy_range=(3, 10), time_intervals=[case["gti"]])
    result = DeadtimeService(state).calculate_fad_correction(
        name, "same-fpma-hard", case["dt"], case["segment"],
        selection_1=selection, output_name="unsafe"
    )
    assert not result["success"]
    assert "NuSTAR FPMA" in result["message"] and "share its dead time" in result["message"]
    assert state.get_analysis_result("unsafe") is None


@pytest.mark.parametrize("module", ["A", "B"])
def test_documented_nustar_source_fits_imports_measured_aperture(grant_session, tmp_path, module):
    grant_session.submit(_source_fits, observation_path(module), tmp_path).result(timeout=90)


def _source_fits(path, directory):
    output = directory / "aperture.evt"
    radius = 60 / 2.45810736
    with fits.open(path, memmap=False) as hdus:
        events = hdus["EVENTS"].data
        keep = (events["X"] - 500.5)**2 + (events["Y"] - 500.5)**2 <= radius**2
        expected = {key.lower(): events[key][keep].copy() for key in ("TIME", "PI")}
        gti = np.column_stack((hdus["GTI"].data["START"], hdus["GTI"].data["STOP"]))
        hdus["EVENTS"].data = events[keep].copy()
        hdus.writeto(output, checksum=True)
    with fits.open(output) as hdus:
        assert all(hdu.verify_checksum() == hdu.verify_datasum() == 1 for hdu in hdus)
    state = StateManager()
    result = DataService(state).load_event_list(
        str(output), "aperture", file_grant=grant(output, "read")
    )
    assert result["success"], result["message"]
    stored = state.get_event_data("aperture")
    for key, values in expected.items():
        np.testing.assert_array_equal(getattr(stored, key), values)
    np.testing.assert_array_equal(stored.gti, gti)
    np.testing.assert_allclose(stored.energy, 1.62 + 0.04 * stored.pi, rtol=2e-15)
    assert stored.mission.lower() == "nustar"
    assert stored.timesys.upper() == "TT" and stored.timeref.upper() == "LOCAL"
