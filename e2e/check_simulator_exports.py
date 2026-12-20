"""Read and independently verify complete Simulator and recovery exports.

This acceptance reader uses the documented tabular file formats and explicit
scientific equations. It does not import application codecs, science services,
optimizers or result validators. A pre-save JSON export is the exact reference
for files exported after a fresh project restore.
"""

import argparse
from decimal import Decimal, localcontext
from fractions import Fraction
import json
from pathlib import Path

from astropy import units as u
from astropy.io import fits
from astropy.table import Table
import numpy as np
from scipy.signal import lfilter
from scipy.stats import beta, gamma


NULL_NAMES = ("noise", "continuum_amplitude", "continuum_index")
ALTERNATIVE_NAMES = (
    *NULL_NAMES,
    "lorentzian_amplitude",
    "lorentzian_frequency",
    "lorentzian_fwhm",
)
OBSERVATION_SCHEMA = "stingray-explorer.simulated-observation.v1"
RECOVERY_SCHEMA = "stingray-explorer.qpo-recovery.v1"
OBSERVATION_COLUMNS = (
    "index",
    "time",
    "latent_rate",
    "expected_counts",
    "counts",
    "observed_mask",
)
RECOVERY_INTEGERS = ("index", "role", "injection_index", "trial_index", "m")
RECOVERY_BOOLEANS = (
    "generation_success",
    "psd_success",
    "success",
    "detected",
    "decision_valid",
    "localized",
)
RECOVERY_FLOATS = (
    "qpo_rms",
    "null_log_likelihood",
    "alternative_log_likelihood",
    "lrt",
    "fitted_centroid_offset_hz",
)
RECOVERY_MATRICES = (
    "counts",
    "latent_rate",
    "psd_power",
    "segment_totals",
    "null_parameters",
    "alternative_parameters",
)
RECOVERY_COLUMNS = (
    *RECOVERY_INTEGERS,
    *RECOVERY_BOOLEANS,
    *RECOVERY_FLOATS,
    *RECOVERY_MATRICES,
)


def read_export(kind, path):
    """Decode each public tabular format without an application codec."""
    path = Path(path)
    if kind == "ecsv":
        table = Table.read(path, format="ascii.ecsv")
        assert_no_missing_values(table)
        return table, table.meta
    if kind == "fits":
        table = Table.read(path, format="fits", hdu=1)
        assert_no_missing_values(table)
        with fits.open(path, memmap=False) as hdus:
            metadata = json.loads(hdus["METADATA"].data["JSON"][0])
        return table, metadata
    if kind == "json":
        payload = json.loads(path.read_text())
        assert payload["schema"] == "stingray-explorer.tabular.v1"
        table = Table(payload["columns"])
        assert payload["row_count"] == len(table)
        assert set(payload["column_units"]) == set(table.colnames)
        for name, unit in payload["column_units"].items():
            if unit is not None:
                table[name].unit = unit
        assert_no_missing_values(table)
        return table, payload["metadata"]
    raise ValueError(f"Unsupported independent reader: {kind}")


def assert_no_missing_values(table):
    # Missing scientific stages use explicit finite zero placeholders and
    # separate validity flags. A masked scalar/vector cell is never equivalent.
    for name in table.colnames:
        assert not np.ma.getmaskarray(table[name]).any(), name


def assert_exact_export(reference, reference_metadata, table, metadata):
    """Compare all rows, physical units, scalar representations and metadata."""
    assert table.colnames == reference.colnames
    assert len(table) == len(reference)
    for name in reference.colnames:
        np.testing.assert_array_equal(table[name], reference[name])
        assert u.Unit(table[name].unit or "") == u.Unit(reference[name].unit or "")
        assert table[name].dtype.kind == reference[name].dtype.kind
        # Astropy can choose different storage widths for equal strings.
        # Numeric scientific columns retain their full scalar width.
        if table[name].dtype.kind not in "SU":
            assert table[name].dtype.itemsize == reference[name].dtype.itemsize
    assert metadata == reference_metadata


def model_curve(frequency, names, parameters):
    """Evaluate physical PSD components from their defining equations."""
    values = dict(zip(names, parameters, strict=True))
    frequency = np.asarray(frequency, dtype=float)
    assert np.isfinite(frequency).all() and np.all(frequency > 0)
    result = np.full(frequency.shape, values["noise"], dtype=float)
    if "continuum_amplitude" in values:
        result += values["continuum_amplitude"] * frequency ** (
            -values["continuum_index"]
        )
    if "lorentzian_amplitude" in values:
        half_width_squared = (values["lorentzian_fwhm"] / 2) ** 2
        result += (
            values["lorentzian_amplitude"]
            * half_width_squared
            / ((frequency - values["lorentzian_frequency"]) ** 2 + half_width_squared)
        )
    assert np.isfinite(result).all() and np.all(result > 0)
    return result


def gamma_log_likelihood(power, mean, averages):
    """Full independent Gamma density, including parameter-free constants."""
    return float(
        np.sum(gamma.logpdf(power, a=averages, scale=np.asarray(mean) / averages))
    )


def likelihood_improvement(power, null_mean, alternative_mean, averages):
    """Direct 60-digit density difference avoids nearly nested cancellation."""
    with localcontext() as context:
        context.prec = 60
        total = Decimal(0)
        for observed, null, alternative in zip(
            power, null_mean, alternative_mean, strict=True
        ):
            p, n, a = map(Decimal.from_float, map(float, (observed, null, alternative)))
            total += (n / a).ln() + p * (1 / n - 1 / a)
        result = float(2 * Decimal.from_float(float(averages)) * total)
    assert result >= -1e-7, "An alternative fit fell below its exact nested null"
    return max(0.0, result)


def observed_grid_mask(size, dt, gti):
    """Recover complete-bin GTI membership from aligned physical intervals."""
    mask = np.zeros(size, dtype=bool)
    previous_stop = 0
    for start, stop in np.asarray(gti, dtype=float):
        left, right = int(round(start / dt)), int(round(stop / dt))
        np.testing.assert_allclose(
            [left * dt, right * dt], [start, stop], rtol=0, atol=1e-10
        )
        assert 0 <= previous_stop <= left < right <= size
        mask[left:right] = True
        previous_stop = right
    return mask


