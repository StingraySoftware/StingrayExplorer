"""Real spectrum exports retain complex values and immutable result identity."""

import copy
from fractions import Fraction
import io
import sys
import json

import httpx
import numpy as np
import pytest
from astropy.io import fits
from astropy.table import Table
from fastapi import FastAPI

from routes import io_utility_routes
from services import io_utility_service as io_module
from services.io_utility_service import IOUtilityService
from services.lightcurve_service import LightcurveService
from services.spectrum_service import SpectrumService
from services.secure_publication import open_secure_publication
from tests.extended_precision import rebuild_column
from tests.mission_spectra import spectra as mission_spectra, export_spectrum as _export
from tests.mission_session import grant, grant_session as grant_session, run_async


@pytest.fixture
def spectra():
    return mission_spectra()


def test_inventory_includes_named_power_cross_and_rebinned_products(spectra):
    result = SpectrumService(spectra).rebin_spectrum(
        "average_cross", 2, output_name="rebinned_cross"
    )
    assert result["success"], result
    catalog = IOUtilityService(spectra).list_exportable_objects()
    assert catalog["success"], catalog
    entries = {
        row["name"]: row
        for row in catalog["data"]["objects"]
        if row["object_type"] == "spectrum"
    }
    assert set(entries) == {
        "power",
        "average_power",
        "cross",
        "average_cross",
        "rebinned_cross",
    }
    for name, entry in entries.items():
        assert entry["exportable"], entry
        assert entry["formats"][:4] == ["csv", "ecsv", "json", "fits"]
        assert (
            entry["result_id"]
            == spectra.get_spectrum_data(name).result_identity["result_id"]
        )
        assert entry["backend_session_id"]


@pytest.mark.parametrize("name", ["power", "average_power", "cross", "average_cross"])
@pytest.mark.parametrize("format", ["csv", "ecsv", "json", "fits", "hdf5"])
def test_real_spectrum_exports_preserve_numeric_products_and_original_inputs(
    grant_session, tmp_path, name, format
):
    if format == "hdf5" and io_module._optional_hdf5_runtime()[0] is None:
        pytest.skip("Optional h5py runtime is unavailable")
    grant_session.submit(_export_product, tmp_path, name, format).result()


def _export_product(tmp_path, name, format):
    spectra = mission_spectra(name)
    spectrum = spectra.get_spectrum_data(name)
    identity = copy.deepcopy(getattr(spectrum, "result_identity", {}))
    # The export must read the saved product's provenance rather than the
    # current mutable dataset or current parameters in a UI.
    spectra.get_event_data("ev1").mission = "CHANGED AFTER CALCULATION"
    destination = tmp_path / f"{name}.{format}"
    result = _export(IOUtilityService(spectra), spectra, name, destination, format)
    assert result["success"], result
    assert result["data"]["verified"]
    assert result["data"]["verification"]["semantic_round_trip"]

    metadata = None
    if format in {"csv", "ecsv"}:
        table = Table.read(destination, format=f"ascii.{format}")
        metadata = table.meta if format == "ecsv" else None
    elif format == "fits":
        table = Table.read(destination, format="fits", hdu=1)
        with fits.open(destination) as hdul:
            text = hdul["METADATA"].data["JSON"][0]
            metadata = json.loads(text)
    elif format == "hdf5":
        with destination.open("rb") as stream:
            table, _ = io_module._read_hdf5_table(
                stream,
                io_module._optional_hdf5_runtime()[0],
                object_type="spectrum",
                object_name=name,
            )
        metadata = table.meta
    else:
        payload = json.loads(destination.read_text())
        table = Table(payload["columns"])
        metadata = payload["metadata"]
        assert payload["object_type"] == "spectrum"
    np.testing.assert_array_equal(rebuild_column(table, "freq"), spectrum.freq)
    if "cross" in name:
        restored = np.asarray(table["power_real"]) + 1j * np.asarray(
            table["power_imag"]
        )
        np.testing.assert_array_equal(restored, spectrum.power)
        np.testing.assert_allclose(
            table["power_magnitude"], np.abs(spectrum.power), rtol=0, atol=0
        )
        np.testing.assert_allclose(
            table["power_phase"], np.angle(spectrum.power), rtol=0, atol=0
        )
        assert np.any(np.abs(table["power_imag"]) > 0)
    else:
        np.testing.assert_array_equal(table["power"], spectrum.power)
    if metadata is not None:
        assert metadata["result_identity"] == identity
        assert "CHANGED AFTER CALCULATION" not in json.dumps(metadata)
    else:
        assert any("metadata" in warning for warning in result["data"]["warnings"])


