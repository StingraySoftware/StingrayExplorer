"""
Var-energy service for energy-dependent variability spectra.

Implemented per docs/superpowers/plans/2026-07-29-quicklook-remaining-pages.md.

Covers rms, lag, excess-variance, a combined counts/rms/lag overview and the
covariance spectrum (unsegmented and segment-averaged), all built on
``stingray.varenergyspectrum``.

Several stingray 2.2.10 quirks are worked around here and documented at their
call sites: ``ExcessVarianceSpectrum`` discards its own results and counts
inter-GTI gaps as real zero-count bins (see
``_GtiAwareExcessVarianceSpectrum``), the FFT length and the frequency mask are
derived from different roundings of ``segment_size / bin_time`` (see
``_fit_segment_to_bins``), and the legacy ``stingray.covariancespectrum``
module corrupts its light curves (see ``covariance_spectrum``).
"""

from typing import Any, Dict, List, Optional, Tuple

import numpy as np
from stingray.gti import time_intervals_from_gtis
from stingray.utils import excess_variance
from stingray.varenergyspectrum import (
    CountSpectrum,
    CovarianceSpectrum,
    ExcessVarianceSpectrum,
    RmsSpectrum,
)

from models.event_selection import NonSpectralEventSelection

from .energy_grid import grid_error, segment_counts, segment_grid_error, variance_grid_error
from .event_selection import selection_record
from .analysis_helpers import (
    analysis_event_copy,
    collect_warnings,
    finite_list,
    isolate_fft_gtis,
    localize_fft_clock,
    segment_size_error,
)
from .scientific_compatibility import (
    binned_gti_mask,
    compatible_lag_spectrum,
    mask_legacy_low_count_rms,
)
from .stored_results import (
    energy_amplitude_units,
    output_name_error,
    publish_record,
    stored_result_field,
    variable_energy_units,
)
from .base_service import BaseService

VALID_NORMS = ("frac", "abs")
VALID_EXCESS_VARIANCE_NORMALIZATIONS = ("fvar", "none")

# A missing estimate does not identify a unique cause. Name only controls
# available on the selected page, including its segment selection policy.
_COVARIANCE_ADVICE = (
    "the covariance spectrum could not be computed for any energy band. "
    "Check that the subject and reference bands contain enough photons "
    "and that the reference power exceeds the Poisson noise level in the "
    "chosen frequency range. "
)
NAN_ADVICE = {
    "default": (
        "the {kind} spectrum could not be computed for any energy band. "
        "Check the selected energy range and photon counts."
    ),
    "rms": (
        "the rms spectrum could not be computed for any energy band. "
        "Each band needs at least 10 photons per complete segment on average. "
        "Check the energy range, use fewer energy bands or increase segment_size."
    ),
    "lag": (
        "the lag spectrum could not be computed for any energy band. "
        "Check for photons in both the subject and reference bands during "
        "the same complete segments and for nonzero cross power in the selected "
        "frequency range. Try fewer energy bands or a longer segment_size."
    ),
    "covariance": _COVARIANCE_ADVICE + "Try fewer energy bands or a wider reference band.",
    "averaged covariance": _COVARIANCE_ADVICE
    + "Try fewer energy bands, a wider reference band or a longer segment_size.",
    "excess variance": (
        "the excess variance spectrum could not be computed for any energy "
        "band. Fractional rms is undefined for negative excess variance or "
        "a zero mean count rate. Check the photon counts and try a coarser "
        "bin_time or fewer energy bands."
    ),
}


def _nan_advice(kind: str) -> str:
    return NAN_ADVICE.get(kind, NAN_ADVICE["default"]).format(kind=kind)


# numpy's floating-point warnings surface verbatim through catch_warnings and
# read as gibberish in the UI ("invalid value encountered in sqrt"), so wrap
# them in a sentence that says what it means for the plot.
_NUMPY_WARNING_PREFIXES = (
    "invalid value encountered",
    "divide by zero encountered",
    "overflow encountered",
    "underflow encountered",
)


def _humanize_warnings(messages: List[str]) -> List[str]:
    """Wrap bare numpy float warnings in something a user can act on."""
    readable: List[str] = []
    for text in messages:
        if text.startswith(_NUMPY_WARNING_PREFIXES):
            text = (
                "undefined maths while computing this spectrum "
                f"(numpy: {text}). Only non-finite values or uncertainties are left blank."
            )
        if text not in readable:
            readable.append(text)
    return readable


class _InsufficientVarianceBins(ValueError):
    """The selected exposure cannot support a variance measurement."""


def _excess_variance_in_gtis(lightcurve, normalization: str) -> Tuple[float, float]:
    """``stingray.utils.excess_variance`` over the in-GTI bins only.

    ``VarEnergySpectrum._construct_lightcurves`` builds ONE light curve running
    from ``gti[0, 0]`` to ``gti[-1, -1]`` (``Lightcurve.make_lightcurve`` with
    ``tseg=tstop - tstart``) and never masks the inter-GTI gaps, so every bin
    that falls in a slew/occultation/SAA gap is a genuine 0-count bin in
    ``lc.counts``.  ``excess_variance`` then takes ``np.var(lc.counts)`` over
    that raw array, so the gaps - not the source - set the variance: a constant
    Poisson source observed in two 100 s GTIs 800 s apart reports
    ``F_var ~ 2.0 +/- 0.011`` instead of a value consistent with zero.

    Masking is the correct fix rather than averaging per-GTI results: F_var
    (Vaughan et al. 2003) is a sample variance over the *observed* bins, so the
    estimator only wants the bins that were actually exposed, and pooling them
    keeps a single well-determined mean count rate.  ``create_gti_mask`` is the
    same helper ``Lightcurve.apply_gtis`` uses; besides the gaps it also drops
    the partially-exposed bins straddling a GTI edge, which would otherwise
    read as low outliers.
    """
    gti = getattr(lightcurve, "gti", None)
    # Even a continuous GTI can yield just one sample. Its population
    # variance is zero by construction, so subtracting the noise would
    # manufacture a negative excess variance from a single measurement.
    if lightcurve.time is None or len(lightcurve.time) < 2:
        raise _InsufficientVarianceBins
    if gti is None or len(gti) == 0:
        return excess_variance(lightcurve, normalization)

    inside = binned_gti_mask(lightcurve.time, gti, dt=lightcurve.dt)
    if inside.all():
        return excess_variance(lightcurve, normalization)
    if np.count_nonzero(inside) < 2:
        raise _InsufficientVarianceBins
    return excess_variance(lightcurve.apply_mask(inside, inplace=False), normalization)


