"""Never disclose or analyze the backing values of withheld RXTE bins."""

from astropy.table import Table
from astropy.utils.masked import Masked
import numpy as np
import pytest

from services.spectrum_products import spectrum_projection, spectrum_table
from services.spectrum_service import SpectrumService
from services.state_manager import StateManager
from tests.mission_rxte import load_observation
from tests.mission_session import grant, grant_session as grant_session
from tests.test_rxte_spectrum_rebin import selection


def withheld(cross=True, column="power"):
    state, direct = selection(cross, 8.)
    obj = state.get_spectrum_data("original")
    values = getattr(obj, column)
    missing = np.abs(direct.power) == np.abs(direct.power).max()
    assert missing.sum() == 1
    setattr(obj, column, Masked(values, mask=missing))
    return state, direct, missing


@pytest.mark.parametrize("cross", [False, True])
def test_hidden_power_stays_missing_in_table_and_projection(cross):
    state, direct, missing = withheld(cross)
    obj = state.get_spectrum_data("original")
    view = spectrum_projection(obj)
    table = spectrum_table(obj)
    assert view["power"][missing.argmax()] is None
    if cross:
        assert view["power_phase"][missing.argmax()] is None
        for key in ("power_real", "power_imag", "power_magnitude", "power_phase"):
            np.testing.assert_array_equal(np.ma.getmaskarray(table[key]), missing)
        power = table["power_real"] + 1j * table["power_imag"]
    else:
        np.testing.assert_array_equal(np.ma.getmaskarray(table["power"]), missing)
        power = table["power"]
    np.testing.assert_array_equal(power[~missing], direct.power[~missing])


@pytest.mark.parametrize("column", ["freq", "power", "power_err", "unnorm_power"])
def test_hidden_m82_bins_never_contribute_to_rebin(column):
    state, _, _ = withheld(False, column)
    result = SpectrumService(state).rebin_spectrum("original", 2., output_name="groups")
    assert not result["success"] and "mask" in result["message"].lower()
    assert state.get_spectrum_data("groups") is None


@pytest.mark.parametrize("column", ["dyn_ps", "time", "freq"])
def test_unavailable_m82_grid_coordinate_is_not_exported(column):
    state = StateManager()
    load_observation(state)
    response = SpectrumService(state).create_dynamical_power_spectrum(
        "m82", .125, 8., output_name="dynamic"
    )
    assert response["success"], response["message"]
    obj = state.get_spectrum_data("dynamic")
    values = getattr(obj, column)
    setattr(obj, column, Masked(values, mask=values == np.max(values)))
    with pytest.raises(ValueError, match="mask"):
        spectrum_table(obj)


def test_rxte_masked_component_error_roundtrip(grant_session, tmp_path):
    grant_session.submit(_export, tmp_path).result()


def _export(tmp_path):
    from services.io_utility_service import IOUtilityService
    from services.project_service import ProjectService

    state, direct, missing = withheld(column="power_err")
    product = state.get_spectrum_data("original")
    project = tmp_path / "m82.srproj"
    saved = ProjectService(state).save(str(project), grant(project, "write"), {})
    assert saved["success"], saved["message"]
    target = StateManager()
    opened = ProjectService(target).reopen(str(project), grant(project, "read"))
    assert opened["success"], opened["message"]
    obj = target.get_spectrum_data("original")
    np.testing.assert_array_equal(np.ma.getmaskarray(obj.power_err), missing)
    path = tmp_path / "cross.ecsv"
    exported = IOUtilityService(target).export_object(
        "spectrum", "original", "ecsv", str(path), grant(path, "write"),
        expected_result_id=product.result_identity["result_id"],
    )
    assert exported["success"], exported["message"]
    table = Table.read(path, format="ascii.ecsv")
    for part in ("real", "imag"):
        errors = table["power_err_" + part]
        np.testing.assert_array_equal(np.ma.getmaskarray(errors), missing)
        np.testing.assert_array_equal(errors[~missing], getattr(direct.power_err, part)[~missing])
        np.testing.assert_array_equal(table["power_" + part], getattr(direct.power, part))


@pytest.mark.parametrize("masked", [False, True])
def test_cross_renormalization_honors_measured_error_provenance(masked):
    from services.cross_products import CrossNormalization, CrossProductService
    from tests.test_rxte_spectrum_rebin import rebin

    state, _ = selection(True, 8.)
    child = rebin(state, 2.)
    if masked:
        child.power_err = np.ma.masked_equal(child.power_err, child.power_err[0])
    request = CrossNormalization(
        name="grouped", expected_result_id=child.result_identity["result_id"],
        norm="abs", output_name="absolute",
    )
    response = CrossProductService(state).renormalize_cross(request)
    converted = state.get_spectrum_data("absolute")
    if masked:
        assert not response["success"] and "mask" in response["message"].lower()
        assert converted is None
        return
    assert response["success"], response["message"]
    scale = np.sqrt(child.nphots1 * child.nphots2) / 8.
    np.testing.assert_allclose(converted.power_err, child.power_err * scale, rtol=2e-13)
    assert "separately" in spectrum_table(converted).meta["uncertainty_convention"]
