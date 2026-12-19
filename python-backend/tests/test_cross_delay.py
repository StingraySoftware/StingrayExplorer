"""Cross-channel sign, phase wrapping, amplitude and failure cases."""

from io import StringIO

import numpy as np
import pytest
from astropy.table import Table

from models.event_selection import EventSelection
from services.cross_delay import DelayRequest, DelayService, calculate
from services.curve_pairs import CurvePairRequest, CurvePairService
from services.ecsv_header import EcsvTextWriter
from services.io_utility_service import _export_table_for_object
from services.state_manager import StateManager
from services.spectrum_service import SpectrumService
from tests.mission_rxte import load_observation, reference_events


def single_spectrum(shift):
    state = StateManager()
    # Two real 2-second extractions with different local time origins.
    # Both cuts include exactly the same photons: the 21 edge bins on
    # either side are measured quiet intervals. No counts are synthesized,
    # rolled, interpolated or padded.
    full = reference_events().to_lc(dt=1 / 256)
    assert not full.counts[70:91].any() and not full.counts[582:603].any()
    assert full.counts[91:582].sum() > 0
    for name, start in (("x", 70 + max(-shift, 0)), ("y", 70 + max(shift, 0))):
        selected = full[start : start + 512]
        relative = selected.shift(-selected.gti[0, 0])
        state.add_lightcurve_data(name, relative)
    pair = CurvePairService(state).run(
        CurvePairRequest(
            lightcurve_names=["x", "y"],
            expected_lightcurve_ids=[
                state.get_lightcurve_identity(name) for name in ("x", "y")
            ],
            operation="cross_spectrum",
            output_name="pair",
        )
    )
    assert pair["success"], pair
    return state, pair


@pytest.mark.parametrize("shift", [21, -21, 0])
def test_delay_recovers_wrapped_phases_from_two_real_curves(shift):
    state, pair = single_spectrum(shift)
    request = DelayRequest(
        name="pair",
        expected_result_id=pair["data"]["result_id"],
        minimum_frequency=0.1,
        maximum_frequency=128.0,
        maximum_delay=0.7,
        output_name="delay",
    )
    response = DelayService(state).run(request)
    assert response["success"], response
    data = response["data"]
    assert data["delay"] == pytest.approx(shift / 256, abs=1e-12)
    z = np.asarray(data["cross_real"]) + 1j * np.asarray(data["cross_imag"])
    assert data["amplitude"] == pytest.approx(np.mean(np.abs(z)), rel=1e-12)
    expected = data["amplitude"] * np.exp(
        2j * np.pi * np.array(data["freq"]) * shift / 256
    )
    np.testing.assert_allclose(data["residual_real"], (z - expected).real, atol=1.0e-11)
    np.testing.assert_allclose(data["residual_imag"], (z - expected).imag, atol=1.0e-11)
    state.remove_spectrum_data("pair")
    assert not DelayService(state).run(
        request.model_copy(update={"output_name": "late"})
    )["success"]


def test_quiet_interval_has_no_identifiable_delay():
    events = reference_events()
    full = events.to_lc(dt=1 / 256)
    quiet = full.counts[70:91]
    active_start = 91 + int(np.flatnonzero(full.counts[91:582])[0])
    active = full.counts[active_start : active_start + len(quiet)]
    assert not quiet.any() and active.sum() > 0
    power = np.fft.rfft(quiet).conj() * np.fft.rfft(active)
    with pytest.raises(ValueError, match="nonzero cross power"):
        calculate(
            dict(
                freq=np.fft.rfftfreq(len(quiet), 1 / 256)[1:],
                power=power[1:],
                request=dict(
                    name="M82",
                    expected_result_id="quiet interval",
                    minimum_frequency=0.0,
                    maximum_frequency=128.0,
                    maximum_delay=0.01,
                ),
                parent={},
                norm="none",
            )
        )


@pytest.mark.parametrize(
    "limit,reason",
    [
        (0.5, "positive-amplitude"),
        (12.0, "half the Fourier"),
        (300.0, "Reduce the maximum"),
    ],
)
def test_unidentified_and_aliased_delays_are_refused(limit, reason):
    state = StateManager()
    load_observation(state)
    source = state.get_event_identity("m82")
    result = SpectrumService(state).create_averaged_cross_spectrum(
        "m82",
        "m82",
        0.125,
        8.0,
        selection_1=EventSelection(pi_range=(0, 64)),
        selection_2=EventSelection(pi_range=(64, 256)),
        expected_dataset_ids=(source, source),
        output_name="pair",
    )
    assert result["success"], result
    response = DelayService(state).run(
        DelayRequest(
            name="pair",
            expected_result_id=result["data"]["result_id"],
            minimum_frequency=0,
            maximum_frequency=4.0,
            maximum_delay=limit,
            output_name="invalid",
        )
    )
    assert not response["success"] and reason in response["message"], response
    assert state.get_analysis_result("invalid") is None


def delay_for_export():
    state, pair = single_spectrum(-21)
    parent = pair["data"]["result_id"]
    response = DelayService(state).run(
        DelayRequest(
            name="pair",
            expected_result_id=parent,
            minimum_frequency=8,
            maximum_frequency=56,
            maximum_delay=0.6,
            output_name="delay",
        )
    )
    assert response["success"], response
    identity = response["stored_result"]["result_id"]
    return state, parent, response, identity


def check_delay_table(table, parent, response, identity):
    assert table.meta["provenance"]["result_id"] == identity
    assert table.meta["provenance"]["input_source"]["result_id"] == parent
    np.testing.assert_array_equal(table["freq"], np.arange(16, 113) / 2)
    for part in ("real", "imag"):
        for prefix in ("cross", "model", "residual"):
            key = prefix + "_" + part
            np.testing.assert_array_equal(table[key], response["data"][key])
        np.testing.assert_allclose(
            table["model_" + part] + table["residual_" + part],
            table["cross_" + part],
            atol=1e-12,
        )


def test_single_fit_ecsv_round_trip():
    state, parent, response, identity = delay_for_export()
    table = _export_table_for_object(
        state.get_analysis_result("delay"), "analysis_result"
    )
    stream = StringIO()
    table.write(EcsvTextWriter(stream), format="ascii.ecsv")
    restored = Table.read(stream.getvalue(), format="ascii.ecsv")
    check_delay_table(restored, parent, response, identity)