class _GtiAwareExcessVarianceSpectrum(ExcessVarianceSpectrum):
    """``ExcessVarianceSpectrum`` that skips gap bins and computes only once.

    Two stingray 2.2.10 problems are fixed by this single override:

    * gap contamination - see ``_excess_variance_in_gtis``;
    * duplicated work - ``VarEnergySpectrum.__init__`` calls
      ``self._spectrum_function()`` and throws the return value away.  Every
      sibling class assigns ``self.spectrum[i]`` in place, but
      ``ExcessVarianceSpectrum`` returns ``(spec, spec_err)`` instead, so the
      constructed object's ``.spectrum`` stays at its all-NaN initial value and
      the service used to recover the numbers by running the whole
      one-light-curve-per-energy-band computation a second time.  Storing the
      arrays here makes the constructor's own call the only one: identical
      numbers, half the light curves and half the peak allocation.
    """

    def _spectrum_function(self):
        spectrum = np.zeros(len(self.energy_intervals), dtype=float)
        spectrum_error = np.zeros_like(spectrum)
        for index, energy_interval in enumerate(self.energy_intervals):
            lightcurve = self._construct_lightcurves(
                energy_interval, exclude=False, only_base=True
            )
            spectrum[index], spectrum_error[index] = _excess_variance_in_gtis(
                lightcurve, self.normalization
            )
        self.spectrum = spectrum
        self.spectrum_error = spectrum_error
        return spectrum, spectrum_error


def _longest_gti(event_list) -> Optional[float]:
    """Duration of the longest single good-time interval, in seconds.

    stingray asserts ``No GTIs are equal to or longer than segment_size``, so
    the longest *single* interval (not the summed exposure) is the limit.
    """
    gti = getattr(event_list, "gti", None)
    if gti is not None and len(gti) > 0:
        spans = np.asarray(gti, dtype=float)
        return float(np.max(spans[:, 1] - spans[:, 0]))
    times = getattr(event_list, "time", None)
    if times is None or len(times) == 0:
        return None
    return float(times[-1] - times[0])


def _gti_usage(event_list, segment_size: float) -> Dict[str, Any]:
    """How much of the exposure a given ``segment_size`` actually reaches.

    ``gti.time_intervals_from_gtis`` skips every good-time interval shorter
    than ``segment_size`` outright (``if g[1] - g[0] + epsilon < segment_size:
    continue``) and only uses whole segments inside the ones it keeps, without
    warning.  A multi-orbit observation segmented at the length of its longest
    GTI therefore contributes a small fraction of its exposure.
    """
    gti = getattr(event_list, "gti", None)
    if gti is None or len(gti) == 0 or segment_size <= 0:
        return {
            "n_segments_hint": 0,
            "n_gtis_total": 0,
            "n_gtis_used": 0,
            "exposure_total": 0.0,
            "exposure_used": 0.0,
        }
    spans = np.asarray(gti, dtype=np.longdouble)
    durations = spans[:, 1] - spans[:, 0]
    segments = segment_counts(spans, segment_size)
    # A GTI can end just short of the last nominal segment boundary. Its
    # missing time must not be counted as exposure or borrowed from another GTI.
    exposure = np.minimum(durations, segments * segment_size)
    return {
        "n_segments_hint": int(np.sum(segments)),
        "n_gtis_total": int(durations.size),
        "n_gtis_used": int(np.count_nonzero(segments)),
        "exposure_total": float(np.sum(durations)),
        "exposure_used": float(np.sum(exposure)),
    }


def _gti_usage_warning(
    usage: Dict[str, Any], segment_size: float, derived_from_longest_gti: bool
) -> Optional[str]:
    """Report skipped intervals and endpoint tolerance separately from ordinary tails."""
    total = usage["exposure_total"]
    used = usage["exposure_used"]
    dropped_gtis = usage["n_gtis_total"] - usage["n_gtis_used"]
    if total <= 0:
        return None
    nominal = usage["n_segments_hint"] * segment_size
    note = None
    if nominal - used > 8 * np.finfo(float).eps * nominal:
        note = (
            "Stingray's GTI endpoint tolerance includes a segment extending "
            "past a GTI boundary. Only time inside the GTIs counts toward "
            f"exposure ({nominal - used:.6g} s excluded)."
        )
    if dropped_gtis <= 0:
        return note
    fraction = used / total
    if derived_from_longest_gti:
        lead = (
            "the longest good-time interval sets the segment length "
            f"({segment_size:g}s), so the {dropped_gtis} shorter "
            f"{'GTI was' if dropped_gtis == 1 else 'GTIs were'} skipped "
            "entirely"
        )
    else:
        lead = (
            f"segment_size ({segment_size:g}s) is longer than {dropped_gtis} "
            f"of the {usage['n_gtis_total']} good-time intervals, which "
            "stingray skips entirely"
        )
    return (
        f"{lead}: {used:g}s of the {total:g}s of exposure "
        f"({fraction:.0%}) contributed to this spectrum, not the whole "
        "observation" + (f". {note}" if note else "")
    )