def replay_observation(
    recipe,
    time,
    latent_rate,
    counts,
    observed_mask,
    gti,
    rng,
    *,
    events=None,
    latent_initial_state=None,
    latent_final_state=None,
):
    """Reconstruct stationary Gaussian recurrences and all Poisson/event draws.

    The production generator uses real two-coordinate recurrences. This reader
    instead filters independent innovations with scalar real/complex transfer
    functions. Poisson draws use the saved, independently checked float64 rates
    so a harmless final-bit difference in complex arithmetic cannot change a
    discrete draw's algorithm branch.
    """
    time = np.asarray(time, dtype=float)
    latent_rate = np.asarray(latent_rate, dtype=float)
    counts = np.asarray(counts)
    observed_mask = np.asarray(observed_mask)
    size = len(time)
    dt = recipe["dt"]
    assert size == int(round(recipe["duration"] / dt))
    np.testing.assert_array_equal(time, (np.arange(size) + 0.5) * dt)
    assert counts.dtype.kind in "iu" and np.all(counts >= 0)
    assert observed_mask.dtype.kind == "b"
    assert counts.shape == latent_rate.shape == observed_mask.shape == time.shape
    assert np.isfinite(latent_rate).all() and np.all(latent_rate > 0)
    np.testing.assert_array_equal(observed_mask, observed_grid_mask(size, dt, gti))
    names = ["red", "qpo", "poisson", "events"]
    assert rng["stream_order"] == names
    assert isinstance(rng["algorithm"], str) and rng["algorithm"]
    children = np.random.SeedSequence(
        rng["seed"], spawn_key=tuple(rng["stream_key"])
    ).spawn(4)
    streams = {
        name: np.random.Generator(np.random.PCG64(child))
        for name, child in zip(names, children, strict=True)
    }
    for name, stream in streams.items():
        assert stream.bit_generator.state == rng["initial_states"][name]
    red_variance = np.log1p(recipe["red_rms"] ** 2)
    qpo_variance = np.log1p(recipe["qpo_rms"] ** 2)
    phi = np.exp(-dt / recipe["red_timescale"])
    red_innovations = np.empty(size, dtype=float)
    red_innovations[0] = np.sqrt(red_variance) * streams["red"].standard_normal()
    red_innovations[1:] = np.sqrt(
        red_variance * -np.expm1(-2 * dt / recipe["red_timescale"])
    ) * streams["red"].standard_normal(size - 1)
    red = lfilter([1.0], [1.0, -phi], red_innovations)
    qpo_step = (recipe["qpo_fwhm"] * dt) * np.pi
    rho = np.exp(-qpo_step)
    angle = (recipe["qpo_frequency"] * dt) * (2 * np.pi)
    coefficient = rho * complex(np.cos(angle), np.sin(angle))
    first = streams["qpo"].standard_normal(2) * np.sqrt(qpo_variance)
    remaining = streams["qpo"].standard_normal((size - 1, 2))
    qpo_innovations = np.empty(size, dtype=np.complex128)
    qpo_innovations[0] = complex(*first)
    qpo_innovations[1:] = np.sqrt(qpo_variance * -np.expm1(-2 * qpo_step)) * (
        remaining[:, 0] + 1j * remaining[:, 1]
    )
    qpo = lfilter([1.0], [1.0, -coefficient], qpo_innovations)
    expected_rate = recipe["mean_rate"] * np.exp(
        red + qpo.real - (red_variance + qpo_variance) / 2
    )
    np.testing.assert_allclose(latent_rate, expected_rate, rtol=2e-12, atol=1e-12)
    for state, index in ((latent_initial_state, 0), (latent_final_state, -1)):
        if state is not None:
            np.testing.assert_allclose(
                [state["red"], state["qpo_x"], state["qpo_y"]],
                [red[index], qpo[index].real, qpo[index].imag],
                rtol=2e-12,
                atol=1e-12,
            )
    expected_counts = streams["poisson"].poisson(latent_rate * dt, size=size)
    np.testing.assert_array_equal(counts, expected_counts)
    if recipe["generate_events"]:
        assert events is not None
        pieces = []
        for index in np.flatnonzero(observed_mask):
            offsets = np.sort(streams["events"].random(int(counts[index])))
            pieces.append(index * dt + offsets * dt)
        expected_events = np.concatenate(pieces) if pieces else np.empty(0)
        np.testing.assert_array_equal(events, expected_events)
        bins = np.floor(expected_events / dt).astype(np.int64)
        histogram = np.bincount(bins, minlength=size)
        np.testing.assert_array_equal(histogram, np.where(observed_mask, counts, 0))
    else:
        assert events is None
    for name, stream in streams.items():
        assert stream.bit_generator.state == rng["final_states"][name]
    return {
        "gaussian_recurrence_bins_checked": size,
        "poisson_bins_checked": size,
        "event_times_checked": 0 if events is None else len(events),
        "rng_states_checked": 8,
    }


