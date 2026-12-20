"""One representable timestamp step at a measured RXTE/PCA photon."""

import numpy as np
import pytest
from stingray import AveragedPowerspectrum, Crossspectrum, Powerspectrum

from services.curve_pairs import CurvePairRequest, CurvePairService
from services.curve_transforms import CurveTransformRequest, CurveTransformService
from services.spectrum_service import SpectrumService
from tests.mission_rxte import reference_events


@pytest.mark.parametrize("kind", ["power", "average", "trim", "pair"])
def test_cut_just_after_a_photon_excludes_the_whole_partial_bin(state_manager, kind):
    events = reference_events()
    t = events.time[1000]
    step = np.spacing(float(t))
    dt = 1 / 8
    events.gti = np.array([[t, t + 8]])
    curve = events.to_lc(dt=dt)
    counts = np.diff(np.searchsorted(events.time, t + np.arange(65) * dt))
    assert counts[0] > 0
    np.testing.assert_array_equal(curve.counts, counts)
    state_manager.add_lightcurve_data("m82", curve)
    identity = state_manager.get_lightcurve_identity("m82")
    if kind == "trim":
        response = CurveTransformService(state_manager).run(
            CurveTransformRequest(
                method="trim",
                name="m82",
                expected_result_id=identity,
                start=t + step,
                stop=t + 8,
                output_name="cut",
            )
        )
        assert response["success"], response["message"]
        selected = state_manager.get_lightcurve_data("cut")
        np.testing.assert_array_equal(selected.counts, counts[1:])
    else:
        curve.gti = np.array([[t + step, t + 8]])
        if kind == "pair":
            hard = events.filter_energy_range([64, 256], use_pi=True)
            hard.gti = events.gti.copy()
            state_manager.add_lightcurve_data("hard", hard.to_lc(dt=dt))
            response = CurvePairService(state_manager).run(
                CurvePairRequest(
                    operation="cross_spectrum",
                    lightcurve_names=["m82", "hard"],
                    expected_lightcurve_ids=[
                        identity,
                        state_manager.get_lightcurve_identity("hard"),
                    ],
                    output_name="cut",
                )
            )
        else:
            service = SpectrumService(state_manager)
            options = dict(lightcurve_name="m82", norm="leahy", output_name="cut")
            if kind == "power":
                response = service.create_power_spectrum(**options)
            else:
                response = service.create_averaged_power_spectrum(
                    **options, segment_size=2
                )
        assert response["success"], response["message"]
        selected = state_manager.get_spectrum_data("cut")
    np.testing.assert_array_equal(selected.gti, [[t + dt, t + 8]])
    if kind == "pair":
        a, b = [ev.to_lc(dt=dt)[1:] for ev in (events, hard)]
        direct = Crossspectrum.from_lightcurve(a, b, norm="leahy", gti=a.gti)
        for field in ("power", "power_err", "freq"):
            np.testing.assert_array_equal(
                getattr(selected, field), getattr(direct, field)
            )
        assert np.asarray(selected.dt).dtype == np.asarray(direct.dt).dtype
        native_frequency = np.arange(1, 32, dtype=np.asarray(a.dt).dtype) * (1.0 / (63 * a.dt))
        np.testing.assert_array_equal(selected.freq, native_frequency)
        np.testing.assert_array_equal(response["data"]["freq"], np.asarray(native_frequency, dtype=float))
        np.testing.assert_array_equal(
            np.asarray(response["data"]["parameters"]["analysis_gti"], dtype=np.longdouble), direct.gti
        )
        other = np.diff(np.searchsorted(hard.time, t + np.arange(1, 65) * dt))
        x, y = [np.fft.rfft(v)[1:] for v in (counts[1:], other)]
        expected = 2 * x.conj() * y / np.sqrt(counts[1:].sum() * other.sum())
        np.testing.assert_allclose(selected.power, expected, rtol=1e-12, atol=1e-12)
    if kind in ("power", "average"):
        base = events.to_lc(dt=dt)[1:]
        direct = (
            Powerspectrum(base, norm="leahy")
            if kind == "power"
            else AveragedPowerspectrum.from_lightcurve(
                base, 2, norm="leahy", silent=True
            )
        )
        for field in ("power", "power_err", "freq"):
            np.testing.assert_array_equal(
                getattr(selected, field), getattr(direct, field)
            )
        blocks = counts[1:][None, :] if kind == "power" else counts[1:49].reshape(3, 16)
        n = blocks.shape[1]
        amplitudes = np.fft.fft(blocks, axis=1)[:, 1 : (n + 1) // 2]
        independent = (
            2 * (abs(amplitudes) ** 2).mean(axis=0) / blocks.sum(axis=1).mean()
        )
        np.testing.assert_allclose(selected.power, independent, rtol=1e-12, atol=1e-12)
    np.testing.assert_array_equal(curve.counts, counts)


@pytest.mark.parametrize("offset", [-1, 0, 1])
def test_join_keeps_resolved_edges(state_manager, offset):
    events = reference_events()
    t = events.time[1000]
    end = t + offset * np.spacing(float(t))
    for name, start, stop in (("first", end - 1, end), ("second", t, t + 1)):
        events.gti = np.array([[start, stop]])
        state_manager.add_lightcurve_data(name, events.to_lc(dt=1 / 16))
    response = CurveTransformService(state_manager).run(
        CurveTransformRequest(
            name="first",
            second_name="second",
            expected_result_id=state_manager.get_lightcurve_identity("first"),
            second_result_id=state_manager.get_lightcurve_identity("second"),
            method="join",
            output_name="both",
        )
    )
    if offset > 0:
        assert not response["success"] and "overlapping" in response["message"]
        assert not state_manager.has_lightcurve_data("both")
        return
    assert response["success"], response["message"]
    both = state_manager.get_lightcurve_data("both")
    assert both.counts.sum() == 68
    np.testing.assert_array_equal(
        both.gti, [[end - 1, end], [t, t + 1]] if offset else [[t - 1, t + 1]]
    )
