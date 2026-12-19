"""Preserve omitted M82 measurements when selecting bins for analysis."""

from astropy.utils.masked import Masked
import numpy as np
import pytest

from services.curve_likelihood import CurveLikelihood, LikelihoodRequest
from services.curve_segments import SegmentRequest, SegmentService
from services.curve_transforms import CurveTransformRequest, CurveTransformService
from services.gti_periodogram import GtiPeriodogramRequest, GtiPeriodogramService
from services.lightcurve_service import LightcurveService
from services.lomb_scargle import LombScargleService
from services.multitaper import MultitaperRequest, MultitaperService
from services.spectrum_service import SpectrumService
from services.state_manager import StateManager
from tests.mission_rxte import reference_events


def selection(mask_type):
    curve = reference_events().to_lc(dt=0.125)
    counts = curve.counts.copy()
    # Withhold the brightest measured bin. Its backing count must never
    # reappear through plain-array conversion or a hidden gap fill.
    missing = counts == counts.max()
    assert np.flatnonzero(missing).tolist() == [9]
    curve.counts = mask_type(counts, mask=missing)
    state = StateManager()
    state.add_lightcurve_data("m82", curve)
    args = dict(
        name="m82",
        expected_result_id=state.get_lightcurve_identity("m82"),
        output_name="selected",
    )
    return state, args, counts


def calculate(state, args, method):
    if method == "multitaper":
        return MultitaperService(state).run(MultitaperRequest(**args, rebin_factor=7))
    if method == "window":
        return GtiPeriodogramService(state).run(GtiPeriodogramRequest(**args))
    if method == "segments":
        return SegmentService(state).run(SegmentRequest(**args, segment_size=8.0))
    if method == "lomb":
        return LombScargleService(state).calculate(
            args["name"],
            0.125,
            3.0,
            24,
            expected_lightcurve_id=args["expected_result_id"],
            output_name=args["output_name"],
        )
    if method == "poisson":
        return CurveLikelihood(state).run(LikelihoodRequest(**args, method="poisson"))
    if method == "power":
        return SpectrumService(state).create_power_spectrum(
            lightcurve_name=args["name"],
            dt=0.125,
            norm="leahy",
            output_name=args["output_name"],
        )
    if method == "rebin":
        return LightcurveService(state).rebin_lightcurve(**args, rebin_factor=4)
    raise AssertionError(method)


@pytest.mark.parametrize(
    "method,mask_type",
    [
        ("multitaper", np.ma.array),
        ("window", Masked),
        ("segments", np.ma.array),
        ("lomb", Masked),
        ("poisson", Masked),
        ("power", Masked),
        ("rebin", np.ma.array),
    ],
)
def test_masked_m82_count_is_never_an_observation(method, mask_type):
    state, args, counts = selection(mask_type)
    result = calculate(state, args, method)
    assert not result["success"], method
    assert "mask" in result["message"].lower()
    assert not state.list_analysis_result_names()
    assert not state.list_spectrum_names()
    assert not state.has_lightcurve_data("selected")
    curve = state.get_lightcurve_data("m82")
    np.testing.assert_array_equal(
        np.ma.getmaskarray(curve.counts), counts == counts.max()
    )
    np.testing.assert_array_equal(np.asarray(curve.counts), counts)


def test_rxte_trim_away_from_missing_samples():
    state, args, counts = selection(np.ma.array)
    curve = state.get_lightcurve_data("m82")
    start = float(curve.gti[0, 0])
    request = CurveTransformRequest(
        **args, method="trim", start=start + 2, stop=start + 10
    )
    result = CurveTransformService(state).run(request)
    assert result["success"], result["message"]
    selected = state.get_lightcurve_data("selected")
    np.testing.assert_array_equal(selected.counts, counts[16:80])
    np.testing.assert_array_equal(selected.time, curve.time[16:80])
    assert np.ma.count_masked(curve.counts) == 1
