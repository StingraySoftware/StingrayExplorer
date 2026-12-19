"""Atomic publication of transformed RXTE series with their original columns."""

import time

from astropy.io import fits
import numpy as np
import pytest

from models.job import JobStatus
from services.curve_transforms import (
    CurveTransformRequest,
    CurveTransformService,
    transform,
)
from services.data_service import DataService
from services.job_manager import JobManager
from services.state_manager import StateManager
from tests.mission_rxte import OBSERVATION, reference_events
from tests.mission_session import grant, grant_session as grant_session


def observation(method):
    events = reference_events()
    full = events.to_lc(dt=0.125)
    low, high = [
        events.filter_energy_range(band, use_pi=True).to_lc(dt=0.125)
        for band in ([0, 64], [64, 256])
    ]
    np.testing.assert_array_equal(low.counts + high.counts, full.counts)
    state = StateManager()
    args = {}
    if method == "split":
        # Use the same two disjoint observing windows for both operations.
        first = full
        first.gti = np.array([full[:353].gti[0], full[391:].gti[0]])
        first.band_counts = low.counts.copy()
    else:
        first, second = full[:353], full[391:]
        first.band_counts = low.counts[:353].copy()
        second.band_counts = low.counts[391:].copy()
        state.add_lightcurve_data("later", second)
        args.update(
            second_name="later", second_result_id=state.get_lightcurve_identity("later")
        )
    state.add_lightcurve_data("m82", first)
    request = CurveTransformRequest(
        name="m82",
        expected_result_id=state.get_lightcurve_identity("m82"),
        method=method,
        output_name="selected",
        **args,
    )
    return state, request, full, low, high


def test_split_rechecks_header_values_before_publishing_either_part():
    state, request, full, _, _ = observation("split")
    with fits.open(OBSERVATION) as hdus:
        original, other = [hdu.header.copy() for hdu in hdus if hdu.name == "GTI"]
    assert list(original) == list(other) and original["DATASUM"] != other["DATASUM"]
    full.header = original
    sources = {"m82": request.expected_result_id}
    snapshots = state.snapshot_lightcurve_group(sources)
    products = transform(
        dict(
            request=request.model_dump(),
            curves=list(snapshots.values()),
            session=state.session_id,
            sources=sources,
        )
    )
    assert len(products) == 2
    assert all(curve.header == original for curve in products.values())
    full.header = other
    with pytest.raises(ValueError, match="changed"):
        state.publish_lightcurve_group(products, state.session_id, sources, snapshots)
    assert state.list_lightcurve_names() == ["m82"]


@pytest.mark.parametrize("method", ["split", "join"])
def test_worker_rechecks_transform_inputs(method):
    state, request, full, _, high = observation(method)
    manager = JobManager(state, DataService(state), max_workers=1)
    names = state.list_lightcurve_names()
    try:
        # Keep the publication lock until a real selection has changed.
        with state._lock:
            submitted = CurveTransformService(state).run(
                request.model_copy(update={"background": True}), manager
            )
            assert submitted["success"], submitted
            if method == "split":
                state.get_lightcurve_data("m82").gti[0, 1] = (
                    full.time[320] - full.dt / 2
                )
            else:
                state.get_lightcurve_data("later").band_counts[:] = high.counts[391:]
            job = manager.get_job(submitted["data"]["job_id"])
        deadline = time.monotonic() + 120
        while not job.is_finished and time.monotonic() < deadline:
            time.sleep(0.1)
        assert job.status == JobStatus.FAILED, (job.status, job.error)
        assert "changed" in job.error
        assert state.list_lightcurve_names() == names
    finally:
        manager.shutdown()


@pytest.mark.parametrize("method", ["split", "join"])
def test_transforms_preserve_photons_and_band_columns(method):
    state, request, full, low, _ = observation(method)
    result = CurveTransformService(state).run(request)
    assert result["success"], result
    products = result["data"]["products"]
    assert len(products) == (2 if method == "split" else 1)
    indices = np.r_[0:353, 391:792]
    outputs = [state.get_lightcurve_data(record["name"]) for record in products]
    for key, values in (
        ("time", full.time),
        ("counts", full.counts),
        ("band_counts", low.counts),
    ):
        np.testing.assert_array_equal(
            np.concatenate([getattr(curve, key) for curve in outputs]), values[indices]
        )
    for record, curve in zip(products, outputs, strict=True):
        assert record["result_id"] == curve.result_identity["result_id"]
    # Existing selections survive a duplicate publication attempt.
    assert not CurveTransformService(state).run(request)["success"]
    for record, curve in zip(products, outputs, strict=True):
        assert state.get_lightcurve_data(record["name"]) is curve


