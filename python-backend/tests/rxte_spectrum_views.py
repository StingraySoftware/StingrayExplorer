"""Record the fields used for peak handoff and signed cross-delay plots.

Run python -m tests.rxte_spectrum_views from python-backend. Pipe stdout to
a fresh JSON file. The projection preserves real frequencies and powers.
"""

from contextlib import redirect_stdout
import json
import sys

import numpy as np
from stingray import Powerspectrum

from models.event_selection import EventSelection
from services.lightcurve_service import LightcurveService
from services.spectrum_service import SpectrumService
from services.state_manager import StateManager
from tests.mission_rxte import SHA256, load_observation, reference_events


def checked(response):
    assert response["success"], response["message"]
    return response["data"]


def powers():
    state = StateManager()
    load_observation(state)
    source = state.get_event_identity("m82")
    service = SpectrumService(state)
    base = checked(
        service.create_power_spectrum(
            "m82", 2, output_name="power", expected_dataset_id=source
        )
    )
    selected = checked(
        service.create_power_spectrum(
            "m82",
            2,
            expected_dataset_id=source,
            selection=EventSelection(detector_ids=[2], pi_range=(0, 64)),
        )
    )
    checked(
        LightcurveService(state).create_lightcurve_from_event_list(
            "m82", 2, "curve", expected_dataset_id=source
        )
    )
    curve = checked(
        service.create_power_spectrum(
            lightcurve_name="curve",
            expected_lightcurve_id=state.get_lightcurve_identity("curve"),
        )
    )
    log = checked(
        service.rebin_spectrum(
            "power",
            0.15,
            log=True,
            output_name="log",
            expected_result_id=base["result_id"],
        )
    )
    converted = checked(
        service.renormalize_spectrum("log", "frac", "frac", log["result_id"])
    )
    ref = reference_events()
    full = Powerspectrum(ref.to_lc(dt=2), norm="leahy")
    mask = (ref.detector_id == 2) & (ref.pi < 64)
    assert 0 < mask.sum() < len(ref.time)
    filtered = Powerspectrum(ref.apply_mask(mask).to_lc(dt=2), norm="leahy")
    rebinned = full.rebin_log(0.15)
    for result, direct in (
        (base, full),
        (selected, filtered),
        (curve, full),
        (log, rebinned),
        (converted, rebinned.to_norm("frac")),
    ):
        # Compare the public projection to the direct native frequencies rounded once.
        np.testing.assert_array_equal(result["freq"], np.asarray(direct.freq, dtype=float))
        np.testing.assert_allclose(
            result["power"], direct.power, rtol=1e-12, atol=1e-15
        )
    for name, direct in (("power", full), ("log", rebinned), ("frac", rebinned.to_norm("frac"))):
        np.testing.assert_array_equal(state.get_spectrum_data(name).freq, direct.freq)
    return state, dict(
        base=base, selected=selected, curve=curve, log=log, converted=converted
    )


def capture():
    from tests.test_cross_delay import delay_for_export

    _, views = powers()
    fields = (
        "freq",
        "power",
        "n_freq",
        "df",
        "frequency_bin_width",
        "name",
        "result_id",
        "operation",
        "parameters",
        "inputs",
    )
    spectra = {
        label: {k: data[k] for k in fields if k in data}
        for label, data in views.items()
    }
    # Older normalized products identify logarithmic bins through ancestry.
    spectra["converted"]["provenance"] = views["converted"]["provenance"]
    _, _, response, identity = delay_for_export()
    delay = response["data"]
    assert abs(delay["delay"] + 21 / 256) < 1e-12
    # A contiguous sample of the actual display including both signs.
    traces = {
        k: delay[k][:16]
        for k in (
            "freq",
            "cross_real",
            "cross_imag",
            "model_real",
            "model_imag",
            "residual_real",
            "residual_imag",
        )
    }
    return dict(
        observation_sha256=SHA256, spectra=spectra, delay_id=identity, traces=traces
    )


if __name__ == "__main__":
    with redirect_stdout(sys.stderr):
        result = capture()
    print(json.dumps(result, allow_nan=False, indent=2))
