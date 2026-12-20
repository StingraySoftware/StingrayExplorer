"""Reproduce the NASA NICER observation's channel and measured timing products."""

import json
from pathlib import Path

import numpy as np
from astropy.io import fits
import stingray
from stingray import AveragedPowerspectrum, EventList
from stingray.mission_support import get_rough_conversion_function

from services.data_service import DataService
from services.mission_io_service import MissionIOService
from services.spectrum_service import SpectrumService
from services.state_manager import StateManager
from tests.mission_nicer import OBSERVATION, checked_observation, reference_events
from tests.mission_session import grant, grant_session as grant_session


def test_nicer_conversion_reference_uses_actual_channels_and_ignores_epoch():
    raw = reference_events()
    capture = json.loads(
        (Path(__file__).parents[2] / "src/test/nicerMissionIO.json").read_bytes()
    )
    with fits.open(OBSERVATION) as hdus:
        header = hdus["EVENTS"].header
        epoch = header["MJDREFI"] + header["MJDREFF"] + (
            header["TSTART"] + header["TIMEZERO"] + 0.5 * header["TIMEDEL"]
        ) / 86400
    assert capture["count"] == len(raw.time)
    assert capture["epoch"] == epoch
    np.testing.assert_array_equal(capture["pi"], raw.pi[:3])
    expected = raw.pi[:3] / 100
    np.testing.assert_allclose(capture["energy"], expected, rtol=2e-15)
    np.testing.assert_array_equal(
        capture["energy"], get_rough_conversion_function("NICER")(raw.pi[:3]),
    )
    result = MissionIOService(StateManager()).convert_pi_to_energy(
        pi_values=raw.pi[:3].tolist(), mission_override="NICER", epoch_mjd=epoch,
    )
    assert result["success"], result["message"]
    data = result["data"]
    assert data["energy_unit"] == "keV"
    assert data["dependencies"]["epoch_mjd"]["used"] is False
    assert data["dependencies"]["epoch_mjd"]["requested_value"] == epoch
    np.testing.assert_array_equal([row["pi"] for row in data["rows"]], raw.pi[:3])
    np.testing.assert_array_equal([row["energy_kev"] for row in data["rows"]], capture["energy"])


def test_nicer_tutorial_measured_lightcurve_and_fourier_comparison(grant_session):
    grant_session.submit(_nicer_guide_window).result(timeout=60)


def test_nicer_actual_granted_interpretation_refuses_with_runtime_version(grant_session):
    grant_session.submit(_native_interpretation).result(timeout=60)


def _native_interpretation():
    checked_observation()
    result = MissionIOService(StateManager()).interpret_selected_fits(
        file_path=str(OBSERVATION), file_grant=grant(OBSERVATION, "read"),
    )
    assert not result["success"]
    assert f"Stingray {stingray.__version__} has no specialized event interpretation" in result["message"]
    assert "'NICER'" in result["message"]
    checked_observation()


def _nicer_guide_window():
    raw = reference_events()
    start, stop = 187470884, 187470948
    expected = raw.time[(raw.time >= start) & (raw.time < stop)]
    local = EventList(time=expected - start, gti=[[0, 64]], dt=raw.dt)
    dt, duration = 1 / 16, 16
    # The original NICER TIMEDEL is a parsed binary64 keyword. Multiplying
    # its exact native value by the requested integer tick count can retain
    # additional precision on wider hosts. Derive the actual grid once.
    ticks = round(dt / local.dt)
    assert ticks == 1_562_500
    native_dt = local.dt * ticks
    edges = np.arange(1025) * native_dt
    counts = np.diff(np.searchsorted(local.time, edges))
    blocks = counts.reshape(4, 256)
    np.testing.assert_array_equal(blocks.sum(axis=1), [238, 202, 261, 256])
    assert counts.sum() == len(local.time) == 957
    frequency = np.fft.rfftfreq(256, native_dt)[1:-1]
    powers = 2 * np.sum(np.abs(np.fft.rfft(blocks)[:, 1:-1])**2, axis=0) / counts.sum()
    direct = AveragedPowerspectrum.from_events(
        local, dt=dt, segment_size=duration, norm="leahy", silent=True,
    )
    assert direct.dt == native_dt
    np.testing.assert_array_equal(direct.freq, frequency)
    np.testing.assert_allclose(direct.power, powers, rtol=2e-13, atol=1e-13)
    np.testing.assert_allclose(direct.power_err, powers / 2, rtol=2e-13, atol=1e-13)
    state = StateManager()
    loaded = DataService(state).load_event_list_by_time_range(
        str(OBSERVATION), "nicer", start, stop, time_origin="absolute",
        file_grant=grant(OBSERVATION, "read"),
    )
    assert loaded["success"], loaded["message"]
    events = state.get_event_data("nicer")
    np.testing.assert_array_equal(events.time, expected)
    result = SpectrumService(state).create_averaged_power_spectrum(
        "nicer", dt=dt, segment_size=duration, norm="leahy", output_name="guide",
        expected_dataset_id=state.get_event_identity("nicer"),
    )
    assert result["success"], result["message"]
    spectrum = state.get_spectrum_data("guide")
    assert spectrum.dt == native_dt
    np.testing.assert_array_equal(spectrum.freq, frequency)
    np.testing.assert_allclose(spectrum.power, powers, rtol=2e-13, atol=1e-13)
    np.testing.assert_allclose(spectrum.power_err, powers / 2, rtol=2e-13, atol=1e-13)
    assert spectrum.m == 4 and len(spectrum.freq) == 127
