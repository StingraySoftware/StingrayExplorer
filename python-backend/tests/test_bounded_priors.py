"""Location-scale priors checked against independent normalized quadrature."""

import numpy as np
import pytest
from scipy.integrate import quad
from scipy.stats import cauchy, norm

from models.posterior import PsdPrior
from services.psd_posterior_math import (
    inverse_prior_transform,
    log_prior,
    prior_transform,
    validate_priors,
)


def definition(kind, **changes):
    return {**dict(kind=kind, lower=0.1, upper=4.0, location=1.6, scale=0.7), **changes}


@pytest.mark.parametrize(
    "kind,law", [("truncated_normal", norm), ("truncated_cauchy", cauchy)]
)
@pytest.mark.parametrize("location", [0.1, 1.6, 4.0])
def test_location_scale_priors_are_normalized_and_invertible(kind, law, location):
    prior = definition(kind, location=location)
    params = {"noise": {"value": 2.0, "fixed": False}}
    priors = validate_priors("constant", params, {"noise": prior})
    assert priors["noise"] == PsdPrior.model_validate(prior).model_dump() == prior
    lower, upper = prior["lower"], prior["upper"]
    unit = np.array([0.0, 1e-8, 0.02, 0.2, 0.5, 0.9, 1 - 1e-8, 1.0])[:, None]
    physical = prior_transform(unit, priors)
    assert physical[0, 0] == lower and physical[-1, 0] == upper
    assert np.all(np.diff(physical.ravel()) > 0)
    np.testing.assert_allclose(
        inverse_prior_transform(physical, priors), unit, atol=1e-14, rtol=0
    )
    distribution = law(loc=location, scale=prior["scale"])
    normalization = quad(distribution.pdf, lower, upper, epsabs=1e-14)[0]
    expected = distribution.logpdf(physical.ravel()) - np.log(normalization)
    np.testing.assert_allclose(log_prior(physical, priors), expected, atol=1e-13)
    for x, u in zip(physical.ravel(), unit.ravel()):
        assert quad(distribution.pdf, lower, x)[0] / normalization == pytest.approx(
            u, abs=1e-12
        )
    assert np.all(np.isneginf(log_prior([[0.0], [5.0]], priors)))


@pytest.mark.parametrize(
    "changes",
    [
        dict(scale=0),
        dict(location=4.01),
        dict(scale=True),
        dict(location=np.nan),
        dict(scale=1e-30),
        dict(scale=None),
        dict(kind="uniform"),
    ],
)
def test_incomplete_or_unrepresentable_prior_is_refused(changes):
    prior = {**definition("truncated_normal"), **changes}
    with pytest.raises(ValueError):
        PsdPrior.model_validate(prior)
    with pytest.raises(ValueError):
        validate_priors(
            "constant", {"noise": {"value": 2.0, "fixed": False}}, {"noise": prior}
        )


@pytest.mark.parametrize("kind", ["truncated_normal", "truncated_cauchy"])
def test_widely_truncated_tail_matches_independent_reference(kind):
    priors = {"noise": definition(kind, lower=-1e8, location=0.0, scale=1.0, upper=1e8)}
    x = prior_transform([[1.0e-13], [1.0 - 1.0e-13]], priors)
    law = norm if kind == "truncated_normal" else cauchy
    expected = law.ppf(law.cdf(-1e8) + 1.0e-13 * (1 - 2 * law.cdf(-1e8)))
    assert x[0, 0] == pytest.approx(expected, rel=1e-12)
    # The binary64 upper coordinate is farther from 1 than 1e-13 is from 0.
    # A Cauchy tail near 1e8 amplifies that difference to almost one unit.
    upper_tail = 1.0 - (1.0 - 1.0e-13)
    expected_upper = law.isf(law.sf(1e8) + upper_tail * (1 - 2 * law.sf(1e8)))
    assert x[1, 0] == pytest.approx(expected_upper, rel=1e-12)
    np.testing.assert_allclose(
        inverse_prior_transform(x, priors)[0, 0], 1.0e-13, rtol=2e-10, atol=0
    )


def test_assessment_accepts_normal_prior_after_verified_sampling():
    from services.psd_assessment_math import validate_assessment_inputs
    from tests.test_psd_assessment_scientific import _m82_band, _real_parent_inputs

    prior = definition(
        "truncated_normal", location=2.0, lower=0.1, upper=4.0, scale=0.5
    )
    parents = _real_parent_inputs(*_m82_band(), priors={"noise": prior})
    validate_assessment_inputs(*parents)