class VarEnergyService(BaseService):
    """Service for rms/lag/excess-variance/covariance energy spectra."""

    # ------------------------------------------------------------------
    # shared validation
    # ------------------------------------------------------------------

    def _resolve_event_list(self, event_list_name: str, selection=None, expected_dataset_id=None):
        """Keep the original dataset identity with the selected photons."""
        captured = self.state.copy_event_data_with_identity(
            event_list_name, selection, expected_dataset_id=expected_dataset_id
        )
        if captured is None:
            return None, f"EventList '{event_list_name}' not found"
        event_list, dataset_id = captured
        if event_list.time is None or len(event_list.time) == 0:
            return None, f"EventList '{event_list_name}' contains no events"
        if getattr(event_list, "energy", None) is None:
            return None, (
                f"EventList '{event_list_name}' has no energy column; "
                "energy-resolved spectra need per-event energies"
            )
        if np.ma.is_masked(event_list.energy):
            return None, "Energy-resolved spectra require energies without masked rows."
        # The upstream FFT paths use searchsorted for both subject and
        # reference bands. Sort every aligned photon attribute on a detached
        # wrapper, including the input used by the legacy low-count guard.
        # A permutation of the same photons must not change a spectrum.
        working = analysis_event_copy(event_list, filter_gtis=True)
        if len(working.time) == 0:
            return (
                None,
                f"EventList '{event_list_name}' contains no photons within its GTIs",
            )
        return (working, dataset_id), None

    def _energy_spec_error(
        self, energy_min: float, energy_max: float, n_bands: int, log_bands: bool
    ) -> Optional[str]:
        if energy_min >= energy_max:
            return (
                f"energy_min ({energy_min} keV) must be below "
                f"energy_max ({energy_max} keV)"
            )
        if n_bands < 2:
            return f"n_bands ({n_bands}) must be at least 2 to make a spectrum"
        if log_bands and energy_min <= 0:
            return (
                f"energy_min ({energy_min} keV) must be above zero for "
                "log-spaced energy bands"
            )
        return grid_error(bands=n_bands)

    def _freq_interval_error(
        self, freq_min: float, freq_max: float, bin_time: float
    ) -> Optional[str]:
        if bin_time <= 0:
            return f"bin_time ({bin_time}s) must be positive"
        if freq_min < 0:
            return f"freq_min ({freq_min} Hz) must not be negative"
        if freq_min >= freq_max:
            return f"freq_min ({freq_min} Hz) must be below freq_max ({freq_max} Hz)"
        nyquist = 1.0 / (2.0 * bin_time)
        if freq_max > nyquist:
            return (
                f"freq_max ({freq_max} Hz) is above the Nyquist frequency "
                f"({nyquist:g} Hz) for bin_time {bin_time}s; lower freq_max or "
                "use a smaller bin_time"
            )
        return None

    def _segment_error(
        self, event_list, segment_size: float, bin_time: float
    ) -> Optional[str]:
        if segment_size <= 0:
            return f"segment_size ({segment_size}s) must be positive"
        error = segment_size_error(segment_size, bin_time)
        if error:
            return error
        span = _longest_gti(event_list)
        if span is not None and segment_size > span:
            return (
                f"segment_size ({segment_size}s) is longer than the longest "
                f"good-time interval ({span:g}s); use a smaller segment_size"
            )
        return None

    def _norm_error(self, norm: str) -> Optional[str]:
        if norm not in VALID_NORMS:
            return (
                f"norm '{norm}' is not supported; use one of {', '.join(VALID_NORMS)}"
            )
        return None

    def _ref_band(
        self, ref_min: Optional[float], ref_max: Optional[float]
    ) -> Tuple[Optional[List[float]], Optional[str]]:
        """Validate the optional reference band. Returns (band, error)."""
        if ref_min is None and ref_max is None:
            return None, None
        if ref_min is None or ref_max is None:
            return None, (
                "ref_min and ref_max must be given together (or both left "
                "empty to use the full band as reference)"
            )
        if ref_min >= ref_max:
            return None, (
                f"ref_min ({ref_min} keV) must be below ref_max ({ref_max} keV)"
            )
        return [float(ref_min), float(ref_max)], None

    def _ref_band_events_error(self, event_list, ref_band, segment_size) -> Optional[str]:
        """Validate the reference PDS on the same clock as the Fourier calls.

        The upstream reference calculation dereferences the PDS even when
        every complete segment was skipped. Run after grid budgeting and
        clock translation. A photon in a partial tail cannot form a pair.
        """
        low, high = ref_band if ref_band is not None else (0, np.inf)
        values = np.asarray(event_list.energy)
        times = np.asarray(event_list.time)
        gti = event_list.gti

        # A dense observation usually satisfies the check in its first
        # segment. Avoid copying a full column or allocating a grid then.
        start = np.longdouble(gti[0, 0])
        stop = start + np.longdouble(segment_size)
        if stop <= gti[0, 1]:
            first, last = np.searchsorted(times, [start, stop])
            band = values[first:min(first + 4096, last)]
            if np.count_nonzero((band >= low) & (band < high)) >= 2:
                return None

        selected = times[(values >= low) & (values < high)]
        if not len(selected):
            if ref_band is None:
                return "The default reference band contains no events with nonnegative finite energy."
            return (
                f"the reference band ({low:g}-{high:g} keV) contains "
                f"no events; this event list covers {np.nanmin(values):g}-"
                f"{np.nanmax(values):g} keV. Choose a reference band inside that "
                "range, or leave ref_min/ref_max empty to use the full band"
            )
        if len(selected) >= 2:
            starts, stops = time_intervals_from_gtis(gti, segment_size)
            for offset in range(0, len(starts), 65536):
                block = slice(offset, offset + 65536)
                counts = selected.searchsorted(stops[block]) - selected.searchsorted(starts[block])
                if np.any(counts >= 2):
                    return None
        return (
            f"The reference band needs at least two photons in the same complete "
            f"{segment_size:g} s segment. Check the energy range and the selected good times."
        )

    def _fit_segment_to_bins(
        self, segment_size: float, bin_time: float, span: Optional[float]
    ) -> Tuple[float, Optional[str]]:
        """Snap ``segment_size`` to a whole number of ``bin_time`` bins.

        stingray sizes the FFT with ``utils.fix_segment_size_to_integer_samples``
        (the floor of ``segment_size / bin_time``, unless it is within 1% of the
        ceiling) but builds the frequency mask in
        ``VarEnergySpectrum._get_good_frequency_bins`` from
        ``np.rint(segment_size / bin_time)``.  When those two roundings disagree
        the mask is one element longer than the power array and
        ``sub_power[good]`` raises ``IndexError: boolean index did not match
        indexed array`` (e.g. bin_time=0.03s with the page's default
        segment_size=8s); when they happen to have equal length the mask is
        silently applied to the wrong frequency grid, integrating power above
        the requested freq_max and normalising with the wrong delta_nu.

        Making segment_size an exact multiple of bin_time makes floor(), rint()
        and the 1%-tolerance branch all land on the same bin count, so both
        failure modes disappear.  The adjustment is reported to the caller so it
        can be surfaced instead of applied behind the user's back.
        """
        if bin_time <= 0 or segment_size <= 0:
            return segment_size, None
        n_bins = int(np.rint(segment_size / bin_time))
        # Rounding up must not push the segment past the longest GTI, which
        # stingray asserts on.
        while n_bins > 1 and span is not None and n_bins * bin_time > span:
            n_bins -= 1
        adjusted = float(n_bins * bin_time)
        if abs(adjusted - segment_size) <= 1e-9 * max(1.0, abs(segment_size)):
            return segment_size, None
        return adjusted, (
            f"segment_size was adjusted from {segment_size:g}s to {adjusted:g}s "
            f"({n_bins} x bin_time {bin_time:g}s) so that it spans a whole "
            "number of time bins; stingray's FFT length and its frequency grid "
            "disagree otherwise"
        )

    def _freq_resolution_error(
        self, freq_min: float, freq_max: float, segment_size: float, bin_time: float
    ) -> Optional[str]:
        """Reject a frequency window that contains no Fourier bin.

        ``_get_good_frequency_bins`` selects ``freq >= freq_min & freq <
        freq_max`` from ``fftfreq(segment_size / bin_time, bin_time)``, whose
        positive entries are the multiples of ``1 / segment_size``.  If no
        multiple lands in the window the mask is all-False, ``np.mean`` runs on
        an empty slice, and every band comes back null behind a bare "Mean of
        empty slice." warning.
        """
        if bin_time <= 0 or segment_size <= 0:
            return None
        n_bins = int(np.rint(segment_size / bin_time))
        if n_bins < 3:
            return None  # already rejected by segment_size_error
        delta_nu = 1.0 / (n_bins * bin_time)
        last = (n_bins - 1) // 2
        highest = last * delta_nu
        # Match fftfreq's index * spacing and Stingray's half-open mask.
        # A tolerance on the quotient can accept a bin below the requested
        # lower edge. Bracket by index without allocating an entire FFT axis.
        candidate = max(1, int(freq_min / delta_nu))
        if candidate * delta_nu < freq_min:
            candidate += 1
        if candidate <= last and freq_min <= candidate * delta_nu < freq_max:
            return None
        return (
            f"no Fourier frequency bin falls inside [{freq_min}, {freq_max}) Hz: "
            f"the frequency resolution is 1/segment_size = {delta_nu:g} Hz, so "
            f"the sampled frequencies are the multiples of {delta_nu:g} Hz from "
            f"{delta_nu:g} Hz to {highest:g} Hz. Widen the frequency range or "
            "use a longer segment_size"
        )

    def _validate_timing(
        self,
        event_list,
        bin_time: float,
        segment_size: float,
        freq_min: float,
        freq_max: float,
        n_bands: int = 0,
        *,
        paired: bool = True,
    ) -> Tuple[float, List[str], Optional[str]]:
        """Validate bin_time, segment_size and the frequency window together.

        Returns ``(segment_size, notes, error)``: ``segment_size`` snapped to a
        whole number of bins, ``notes`` recording that adjustment for the
        payload's ``warnings``, and ``error`` the first readable rejection.
        """
        error = self._freq_interval_error(freq_min, freq_max, bin_time)
        if error:
            return segment_size, [], error
        error = self._segment_error(event_list, segment_size, bin_time)
        if error:
            return segment_size, [], error

        bins = segment_size / bin_time
        # Guard even the rounding loop. Above float precision, decrementing
        # an integer bin count may not change the duration for many steps.
        error = grid_error(bins=bins)
        if error:
            return segment_size, [], error
        segment_size, note = self._fit_segment_to_bins(
            segment_size, bin_time, _longest_gti(event_list)
        )
        notes = [note] if note else []
        error = segment_grid_error(
            event_list.gti, segment_size, bins=round(segment_size / bin_time),
            bands=n_bands, paired=paired,
        )
        if not error:
            error = self._freq_resolution_error(freq_min, freq_max, segment_size, bin_time)
        return segment_size, notes, error

    def _energy_spec(
        self, energy_min: float, energy_max: float, n_bands: int, log_bands: bool
    ) -> Tuple[float, float, int, str]:
        return (
            float(energy_min),
            float(energy_max),
            int(n_bands),
            "log" if log_bands else "lin",
        )

    def _add_nan_advice(self, values, warnings: List[str], kind: str) -> None:
        """Explain an entirely non-finite spectrum instead of showing bare gaps."""
        array = np.asarray(values, dtype=float)
        if array.size and not np.isfinite(array).any():
            advice = _nan_advice(kind)
            if advice not in warnings:
                warnings.append(advice)

    def _add_undefined_lag_error_note(self, lag, warnings: List[str]) -> None:
        """Explain null lag error bars next to finite lags."""
        values = np.asarray(lag.spectrum, dtype=float)
        undefined = np.isfinite(values) & ~np.isfinite(np.asarray(lag.spectrum_error, dtype=float))
        if undefined.any():
            # LagSpectrum uses Ingram (2019) eq. 19 for overlapping bands,
            # which can be undefined even with positive raw coherence.
            bands = np.asarray(lag.energy_intervals)[undefined]
            low, high = lag.ref_band[0]
            overlap = (bands[:, 0] < high) & (bands[:, 1] > low)
            note = (
                f"{len(bands)} of {values.size} lag uncertainties are undefined. "
                "The measured lags are retained without those error bars."
            )
            if overlap.any():
                note += (
                    " For bands that overlap the reference, the estimated phase "
                    "variance can be negative even with positive coherence."
                )
            if not overlap.all():
                note += (
                    " For disjoint bands, zero noise-corrected coherence can "
                    "make the phase uncertainty undefined."
                )
            warnings.append(note)

    def _publish(
        self,
        output_name: Optional[str],
        data: Dict[str, Any],
        operation: str,
        event_list_name: str,
        dataset_id: str,
        event_list,
        parameters: Dict[str, Any],
        units: Dict[str, str],
        non_column_fields: Tuple[str, ...] = (),
        columns: Optional[Dict[str, Any]] = None,
    ) -> Optional[str]:
        """Store the result under ``output_name`` (see ``stored_results``)."""
        with self.state.guard_event_source(event_list_name, dataset_id):
            return publish_record(
                self.state,
                output_name,
                data,
                operation=operation,
                input_source={
                    "kind": "event_list",
                    "name": event_list_name,
                    "dataset_id": dataset_id,
                    "selection": selection_record(event_list),
                },
                parameters=parameters,
                units=units,
                non_column_fields=non_column_fields,
                columns=columns,
            )

    # ------------------------------------------------------------------
    # rms-spectrum
    # ------------------------------------------------------------------

    def rms_spectrum(
        self,
        event_list_name: str,
        bin_time: float,
        segment_size: float,
        freq_min: float,
        freq_max: float,
        energy_min: float,
        energy_max: float,
        n_bands: int = 5,
        log_bands: bool = False,
        norm: str = "frac",
        selection: Optional[NonSpectralEventSelection] = None,
        output_name: Optional[str] = None,
        expected_dataset_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Fractional (or absolute) rms as a function of energy.

        No reference band: stingray's ``ref_band`` is silently ignored by
        ``RmsSpectrum`` for a single event list, so the endpoint does not
        expose a control that would do nothing.
        """
        try:
            captured, error = self._resolve_event_list(
                event_list_name, selection, expected_dataset_id
            )
            error = error or output_name_error(self.state, output_name)
            if error:
                return self.create_result(False, None, error, None)
            event_list, dataset_id = captured

            requested_segment_size = float(segment_size)
            segment_size, notes, timing_error = self._validate_timing(
                event_list, bin_time, segment_size, freq_min, freq_max, n_bands, paired=False
            )
            for check in (
                self._norm_error(norm),
                self._energy_spec_error(energy_min, energy_max, n_bands, log_bands),
                timing_error,
            ):
                if check:
                    return self.create_result(False, None, check, None)

            usage = _gti_usage(event_list, float(segment_size))
            fft_origin = localize_fft_clock(event_list.gti, segment_size, event_list)
            guard = isolate_fft_gtis(segment_size, notes, event_list)
            warnings: List[str] = list(notes)
            gti_note = _gti_usage_warning(usage, float(segment_size), False)
            if gti_note:
                warnings.append(gti_note)
            with collect_warnings(warnings):
                spectrum = RmsSpectrum(
                    event_list,
                    energy_spec=self._energy_spec(
                        energy_min, energy_max, n_bands, log_bands
                    ),
                    freq_interval=[float(freq_min), float(freq_max)],
                    bin_time=float(bin_time),
                    segment_size=float(segment_size),
                    norm=norm,
                )
            mask_legacy_low_count_rms(
                spectrum, event_list, float(segment_size), warnings
            )
            self._add_nan_advice(spectrum.spectrum, warnings, "rms")

            data = {
                "energy": finite_list(spectrum.energy),
                "spectrum": finite_list(spectrum.spectrum),
                "spectrum_error": finite_list(spectrum.spectrum_error),
                "freq_range": [float(freq_min), float(freq_max)],
                "norm": norm,
                "n_segments_hint": usage["n_segments_hint"],
                "warnings": _humanize_warnings(warnings),
                "selection": selection_record(event_list),
            }
            stored_error = self._publish(
                output_name,
                data,
                "varenergy_rms_spectrum",
                event_list_name,
                dataset_id,
                event_list,
                {
                    "bin_time": float(bin_time),
                    "segment_size": float(segment_size),
                    "requested_segment_size": requested_segment_size,
                    "fft_origin_s": fft_origin,
                    **guard,
                    "freq_min": float(freq_min),
                    "freq_max": float(freq_max),
                    "energy_min": float(energy_min),
                    "energy_max": float(energy_max),
                    "n_bands": int(n_bands),
                    "log_bands": bool(log_bands),
                    "norm": norm,
                },
                energy_amplitude_units(norm),
                ("freq_range",),
            )
            if stored_error:
                return self.create_result(False, None, stored_error, None)
            return self.create_result(
                True,
                data,
                f"Computed rms spectrum in {n_bands} energy bands",
                **stored_result_field(self.state, output_name),
            )
        except Exception as exc:
            return self.handle_error(
                exc, "Calculating rms spectrum", event_list=event_list_name
            )

    # ------------------------------------------------------------------
    # lag-spectrum
    # ------------------------------------------------------------------

    def lag_spectrum(
        self,
        event_list_name: str,
        bin_time: float,
        segment_size: float,
        freq_min: float,
        freq_max: float,
        energy_min: float,
        energy_max: float,
        n_bands: int = 5,
        log_bands: bool = False,
        ref_min: Optional[float] = None,
        ref_max: Optional[float] = None,
        selection: Optional[NonSpectralEventSelection] = None,
        output_name: Optional[str] = None,
        expected_dataset_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Time lag (seconds) as a function of energy."""
        try:
            captured, error = self._resolve_event_list(
                event_list_name, selection, expected_dataset_id
            )
            error = error or output_name_error(self.state, output_name)
            if error:
                return self.create_result(False, None, error, None)
            event_list, dataset_id = captured

            ref_band, ref_error = self._ref_band(ref_min, ref_max)
            requested_segment_size = float(segment_size)
            segment_size, notes, timing_error = self._validate_timing(
                event_list, bin_time, segment_size, freq_min, freq_max, n_bands
            )
            for check in (
                ref_error,
                self._energy_spec_error(energy_min, energy_max, n_bands, log_bands),
                timing_error,
            ):
                if check:
                    return self.create_result(False, None, check, None)

            usage = _gti_usage(event_list, float(segment_size))
            fft_origin = localize_fft_clock(event_list.gti, segment_size, event_list)
            guard = isolate_fft_gtis(segment_size, notes, event_list)
            error = self._ref_band_events_error(event_list, ref_band, segment_size)
            if error:
                return self.create_result(False, None, error, None)
            warnings: List[str] = list(notes)
            gti_note = _gti_usage_warning(usage, float(segment_size), False)
            if gti_note:
                warnings.append(gti_note)
            with collect_warnings(warnings):
                spectrum = compatible_lag_spectrum(
                    event_list,
                    freq_interval=[float(freq_min), float(freq_max)],
                    energy_spec=self._energy_spec(
                        energy_min, energy_max, n_bands, log_bands
                    ),
                    ref_band=ref_band,
                    bin_time=float(bin_time),
                    segment_size=float(segment_size),
                )
            self._add_nan_advice(spectrum.spectrum, warnings, "lag")
            self._add_undefined_lag_error_note(spectrum, warnings)

            data = {
                "energy": finite_list(spectrum.energy),
                "spectrum": finite_list(spectrum.spectrum),
                "spectrum_error": finite_list(spectrum.spectrum_error),
                "freq_range": [float(freq_min), float(freq_max)],
                "ref_band": ref_band,
                "n_segments_hint": usage["n_segments_hint"],
                "warnings": _humanize_warnings(warnings),
                "selection": selection_record(event_list),
            }
            stored_error = self._publish(
                output_name,
                data,
                "varenergy_lag_spectrum",
                event_list_name,
                dataset_id,
                event_list,
                {
                    "bin_time": float(bin_time),
                    "segment_size": float(segment_size),
                    "requested_segment_size": requested_segment_size,
                    "fft_origin_s": fft_origin,
                    **guard,
                    "freq_min": float(freq_min),
                    "freq_max": float(freq_max),
                    "energy_min": float(energy_min),
                    "energy_max": float(energy_max),
                    "n_bands": int(n_bands),
                    "log_bands": bool(log_bands),
                    "ref_band": ref_band,
                },
                # LagSpectrum reports the time lag in seconds.
                {"energy": "keV", "spectrum": "s", "spectrum_error": "s"},
                ("freq_range", "ref_band"),
            )
            if stored_error:
                return self.create_result(False, None, stored_error, None)
            return self.create_result(
                True,
                data,
                f"Computed lag spectrum in {n_bands} energy bands",
                **stored_result_field(self.state, output_name),
            )
        except Exception as exc:
            return self.handle_error(
                exc, "Calculating lag spectrum", event_list=event_list_name
            )

    # ------------------------------------------------------------------
    # excess-variance
    # ------------------------------------------------------------------

    def excess_variance_spectrum(
        self,
        event_list_name: str,
        bin_time: float,
        energy_min: float,
        energy_max: float,
        n_bands: int = 5,
        log_bands: bool = False,
        normalization: str = "fvar",
        selection: Optional[NonSpectralEventSelection] = None,
        output_name: Optional[str] = None,
        expected_dataset_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Excess variance (F_var or unnormalized) as a function of energy.

        No frequency range and no segment size: ``ExcessVarianceSpectrum``
        stores ``freq_interval`` but never reads it, and ignores
        ``segment_size`` entirely — it always builds one light curve spanning
        the whole GTI at ``bin_time`` resolution. That light curve also runs
        straight through the inter-GTI gaps, which is why this endpoint uses
        ``_GtiAwareExcessVarianceSpectrum`` rather than stingray's class.
        """
        try:
            captured, error = self._resolve_event_list(
                event_list_name, selection, expected_dataset_id
            )
            error = error or output_name_error(self.state, output_name)
            if error:
                return self.create_result(False, None, error, None)
            event_list, dataset_id = captured

            if normalization not in VALID_EXCESS_VARIANCE_NORMALIZATIONS:
                return self.create_result(
                    False,
                    None,
                    f"normalization '{normalization}' is not supported; use one "
                    f"of {', '.join(VALID_EXCESS_VARIANCE_NORMALIZATIONS)}",
                    None,
                )
            if not np.isfinite(bin_time) or bin_time <= 0:
                return self.create_result(
                    False, None, f"bin_time ({bin_time}s) must be positive", None
                )
            energy_error = self._energy_spec_error(
                energy_min, energy_max, n_bands, log_bands
            )
            energy_error = energy_error or variance_grid_error(event_list.gti, bin_time, n_bands)
            if energy_error:
                return self.create_result(False, None, energy_error, None)

            warnings: List[str] = []
            with collect_warnings(warnings):
                # _GtiAwareExcessVarianceSpectrum masks the inter-GTI gap bins
                # (which stingray counts as real zero-count bins) and stores its
                # results on the object, so the constructor's own call to
                # _spectrum_function() is the only one that runs — see the class
                # docstring for both stingray 2.2.10 bugs it stands in for.
                spectrum = _GtiAwareExcessVarianceSpectrum(
                    events=event_list,
                    # Required positionally by stingray but never read by
                    # _spectrum_function(); the sampled frequency range is set
                    # by bin_time and the GTI length instead.
                    freq_interval=[0.0, 1.0 / (2.0 * float(bin_time))],
                    energy_spec=self._energy_spec(
                        energy_min, energy_max, n_bands, log_bands
                    ),
                    bin_time=float(bin_time),
                    normalization=normalization,
                )
            self._add_nan_advice(spectrum.spectrum, warnings, "excess variance")
            units = {"energy": "keV"}
            values = np.asarray(spectrum.spectrum)
            errors = np.asarray(spectrum.spectrum_error)
            if normalization == "none":
                units.update(spectrum="ct2", spectrum_error="ct2")
                missing = np.isfinite(values) & ~np.isfinite(errors)
                if missing.any():
                    warnings.append(
                        f"The uncertainty is undefined in {int(missing.sum())} of "
                        f"{int(np.isfinite(values).sum())} bands with a reported excess variance. The "
                        "signed estimate is retained even when a negative value "
                        "makes fractional rms undefined."
                    )
            elif not np.isfinite(values).all():
                warnings.append(
                    "A negative excess variance has no real fractional rms. "
                    "Choose none to inspect the signed variance in counts squared."
                )

            data = {
                "energy": finite_list(spectrum.energy),
                "spectrum": finite_list(spectrum.spectrum),
                "spectrum_error": finite_list(spectrum.spectrum_error),
                "normalization": normalization,
                "warnings": _humanize_warnings(warnings),
                "selection": selection_record(event_list),
            }
            stored_error = self._publish(
                output_name,
                data,
                "varenergy_excess_variance_spectrum",
                event_list_name,
                dataset_id,
                event_list,
                {
                    "bin_time": float(bin_time),
                    "energy_min": float(energy_min),
                    "energy_max": float(energy_max),
                    "n_bands": int(n_bands),
                    "log_bands": bool(log_bands),
                    "normalization": normalization,
                },
                units,
            )
            if stored_error:
                return self.create_result(False, None, stored_error, None)
            return self.create_result(
                True,
                data,
                f"Computed excess-variance spectrum in {n_bands} energy bands",
                **stored_result_field(self.state, output_name),
            )
        except _InsufficientVarianceBins:
            return self.create_result(
                False, None,
                "Excess variance needs at least two fully exposed bins. "
                "Use a shorter time bin or select more good time.",
                None,
            )
        except Exception as exc:
            return self.handle_error(
                exc, "Calculating excess-variance spectrum", event_list=event_list_name
            )

    # ------------------------------------------------------------------
    # variable-energy-spectrum (counts + rms + lag overview)
    # ------------------------------------------------------------------

    def variable_energy_spectrum(
        self,
        event_list_name: str,
        bin_time: float,
        segment_size: float,
        freq_min: float,
        freq_max: float,
        energy_min: float,
        energy_max: float,
        n_bands: int = 5,
        log_bands: bool = False,
        ref_min: Optional[float] = None,
        ref_max: Optional[float] = None,
        selection: Optional[NonSpectralEventSelection] = None,
        output_name: Optional[str] = None,
        expected_dataset_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Counts, fractional rms and lag versus energy from one set of params."""
        try:
            captured, error = self._resolve_event_list(
                event_list_name, selection, expected_dataset_id
            )
            error = error or output_name_error(self.state, output_name)
            if error:
                return self.create_result(False, None, error, None)
            event_list, dataset_id = captured

            ref_band, ref_error = self._ref_band(ref_min, ref_max)
            requested_segment_size = float(segment_size)
            segment_size, notes, timing_error = self._validate_timing(
                event_list, bin_time, segment_size, freq_min, freq_max, n_bands
            )
            for check in (
                ref_error,
                self._energy_spec_error(energy_min, energy_max, n_bands, log_bands),
                timing_error,
            ):
                if check:
                    return self.create_result(False, None, check, None)

            energy_spec = self._energy_spec(energy_min, energy_max, n_bands, log_bands)
            freq_interval = [float(freq_min), float(freq_max)]
            usage = _gti_usage(event_list, float(segment_size))
            fft_origin = localize_fft_clock(event_list.gti, segment_size, event_list)
            guard = isolate_fft_gtis(segment_size, notes, event_list)
            error = self._ref_band_events_error(event_list, ref_band, segment_size)
            if error:
                return self.create_result(False, None, error, None)
            warnings: List[str] = list(notes)
            gti_note = _gti_usage_warning(usage, float(segment_size), False)
            if gti_note:
                warnings.append(gti_note)
            with collect_warnings(warnings):
                counts = CountSpectrum(event_list, energy_spec)
                # RmsSpectrum ignores ref_band for a single event list, so the
                # reference band only reaches the lag panel.
                rms = RmsSpectrum(
                    event_list,
                    energy_spec=energy_spec,
                    freq_interval=freq_interval,
                    bin_time=float(bin_time),
                    segment_size=float(segment_size),
                    norm="frac",
                )
                lag = compatible_lag_spectrum(
                    event_list,
                    freq_interval=freq_interval,
                    energy_spec=energy_spec,
                    ref_band=ref_band,
                    bin_time=float(bin_time),
                    segment_size=float(segment_size),
                )
            mask_legacy_low_count_rms(rms, event_list, float(segment_size), warnings)
            self._add_nan_advice(rms.spectrum, warnings, "rms")
            self._add_nan_advice(lag.spectrum, warnings, "lag")
            self._add_undefined_lag_error_note(lag, warnings)

            data = {
                "energy": finite_list(counts.energy),
                "counts": {
                    "spectrum": finite_list(counts.spectrum),
                    "error": finite_list(counts.spectrum_error),
                },
                "rms": {
                    "spectrum": finite_list(rms.spectrum),
                    "error": finite_list(rms.spectrum_error),
                },
                "lag": {
                    "spectrum": finite_list(lag.spectrum),
                    "error": finite_list(lag.spectrum_error),
                },
                "freq_range": freq_interval,
                "ref_band": ref_band,
                "norm": "frac",
                "n_segments_hint": usage["n_segments_hint"],
                "warnings": _humanize_warnings(warnings),
                "selection": selection_record(event_list),
            }
            # The response nests each spectrum with its error; the stored
            # record holds them as flat, equally long per-energy columns.
            stored_error = self._publish(
                output_name,
                data,
                "varenergy_variable_energy_spectrum",
                event_list_name,
                dataset_id,
                event_list,
                {
                    "bin_time": float(bin_time),
                    "segment_size": float(segment_size),
                    "requested_segment_size": requested_segment_size,
                    "fft_origin_s": fft_origin,
                    **guard,
                    "freq_min": float(freq_min),
                    "freq_max": float(freq_max),
                    "energy_min": float(energy_min),
                    "energy_max": float(energy_max),
                    "n_bands": int(n_bands),
                    "log_bands": bool(log_bands),
                    "ref_band": ref_band,
                },
                variable_energy_units(),
                ("freq_range", "ref_band"),
                columns={
                    key: values
                    for part in ("counts", "rms", "lag")
                    for key, values in (
                        (part, data[part]["spectrum"]),
                        (f"{part}_error", data[part]["error"]),
                    )
                },
            )
            if stored_error:
                return self.create_result(False, None, stored_error, None)
            return self.create_result(
                True,
                data,
                f"Computed counts, rms and lag spectra in {n_bands} energy bands",
                **stored_result_field(self.state, output_name),
            )
        except Exception as exc:
            return self.handle_error(
                exc, "Calculating variable-energy spectrum", event_list=event_list_name
            )

    # ------------------------------------------------------------------
    # covariance spectra
    # ------------------------------------------------------------------

    def covariance_spectrum(
        self,
        event_list_name: str,
        bin_time: float,
        freq_min: float,
        freq_max: float,
        energy_min: float,
        energy_max: float,
        n_bands: int = 5,
        log_bands: bool = False,
        ref_min: Optional[float] = None,
        ref_max: Optional[float] = None,
        norm: str = "abs",
        selection: Optional[NonSpectralEventSelection] = None,
        output_name: Optional[str] = None,
        expected_dataset_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Covariance spectrum with segment length derived from the longest GTI.

        Deliberately NOT built on the legacy ``stingray.covariancespectrum``
        module: its ``Covariancespectrum``/``AveragedCovariancespectrum`` pass
        the full ``(time, energy)`` array to ``Lightcurve.make_lightcurve``,
        which flattens it and histograms the *energy* column as arrival times
        (verified: the bins covering 0.3-12 s carry ~10x the true rate), and
        ``AveragedCovariancespectrum`` additionally always computes
        ``nbins = int(segment_size / segment_size) = 1``, so it only ever looks
        at the first segment. Both are unusable, so this endpoint uses
        ``varenergyspectrum.CovarianceSpectrum`` with a segment length
        derived from the longest good-time interval. Equally long GTIs
        can each contribute a segment.

        "Whole observation" means the longest *single* GTI, not the summed
        exposure: ``gti.time_intervals_from_gtis`` starts every segment at a GTI
        boundary and skips any GTI shorter than the segment, so no single-segment
        choice can span a gap. The longest GTI is the largest such segment, but
        on a multi-GTI observation it drops the shorter ones, so the payload
        reports ``n_gtis_used``/``n_gtis_total`` and
        ``exposure_used``/``exposure_total`` and adds a warning naming the lost
        exposure rather than letting the result read as the full observation.
        (Picking a shorter segment would keep more exposure but silently change
        the frequency resolution the user's freq_min/freq_max are measured
        against, so the choice is surfaced instead of second-guessed;
        ``avg_covariance_spectrum`` is the endpoint for choosing it explicitly.)
        """
        try:
            captured, error = self._resolve_event_list(
                event_list_name, selection, expected_dataset_id
            )
            error = error or output_name_error(self.state, output_name)
            if error:
                return self.create_result(False, None, error, None)
            event_list, dataset_id = captured
            segment_size = _longest_gti(event_list)
            if not segment_size or segment_size <= 0:
                return self.create_result(
                    False,
                    None,
                    f"EventList '{event_list_name}' has no usable good-time interval",
                    None,
                )
        except Exception as exc:
            return self.handle_error(
                exc, "Calculating covariance spectrum", event_list=event_list_name
            )
        return self._covariance(
            event_list_name=event_list_name,
            dataset_id=dataset_id,
            event_list=event_list,
            bin_time=bin_time,
            segment_size=float(segment_size),
            freq_min=freq_min,
            freq_max=freq_max,
            energy_min=energy_min,
            energy_max=energy_max,
            n_bands=n_bands,
            log_bands=log_bands,
            ref_min=ref_min,
            ref_max=ref_max,
            norm=norm,
            segment_derived_from_longest_gti=True,
            output_name=output_name,
            operation="varenergy_covariance_spectrum",
        )

    def avg_covariance_spectrum(
        self,
        event_list_name: str,
        bin_time: float,
        segment_size: float,
        freq_min: float,
        freq_max: float,
        energy_min: float,
        energy_max: float,
        n_bands: int = 5,
        log_bands: bool = False,
        ref_min: Optional[float] = None,
        ref_max: Optional[float] = None,
        norm: str = "abs",
        selection: Optional[NonSpectralEventSelection] = None,
        output_name: Optional[str] = None,
        expected_dataset_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Covariance spectrum averaged over segments of ``segment_size``."""
        try:
            captured, error = self._resolve_event_list(
                event_list_name, selection, expected_dataset_id
            )
            error = error or output_name_error(self.state, output_name)
            if error:
                return self.create_result(False, None, error, None)
            event_list, dataset_id = captured
        except Exception as exc:
            return self.handle_error(
                exc, "Calculating covariance spectrum", event_list=event_list_name
            )
        return self._covariance(
            event_list_name=event_list_name,
            dataset_id=dataset_id,
            event_list=event_list,
            bin_time=bin_time,
            segment_size=segment_size,
            freq_min=freq_min,
            freq_max=freq_max,
            energy_min=energy_min,
            energy_max=energy_max,
            n_bands=n_bands,
            log_bands=log_bands,
            ref_min=ref_min,
            ref_max=ref_max,
            norm=norm,
            output_name=output_name,
            operation="varenergy_averaged_covariance_spectrum",
        )

    def _covariance(
        self,
        event_list_name: str,
        dataset_id: str,
        event_list,
        bin_time: float,
        segment_size: float,
        freq_min: float,
        freq_max: float,
        energy_min: float,
        energy_max: float,
        n_bands: int,
        log_bands: bool,
        ref_min: Optional[float],
        ref_max: Optional[float],
        norm: str,
        segment_derived_from_longest_gti: bool = False,
        output_name: Optional[str] = None,
        operation: str = "varenergy_averaged_covariance_spectrum",
    ) -> Dict[str, Any]:
        try:
            ref_band, ref_error = self._ref_band(ref_min, ref_max)
            requested_segment_size = float(segment_size)
            segment_size, notes, timing_error = self._validate_timing(
                event_list, bin_time, segment_size, freq_min, freq_max, n_bands
            )
            for check in (
                ref_error,
                self._norm_error(norm),
                self._energy_spec_error(energy_min, energy_max, n_bands, log_bands),
                timing_error,
            ):
                if check:
                    return self.create_result(False, None, check, None)

            usage = _gti_usage(event_list, float(segment_size))
            fft_origin = localize_fft_clock(event_list.gti, segment_size, event_list)
            guard = isolate_fft_gtis(segment_size, notes, event_list)
            error = self._ref_band_events_error(event_list, ref_band, segment_size)
            if error:
                return self.create_result(False, None, error, None)
            warnings: List[str] = list(notes)
            gti_note = _gti_usage_warning(
                usage, float(segment_size), segment_derived_from_longest_gti
            )
            if gti_note:
                warnings.append(gti_note)
            with collect_warnings(warnings):
                spectrum = CovarianceSpectrum(
                    event_list,
                    energy_spec=self._energy_spec(
                        energy_min, energy_max, n_bands, log_bands
                    ),
                    ref_band=ref_band,
                    freq_interval=[float(freq_min), float(freq_max)],
                    bin_time=float(bin_time),
                    segment_size=float(segment_size),
                    norm=norm,
                )
            kind = "covariance" if segment_derived_from_longest_gti else "averaged covariance"
            self._add_nan_advice(spectrum.spectrum, warnings, kind)

            data = {
                "energy": finite_list(spectrum.energy),
                "spectrum": finite_list(spectrum.spectrum),
                "spectrum_error": finite_list(spectrum.spectrum_error),
                "freq_range": [float(freq_min), float(freq_max)],
                "ref_band": ref_band,
                "norm": norm,
                "segment_size": float(segment_size),
                **usage,
                "warnings": _humanize_warnings(warnings),
                "selection": selection_record(event_list),
            }
            stored_error = self._publish(
                output_name,
                data,
                operation,
                event_list_name,
                dataset_id,
                event_list,
                {
                    "bin_time": float(bin_time),
                    "segment_size": float(segment_size),
                    "requested_segment_size": requested_segment_size,
                    "fft_origin_s": fft_origin,
                    **guard,
                    "segment_derived_from_longest_gti": bool(
                        segment_derived_from_longest_gti
                    ),
                    "freq_min": float(freq_min),
                    "freq_max": float(freq_max),
                    "energy_min": float(energy_min),
                    "energy_max": float(energy_max),
                    "n_bands": int(n_bands),
                    "log_bands": bool(log_bands),
                    "ref_band": ref_band,
                    "norm": norm,
                },
                energy_amplitude_units(norm),
                ("freq_range", "ref_band"),
            )
            if stored_error:
                return self.create_result(False, None, stored_error, None)
            dropped = usage["n_gtis_total"] - usage["n_gtis_used"]
            message = f"Computed covariance spectrum in {n_bands} energy bands"
            if dropped > 0:
                message += (
                    f" from {usage['n_gtis_used']} of "
                    f"{usage['n_gtis_total']} good-time intervals"
                )
            return self.create_result(
                True, data, message, **stored_result_field(self.state, output_name)
            )
        except Exception as exc:
            return self.handle_error(
                exc, "Calculating covariance spectrum", event_list=event_list_name
            )