def test_export_rejects_missing_or_stale_spectrum_identity_before_publication(
    grant_session, tmp_path
):
    grant_session.submit(_stale, tmp_path).result()


def _stale(tmp_path):
    spectra = mission_spectra("power", "cross")
    service = IOUtilityService(spectra)
    destination = tmp_path / "stale.ecsv"
    for expected_id in (
        None,
        spectra.get_spectrum_data("cross").result_identity["result_id"],
    ):
        arguments = {} if expected_id is None else {"expected_result_id": expected_id}
        result = service.export_object(
            "spectrum",
            "power",
            "ecsv",
            str(destination),
            grant(destination, "write"),
            **arguments,
        )
        assert not result["success"], result
        assert not destination.exists()
        assert list(tmp_path.glob(".stingray-export-*")) == []


def test_spectrum_export_refuses_overwrite(grant_session, tmp_path):
    grant_session.submit(_duplicate, tmp_path).result()


def _duplicate(tmp_path):
    spectra = mission_spectra("power", "cross")
    destination = tmp_path / "power.ecsv"
    service = IOUtilityService(spectra)
    saved = _export(service, spectra, "power", destination, "ecsv")
    assert saved["success"], saved
    data = destination.read_bytes()
    result = _export(service, spectra, "cross", destination, "ecsv")
    assert not result["success"]
    assert destination.read_bytes() == data


def test_deleted_then_recreated_name_cannot_export_a_stale_catalog_identity(
    grant_session, tmp_path
):
    grant_session.submit(_reused, tmp_path).result()


def _reused(tmp_path):
    spectra = mission_spectra("power")
    previous = spectra.get_spectrum_data("power").result_identity["result_id"]
    spectra.remove_spectrum_data("power")
    created = SpectrumService(spectra).create_power_spectrum(
        "ev1", 0.125, output_name="power"
    )
    assert created["success"], created
    assert spectra.get_spectrum_data("power").result_identity["result_id"] != previous
    destination = tmp_path / "reused-name.ecsv"
    result = IOUtilityService(spectra).export_object(
        "spectrum",
        "power",
        "ecsv",
        str(destination),
        grant(destination, "write"),
        expected_result_id=previous,
    )
    assert not result["success"], result
    assert not destination.exists()


@pytest.mark.parametrize(
    "fmt,corruption",
    [(fmt, field) for fmt in ("json", "ecsv") for field in ("numeric", "identity")]
    + [("ecsv", "units"), ("json", "column_order"), ("json", "encoder")],
)
def test_staged_spectrum_corruption_is_never_published(
    tmp_path, grant_session, fmt, corruption
):
    grant_session.submit(_corrupt_file, tmp_path, fmt, corruption).result()


def _corrupt_file(tmp_path, fmt, corruption):
    state = mission_spectra("power", "cross")
    ps = state.get_spectrum_data("cross")
    table = io_module._export_table_for_object(ps, "spectrum")
    other_id = state.get_spectrum_data("power").result_identity["result_id"]
    destination = tmp_path / f"corrupt-{corruption}.{fmt}"
    if fmt == "ecsv":

        def encode(t):
            stream = io.StringIO()
            t.write(stream, format="ascii.ecsv")
            return stream.getvalue().encode()

        before = encode(table)
        changed = table.copy()
        if corruption == "numeric":
            changed["power_real"][:2] = table["power_real"][:2][::-1]
        elif corruption == "identity":
            changed.meta["result_identity"]["result_id"] = other_id
        else:
            changed["freq"].unit = "ct"
        damaged = encode(changed)
    else:
        payload = io_module._json_export_payload(
            table, object_type="spectrum", object_name="cross", warnings_out=[]
        )
        before = json.dumps(payload, allow_nan=False).encode()
        altered = copy.deepcopy(payload)
        if corruption in ("numeric", "encoder"):
            values = altered["columns"]["power_real"]
            values[:2] = values[:2][::-1]
        elif corruption == "identity":
            altered["metadata"]["result_identity"]["result_id"] = other_id
        else:
            altered["columns"] = dict(reversed(list(altered["columns"].items())))
        damaged = json.dumps(altered, allow_nan=False).encode()
        if corruption == "encoder":
            # Both the encoded envelope and bytes agree, but the power
            # no longer matches the original scientific table.
            payload = altered
    assert len(damaged) == len(before) and damaged != before
    with pytest.raises(ValueError, match="semantic verification"):
        with open_secure_publication(
            str(destination), grant(destination, "write")
        ) as publication:
            publication.assert_destination_available()
            publication.reserve_staging(destination.suffix)
            with publication.open_writer("wb", encoding=None) as stream:
                stream.write(damaged)
            with publication.open_reader("rb", encoding=None) as stream:
                if fmt == "ecsv":
                    io_module._verify_spectrum_table(
                        table, Table.read(stream, format="ascii.ecsv"), fmt
                    )
                else:
                    io_module._verify_json_export(
                        table, payload, json.load(stream), True
                    )
            publication.publish()
    assert not destination.exists()
    assert list(tmp_path.iterdir()) == []