@pytest.mark.parametrize("method,kind", [
    ("split", "numpy"), ("join", "quantity"), ("split", "column"), ("join", "mismatch")
])
def test_m82_auxiliary_columns_keep_masks_and_units(method, kind):
    from astropy import units as u
    from astropy.table import MaskedColumn
    from astropy.utils.masked import Masked

    from services.project_service import decode, encode

    state, request, _, low, high = observation(method)
    # Keep the low-energy band only where at least as many photons were
    # measured in it as in the higher band. The full-band series stays intact.
    missing = low.counts < high.counts
    parts = [("m82", slice(None))] if method == "split" else [
        ("m82", slice(0, 353)), ("later", slice(391, None))
    ]
    for name, rows in parts:
        source = state.get_lightcurve_data(name)
        values = low.counts[rows]
        if kind == "numpy":
            column = np.ma.array(values, mask=missing[rows])
        elif kind == "column":
            column = MaskedColumn(values, mask=missing[rows], unit="ct", name="band_counts")
        else:
            quantity = values * u.ct
            if name == "later" and kind == "mismatch":
                quantity = quantity / (low.dt * u.s)
            column = Masked(quantity, mask=missing[rows])
        source.band_counts = column

    result = CurveTransformService(state).run(request)
    if kind == "mismatch":
        assert not result["success"]
        assert "unit" in result["message"].lower()
        assert not state.has_lightcurve_data("selected")
        return
    assert result["success"], result["message"]
    indices = np.r_[0:353, 391:792]
    outputs = [state.get_lightcurve_data(p["name"]) for p in result["data"]["products"]]
    for products in (outputs, decode(encode(outputs))):
        columns = [item.band_counts for item in products]
        np.testing.assert_array_equal(
            np.concatenate([np.ma.getmaskarray(col) for col in columns]), missing[indices]
        )
        np.testing.assert_array_equal(
            np.concatenate([np.asarray(col) for col in columns]), low.counts[indices]
        )
        if kind != "numpy":
            assert all(col.unit == u.ct for col in columns)
        if kind == "column":
            assert all(col.name == "band_counts" for col in columns)
    for name, rows in parts:
        np.testing.assert_array_equal(
            np.ma.getmaskarray(state.get_lightcurve_data(name).band_counts), missing[rows]
        )


def _export_measurements(root, fmt):
    from astropy.table import MaskedColumn, Table

    from services.io_utility_service import IOUtilityService

    state, request, full, low, high = observation("split")
    missing = low.counts < high.counts
    full.band_counts = MaskedColumn(
        low.counts, unit="ct", mask=missing, name="band_counts"
    )
    result = CurveTransformService(state).run(request)
    assert result["success"], result
    product = result["data"]["products"][0]
    path = root / ("first." + fmt)
    result = IOUtilityService(state).export_object(
        "lightcurve", product["name"], fmt, str(path), grant(path, "write"),
        expected_result_id=product["result_id"],
    )
    assert result["success"], result["message"]
    table = Table.read(path, format="ascii.ecsv" if fmt == "ecsv" else "hdf5")
    assert table.meta["result_identity"]["result_id"] == product["result_id"]
    np.testing.assert_array_equal(table["time"], full.time[:353])
    np.testing.assert_array_equal(table["counts"], full.counts[:353])
    column = table["band_counts"]
    assert str(column.unit) == "ct"
    mask = missing[:353]
    assert mask.any() and not mask.all()
    np.testing.assert_array_equal(np.ma.getmaskarray(column), mask)
    np.testing.assert_array_equal(column[~mask], low.counts[:353][~mask])


@pytest.mark.parametrize("fmt", ["ecsv", "hdf5"])
def test_split_m82_export(tmp_path, grant_session, fmt):
    grant_session.submit(_export_measurements, tmp_path, fmt).result()


def _band_control():
    _, _, _, low, high = observation("split")
    # Same detector and extraction, so the area ratio is unity. The high PI
    # band exercises the control input, not a physical background estimate.
    low.bg_counts = high.counts.copy()
    low.bg_ratio = np.full_like(low.counts, 1.0)
    return low, high


def _subtract(control):
    state = StateManager()
    state.add_lightcurve_data("m82", control)
    request = CurveTransformRequest(
        name="m82",
        expected_result_id=state.get_lightcurve_identity("m82"),
        method="subtract_background",
        output_name="difference",
    )
    result = CurveTransformService(state).run(request)
    return result, state.get_lightcurve_data("difference")


