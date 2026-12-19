"""Validate the saved desktop RXTE M82 four-lag bispectrum and plotted data."""

import argparse
from pathlib import Path

import numpy as np

from tests.mission_rxte import reference_events
from tests.test_rxte_bispectrum_grid import independent
from tests.test_rxte_bispectrum_view import verify
from tests.test_rxte_energy_units import read_native


def check(project):
    dataset, records, views = read_native(project)
    events = reference_events()
    product = records["m82_bis"]
    view = views["Bispectrum"]
    result = view["result"]
    provenance = product.provenance
    assert provenance == result["provenance"]
    assert view["resultIdentity"]["resultId"] == provenance["result_id"]
    assert provenance["input_source"] == dict(
        kind="event_list", name="m82", dataset_id=dataset, selection=None
    )
    request = dict(maxlag=4, window="uniform", scale="unbiased", output_name="m82_bis")
    assert view["resultInputs"] == dict(
        operation="bispectrum",
        event_list_name="m82",
        expected_dataset_id=dataset,
        dt=0.001,
        **request,
    )
    dt = 1049 * 2**-20
    counts, moments, spectrum = independent(events, dt, 4)
    start = events.gti[0, 0]
    extent = np.array([[start, start + len(counts) * dt]])
    params = provenance["parameters"]
    np.testing.assert_array_equal(np.array(params["analysis_gti"], dtype=float), extent)
    assert params == dict(
        requested_dt=0.001,
        dt=dt,
        analysis_gti=params["analysis_gti"],
        bin_policy="continuous_gti_complete_half_open_bins",
        **request,
    )
    assert product.lc.dt == dt and product.lc.mjdref == events.mjdref
    np.testing.assert_array_equal(product.lc.gti, extent)
    np.testing.assert_array_equal(
        product.lc.time, start + (np.arange(len(counts)) + 0.5) * dt
    )
    np.testing.assert_array_equal(product.lc.counts, counts)
    np.testing.assert_allclose(product.cum3, moments, rtol=1e-12, atol=1e-13)
    np.testing.assert_allclose(product.bispec, spectrum, rtol=1e-12, atol=1e-13)
    assert product.warnings == view["warnings"] == result["warnings"]
    for field in ("lags", "freq", "bispec_phase", "bispec_mag"):
        np.testing.assert_array_equal(getattr(product, field), result[field])
    verify(result)
    print(
        len(counts),
        int(counts.sum()),
        spectrum.shape,
        np.max(abs(product.bispec - spectrum)),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path)
    check(parser.parse_args().project)
