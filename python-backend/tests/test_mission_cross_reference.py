"""Measured NICER and NuSTAR FFT, lag and coherence on their original clocks."""

import numpy as np
from packaging.version import Version
import pytest
import stingray
from stingray import AveragedCrossspectrum, Crossspectrum

from models.event_selection import EventSelection
from services.data_service import DataService
from services.spectrum_service import SpectrumService
from services.state_manager import StateManager
from services.timing_service import TimingService
from services.utility_helpers import GrantedReadFile
from tests import mission_nicer, mission_nustar


def measured_cross_workflow(mission, archived_source=None):
    state = StateManager()
    if mission == "nicer":
        raw = mission_nicer.reference_events()
        source = mission_nicer.load_observation(state, mission)
        intervals = [(187470884, 187470948)]
        bands = [(20, 100), (100, 1500)]
        dt = 1/16
        segment_counts = [[177, 158, 189, 193], [61, 44, 72, 63]]
    else:
        raw = mission_nustar.reference_events("A")
        path = mission_nustar.observation_path("A")
        with path.open("rb") as stream:
            loaded = DataService(state).load_event_list(str(path), mission, _file_source=GrantedReadFile(path, stream, path.stat().st_size))
        assert loaded["success"], loaded
        source = state.get_event_data(mission)
        # Two complete 64 s windows wholly inside the first and seventh
        # measured GTIs. The full cleaned detector aperture is retained.
        intervals = [(133623621, 133623685), (133624255, 133624319)]
        bands = [(35, 135), (135, 1950)]
        dt = 1/4
        segment_counts = [[5, 10, 16, 11, 16, 11, 7, 6], [8, 11, 10, 9, 6, 6, 8, 9]]
    np.testing.assert_array_equal(source.time, raw.time)
    np.testing.assert_array_equal(source.pi, raw.pi)
    np.testing.assert_array_equal(source.gti, raw.gti)
    if archived_source is not None:
        # A project may have been saved on a platform with a different
        # native clock precision. Prove its measurements against the FITS
        # reference at the archived precision, then use that identical
        # source for both the application service and the direct calculation.
        for field in ("time", "pi", "energy", "detector_id", "gti", "dt", "mjdref"):
            archived = getattr(archived_source, field)
            expected = np.asarray(getattr(source, field), dtype=np.asarray(archived).dtype)
            np.testing.assert_array_equal(archived, expected)
        source = archived_source
        raw = archived_source
        state = StateManager()
        state.add_event_data(mission, source)
    for lower, upper in intervals:
        assert np.any((raw.gti[:, 0] <= lower) & (raw.gti[:, 1] >= upper))
    identity = state.get_event_identity(mission)
    spectrum_service = SpectrumService(state)
    timing_service = TimingService(state)
    verified = {"source": source}

    for averaged in (False, True):
        selected = intervals if averaged else intervals[:1]
        gti = np.array(selected, dtype=raw.gti.dtype)
        enclosing = np.zeros(len(raw.time), dtype=bool)
        for lower, upper in selected:
            enclosing |= (raw.time >= lower) & (raw.time < upper)
        photons = [raw.apply_mask(enclosing & (raw.pi >= low) & (raw.pi < high)) for low, high in bands]
        for stream in photons:
            stream.gti = gti.copy()
        selections = [EventSelection(pi_range=band, time_intervals=selected) for band in bands]
        inputs = dict(event_list_1_name=mission, event_list_2_name=mission, dt=dt,
                      selection_1=selections[0], selection_2=selections[1], expected_dataset_ids=(identity, identity))
        output = "avg" if averaged else "single"
        duration = 16 if averaged else 64
        if averaged:
            result = spectrum_service.create_averaged_cross_spectrum(**inputs, segment_size=duration, norm="leahy", output_name=output)
            direct = AveragedCrossspectrum.from_events(*photons, dt=dt, segment_size=duration, norm="leahy", gti=gti, silent=True)
        else:
            result = spectrum_service.create_cross_spectrum(**inputs, norm="leahy", output_name=output)
            direct = Crossspectrum.from_events(*photons, dt=dt, norm="leahy", gti=gti)
        assert result["success"], result
        data = result["data"]
        stored = state.get_spectrum_data(output)
        assert data["metadata"]["units"] == {"freq": "Hz", "power": "", "power_phase": "rad"}
        for item, band, expected_photons in zip(data["inputs"], bands, photons):
            assert item["dataset_id"] == identity and item["n_events"] == len(expected_photons.time)
            assert item["selection"]["pi_range"] == list(band)
            np.testing.assert_array_equal(np.asarray(item["gti"], dtype=np.longdouble), gti)
        for field in ("freq", "power", "power_err", "unnorm_power"):
            np.testing.assert_allclose(getattr(stored, field), getattr(direct, field), rtol=2e-13, atol=1e-12, equal_nan=True)
        assert stored.dt == direct.dt
        # Actual selected photons independently binned on native GTI edges.
        n = round(duration/stored.dt)
        edges = [start + np.arange(round((stop-start)/duration)*n + 1)*stored.dt for start, stop in selected]
        rows = [np.concatenate([np.diff(np.searchsorted(stream.time, edge)) for edge in edges]).reshape(-1, n) for stream in photons]
        valid = (rows[0].sum(axis=1) >= 2) & (rows[1].sum(axis=1) >= 2)
        x, y = [np.fft.rfft(row[valid], axis=1)[:, 1:-1] for row in rows]
        counts = [row[valid].sum(axis=1).mean() for row in rows]
        m = valid.sum()
        assert stored.m == m
        if averaged:
            np.testing.assert_array_equal([row.sum(axis=1) for row in rows], segment_counts)
            assert int(m) == len(segment_counts[0])
        else:
            np.testing.assert_array_equal([row.sum() for row in rows], np.sum(np.asarray(segment_counts)[:, :4], axis=1))
        power = 2*np.mean(x.conj()*y, axis=0)/np.sqrt(counts[0]*counts[1])
        frequency = np.fft.rfftfreq(n, stored.dt)[1:-1]
        # Stingray may round the requested bin to a multiple of the native
        # instrument tick using extended precision. Compare to the physical
        # grid at the precision of the requested double-precision bin, while
        # the comparison above also checks the direct Stingray frequencies.
        np.testing.assert_allclose(frequency, np.fft.rfftfreq(n, dt)[1:-1], rtol=np.finfo(float).eps, atol=0)
        np.testing.assert_array_equal(stored.freq, frequency)
        np.testing.assert_allclose(stored.power, power, rtol=2e-13, atol=1e-12)
        np.testing.assert_allclose(data["power"], abs(power), rtol=2e-13, atol=1e-12)
        lag = timing_service.calculate_time_lags(**inputs, segment_size=duration, spectrum_type="averaged" if averaged else "single", output_name=f"{output}_lag")
        assert lag["success"], lag
        measured = lag["data"]
        assert measured["provenance"]["input_source"]["dataset_ids"] == [identity, identity]
        assert measured["metadata"]["units"]["time_lags"] == "s"
        assert measured["metadata"]["units"]["phase_lags"] == "rad"
        np.testing.assert_array_equal(measured["freq"], np.asarray(frequency, dtype=float))
        np.testing.assert_allclose(measured["time_lags"], np.angle(power)/(2*np.pi*frequency), rtol=2e-13, atol=1e-12)
        verified[output] = {"spectrum": stored, "view": data, "lag": measured}
        if averaged:
            phase, phase_error = direct.phase_lag()
            direct_lag, lag_error = direct.time_lag()
            np.testing.assert_allclose(measured["time_lags"], direct_lag, rtol=2e-13, atol=1e-12)
            np.testing.assert_allclose(measured["phase_lags"], phase, rtol=2e-13, atol=1e-12)
            if Version(stingray.__version__) >= Version("2.3"):
                # JSON null represents an upstream undefined error.
                for field, expected_error in (("time_lags_err", lag_error), ("phase_lags_err", phase_error)):
                    np.testing.assert_array_equal([value is None for value in measured[field]], ~np.isfinite(expected_error))
                    finite = np.isfinite(expected_error)
                    np.testing.assert_allclose(np.asarray(measured[field], float)[finite], expected_error[finite], rtol=2e-13, atol=1e-12)
            coherence = timing_service.calculate_coherence(**inputs, segment_size=duration, output_name="coherence")
            assert coherence["success"], coherence
            measured = coherence["data"]
            verified["coherence"] = measured
            assert measured["provenance"]["input_source"]["dataset_ids"] == [identity, identity]
            assert measured["metadata"]["units"]["coherence"] == "1"
            px, py = [2*np.mean(abs(z)**2, axis=0)/count for z, count in zip((x,y), counts)]
            independent = np.maximum(abs(power)**2 - (2*px + 2*py - 4)/m, 0)/(px*py)
            # Bendat–Piersol lag errors and VN97 raw-coherence uncertainty,
            # with the measured m-average noise correction and error floor.
            independent_phase_error = np.full_like(independent, np.nan)
            finite = (independent > 0) & (independent <= 1)
            independent_phase_error[finite] = np.sqrt((1 - independent[finite]) / (2 * independent[finite] * m))
            independent_coh_error = np.maximum(1/m, np.sqrt(2*independent/m)*(1-independent))
            for field, expected_error in (("phase_lags_err", independent_phase_error), ("time_lags_err", independent_phase_error/(2*np.pi*frequency))):
                np.testing.assert_array_equal([value is None for value in lag["data"][field]], ~finite)
                np.testing.assert_allclose(np.asarray(lag["data"][field], float)[finite], expected_error[finite], rtol=2e-13, atol=1e-12)
            np.testing.assert_array_equal(measured["freq"], np.asarray(frequency, dtype=float))
            np.testing.assert_allclose(measured["coherence"], independent, rtol=2e-13, atol=1e-12)
            np.testing.assert_allclose(measured["coherence_err"], independent_coh_error, rtol=2e-13, atol=1e-12)
            if Version(stingray.__version__) >= Version("2.3"):
                raw_coherence, error = direct.raw_coherence()
                np.testing.assert_allclose(measured["coherence"], raw_coherence, rtol=2e-13, atol=1e-12)
                np.testing.assert_allclose(np.asarray(measured["coherence_err"], float), error, rtol=2e-13, atol=1e-12, equal_nan=True)
            if Version(stingray.__version__) >= Version("2.3.1"):
                intrinsic, intrinsic_error = direct.intrinsic_coherence(adjust_bias=False)
                for field, expected_values in (("intrinsic_coherence", intrinsic), ("intrinsic_coherence_err", intrinsic_error)):
                    finite = np.isfinite(expected_values)
                    np.testing.assert_array_equal([value is None for value in measured[field]], ~finite)
                    np.testing.assert_allclose(np.asarray(measured[field], float)[finite], expected_values[finite], rtol=2e-13, atol=1e-12)
        else:
            assert measured["time_lags_err"] is None and measured["phase_lags_err"] is None
        for field in ("time", "pi", "gti"):
            np.testing.assert_array_equal(getattr(state.get_event_data(mission), field), getattr(raw, field))
    return verified


@pytest.mark.parametrize("mission", ["nicer", "nustar"])
def test_measured_cross_spectrum_lag_and_coherence(mission):
    measured_cross_workflow(mission)