def observation_periodogram(counts, recipe, observed_mask, gti):
    """Direct segment rFFT and common-mean Leahy normalization from counts."""
    counts = np.asarray(counts)
    dt = recipe["dt"]
    segment_bins = int(round(recipe["segment_size"] / dt))
    np.testing.assert_array_equal(
        observed_mask, observed_grid_mask(len(counts), dt, gti)
    )
    segments = []
    for start, stop in np.asarray(gti, dtype=float):
        left, right = int(round(start / dt)), int(round(stop / dt))
        for first in range(left, right - segment_bins + 1, segment_bins):
            segment = counts[first : first + segment_bins]
            if np.sum(segment) == 0:
                raise ValueError("A complete GTI segment has zero total counts")
            segments.append(segment)
    if not segments:
        raise ValueError("No complete GTI segment is available")
    segments = np.asarray(segments, dtype=np.float64)
    coefficients = np.fft.rfft(segments, axis=1)
    frequency = np.fft.rfftfreq(segment_bins, dt)
    keep = np.arange(1, (segment_bins + 1) // 2)
    if segment_bins % 2:
        keep = np.arange(1, segment_bins // 2 + 1)
    # With a common mean, the two averages cancel exactly: 2 * sum FFT power /
    # sum segment photons. This is not an average of individually normalized
    # segment powers when segment photon totals differ.
    power = 2 * np.sum(np.abs(coefficients[:, keep]) ** 2, axis=0) / np.sum(segments)
    return frequency[keep], power, len(segments)


def verify_threshold(threshold, calibration_statistics, calibration_success, alpha):
    """Derive the strict upper-rank rule using exact submitted-float arithmetic."""
    statistics = np.asarray(calibration_statistics, dtype=float)
    success = np.asarray(calibration_success, dtype=bool)
    count = len(statistics)
    assert success.shape == statistics.shape
    probability = Fraction(float(alpha))
    assert Fraction(1, count + 1) <= probability < 1
    position = (count + 1) * (1 - probability)
    rank = -(-position.numerator // position.denominator)
    valid = int(np.count_nonzero(success))
    available = valid == count
    expected_value = float(np.sort(statistics)[rank - 1]) if available else None
    assert threshold["status"] == ("available" if available else "unavailable")
    assert threshold["alpha"] == alpha
    assert threshold["calibration_trials"] == count
    assert threshold["successful_trials"] == valid
    assert threshold["failed_trials"] == count - valid
    assert threshold["rank"] == rank
    assert threshold["value"] == expected_value
    assert threshold["comparison"] == "strict_greater_than"
    assert threshold["method"] == "finite_upper_rank_v1"
    expected_bound = float(Fraction(count + 1 - rank, count + 1))
    assert threshold["exchangeability_bound"] == (expected_bound if available else None)
    if available:
        assert threshold["reason"] is None
    else:
        assert isinstance(threshold["reason"], str) and threshold["reason"].strip()
    return expected_value


def verify_metric(metric, detected, valid):
    """Recompute unconditional denominators and unknown-outcome CP intervals."""
    detected = np.asarray(detected, dtype=bool)
    valid = np.asarray(valid, dtype=bool)
    assert detected.shape == valid.shape and len(valid) > 0
    assert not np.any(detected & ~valid)
    count = len(valid)
    known = int(np.count_nonzero(valid))
    unknown = count - known
    detections = int(np.count_nonzero(detected))
    confidence = metric["confidence"]
    assert confidence == 0.95
    tail = (1 - confidence) / 2
    lower = (
        0.0 if detections == 0 else beta.ppf(tail, detections, count - detections + 1)
    )
    upper_count = detections + unknown
    upper = (
        1.0
        if upper_count == count
        else beta.ppf(1 - tail, upper_count + 1, count - upper_count)
    )
    assert metric["detections"] == detections
    assert metric["valid_trials"] == known
    assert metric["unknown_trials"] == unknown
    assert metric["total_trials"] == count
    assert metric["estimate"] == (None if unknown else detections / count)
    assert metric["status"] == ("incomplete" if unknown else "complete")
    assert metric["method"] == "clopper_pearson_with_unknown_outcomes"
    np.testing.assert_allclose(
        metric["interval"], [lower, upper], rtol=1e-12, atol=1e-14
    )
    return {
        "detections": detections,
        "valid_trials": known,
        "unknown_trials": unknown,
        "total_trials": count,
        "interval": [float(lower), float(upper)],
    }


def verify_fitted_parameters(values, parameters, names):
    """Respect the captured fixed/free scientific protocol for every fit."""
    values = np.asarray(values, dtype=float)
    assert values.shape[-1] == len(names)
    assert np.isfinite(values).all()
    rows = (
        parameters
        if isinstance(parameters, dict)
        else {row["name"]: row for row in parameters}
    )
    for index, name in enumerate(names):
        row = rows[name]
        assert np.all(values[..., index] >= row["lower"]), name
        assert np.all(values[..., index] <= row["upper"]), name
        if row["fixed"]:
            assert np.all(values[..., index] == row["value"]), name


def verify_analytic_null_mle(power, values, parameters):
    """A zero-fixed-continuum Gamma fit has an exact bounded-mean MLE."""
    rows = (
        parameters
        if isinstance(parameters, dict)
        else {row["name"]: row for row in parameters}
    )
    amplitude, noise = rows["continuum_amplitude"], rows["noise"]
    if amplitude["fixed"] and amplitude["value"] == 0 and not noise["fixed"]:
        expected = float(np.clip(np.mean(power), noise["lower"], noise["upper"]))
        np.testing.assert_allclose(values[0], expected, rtol=1e-6, atol=1e-8)
        return 1
    return 0


def verify_recovery_numerics(record, trials):
    """Replay every retained observation and independently assess frozen scores."""
    protocol = record["protocol"]
    recipe = record["recipe"]["effective"]
    axes = record["axes"]
    levels = record["effective_injection_rms"]
    assert levels == protocol["injection_rms"]
    schedule = []
    for role, count in (
        (0, protocol["calibration_trials"]),
        (1, protocol["null_trials"]),
    ):
        schedule.extend((role, -1, trial, 0.0) for trial in range(count))
    for level, amplitude in enumerate(levels):
        schedule.extend(
            (2, level, trial, amplitude)
            for trial in range(protocol["injection_trials"])
        )
    count, bins = len(schedule), len(axes["time"])
    assert protocol["total_trials"] == count
    assert protocol["trajectory_cells"] == 2 * count * bins
    assert protocol["trajectory_cells"] <= 4_000_000
    data = {name: np.asarray(values) for name, values in trials.items()}
    np.testing.assert_array_equal(data["index"], np.arange(count))
    for column, name in enumerate(
        ("role", "injection_index", "trial_index", "qpo_rms")
    ):
        np.testing.assert_array_equal(data[name], [row[column] for row in schedule])
    time = np.asarray(axes["time"], dtype=float)
    mask = np.asarray(axes["observed_mask"])
    assert mask.dtype.kind == "b" and mask.shape == (bins,)
    gti = np.asarray(axes["gti"], dtype=float)
    frequency = np.asarray(axes["freq"], dtype=float)
    segment_bins = int(round(recipe["segment_size"] / recipe["dt"]))
    starts = []
    for start, stop in gti:
        left, right = int(round(start / recipe["dt"])), int(round(stop / recipe["dt"]))
        starts.extend(range(left, right - segment_bins + 1, segment_bins))
    np.testing.assert_array_equal(axes["segment_start_indices"], starts)
    np.testing.assert_array_equal(protocol["segment_start_indices"], starts)
    assert protocol["segments_used"] == len(starts)
    full_frequency = np.fft.fftfreq(segment_bins, recipe["dt"])
    full_frequency = full_frequency[full_frequency > 0]
    selected = np.flatnonzero(
        (full_frequency >= protocol["fit_protocol"]["min_freq"])
        & (full_frequency <= protocol["fit_protocol"]["max_freq"])
    )
    np.testing.assert_array_equal(protocol["selected_frequency_indices"], selected)
    np.testing.assert_array_equal(frequency, full_frequency[selected])
    np.testing.assert_array_equal(protocol["selected_frequency"], frequency)
    assert protocol["n_bins"] == len(frequency)
    assert protocol["normalization"] == "leahy"
    work = count * len(frequency) * protocol["starts"] * protocol["max_iterations"] * 2
    assert protocol["work_estimate"] == work and work <= 500_000_000
    vectors = {
        "counts": ((count, bins), "i"),
        "latent_rate": ((count, bins), "f"),
        "psd_power": ((count, len(frequency)), "f"),
        "segment_totals": ((count, len(starts)), "i"),
        "null_parameters": ((count, len(NULL_NAMES)), "f"),
        "alternative_parameters": ((count, len(ALTERNATIVE_NAMES)), "f"),
    }
    for name, (shape, kind) in vectors.items():
        assert data[name].shape == shape and data[name].dtype.kind == kind, name
        assert data[name].dtype.itemsize == 8 and np.isfinite(data[name]).all(), name
    flags = (
        "generation_success",
        "psd_success",
        "success",
        "detected",
        "decision_valid",
        "localized",
    )
    for name in flags:
        assert data[name].shape == (count,) and data[name].dtype.kind == "b", name
    for name in (
        "index",
        "role",
        "injection_index",
        "trial_index",
        "m",
        "qpo_rms",
        "null_log_likelihood",
        "alternative_log_likelihood",
        "lrt",
        "fitted_centroid_offset_hz",
    ):
        assert data[name].shape == (count,), name
        assert data[name].dtype.itemsize == 8 and np.isfinite(data[name]).all(), name
    generated, psd_valid, success = (
        data["generation_success"],
        data["psd_success"],
        data["success"],
    )
    assert not np.any(success & ~psd_valid) and not np.any(psd_valid & ~generated)
    parameters = protocol["fit_protocol"]["parameters"]
    centroid = parameters["lorentzian_frequency"]
    low, high = (
        (centroid["value"], centroid["value"])
        if centroid["fixed"]
        else (centroid["lower"], centroid["upper"])
    )
    target, tolerance = recipe["qpo_frequency"], protocol["localization_tolerance_hz"]
    assert protocol["target_within_centroid_search"] == (low <= target <= high)
    assert protocol["localization_window_overlaps_search"] == (
        low <= target + tolerance and high >= target - tolerance
    )
    verify_fitted_parameters(data["null_parameters"][success], parameters, NULL_NAMES)
    verify_fitted_parameters(
        data["alternative_parameters"][success], parameters, ALTERNATIVE_NAMES
    )
    for name in (
        "null_parameters",
        "alternative_parameters",
        "null_log_likelihood",
        "alternative_log_likelihood",
        "lrt",
        "fitted_centroid_offset_hz",
    ):
        assert np.all(data[name][~success] == 0), name
    for name in ("psd_power", "m"):
        assert np.all(data[name][~psd_valid] == 0), name
    for name in ("counts", "latent_rate", "segment_totals"):
        assert np.all(data[name][~generated] == 0), name
    states = record["rng"]["trial_states"]
    assert len(states) == count
    assert len(record["fit_diagnostics"]) == count
    assert len(record["generation_diagnostics"]) == count
    namespaces = set()
    replay_bins = replay_states = psd_rows = analytic_mle = physical_rows = 0
    for index, (role, level, trial, amplitude) in enumerate(schedule):
        namespace = (1, role, level + 1, trial)
        state = states[index]
        assert state["seed"] == record["rng"]["seed"]
        assert tuple(state["stream_key"]) == namespace
        assert namespace not in namespaces
        namespaces.add(namespace)
        diagnostics = record["fit_diagnostics"][index]
        assert diagnostics["index"] == index
        if not generated[index]:
            continue
        trial_recipe = {**recipe, "qpo_rms": amplitude, "generate_events": False}
        generation = record["generation_diagnostics"][index]
        replay = replay_observation(
            trial_recipe,
            time,
            data["latent_rate"][index],
            data["counts"][index],
            mask,
            gti,
            state,
            latent_initial_state=generation.get("latent_initial_state"),
            latent_final_state=generation.get("latent_final_state"),
        )
        replay_bins += replay["poisson_bins_checked"]
        replay_states += replay["rng_states_checked"]
        expected_totals = np.array(
            [
                data["counts"][index, start : start + segment_bins].sum()
                for start in starts
            ],
            dtype=np.int64,
        )
        np.testing.assert_array_equal(data["segment_totals"][index], expected_totals)
        try:
            row_frequency, powers, averages = observation_periodogram(
                data["counts"][index], recipe, mask, gti
            )
        except ValueError:
            assert not psd_valid[index]
            continue
        if not psd_valid[index]:
            continue
        np.testing.assert_array_equal(row_frequency[selected], frequency)
        np.testing.assert_allclose(
            data["psd_power"][index], powers[selected], rtol=5e-12, atol=1e-12
        )
        assert data["m"][index] == averages == len(starts)
        psd_rows += 1
        if not success[index]:
            continue
        assert diagnostics["null"]["success"] is True
        assert diagnostics["alternative"]["success"] is True
        null_mean = model_curve(frequency, NULL_NAMES, data["null_parameters"][index])
        alternative_mean = model_curve(
            frequency, ALTERNATIVE_NAMES, data["alternative_parameters"][index]
        )
        # Density checks use the saved powers after a separately checked FFT;
        # this avoids amplifying FFT roundoff in a nearly nested score.
        saved_powers = data["psd_power"][index]
        for name, mean in (("null", null_mean), ("alternative", alternative_mean)):
            expected = gamma_log_likelihood(saved_powers, mean, averages)
            np.testing.assert_allclose(
                data[f"{name}_log_likelihood"][index], expected, rtol=1e-11, atol=1e-8
            )
        expected_score = likelihood_improvement(
            saved_powers, null_mean, alternative_mean, averages
        )
        np.testing.assert_allclose(
            data["lrt"][index], expected_score, rtol=1e-8, atol=1e-8
        )
        analytic_mle += verify_analytic_null_mle(
            saved_powers, data["null_parameters"][index], parameters
        )
        assert data["fitted_centroid_offset_hz"][index] == (
            data["alternative_parameters"][index, 4] - recipe["qpo_frequency"]
        )
        physical_rows += 1
    failed = np.flatnonzero(~success).tolist()
    assert sorted(item["index"] for item in record["failures"]) == failed
    for failure in record["failures"]:
        assert isinstance(failure["stage"], str) and failure["stage"].strip()
        assert isinstance(failure["message"], str) and failure["message"].strip()
    calibration = data["role"] == 0
    cutoff = verify_threshold(
        record["threshold"],
        data["lrt"][calibration],
        success[calibration],
        protocol["alpha"],
    )
    expected_valid = success if cutoff is not None else np.zeros(count, dtype=bool)
    expected_detected = (
        success & (data["lrt"] > cutoff)
        if cutoff is not None
        else np.zeros(count, dtype=bool)
    )
    np.testing.assert_array_equal(data["decision_valid"], expected_valid)
    np.testing.assert_array_equal(data["detected"], expected_detected)
    expected_localized = (
        (data["role"] == 2)
        & expected_detected
        & (
            np.abs(data["fitted_centroid_offset_hz"])
            <= protocol["localization_tolerance_hz"]
        )
    )
    np.testing.assert_array_equal(data["localized"], expected_localized)
    heldout = data["role"] == 1
    metrics = {
        "heldout_null": verify_metric(
            record["metrics"]["heldout_null"],
            data["detected"][heldout],
            expected_valid[heldout],
        ),
        "injected": [],
    }
    assert len(record["metrics"]["injected"]) == len(levels)
    for level, amplitude in enumerate(levels):
        group = (data["role"] == 2) & (data["injection_index"] == level)
        metric = record["metrics"]["injected"][level]
        assert metric["injection_index"] == level and metric["qpo_rms"] == amplitude
        metrics["injected"].append(
            {
                "injection_index": level,
                "qpo_rms": amplitude,
                "detection": verify_metric(
                    metric, data["detected"][group], expected_valid[group]
                ),
                "localized_recovery": verify_metric(
                    metric["localized_recovery"],
                    data["localized"][group],
                    expected_valid[group],
                ),
            }
        )
    return {
        "trials": count,
        "generated_trials": int(generated.sum()),
        "psd_successful_trials": int(psd_valid.sum()),
        "successful_trials": int(success.sum()),
        "failed_trials": len(failed),
        "generation_failures_without_replay": int((~generated).sum()),
        "gaussian_and_poisson_bins_checked": replay_bins,
        "rng_states_checked": replay_states,
        "independent_psd_rows_checked": psd_rows,
        "physical_density_rows_checked": physical_rows,
        "analytic_null_mle_rows_checked": analytic_mle,
        "disjoint_trial_namespaces_checked": len(namespaces),
        "threshold": record["threshold"],
        "metrics": metrics,
    }


def verify_observation_numerics(record, arrays):
    """Check the complete generated realization, ensemble moments and PSD."""
    recipe = record["recipe"]["effective"]
    data = {name: np.asarray(arrays[name]) for name in OBSERVATION_COLUMNS[1:]}
    size = len(data["time"])
    np.testing.assert_array_equal(arrays["index"], np.arange(size))
    assert record["status"] == "generated"
    assert record["rng"]["stream_key"] == [0]
    assert record["rng"]["seed"] == record["settings"]["requested"]["seed"]
    assert record["settings"]["requested"]["recipe"] == record["recipe"]["requested"]
    np.testing.assert_array_equal(
        data["expected_counts"], data["latent_rate"] * recipe["dt"]
    )
    scientific = replay_observation(
        recipe,
        data["time"],
        data["latent_rate"],
        data["counts"],
        data["observed_mask"],
        record["gti"],
        record["rng"],
        events=record["events"],
        latent_initial_state=record["latent_initial_state"],
        latent_final_state=record["latent_final_state"],
    )
    counts, rate, mask = data["counts"], data["latent_rate"], data["observed_mask"]
    diagnostics = record["diagnostics"]
    for name, expected in (
        ("realized_full_counts", int(counts.sum())),
        ("realized_observed_counts", int(counts[mask].sum())),
        ("observed_bins", int(mask.sum())),
        ("gap_bins", int((~mask).sum())),
    ):
        assert diagnostics[name] == expected, name
    for name, expected in (
        ("expected_full_photons", recipe["mean_rate"] * recipe["duration"]),
        ("expected_observed_photons", recipe["mean_rate"] * mask.sum() * recipe["dt"]),
        ("conditional_full_photons", np.sum(rate * recipe["dt"])),
        ("conditional_observed_photons", np.sum(rate[mask] * recipe["dt"])),
        ("sample_rate_mean", np.mean(rate)),
        ("sample_rate_fractional_rms", np.std(rate) / np.mean(rate)),
        ("observed_exposure", mask.sum() * recipe["dt"]),
    ):
        np.testing.assert_allclose(diagnostics[name], expected, rtol=1e-12, atol=1e-12)
    vr, vq = np.log1p(recipe["red_rms"] ** 2), np.log1p(recipe["qpo_rms"] ** 2)
    rate_variance_factor = (
        recipe["red_rms"] ** 2
        + recipe["qpo_rms"] ** 2
        + recipe["red_rms"] ** 2 * recipe["qpo_rms"] ** 2
    )
    mean_count = recipe["mean_rate"] * recipe["dt"]
    log_covariance = vr * np.exp(-recipe["dt"] / recipe["red_timescale"]) + vq * np.exp(
        -np.pi * recipe["qpo_fwhm"] * recipe["dt"]
    ) * np.cos(2 * np.pi * recipe["qpo_frequency"] * recipe["dt"])
    for name, expected in (
        ("rate_mean", recipe["mean_rate"]),
        ("rate_variance", recipe["mean_rate"] ** 2 * rate_variance_factor),
        ("count_mean_per_bin", mean_count),
        ("count_variance_per_bin", mean_count + mean_count**2 * rate_variance_factor),
        ("count_covariance_lag_one", mean_count**2 * np.expm1(log_covariance)),
        ("combined_rate_fractional_rms", np.sqrt(rate_variance_factor)),
    ):
        np.testing.assert_allclose(
            record["theory"][name], expected, rtol=1e-11, atol=1e-12
        )
    snapshot = record["psd"]
    if snapshot["status"] == "available":
        frequency, power, averages = observation_periodogram(
            counts, recipe, mask, record["gti"]
        )
        saved = snapshot["data"]
        np.testing.assert_array_equal(saved["freq"], frequency)
        np.testing.assert_allclose(saved["power"], power, rtol=5e-12, atol=1e-12)
        assert saved["m"] == saved["segments_used"] == averages
        assert saved["norm"] == "leahy" and saved["use_common_mean"] is True
        assert saved["dt"] == recipe["dt"]
        assert (
            saved["n"]
            == saved["segment_bins"]
            == round(recipe["segment_size"] / recipe["dt"])
        )
        assert saved["df"] == 1 / recipe["segment_size"]
        assert snapshot["reason"] is None
        scientific.update(
            independent_psd_bins_checked=len(frequency), segments=averages
        )
    else:
        assert snapshot["status"] == "unavailable" and snapshot["data"] is None
        assert isinstance(snapshot["reason"], str) and snapshot["reason"].strip()
        scientific.update(independent_psd_bins_checked=0, segments=0)
    outputs = record["native_outputs"]
    assert set(outputs) == {"lightcurve", "events", "spectrum"}
    identifiers = {record["result_id"]}
    for role, present, suffix in (
        ("lightcurve", True, "_lc"),
        ("events", recipe["generate_events"], "_events"),
        ("spectrum", snapshot["status"] == "available", "_psd"),
    ):
        identity = outputs[role]
        if present:
            assert set(identity) == {"name", "result_id", "backend_session_id"}
            assert identity["name"] == record["name"] + suffix
            assert identity["result_id"] not in identifiers
            assert identity["backend_session_id"] == record["backend_session_id"]
            identifiers.add(identity["result_id"])
        else:
            assert identity is None
    scientific.update(
        bins=size,
        observed_bins=int(mask.sum()),
        gap_bins=int((~mask).sum()),
        hypothetical_gap_counts=int(counts[~mask].sum()),
        realized_counts=int(counts.sum()),
        observed_counts=int(counts[mask].sum()),
    )
    return scientific


def _preview_indices(size, limit):
    return (
        np.arange(size, dtype=np.int64)
        if size <= limit
        else np.linspace(0, size - 1, limit, dtype=np.int64)
    )


def verify_observation_summary(summary, record, table):
    assert summary["schema"] == "stingray-explorer.simulated-observation-view.v1"
    assert summary["product_schema"] == OBSERVATION_SCHEMA
    excluded = {"schema", "rng", "psd", "events"}
    for name, value in record.items():
        if name not in excluded:
            assert summary[name] == value, name
    display = summary["display"]
    for name in (
        "projected",
        "display_only",
        "export_full_product_available",
        "full_record_verified",
    ):
        assert display[name] is True, name
    assert display["full_data_included"] is False
    assert display["original_bins"] == len(table)
    assert display["original_events"] == (
        0 if record["events"] is None else len(record["events"])
    )
    assert display["event_times_included"] is False and "events" not in summary
    assert display["bin_sampling"] == "evenly_spaced_original_bins_no_sum"
    indices = _preview_indices(len(table), 1024)
    np.testing.assert_array_equal(display["time_indices"], indices)
    for name in OBSERVATION_COLUMNS[1:]:
        np.testing.assert_array_equal(summary[name], np.asarray(table[name])[indices])
    assert summary["rng"] == {
        name: record["rng"][name]
        for name in ("algorithm", "seed", "stream_key", "stream_order")
    }
    if record["psd"]["status"] == "available":
        full_psd = record["psd"]["data"]
        indices = _preview_indices(len(full_psd["freq"]), 512)
        np.testing.assert_array_equal(display["psd_frequency_indices"], indices)
        assert display["original_psd_bins"] == len(full_psd["freq"])
        for name, value in full_psd.items():
            if name in {"freq", "power"}:
                np.testing.assert_array_equal(
                    summary["psd"]["data"][name], np.asarray(value)[indices]
                )
            else:
                assert summary["psd"]["data"][name] == value, name
    else:
        assert summary["psd"] == record["psd"]
        assert display["original_psd_bins"] == 0


def verify_fit_related(path, observation, spectrum_table, parent=None):
    fitted = json.loads(Path(path).read_text())
    if fitted.get("schema") == "stingray-explorer.tabular.v1":
        table, metadata = read_export("json", path)
        fitted = dict(metadata["psd_fit"])
        fitted.update(
            {
                name: np.asarray(table[name])
                for name in ("freq", "power", "model_power", "ratio")
            }
        )
    frequency, power = np.asarray(fitted["freq"]), np.asarray(fitted["power"])
    parent = observation["native_outputs"]["spectrum"] if parent is None else parent
    assert fitted["parent"] == parent
    assert fitted["norm"] == "leahy" and fitted["m"] == observation["psd"]["data"]["m"]
    full_frequency = np.asarray(spectrum_table["freq"])
    indices = np.searchsorted(full_frequency, frequency)
    np.testing.assert_array_equal(frequency, full_frequency[indices])
    np.testing.assert_array_equal(power, np.asarray(spectrum_table["power"])[indices])
    rows = fitted["parameters"]
    names = {
        "constant": ("noise",),
        "power_law_constant": NULL_NAMES,
        "power_law_lorentzian_constant": ALTERNATIVE_NAMES,
    }[fitted["model"]]
    mapping = {row["name"]: row["value"] for row in rows}
    parameters = np.array([mapping[name] for name in names])
    verify_fitted_parameters(parameters, rows, names)
    mean = model_curve(frequency, names, parameters)
    np.testing.assert_allclose(fitted["model_power"], mean, rtol=1e-12, atol=1e-12)
    np.testing.assert_allclose(fitted["ratio"], power / mean, rtol=1e-12, atol=1e-12)
    np.testing.assert_allclose(
        fitted["statistics"]["log_likelihood"],
        gamma_log_likelihood(power, mean, fitted["m"]),
        rtol=1e-11,
        atol=1e-8,
    )
    assert fitted["convergence"]["success"] is True
    report = {
        "fit_result_id": fitted["result_id"],
        "fit_gamma_bins_checked": len(frequency),
    }
    if fitted["model"] == "constant" and not rows[0]["fixed"]:
        expected = np.clip(np.mean(power), rows[0]["lower"], rows[0]["upper"])
        np.testing.assert_allclose(parameters[0], expected, rtol=1e-6, atol=1e-8)
        report["fit_analytic_constant_mle_checked"] = True
    return report


def verify_related_observation(record, arrays, paths):
    report = {}
    parent = {
        name: record[name] for name in ("name", "result_id", "backend_session_id")
    }
    mask = np.asarray(arrays["observed_mask"], dtype=bool)
    spectrum_table = None
    for role in ("lightcurve", "events", "spectrum"):
        if role not in paths:
            continue
        table, metadata = read_export("json", paths[role])
        identity = record["native_outputs"][role]
        assert identity is not None
        if role == "events":
            lineage = metadata["event_lineage"]
            assert lineage["dataset_identity"] == identity
            assert lineage["source_observation"] == parent
            np.testing.assert_array_equal(table["time"], record["events"])
            report["native_event_times_checked"] = len(table)
            if "event_baseline" in paths:
                from verify_pulsar_exports import assert_source_export_continuity, file_receipt

                continuity = assert_source_export_continuity(
                    paths["event_baseline"], paths[role], identity
                )
                assert continuity["native_export_history_available"] is True
                assert continuity["original_export_session_id"] != continuity["restored_export_session_id"]
                report["native_event_export_continuity"] = {
                    **continuity,
                    "reference": file_receipt(paths["event_baseline"]),
                    "restored": file_receipt(paths[role]),
                }
        else:
            captured = metadata["result_identity"]
            assert captured["result_id"] == identity["result_id"]
            assert captured["backend_session_id"] == identity["backend_session_id"]
            assert captured["parameters"]["source_observation"] == parent
            if role == "lightcurve":
                np.testing.assert_array_equal(
                    table["time"], np.asarray(arrays["time"])[mask]
                )
                np.testing.assert_array_equal(
                    table["counts"], np.asarray(arrays["counts"])[mask]
                )
                np.testing.assert_array_equal(metadata["gti"], record["gti"])
                report["native_lightcurve_bins_checked"] = len(table)
            else:
                spectrum_table = table
                saved = record["psd"]["data"]
                np.testing.assert_array_equal(table["freq"], saved["freq"])
                np.testing.assert_array_equal(table["power"], saved["power"])
                assert np.all(np.asarray(table["n_averaged"]) == saved["m"])
                report["native_spectrum_bins_checked"] = len(table)
    fit_parent = record["native_outputs"]["spectrum"]
    if "analysis_spectrum" in paths:
        spectrum_table, metadata = read_export("json", paths["analysis_spectrum"])
        payload = json.loads(Path(paths["analysis_spectrum"]).read_text())
        identity = metadata["result_identity"]
        assert identity["operation"] == "averaged_power_spectrum"
        assert len(identity["inputs"]) == 1
        source = identity["inputs"][0]
        curve = record["native_outputs"]["lightcurve"]
        assert (
            source["kind"] == "lightcurve" and source["result_id"] == curve["result_id"]
        )
        assert source["name"] == curve["name"] and source["n_bins"] == int(mask.sum())
        assert source["dt"] == record["recipe"]["effective"]["dt"]
        fit_parent = {
            "name": payload["object_name"],
            "result_id": identity["result_id"],
            "backend_session_id": identity["backend_session_id"],
        }
        assert (
            fit_parent["result_id"] != record["native_outputs"]["spectrum"]["result_id"]
        )
        assert fit_parent["name"] != record["native_outputs"]["spectrum"]["name"]
        saved = record["psd"]["data"]
        np.testing.assert_array_equal(spectrum_table["freq"], saved["freq"])
        np.testing.assert_array_equal(spectrum_table["power"], saved["power"])
        assert np.all(np.asarray(spectrum_table["n_averaged"]) == saved["m"])
        assert metadata["norm"] == "leahy"
        report.update(
            analysis_spectrum_result_id=fit_parent["result_id"],
            analysis_spectrum_bins_checked=len(spectrum_table),
            analysis_spectrum_lightcurve_id=source["result_id"],
        )
    if "fit" in paths:
        assert spectrum_table is not None, (
            "A related fit requires its original spectrum export"
        )
        report.update(
            verify_fit_related(paths["fit"], record, spectrum_table, fit_parent)
        )
    return report


def verify_recovery_summary(summary, record, table):
    assert summary["schema"] == "stingray-explorer.qpo-recovery-view.v1"
    assert summary["product_schema"] == RECOVERY_SCHEMA
    excluded = {
        "schema",
        "input_snapshot",
        "axes",
        "rng",
        "generation_diagnostics",
        "fit_diagnostics",
        "failures",
    }
    for name, value in record.items():
        if name not in excluded:
            assert summary[name] == value, name
    display = summary["display"]
    for name in (
        "projected",
        "display_only",
        "export_full_product_available",
        "full_record_verified",
    ):
        assert display[name] is True, name
    assert display["full_data_included"] is False
    assert display["trajectory_matrices_included"] is False
    assert display["trial_sampling"] == "evenly_spaced_original_rows_no_aggregation"
    assert display["original_bins"] == len(record["axes"]["time"])
    assert display["original_frequency_bins"] == len(record["axes"]["freq"])
    assert display["original_trials"] == len(table)
    assert display["original_failed_trials"] == len(record["failures"])
    times = _preview_indices(len(record["axes"]["time"]), 1024)
    frequencies = _preview_indices(len(record["axes"]["freq"]), 512)
    trials = _preview_indices(len(table), 512)
    for name, expected in (
        ("time_indices", times),
        ("frequency_indices", frequencies),
        ("trial_indices", trials),
    ):
        np.testing.assert_array_equal(display[name], expected)
    for name in ("time", "observed_mask"):
        np.testing.assert_array_equal(
            summary["axes"][name], np.asarray(record["axes"][name])[times]
        )
    np.testing.assert_array_equal(
        summary["axes"]["freq"], np.asarray(record["axes"]["freq"])[frequencies]
    )
    assert summary["axes"]["gti"] == record["axes"]["gti"]
    scalar_names = (*RECOVERY_INTEGERS, *RECOVERY_BOOLEANS, *RECOVERY_FLOATS)
    assert set(summary["trials"]) == set(scalar_names)
    for name in scalar_names:
        np.testing.assert_array_equal(
            summary["trials"][name], np.asarray(table[name])[trials]
        )
    assert summary["failures"] == [
        item for item in record["failures"] if item["index"] in trials
    ]
    assert summary["rng"] == {
        name: record["rng"][name]
        for name in ("algorithm", "seed", "namespace_convention")
    }
    for name in ("input_snapshot", "generation_diagnostics", "fit_diagnostics"):
        assert name not in summary


def verify_recovery_columns(table, metadata):
    assert table.colnames == list(RECOVERY_COLUMNS)
    for name in RECOVERY_COLUMNS:
        expected_kind = (
            "b"
            if name in RECOVERY_BOOLEANS
            else "i"
            if name in RECOVERY_INTEGERS or name in {"counts", "segment_totals"}
            else "f"
        )
        assert table[name].dtype.kind == expected_kind, name
        if expected_kind != "b":
            assert table[name].dtype.itemsize == 8, name
        unit = (
            "ct"
            if name in {"counts", "segment_totals"}
            else "ct/s"
            if name == "latent_rate"
            else "Hz"
            if name == "fitted_centroid_offset_hz"
            else ""
        )
        assert u.Unit(table[name].unit or "") == u.Unit(unit), name
    assert metadata["parameter_columns"] == {
        "null_parameters": [{"name": name, "unit": ""} for name in NULL_NAMES],
        "alternative_parameters": [
            {
                "name": name,
                "unit": "Hz"
                if name in {"lorentzian_frequency", "lorentzian_fwhm"}
                else "",
            }
            for name in ALTERNATIVE_NAMES
        ],
    }


def verify_recovery_source(record, related_paths):
    parent = record["parent_observation"]
    snapshot = record["input_snapshot"]
    assert record["settings"]["requested"]["observation_name"] == parent["name"]
    assert (
        record["settings"]["requested"]["expected_observation_id"]
        == parent["result_id"]
    )
    assert record["result_id"] != parent["result_id"]
    assert record["provenance"]["parent_observation"] == parent
    assert snapshot["observation_recipe"]["requested"] == record["recipe"]["requested"]
    for name in ("result_id", "backend_session_id"):
        assert snapshot["observation_identity"][name] == parent[name]
    digest = snapshot["observation_digest"]
    assert len(digest) == 64 and all(
        character in "0123456789abcdef" for character in digest
    )
    if "observation" not in related_paths:
        return {}
    table, metadata = read_export("json", related_paths["observation"])
    observation = metadata["simulated_observation"]
    assert observation["schema"] == OBSERVATION_SCHEMA
    assert {name: observation[name] for name in parent} == parent
    assert snapshot["observation_identity"] == metadata["result_identity"]
    assert snapshot["observation_recipe"] == observation["recipe"]
    assert record["recipe"]["effective"] == {
        **observation["recipe"]["effective"],
        "generate_events": False,
    }
    arrays = {name: np.asarray(table[name]) for name in table.colnames}
    checks = verify_observation_numerics(observation, arrays)
    checks.update(verify_related_observation(observation, arrays, related_paths))
    return {
        "source_result_id": parent["result_id"],
        "parent_observation_checks": checks,
    }


def validate_exports(baseline_path, summary_path, paths, *, related_paths=None):
    """Validate complete pre-save science and exact fresh-reopened exports."""
    table, metadata = read_export("json", baseline_path)
    related_paths = {} if related_paths is None else dict(related_paths)
    if "simulated_observation" in metadata:
        record = metadata["simulated_observation"]
        assert record["schema"] == OBSERVATION_SCHEMA
        assert table.colnames == list(OBSERVATION_COLUMNS)
        units = {
            "index": "",
            "time": "s",
            "latent_rate": "ct/s",
            "expected_counts": "ct",
            "counts": "ct",
            "observed_mask": "",
        }
        for name in OBSERVATION_COLUMNS:
            assert u.Unit(table[name].unit or "") == u.Unit(units[name]), name
            expected_kind = (
                "i"
                if name in {"index", "counts"}
                else "b"
                if name == "observed_mask"
                else "f"
            )
            assert table[name].dtype.kind == expected_kind, name
            if expected_kind != "b":
                assert table[name].dtype.itemsize == 8, name
        arrays = {name: np.asarray(table[name]) for name in table.colnames}
        scientific = verify_observation_numerics(record, arrays)
        scientific.update(verify_related_observation(record, arrays, related_paths))
        if summary_path is not None:
            verify_observation_summary(
                json.loads(Path(summary_path).read_text()), record, table
            )
    else:
        record = metadata["qpo_recovery"]
        assert record["schema"] == RECOVERY_SCHEMA
        verify_recovery_columns(table, metadata)
        assert record["rng"]["seed"] == record["settings"]["requested"]["seed"]
        assert record["settings"]["effective"] == {
            "protocol": record["protocol"],
            "seed": record["rng"]["seed"],
        }
        scientific = verify_recovery_numerics(
            record, {name: np.asarray(table[name]) for name in table.colnames}
        )
        assert record["status"] == (
            "complete"
            if scientific["failed_trials"] == 0
            and record["threshold"]["status"] == "available"
            else "incomplete"
        )
        scientific.update(verify_recovery_source(record, related_paths))
        if summary_path is not None:
            verify_recovery_summary(
                json.loads(Path(summary_path).read_text()), record, table
            )
    for name, value in metadata["result_identity"].items():
        assert record[name] == value, name
    reports = []
    for kind, path in paths.items() if isinstance(paths, dict) else paths:
        reopened, reopened_metadata = read_export(kind, path)
        assert_exact_export(table, metadata, reopened, reopened_metadata)
        reports.append(
            {
                "format": kind,
                "rows": len(reopened),
                "full_numeric_columns_exact": True,
                "complete_metadata_exact": True,
            }
        )
    return {
        "status": "passed",
        "schema": record["schema"],
        "result_id": record["result_id"],
        **scientific,
        "exports": reports,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", required=True, type=Path)
    parser.add_argument("--summary", type=Path)
    parser.add_argument("--related", action="append", default=[])
    parser.add_argument("--export", action="append", required=True)
    arguments = parser.parse_args()
    exports = [
        (kind, Path(path))
        for kind, path in (value.split("=", 1) for value in arguments.export)
    ]
    related = dict(value.split("=", 1) for value in arguments.related)
    print(
        json.dumps(
            validate_exports(
                arguments.baseline, arguments.summary, exports, related_paths=related
            )
        )
    )
