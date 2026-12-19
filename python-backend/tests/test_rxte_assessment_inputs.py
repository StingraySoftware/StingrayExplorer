"""Direct assessment admission and stationarity on real RXTE PCA fits."""

from copy import deepcopy

from astropy.utils.masked import Masked
import numpy as np
import pytest

from services.psd_assessment_math import (
    NULL_PARAMETER_ORDER, validate_assessment_inputs, validate_refit_stationarity,
)
from tests.test_assessment_auth_identity import create_canonical_inputs


@pytest.fixture(scope="module")
def records():
    data = create_canonical_inputs()["records"]
    parents = [data[k] for k in ("null_fit", "alternative_fit", "null_posterior")]
    validate_assessment_inputs(*parents)
    return parents


@pytest.mark.parametrize("index", [1, 2], ids=["alternative", "posterior"])
@pytest.mark.parametrize("key", ["freq", "power"])
@pytest.mark.parametrize("masked", [np.ma.array, Masked], ids=["numpy", "astropy"])
def test_missing_assessment_measurements_do_not_match_original(records, index, key, masked):
    parents = deepcopy(records)
    peak = np.argmax(parents[0]["power"])
    field = parents[index][key]
    parents[index][key] = masked(field, mask=field == field[peak])
    with pytest.raises(ValueError, match="mask"):
        validate_assessment_inputs(*parents)


def test_refit_requires_the_actual_noise_estimate(records):
    fit = records[0]
    vector = np.array([row["value"] for row in fit["parameters"]])
    assert [row["name"] for row in fit["parameters"]] == list(NULL_PARAMETER_ORDER)
    args = (fit["freq"], fit["power"], fit["m"], fit["model"],
            fit["settings"]["requested"]["parameters"])
    validate_refit_stationarity(*args, vector, fit["convergence"])
    with pytest.raises(ValueError, match="mask"):
        validate_refit_stationarity(
            *args, Masked(vector, mask=vector == vector[0]), fit["convergence"]
        )
