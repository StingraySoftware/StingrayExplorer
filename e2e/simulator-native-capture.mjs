/** Compare a native simulator response with the measured-rate reference. */
import assert from 'node:assert/strict';

function subset(actual, expected) {
  return Object.fromEntries(Object.keys(expected).map(key => [key, actual[key]]));
}

function closeField(actual, expected, field, label, rtol, atol) {
  const left = Array.isArray(actual[field]) ? actual[field] : [actual[field]];
  const right = Array.isArray(expected[field]) ? expected[field] : [expected[field]];
  assert.equal(Array.isArray(actual[field]), Array.isArray(expected[field]), label);
  assert.equal(left.length, right.length, label);
  let maxAbsoluteDifference = 0;
  for (const [index, reference] of right.entries()) {
    const value = left[index];
    assert.ok(Number.isFinite(value) && Number.isFinite(reference), `${label}[${index}] must be finite`);
    const difference = Math.abs(value - reference);
    assert.ok(difference <= atol + rtol * Math.abs(reference), `${label}[${index}]: ${value} versus ${reference}`);
    maxAbsoluteDifference = Math.max(difference, maxAbsoluteDifference);
  }
  // Compare every other value and the original nested shape exactly below.
  actual[field] = expected[field];
  return { maxAbsoluteDifference, rtol, atol };
}

export function compareObservationCapture(actual, expected, crossAbi = false) {
  const comparable = structuredClone(subset(actual, expected));
  const differences = {};
  if (crossAbi) {
    // Same bounds used by the independent latent-process replay and Fourier
    // reader in check_simulator_exports.py. Counts, masks, axes, warnings,
    // display and segmentation remain exact.
    differences.latent_rate = closeField(comparable, expected, 'latent_rate', 'latent_rate', 2e-12, 1e-12);
    differences.power = closeField(comparable.psd.data, expected.psd.data, 'power', 'psd.data.power', 5e-12, 1e-12);
  }
  assert.deepEqual(comparable, expected);
  return differences;
}

export function compareRecoveryCapture(actual, expected, crossAbi = false, { rendererReference = false } = {}) {
  const comparable = structuredClone(subset(actual, expected));
  const differences = {};
  if (crossAbi) {
    // Independent Gamma-density, likelihood ratio, and CP interval tolerances
    // from check_simulator_exports.py. Preserve all discrete outcomes,
    // failures, calibration rank, localization and trial assignments exactly.
    for (const field of ['null_log_likelihood', 'alternative_log_likelihood']) {
      differences[field] = closeField(comparable.trials, expected.trials, field, `trials.${field}`, 1e-11, 1e-8);
    }
    // The historical renderer reference uses the stricter Python renderer
    // acceptance bounds and retains its exact confidence interval values.
    const scoreRtol = rendererReference ? 1e-9 : 1e-8;
    differences.lrt = closeField(comparable.trials, expected.trials, 'lrt', 'trials.lrt', scoreRtol, 1e-8);
    // The independently verified Linux search retains identical decisions
    // while the fitted continuous centroid differs by up to 3.97e-8 Hz
    // across architectures. This precision is far finer than the 0.125 Hz
    // Fourier grid and 0.5 Hz localization rule, which stays exact below.
    const centroidFixed = actual.settings.requested.parameters.lorentzian_frequency.fixed;
    assert.equal(typeof centroidFixed, 'boolean');
    if (!centroidFixed) differences.centroidOffset = closeField(comparable.trials, expected.trials, 'fitted_centroid_offset_hz',
      'trials.fitted_centroid_offset_hz', 0, 1e-7);
    differences.threshold = closeField(comparable.threshold, expected.threshold, 'value', 'threshold.value', scoreRtol, 1e-8);
    if (!rendererReference) {
      differences.heldoutInterval = closeField(comparable.metrics.heldout_null, expected.metrics.heldout_null, 'interval', 'held-out interval', 1e-12, 1e-14);
      differences.injectedIntervals = expected.metrics.injected.map((metric, index) => {
        const actualMetric = comparable.metrics.injected[index];
        return {
          detection: closeField(actualMetric, metric, 'interval', `injection ${index} detection interval`, 1e-12, 1e-14),
          localized: closeField(actualMetric.localized_recovery, metric.localized_recovery, 'interval', `injection ${index} localization interval`, 1e-12, 1e-14),
        };
      });
    }
  }
  assert.deepEqual(comparable, expected);
  return differences;
}
