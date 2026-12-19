"""Withhold measured RXTE bins and samples from their actual posterior."""

from copy import deepcopy

from astropy.utils.masked import Masked
import numpy as np
import pytest
from scipy.stats import gamma, loguniform

from services.posterior_products import validate_psd_posterior
from services.posterior_service import PosteriorService, compute_psd_posterior
from services.psd_assessment_math import highest_outlier
from services.psd_posterior_math import (
    chain_diagnostics, log_prior, posterior_predictive, sample_psd_posterior,
)
from tests.test_posterior_service import body, state as state  # noqa: F401


def omit(array):
    mask = np.asarray(array) == np.max(array)
    assert np.any(mask) and not np.all(mask)
    return Masked(array, mask=mask)


@pytest.fixture
def observed(state):
    service = PosteriorService(state)
    payload = service._prepare(body(state))
    outcome = compute_psd_posterior(payload)
    assert outcome["success"], outcome
    return payload["parent_fit"], outcome["record"]


def test_rxte_physical_posterior_densities(observed):
    fit, record = observed
    samples = record["chain"][:, :, 0]
    assert samples.shape == (40, 8)
    prior = loguniform.logpdf(samples, .1, 10)
    likelihood = gamma.logpdf(fit["power"], 12, scale=samples[:, :, None] / 12).sum(axis=2)
    for field, expected in (("log_likelihood", likelihood), ("log_prior", prior),
                            ("log_posterior", likelihood + prior)):
        np.testing.assert_allclose(record[field], expected, atol=1e-11, rtol=0)


@pytest.mark.parametrize("stage", [
    "sample", "prior", "diagnostics", "acceptance", "predictive", "outlier",
    "saved_chain", "saved_density",
])
def test_withheld_bin_or_chain_element_cannot_enter_inference(observed, stage):
    fit, record = observed
    chain = record["chain"]
    names = record["parameter_order"]
    acceptance = np.asarray(record["diagnostics"]["acceptance_fraction"])
    with pytest.raises(ValueError, match="(?i)mask"):
        if stage == "sample":
            sample_psd_posterior(
                fit["freq"], omit(fit["power"]), fit["m"], fit["model"], fit["parameters"],
                record["priors"], walkers=8, warmup_steps=20, sample_steps=40,
                seed=223, predictive_draws=32,
            )
        elif stage == "prior":
            log_prior(omit(chain), record["priors"], names)
        elif stage == "diagnostics":
            chain_diagnostics(omit(chain), names, acceptance)
        elif stage == "acceptance":
            chain_diagnostics(chain, names, omit(acceptance))
        elif stage == "predictive":
            posterior_predictive(fit["freq"], fit["model"], fit["parameters"], names,
                                 omit(chain), fit["m"], draws=32, seed=223)
        elif stage == "outlier":
            highest_outlier(omit(fit["power"]), fit["model_power"], fit["m"], fit["freq"])
        else:
            saved = deepcopy(record)
            field = "chain" if stage == "saved_chain" else "log_likelihood"
            saved[field] = omit(saved[field])
            validate_psd_posterior(saved)


@pytest.mark.parametrize("conversion", [complex, bool, str])
def test_walker_acceptance_requires_real_numbers(observed, conversion):
    _, record = observed
    fractions = np.asarray(record["diagnostics"]["acceptance_fraction"])
    corrupted = fractions.astype(conversion)
    if conversion is complex:
        corrupted.imag = fractions
    with pytest.raises(ValueError, match="(?i)acceptance"):
        chain_diagnostics(record["chain"], record["parameter_order"], corrupted)


@pytest.mark.parametrize("change", ["missing_changes", "half_proposal", "stuck_fraction"])
def test_provisional_posterior_keeps_verifiable_walker_counts(observed, change):
    _, record = observed
    assert record["diagnostics"]["status"] == "insufficient"
    assert validate_psd_posterior(record) is record
    damaged = deepcopy(record)
    chain = damaged["chain"]
    steps, walkers, _ = chain.shape
    changed = np.any(chain[1:] != chain[:-1], axis=2).sum(axis=0)
    index = int(np.argmax(changed))
    assert changed[index] > 1
    diagnostics = damaged["diagnostics"]
    fractions = diagnostics["acceptance_fraction"]
    if change == "missing_changes":
        fractions[index] = (changed[index] - 1) / steps
    elif change == "half_proposal":
        fractions[index] = (changed[index] + 0.5) / steps
    else:
        row = diagnostics["per_parameter"][0]
        assert row["stuck_walker_fraction"] == 0
        row["stuck_walker_fraction"] = 1 / walkers
    with pytest.raises(ValueError, match="(?i)acceptance|stuck"):
        validate_psd_posterior(damaged)
