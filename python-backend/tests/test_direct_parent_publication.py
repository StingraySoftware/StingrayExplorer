"""Interleave real source deletion between numerical work and publication."""

import sys

import pytest

from services.lightcurve_service import LightcurveService
from services.spectrum_products import attach_spectrum_identity
from services.spectrum_service import SpectrumService


@pytest.mark.parametrize(
    "operation",
    [
        "rebin_lightcurve",
        "power_events",
        "average_events",
        "power_curve",
        "average_curve",
        "dynamical",
        "rebin_spectrum",
        "renormalize_spectrum",
        "subtract_white_noise",
    ],
)
def test_direct_product_rechecks_pinned_parent(loaded_state, operation):
    state = loaded_state
    spectra = SpectrumService(state)
    curves = LightcurveService(state)
    curve = curves.create_lightcurve_from_event_list("ev1", 0.125, "base")
    assert curve["success"], curve
    curve_id = curve["data"]["result_id"]
    parent = spectra.create_power_spectrum("ev1", 0.125, output_name="parent")
    assert parent["success"], parent
    options = dict(output_name="child")
    if operation == "rebin_lightcurve" or operation.endswith("_curve"):

        def delete():
            return state.remove_lightcurve_data("base")
    elif operation.endswith("_events") or operation == "dynamical":

        def delete():
            return state.remove_event_data("ev1")
    else:

        def delete():
            return state.remove_spectrum_data("parent")

    if operation == "rebin_lightcurve":
        method = curves.rebin_lightcurve
        options.update(name="base", rebin_factor=2, expected_result_id=curve_id)
    elif operation in (
        "rebin_spectrum",
        "renormalize_spectrum",
        "subtract_white_noise",
    ):
        method = getattr(spectra, operation)
        options.update(name="parent", expected_result_id=parent["data"]["result_id"])
        if operation == "rebin_spectrum":
            options["rebin_factor"] = 2
        if operation == "renormalize_spectrum":
            options["norm"] = "frac"
    else:
        if operation.endswith("_curve"):
            options.update(lightcurve_name="base", expected_lightcurve_id=curve_id)
        else:
            options.update(
                event_list_name="ev1",
                expected_dataset_id=state.get_event_identity("ev1"),
                dt=0.125,
            )
        method = spectra.create_power_spectrum
        if operation.startswith("average") or operation == "dynamical":
            options["segment_size"] = 4
            method = (
                spectra.create_dynamical_power_spectrum
                if operation == "dynamical"
                else spectra.create_averaged_power_spectrum
            )

    removed = []

    def on_identity(frame, event, result):
        if event == "return" and frame.f_code is attach_spectrum_identity.__code__:
            removed.append(delete())

    previous = sys.getprofile()
    sys.setprofile(on_identity)
    try:
        response = method(**options)
    finally:
        sys.setprofile(previous)
    assert removed == [True]
    assert not response["success"] and "deleted" in response["message"]
    assert not state.has_lightcurve_data("child")
    assert not state.has_spectrum_data("child")
