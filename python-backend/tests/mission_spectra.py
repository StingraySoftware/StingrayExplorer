"""RXTE PCA M82 spectra for file and numerical interoperability checks."""

import numpy as np
from stingray import (
    AveragedCrossspectrum,
    AveragedPowerspectrum,
    Crossspectrum,
    Powerspectrum,
)

from models.event_selection import EventSelection
from services.spectrum_service import SpectrumService
from services.state_manager import StateManager
from tests.mission_rxte import load_observation, reference_events
from tests.mission_session import grant


def spectra(*names):
    """Use one measured observation and disjoint PI bands for complex products."""
    state = StateManager()
    load_observation(state, "ev1")
    service = SpectrumService(state)
    for name in names or ("power", "average_power", "cross", "average_cross"):
        options = dict(dt=1 / 16, norm="leahy", output_name=name)
        if "average" in name:
            options["segment_size"] = 8
        if "cross" in name:
            method = (
                service.create_averaged_cross_spectrum
                if "average" in name
                else service.create_cross_spectrum
            )
            created = method(
                "ev1",
                "ev1",
                selection_1=EventSelection(pi_range=(0, 64)),
                selection_2=EventSelection(pi_range=(64, 256)),
                **options,
            )
        else:
            method = (
                service.create_averaged_power_spectrum
                if "average" in name
                else service.create_power_spectrum
            )
            created = method("ev1", **options)
        assert created["success"], created
    return state


def check_spectrum(state, name):
    """Compare native bins to Stingray and explicitly accumulated Fourier products."""
    ev = reference_events()
    origin = ev.gti[0, 0]
    averaged = "average" in name
    cross = "cross" in name
    n, m = (128, 12) if averaged else (1584, 1)
    edges = origin + np.arange(n * m + 1) / 16
    curves, transforms, totals = [], [], []
    for low, high in [(0, 64), (64, 256)] if cross else [(0, 256)]:
        band = ev.apply_mask((ev.pi >= low) & (ev.pi < high), inplace=False)
        counts = np.diff(np.searchsorted(band.time, edges))
        lc = band.to_lc(dt=1 / 16)
        np.testing.assert_array_equal(lc.counts[: n * m], counts)
        curves.append(lc)
        transforms.append(np.fft.rfft(counts.reshape(m, n))[:, 1:-1])
        totals.append(counts.sum())
    if averaged:
        cls = AveragedCrossspectrum if cross else AveragedPowerspectrum
        direct = cls.from_lightcurve(*curves, segment_size=8, norm="leahy", silent=True)
    else:
        cls = Crossspectrum if cross else Powerspectrum
        direct = cls.from_lightcurve(*curves, norm="leahy")
    expected = (
        2
        * np.sum(transforms[0].conj() * transforms[-1], axis=0)
        / np.sqrt(totals[0] * totals[-1])
    )
    stored = state.get_spectrum_data(name)
    np.testing.assert_array_equal(stored.freq, direct.freq)
    for ps in (stored, direct):
        assert ps.m == m and ps.norm == "leahy"
        # Independent rational frequency grid with native rounding. The
        # FFT uses a rounded reciprocal multiplied by integer bin indices;
        # direct division may differ by one final native ULP.
        frequency = np.arange(1, n // 2, dtype=ps.freq.dtype) / (n / 16)
        assert np.all(np.abs(ps.freq - frequency) <= np.spacing(frequency))
        np.testing.assert_allclose(ps.power, expected, rtol=2e-13, atol=2e-13)
    np.testing.assert_allclose(
        stored.power_err, direct.power_err, rtol=2e-13, atol=2e-13
    )


def export_spectrum(service, state, name, destination, fmt):
    spectrum = state.get_spectrum_data(name)
    return service.export_object(
        "spectrum",
        name,
        fmt,
        str(destination),
        grant(destination, "write"),
        expected_result_id=spectrum.result_identity["result_id"],
    )