def test_spectrum_snapshot_caps_run_before_deepcopy_or_projection(
    grant_session, tmp_path
):
    grant_session.submit(_large_spectrum, tmp_path).result()


def _large_spectrum(tmp_path):
    from stingray import Powerspectrum
    from services.spectrum_products import attach_spectrum_identity, input_snapshot
    from services.state_manager import StateManager
    from tests.mission_rxte import load_observation

    state = StateManager()
    events = load_observation(state, "ev1")
    # 64 seconds of actual photons at sixteen native ticks per bin.
    dt = 1 / 65536
    start = events.gti[0, 0]
    curve = events.to_lc(dt=dt, tstart=start, tseg=64)
    assert len(curve.time) == 2**22
    ps = Powerspectrum.from_lightcurve(curve, norm="leahy")
    assert len(ps.freq) == 2**21 - 1 > io_module.MAX_EXPORT_ROWS
    attach_spectrum_identity(
        ps,
        operation="power_spectrum",
        backend_session_id=state.session_id,
        inputs=[input_snapshot("ev1", events, state.get_event_identity("ev1"))],
        parameters={
            "dt": dt,
            "norm": "leahy",
            "analysis_gti": [[str(start), str(start + 64)]],
        },
        warnings=[],
    )
    state.add_spectrum_data("power", ps)
    seen = []

    def observe(frame, event, arg):
        if event != "call":
            return
        if frame.f_code is copy.deepcopy.__code__ and frame.f_locals["x"] is ps:
            seen.append("snapshot")
        if frame.f_code is io_module.spectrum_table.__code__:
            seen.append("projection")
        if frame.f_code is io_module._table_for_object.__code__:
            seen.append("table construction")

    previous = sys.getprofile()
    try:
        sys.setprofile(observe)
        formats = ["ecsv"]
        if io_module._optional_hdf5_runtime()[0] is not None:
            formats.append("hdf5")
        for fmt in formats:
            destination = tmp_path / f"too-large.{fmt}"
            result = _export(IOUtilityService(state), state, "power", destination, fmt)
            assert not result["success"] and "cap" in result["error"].lower(), result
            assert not seen and not destination.exists()
    finally:
        sys.setprofile(previous)


@pytest.mark.parametrize("kind", ["float", "unsigned"])
def test_semantic_verifier_does_not_round_distinct_large_numeric_values(kind):
    from tests.mission_rxte import reference_events

    # Express a real barycentric photon timestamp in ns. A rounding
    # discrepancy here disappears if both sides are promoted to float64.
    when = reference_events().time[0]
    numerator, denominator = when.as_integer_ratio()
    ns = round(Fraction(numerator * 10**9, denominator))
    rounded = int(float(ns))
    assert ns != rounded and ns > 2**53
    original = Table({"time_ns": np.asarray([ns], dtype=np.int64)})
    column = np.asarray(
        [rounded], dtype=np.uint64 if kind == "unsigned" else np.float64
    )
    reopened = Table({"time_ns": column})
    with pytest.raises(ValueError, match="values"):
        io_module._verify_spectrum_table(original, reopened, "csv")


@pytest.mark.parametrize("corruption", ["shape", "normalization"])
def test_inventory_disables_invalid_projection(spectra, corruption):
    spectrum = spectra.get_spectrum_data("power")
    if corruption == "shape":
        spectrum.power = spectrum.power[:-1]
    else:
        spectrum.norm = "unrecognized"
    catalog = IOUtilityService(spectra).list_exportable_objects()
    assert catalog["success"], catalog
    entry = next(row for row in catalog["data"]["objects"] if row["name"] == "power")
    assert not entry["exportable"]
    assert entry["formats"] == []
    assert "aligned" in entry["reason"] or "normalization" in entry["reason"]


def test_dynamical_spectrum_catalog_advertises_full_grid_exports(
    spectra,
):
    result = SpectrumService(spectra).create_dynamical_power_spectrum(
        "ev1", 0.0625, 8, output_name="dynamic"
    )
    assert result["success"], result
    catalog = IOUtilityService(spectra).list_exportable_objects()
    entry = next(row for row in catalog["data"]["objects"] if row["name"] == "dynamic")
    spectrum = spectra.get_spectrum_data("dynamic")
    assert entry["exportable"], entry
    assert entry["formats"][:4] == ["csv", "ecsv", "json", "fits"]
    assert entry["row_count"] == spectrum.dyn_ps.size
    assert entry["result_id"] == spectrum.result_identity["result_id"]


