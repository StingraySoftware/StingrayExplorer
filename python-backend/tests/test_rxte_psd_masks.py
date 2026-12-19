"""Withhold actual RXTE Fourier bins before and during PSD fitting."""

from astropy.utils.masked import Masked
import numpy as np
import pytest

from services.modeling_service import ModelingService, compute_psd_fit
from services.spectrum_service import SpectrumService
from tests.test_modeling_service import body, state as state  # noqa: F401


def omit(values):
    # This is an actual measured Fourier bin inside the requested fit range.
    return Masked(values, mask=np.arange(len(values)) == 2)


@pytest.mark.parametrize("field", ["freq", "power"])
@pytest.mark.parametrize("grouped", [False, True])
def test_withheld_bin_is_never_an_eligible_fit_source(state, grouped, field):
    model = ModelingService(state)
    request = body(state)
    if grouped:
        out = SpectrumService(state).rebin_spectrum(
            "parent", 2., output_name="group",
            expected_result_id=request["expected_result_id"],
        )
        assert out["success"], out["message"]
        request.update(name="group", grouped_parent_id=request["expected_result_id"],
                       expected_result_id=out["data"]["result_id"])
    spectrum = state.get_spectrum_data(request["name"])
    values = getattr(spectrum, field).copy()
    setattr(spectrum, field, omit(values))
    entry = next(r for r in model.list_spectra()["data"] if r["name"] == request["name"])
    result = model.fit(request)
    assert not result["success"], f"Used a withheld {field} bin"
    assert not entry["eligible"] and "grouped_parent_id" not in entry
    assert "mask" in entry["reason"].lower() and "mask" in result["message"].lower()
    assert state.get_analysis_result("fit") is None
    np.testing.assert_array_equal(np.asarray(getattr(spectrum, field)), values)
    assert np.ma.getmaskarray(getattr(spectrum, field))[2]


@pytest.mark.parametrize("stage", ["payload", "outcome", "parent"])
def test_worker_cannot_reintroduce_masked_rxte_power(state, stage):
    service = ModelingService(state)
    payload = service._prepare(body(state))
    if stage == "payload":
        payload["power"] = omit(payload["power"])
        with pytest.raises(ValueError, match="mask"):
            compute_psd_fit(payload)
    else:
        outcome = compute_psd_fit(payload)
        assert outcome["success"]
        if stage == "parent":
            source = state.get_spectrum_data("parent")
            source.power = omit(source.power)
        else:
            record = outcome["record"]
            record["power"] = omit(record["power"])
        with pytest.raises(ValueError):
            service._publish(payload, outcome)
    assert state.get_analysis_result("fit") is None
