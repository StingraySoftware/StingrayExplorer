"""Read frequency-bin geometry without changing saved spectra or their records."""

import numpy as np


def rebin_history(spectrum):
    """Recorded rebin operations in creation order, including derived parents."""
    identity = getattr(spectrum, "result_identity", None) or {}
    record = identity.get("provenance") or identity
    operations = []
    seen = set()
    while record:
        if not isinstance(record, dict) or id(record) in seen:
            raise ValueError("The spectrum has an invalid frequency-rebin history")
        seen.add(id(record))
        if record.get("operation") == "rebin_spectrum":
            operations.append(record.get("parameters") or {})
        record = record.get("parent_provenance") or {}
    return list(reversed(operations))


def frequency_bin_widths(spectrum):
    """Actual widths: linear rebin updates df; logarithmic rebin stores df*k.

    Stingray does not correctly propagate widths when rebinning an already
    logarithmically binned product. Historical products with that ancestry
    remain preservable, but cannot supply trustworthy integration weights.
    """
    logarithmic = False
    for operation in rebin_history(spectrum):
        if logarithmic:
            raise ValueError(
                "The stored spectrum was rebinned after logarithmic rebinning, "
                "so its frequency-bin widths are not reliable. Rebin the original "
                "spectrum or a uniformly rebinned parent instead."
            )
        logarithmic = bool(operation.get("log"))
    frequency = np.asarray(spectrum.freq)
    resolution = np.asarray(spectrum.df)
    counts = np.asarray(getattr(spectrum, "k", 1))
    if (
        frequency.ndim != 1
        or not frequency.size
        or np.iscomplexobj(resolution)
        or np.iscomplexobj(counts)
    ):
        raise ValueError("The spectrum's frequency-bin widths are invalid")
    try:
        widths = np.broadcast_to(
            resolution.astype(float) * counts.astype(float), frequency.shape
        )
    except (TypeError, ValueError) as exception:
        raise ValueError(
            "The spectrum's frequency-bin widths do not align with its frequencies"
        ) from exception
    if not np.isfinite(widths).all() or np.any(widths <= 0):
        raise ValueError(
            "The spectrum's frequency-bin widths must be finite and positive"
        )
    return widths


def require_unrebinned_frequencies(spectrum):
    """Keep sinusoidal amplitude limits separate from frequency averaging.

    m combines time-segment and frequency averaging. Only the former preserves
    a sinusoid's mean signal power per segment, so m alone cannot establish a
    valid amplitude conversion. Missing geometry is refused, never inferred by
    rewriting a historical record.
    """
    widths = frequency_bin_widths(spectrum)
    try:
        samples = float(spectrum.n)
        bin_time = float(spectrum.dt)
    except (AttributeError, TypeError, ValueError) as exception:
        raise ValueError(
            "The original Fourier binning is unavailable; create an original "
            "power spectrum before calculating a modulation upper limit"
        ) from exception
    if (
        not np.isfinite(samples)
        or samples <= 0
        or not np.isfinite(bin_time)
        or bin_time <= 0
    ):
        raise ValueError(
            "The original Fourier binning is unavailable; create an original "
            "power spectrum before calculating a modulation upper limit"
        )
    fundamental = 1.0 / (samples * bin_time)
    spacing = np.diff(np.asarray(spectrum.freq, dtype=float))
    if (
        rebin_history(spectrum)
        or not np.allclose(widths, fundamental, rtol=1e-7, atol=0)
        or not np.allclose(spacing, fundamental, rtol=1e-7, atol=0)
    ):
        raise ValueError(
            "Modulation upper limits are unavailable for frequency-rebinned "
            "spectra: averaging frequency bins dilutes a narrow sinusoidal "
            "signal. Use the original spectrum before frequency rebinning; "
            "averaging time segments is supported."
        )