def test_identified_lightcurve_catalog_export_and_stale_guard_preserve_original_inputs(
    grant_session, tmp_path
):
    grant_session.submit(_curve, tmp_path).result()


def _curve(tmp_path):
    spectra = mission_spectra("power")
    curves = LightcurveService(spectra)
    created = curves.create_lightcurve_from_event_list("ev1", 0.5, "selected_curve")
    assert created["success"], created
    identity = copy.deepcopy(
        spectra.get_lightcurve_data("selected_curve").result_identity
    )
    service = IOUtilityService(spectra)
    catalog = service.list_exportable_objects()
    entry = next(
        row for row in catalog["data"]["objects"] if row["name"] == "selected_curve"
    )
    assert entry["result_id"] == identity["result_id"]
    assert entry["backend_session_id"] == identity["backend_session_id"]

    destination = tmp_path / "selected_curve.ecsv"
    exported = service.export_object(
        "lightcurve",
        "selected_curve",
        "ecsv",
        str(destination),
        grant(destination, "write"),
        expected_result_id=identity["result_id"],
    )
    assert exported["success"], exported
    assert exported["data"]["result_id"] == identity["result_id"]
    assert (
        Table.read(destination, format="ascii.ecsv").meta["result_identity"] == identity
    )

    spectra.remove_lightcurve_data("selected_curve")
    recreated = curves.create_lightcurve_from_event_list("ev1", 1.0, "selected_curve")
    assert recreated["success"], recreated
    stale_destination = tmp_path / "stale_curve.ecsv"
    rejected = service.export_object(
        "lightcurve",
        "selected_curve",
        "ecsv",
        str(stale_destination),
        grant(stale_destination, "write"),
        expected_result_id=identity["result_id"],
    )
    assert not rejected["success"], rejected
    assert not stale_destination.exists()


def test_export_route_forwards_exact_selected_spectrum_identity(
    grant_session, tmp_path
):
    grant_session.submit(run_async, _route, tmp_path).result()


async def _route(tmp_path):
    spectra = mission_spectra("cross")
    app = FastAPI()
    app.state.state_manager = spectra
    app.state.performance_monitor = None
    app.include_router(io_utility_routes.router)
    destination = tmp_path / "route-spectrum.json"
    request = {
        "object_type": "spectrum",
        "object_name": "cross",
        "format": "json",
        "destination_path": str(destination),
        "destination_grant": grant(destination, "write"),
    }
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        rejected = await client.post("/export", json=request)
        assert rejected.status_code == 200
        assert rejected.json()["success"] is False
        assert not destination.exists()
        identity = spectra.get_spectrum_data("cross").result_identity
        response = await client.post(
            "/export", json={**request, "expected_result_id": identity["result_id"]}
        )
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["success"] is True, payload
    assert payload["data"]["result_id"] == identity["result_id"]
    assert (
        json.loads(destination.read_text())["metadata"]["result_identity"] == identity
    )


def test_catalog_projects_each_spectrum_once_and_revalidates_on_next_request(spectra):

    result = SpectrumService(spectra).create_dynamical_power_spectrum(
        "ev1", 0.0625, 8, output_name="dynamic"
    )
    assert result["success"], result
    service = IOUtilityService(spectra)
    projections = []

    def observe(frame, event, arg):
        if event != "call":
            return
        if frame.f_code is io_module.spectrum_table.__code__:
            projections.append("spectrum")
        if frame.f_code is io_module.dynamical_spectrum_table.__code__:
            assert frame.f_locals["schema_only"]
            projections.append("grid")

    previous = sys.getprofile()
    try:
        sys.setprofile(observe)
        catalog = service.list_exportable_objects()
    finally:
        sys.setprofile(previous)
    assert catalog["success"], catalog
    assert projections.count("spectrum") == 4
    assert projections.count("grid") == 1
    entries = [
        item for item in catalog["data"]["objects"] if item["object_type"] == "spectrum"
    ]
    assert len(entries) == 5
    assert all(item["exportable"] for item in entries)
    if io_module._hdf5_capability()["supported"]:
        assert all("hdf5" in item["formats"] for item in entries), entries
    spectra.get_spectrum_data("cross").norm = "invalid"
    updated = service.list_exportable_objects()
    entry = next(item for item in updated["data"]["objects"] if item["name"] == "cross")
    assert not entry["exportable"]
    assert entry["formats"] == []