@pytest.mark.parametrize("operation", ["subtract", "bexvar"])
@pytest.mark.parametrize("field", ["bg_counts", "bg_ratio"])
def test_masked_m82_control_is_not_a_measurement(operation, field):
    from astropy.utils.masked import Masked

    from services.bayesian_variance import _inputs

    low, high = _band_control()
    # Withhold the control band where it dominates the source band.
    mask = high.counts > low.counts
    assert mask.any() and not mask.all()
    setattr(low, field, Masked(getattr(low, field), mask=mask))
    if operation == "subtract":
        result, output = _subtract(low)
        assert not result["success"]
        assert field in result["message"] and "masked" in result["message"]
        assert output is None
    else:
        with pytest.raises(ValueError, match="masked " + field):
            _inputs(low)


def test_complete_m82_control_on_selected_intervals():
    from services.bayesian_variance import _inputs

    low, high = _band_control()
    low.gti = np.array([low[:353].gti[0], low[391:].gti[0]])
    excluded = (low.time >= low.gti[0, 1]) & (low.time < low.gti[1, 0])
    low.bg_counts = np.ma.array(low.bg_counts, mask=excluded)
    keep = ~excluded
    assert excluded.sum() == 38
    result, output = _subtract(low)
    assert result["success"], result["message"]
    np.testing.assert_array_equal(output.time, low.time[keep])
    np.testing.assert_array_equal(output.counts, low.counts[keep] - high.counts[keep])
    np.testing.assert_allclose(
        output.counts_err, np.sqrt(low.counts[keep] + high.counts[keep]), rtol=1e-14
    )
    inputs = _inputs(low)
    np.testing.assert_array_equal(inputs["retained"], np.flatnonzero(keep))
    assert inputs["rows"][:, 1] @ inputs["repeats"] == high.counts[keep].sum()


@pytest.mark.parametrize("case", ["whole", "masked", "scaled", "fractional", "area"])
def test_m82_rebin_control_inputs(case):
    from services.lightcurve_service import LightcurveService
    from services.project_service import decode, encode

    low, high = _band_control()
    low.gti = np.array([low[:353].gti[0], low[391:].gti[0]])
    if case == "scaled":
        from tests.test_curve_transforms import sampled_bands

        events, edges, live, source, control = sampled_bands(
            [0.5, 1, 0.75, 0.75, 1, 1, 1, 1], dt=0.125
        )
        low = events.filter_energy_range([0, 64], use_pi=True).to_lc(dt=0.125)[:8]
        np.testing.assert_array_equal(low.time, edges[:-1] + low.dt / 2)
        low.counts = source / live
        low.input_frac_exp = live
        low.bg_counts = control
        low.bg_ratio = np.ones_like(control)
    if case == "masked":
        low.bg_counts = np.ma.array(high.counts, mask=high.counts == high.counts.max())
    if case == "area":
        # Test the scale transition on the same recorded control band.
        low.bg_ratio = low.bg_ratio.astype(float)
        low.bg_ratio[1:] /= 4
    factor = 1.5 if case == "fractional" else 2
    state = StateManager()
    state.add_lightcurve_data("m82", low)
    response = LightcurveService(state).rebin_lightcurve("m82", factor, "coarse")
    assert response["success"], response["message"]
    output = state.get_lightcurve_data("coarse")
    assert output.bg_counts is not None and output.bg_ratio is not None
    if case == "fractional":
        assert np.ma.getmaskarray(output.bg_counts).all()
        assert any("background" in warning for warning in response["warnings"])
        return
    rows = np.searchsorted(low.time, output.time - output.dt / 2)[:, None] + [0, 1]
    expected = low.bg_counts[rows].sum(axis=1)
    omitted = np.ma.getmaskarray(low.bg_counts)[rows].any(axis=1)
    if case == "masked":
        assert omitted.any() and not omitted.all()
    for product in (output, decode(encode(output))):
        np.testing.assert_array_equal(np.ma.getmaskarray(product.bg_counts), omitted)
        np.testing.assert_array_equal(product.bg_counts[~omitted], expected[~omitted])
        invalid = np.ma.getmaskarray(product.bg_ratio)
        if case in ("area", "scaled"):
            np.testing.assert_array_equal(np.flatnonzero(invalid), [0])
        else:
            assert not invalid.any()
        np.testing.assert_array_equal(
            product.bg_ratio[~invalid], low.bg_ratio[rows[~invalid, 0]]
        )
    result, net = _subtract(output)
    if case == "whole":
        assert result["success"], result["message"]
        np.testing.assert_array_equal(net.counts, output.counts - expected)
        np.testing.assert_allclose(net.counts_err, np.sqrt(output.counts + expected))
    else:
        assert not result["success"] and net is None
