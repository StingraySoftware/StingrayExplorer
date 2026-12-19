"""Check rendered widths against the actual grouping of measured Fourier bins."""

import numpy as np
from astropy import units as u

from services.spectrum_products import spectrum_projection, spectrum_table
from services.spectrum_service import SpectrumService
from tests.rxte_spectrum_views import checked, powers


def test_rxte_log_widths_survive_normalization():
    state, views = powers()
    base = views["base"]
    freq = np.asarray(base["freq"])
    # Assign the measured Fourier frequencies to geometric groups independently.
    edges = [0.5 * base["df"]]
    while edges[-1] <= freq[-1]:
        edges.append(edges[-1] + base["df"] * 1.15 ** (len(edges) - 1))
    groups = np.digitize(freq, edges)
    counts = np.bincount(groups)[1:]
    widths = counts / 98
    assert min(counts) == 1 and max(counts) > 1 and sum(counts) == 24
    for name in ("log", "converted"):
        view = views[name]
        stored = state.get_spectrum_data(view["name"])
        for data in (view, spectrum_projection(stored)):
            assert data["metadata"]["units"]["frequency_bin_width"] == "Hz"
            np.testing.assert_allclose(data["frequency_bin_width"], widths, rtol=1e-14)
            np.testing.assert_allclose(
                data["freq"],
                [freq[groups == i].mean() for i in range(1, len(counts) + 1)],
                rtol=1e-14,
            )
        table = spectrum_table(stored)
        assert table["df"].unit == u.Hz
        np.testing.assert_array_equal(table["rebin_count"], counts)
        np.testing.assert_allclose(
            table["df"] * table["rebin_count"], widths, rtol=1e-14
        )
    linear = checked(
        SpectrumService(state).rebin_spectrum(
            "power", 2, expected_result_id=base["result_id"]
        )
    )
    assert linear["df"] == 2 * base["df"]
    assert "frequency_bin_width" not in linear
    assert "frequency_bin_width" not in base
