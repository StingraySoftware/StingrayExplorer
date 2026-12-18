"""Independent references for corrections of stored light curves."""

import numpy as np
import pytest
from stingray import Lightcurve

from services.curve_transforms import CurveTransformRequest, CurveTransformService
from services.state_manager import StateManager
from tests.test_curve_transforms import apply, install
from tests.test_lightcurve_files import _read, nicer_like


def test_raw_gaussian_exposure_and_idempotent_selection():
    state = StateManager()
    args = install(state)
    initial = state.get_lightcurve_data("base")
    original = initial.counts.copy()
    (product,) = apply(state, args, "exposure", "scaled", min_exposure=0.75)
    curve = state.get_lightcurve_data("scaled")
    pick = [2, 3, 4, 8, 9, 10, 11]
    fractions = initial.frac_exp[pick]
    np.testing.assert_array_equal(curve.gti, [[1, 2.5], [4, 6]])
    np.testing.assert_allclose(curve.counts, original[pick] / fractions)
    np.testing.assert_allclose(curve.counts_err, (np.array(pick) + 0.25) / fractions)
    np.testing.assert_array_equal(curve.input_frac_exp, fractions)
    np.testing.assert_array_equal(initial.counts, original)
    assert curve.frac_exp is None
    assert curve.err_dist == "gauss"
    apply(
        state,
        dict(name="scaled", expected_result_id=product["result_id"]),
        "exposure",
        "next",
        min_exposure=0.75,
    )
    second = state.get_lightcurve_data("next")
    np.testing.assert_array_equal(second.counts, curve.counts)
    np.testing.assert_allclose(second.counts_err, curve.counts_err)


def test_zero_exposure_gap_and_poisson_errors():
    state = StateManager()
    curve = Lightcurve(
        [0.5, 1.5, 2.5, 3.5],
        [16, 7, 9, 25],
        dt=1,
        frac_exp=[0.5, 0, 0.25, 1],
        gti=[[0, 4]],
    )
    state.add_lightcurve_data("raw", curve)
    args = dict(name="raw", expected_result_id=state.get_lightcurve_identity("raw"))
    apply(state, args, "exposure", "scaled", min_exposure=0)
    output = state.get_lightcurve_data("scaled")
    np.testing.assert_array_equal(output.gti, [[0, 1], [2, 4]])
    np.testing.assert_array_equal(output.counts, [32, 36, 25])
    np.testing.assert_array_equal(output.counts_err, [8, 12, 5])
    assert output.err_dist == "gauss"


def test_retain_fits_scaling_and_exclude_failed_bins(tmp_path):
    from astropy.io import fits

    path = nicer_like(tmp_path / "input.lc")
    with fits.open(path, mode="update") as tables:
        tables["RATE"].data["FRACEXP"][0] = 0.9375
    curve, _, _ = _read(path)
    state = StateManager()
    state.add_lightcurve_data("fits", curve)
    args = dict(name="fits", expected_result_id=state.get_lightcurve_identity("fits"))
    apply(state, args, "exposure", "good", min_exposure=0.9)
    result = state.get_lightcurve_data("good")
    assert len(result.time) == 99
    assert result.counts[0] == pytest.approx(20 / 0.9375)
    assert result.counts_err[0] == pytest.approx(4 / 0.9375)
    np.testing.assert_array_equal(
        result.gti, [[299999999, 300000009], [300000010, 300000099]]
    )
    assert np.all(result.exposure_accepted)


@pytest.mark.parametrize("bad", [None, np.nan, -1, 1.01, 0])
def test_bad_exposure_no_publication(bad):
    state = StateManager()
    args = install(state)
    curve = state.get_lightcurve_data("base")
    curve.frac_exp = None if bad is None else np.full(len(curve.time), bad)
    result = CurveTransformService(state).run(
        CurveTransformRequest(
            **args,
            method="exposure",
            output_name="out",
            min_exposure=0.5,
        )
    )
    assert not result["success"]
    assert state.list_lightcurve_names() == ["base"]
