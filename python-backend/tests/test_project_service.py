"""Real project round trips and transactional failure regressions."""

import json
import numpy as np
import pytest
from stingray import AveragedCrossspectrum, Crossspectrum
from services.project_service import ProjectService, encode, decode
from services.spectrum_service import SpectrumService
from services.state_manager import StateManager
from tests.mission_rxte import OBSERVATION, SHA256, reference_events
from tests.mission_session import grant, grant_session as grant_session


def test_project_roundtrip_retains_inputs_complex_results_and_rebin(
    tmp_path, grant_session
):
    grant_session.submit(_round_trip, tmp_path).result()


def _bands():
    events = reference_events()
    return tuple(
        events.filter_energy_range(band, use_pi=True) for band in ((0, 64), (64, 256))
    )


def _round_trip(tmp_path):
    state = StateManager()
    bands = _bands()
    for name, photons in zip(("a", "b"), bands, strict=True):
        assert isinstance(photons.mjdref, np.longdouble)
        state.add_event_data(name, photons)
    result = SpectrumService(state_manager=state).create_cross_spectrum(
        "a", "b", 0.125, output_name="cross"
    )
    assert result["success"], result
    path = tmp_path / "project.srproj"
    renderer = {"Cross spectrum": {"result": result["data"], "settings": {"dt": 0.125}}}
    workspace = {
        "version": 1,
        "fields": {
            "QuickLook/PowerSpectrum:dt": "unfinished.",
            "selected": "a",
            "logX": False,
        },
        "path": "/quicklook/power-spectrum",
        "preferences": {"logPanelOpen": True, "rightToolbarCollapsed": False},
    }
    saved = ProjectService(state_manager=state).save(
        str(path), grant(path, "write"), renderer, workspace
    )
    assert saved["success"], saved
    archived = path.read_bytes()
    target = StateManager()
    opened = ProjectService(state_manager=target).reopen(str(path), grant(path, "read"))
    assert opened["success"], opened
    assert opened["data"]["renderer"] == renderer
    assert opened["data"]["workspace"] == workspace
    for name in ("a", "b"):
        assert target.get_event_identity(name) == state.get_event_identity(name)
        for field in ("time", "gti", "pi", "energy", "detector_id", "mjdref", "timesys", "timeref"):
            np.testing.assert_array_equal(
                getattr(target.get_event_data(name), field),
                getattr(state.get_event_data(name), field),
            )
    old, new = state.get_spectrum_data("cross"), target.get_spectrum_data("cross")
    for field in ("freq", "power", "power_err", "unnorm_power", "unnorm_power_err"):
        np.testing.assert_array_equal(getattr(old, field), getattr(new, field))
    assert old.result_identity == new.result_identity
    start = bands[0].gti[0, 0]
    direct = Crossspectrum.from_events(
        *bands, dt=0.125, norm="leahy", gti=np.array([[start, start + 99]])
    )
    for field in ("freq", "power", "power_err", "unnorm_power", "unnorm_power_err"):
        np.testing.assert_array_equal(getattr(new, field), getattr(direct, field))
    edges = bands[0].gti[0, 0] + np.arange(793) / 8
    a, b = [np.diff(np.searchsorted(band.time, edges)) for band in bands]
    assert (a.sum(), b.sum()) == (1781, 1634)
    left, right = [np.fft.rfft(row)[1:-1] for row in (a, b)]
    power = 2 * left.conj() * right / np.sqrt(a.sum() * b.sum())
    np.testing.assert_allclose(new.power, power, atol=1e-12, rtol=1e-12)
    rebinned = SpectrumService(state_manager=target).rebin_spectrum(
        "cross",
        2,
        output_name="derived",
        expected_result_id=new.result_identity["result_id"],
    )
    assert rebinned["success"], rebinned
    output = target.get_spectrum_data("derived")
    reference = direct.rebin(f=2)
    for field in ("freq", "power", "unnorm_power"):
        np.testing.assert_array_equal(getattr(output, field), getattr(reference, field))
    np.testing.assert_allclose(
        output.power, power[:394].reshape(-1, 2).mean(axis=1), atol=1e-12, rtol=1e-12
    )
    # Stingray's direct linear rebin squares complex uncertainties together.
    # The explorer instead groups the independent real and imaginary standard
    # errors by component, as recorded with the derived result.
    assert len(output.freq) == 197
    for field in ("power_err", "unnorm_power_err"):
        parent = getattr(direct, field)
        measured = getattr(output, field)
        for component in ("real", "imag"):
            pairs = getattr(parent, component)[:394].reshape(-1, 2)
            expected = np.sqrt(np.sum(pairs**2, axis=1)) / 2
            np.testing.assert_allclose(
                getattr(measured, component), expected, atol=1e-13, rtol=2e-13
            )
        np.testing.assert_array_equal(
            getattr(target.get_spectrum_data("cross"), field), parent
        )
    assert output.result_identity["parameters"]["complex_error_propagation"] == "component_quadrature"
    assert output.result_identity["provenance"]["parent_result"]["result_id"] == (
        new.result_identity["result_id"]
    )
    assert (
        "Real and imaginary errors are propagated separately in quadrature "
        "assuming independent input frequency bins."
    ) in rebinned["warnings"]
    assert not ProjectService(state_manager=target).reopen(
        str(path), grant(path, "read")
    )["success"]
    assert not ProjectService(state_manager=state).save(
        str(path), grant(path, "write"), renderer
    )["success"]
    assert path.read_bytes() == archived


@pytest.mark.parametrize(
    "bad",
    [
        {"$object": "os.system", "attributes": {"$dict": {}}},
        {"$array": "invalid"},
        {"$unknown": 1},
    ],
)
def test_unsupported_encodings_are_rejected(bad):
    encoded = encode(reference_events())
    encoded["attributes"] = bad
    with pytest.raises((ValueError, TypeError)):
        decode(encoded)


def test_grants_excluded_and_numeric_dtypes_preserved(grant_session):
    grant_session.submit(_check_grant_exclusion).result()


def _check_grant_exclusion():
    # Retain every bit of the actual file digest, including high unsigned bits.
    reference_events()
    words = np.frombuffer(bytes.fromhex(SHA256), dtype="<u8").astype(np.uint64)
    assert np.any(words > np.iinfo(np.int64).max)
    capability = grant(OBSERVATION, "read")
    encoded = encode(
        {"grant": capability, "nested": {"token": capability}, "data": words}
    )
    assert capability not in json.dumps(encoded)
    restored = decode(encoded)
    assert "grant" not in restored and "token" not in restored["nested"]
    np.testing.assert_array_equal(restored["data"], words)
    assert restored["data"].dtype == np.uint64


def test_invalid_version_does_not_mutate_workspace(tmp_path, grant_session):
    grant_session.submit(_invalid_version, tmp_path).result()


def _invalid_version(tmp_path):
    from services.bayesian_blocks import BlockRequest, BlockService

    state = StateManager()
    state.add_lightcurve_data("m82", reference_events().to_lc(dt=0.125))
    result = BlockService(state).run(
        BlockRequest(
            name="m82",
            expected_result_id=state.get_lightcurve_identity("m82"),
            output_name="existing",
        )
    )
    assert result["success"], result["message"]
    before = encode(state.get_analysis_result("existing"))
    status = state.workspace_status()
    path = tmp_path / "bad.srproj"
    path.write_text(json.dumps({"schema": "future", "state": before}))
    result = ProjectService(state_manager=state).reopen(str(path), grant(path, "read"))
    assert not result["success"]
    assert state.workspace_status() == status
    assert encode(state.get_analysis_result("existing")) == before


def test_codec_preserves_masks_tuples_and_nonfinite_scientific_values():
    bands = _bands()
    cs = AveragedCrossspectrum.from_events(
        *bands, dt=0.125, segment_size=8.0, norm="leahy", silent=True
    )
    from services.scientific_compatibility import averaged_phase_lag_errors

    backport = averaged_phase_lag_errors(cs)
    errors = cs.phase_lag()[1] if backport is None else backport
    mask = ~np.isfinite(errors)
    assert mask.any() and not mask.all()
    # Undefined error bars become NaN when the masked export is read as
    # floats. Preserve that representation as well as the original error.
    values = np.ma.masked_invalid(errors).filled(np.nan)
    original = (
        np.ma.array(cs.freq, mask=mask),
        float(values[mask][0]),
        float(errors[mask][0]),
    )
    restored = decode(encode(original))
    assert isinstance(restored, tuple)
    np.testing.assert_array_equal(restored[0].mask, original[0].mask)
    np.testing.assert_array_equal(restored[0].data, original[0].data)
    assert np.isnan(restored[1])
    assert restored[2] == original[2]


@pytest.mark.parametrize(
    "workspace",
    [
        {"version": 99, "fields": {}},
        {"version": 1, "fields": [], "path": "/"},
        {"version": 1, "fields": {}, "path": "//external.invalid"},
        {"version": 1, "fields": {}, "preferences": {"isProcessing": True}},
    ],
)
def test_invalid_workspace_is_rejected_before_creating_a_project(
    tmp_path, grant_session, workspace
):
    grant_session.submit(_invalid_workspace, tmp_path, workspace).result()


def _invalid_workspace(tmp_path, workspace):
    state = StateManager()
    state.add_event_data("m82", reference_events())
    path = tmp_path / "bad-workspace.srproj"
    result = ProjectService(state_manager=state).save(
        str(path), grant(path, "write"), {}, workspace
    )
    assert not result["success"]
    assert not path.exists()


@pytest.mark.parametrize("kind", ["numpy", "astropy"])
def test_masked_detector_channels_survive_spectrum_project(
    tmp_path, grant_session, kind
):
    grant_session.submit(_masked_spectrum_roundtrip, tmp_path, kind).result()


def _masked_spectrum_roundtrip(tmp_path, kind):
    from astropy.utils.masked import Masked
    from astropy.table import Table
    from models.event_selection import EventSelection
    from services.event_selection import EventSelectionError
    from services.io_utility_service import IOUtilityService

    state = StateManager()
    events = reference_events()
    rejected = events.pi >= 64
    channels = events.pi.copy()
    events.pi = (
        np.ma.masked_where(rejected, channels)
        if kind == "numpy"
        else Masked(channels, mask=rejected)
    )
    assert np.ma.is_masked(events.pi)
    state.add_event_data("m82", events)
    result = SpectrumService(state).create_averaged_power_spectrum(
        "m82", 0.125, 8, "leahy", output_name="full", stream_segments=True
    )
    assert result["success"], result["message"]
    spectrum = state.get_spectrum_data("full")
    saved_id = spectrum.result_identity
    file = tmp_path / "masked.srproj"
    saved = ProjectService(state).save(str(file), grant(file, "write"), {})
    assert saved["success"], saved["message"]
    reopened = StateManager()
    loaded = ProjectService(reopened).reopen(str(file), grant(file, "read"))
    assert loaded["success"], loaded["message"]
    pi = reopened.get_event_data("m82").pi
    np.testing.assert_array_equal(np.ma.getmaskarray(pi), rejected)
    np.testing.assert_array_equal(np.asarray(pi), channels)
    assert reopened.get_spectrum_data("full").result_identity == saved_id
    with pytest.raises(EventSelectionError, match="masked"):
        SpectrumService(reopened).create_averaged_power_spectrum(
            "m82", 0.125, 8, "leahy", selection=EventSelection(pi_range=(0, 256))
        )
    table = tmp_path / "masked.ecsv"
    exported = IOUtilityService(reopened).export_object(
        "spectrum",
        "full",
        "ecsv",
        str(table),
        grant(table, "write"),
        expected_result_id=saved_id["result_id"],
    )
    assert exported["success"], exported["message"]
    data = Table.read(table, format="ascii.ecsv")
    assert data.meta["result_identity"] == saved_id
    assert saved_id["inputs"][0]["pi_masked_rows"] == int(rejected.sum())
    assert saved_id["inputs"][0]["pi_range"] == [2, 63]
    np.testing.assert_array_equal(data["power"], spectrum.power)
    np.testing.assert_array_equal(data["power_err"], spectrum.power_err)


def test_rxte_project_keeps_attached_energy_units(tmp_path, grant_session):
    grant_session.submit(_energy_units_roundtrip, tmp_path).result()


def _energy_units_roundtrip(tmp_path):
    from astropy import units as u
    from astropy.table import Column, MaskedColumn
    from astropy.utils.masked import Masked

    state = StateManager()
    source = reference_events()
    rejected = source.pi >= 64
    energy = source.energy * u.keV
    columns = {
        "energy": energy,
        "subset": Masked(energy, mask=rejected),
        "table": Column(energy, name="ENERGY"),
        "masked_table": MaskedColumn(energy, name="ENERGY", mask=rejected),
    }
    for name, column in columns.items():
        events = reference_events()
        events.energy = column
        assert events.energy.unit == u.keV
        state.add_event_data(name, events)
    file = tmp_path / "energy.srproj"
    saved = ProjectService(state).save(str(file), grant(file, "write"), {})
    assert saved["success"], saved["message"]
    reopened = StateManager()
    loaded = ProjectService(reopened).reopen(str(file), grant(file, "read"))
    assert loaded["success"], loaded["message"]
    for name, original in columns.items():
        restored = reopened.get_event_data(name).energy
        assert getattr(restored, "unit", None) == u.keV, name
        assert type(restored) is type(original)
        assert getattr(restored, "name", None) == getattr(original, "name", None)
        assert restored.dtype == original.dtype
        np.testing.assert_array_equal(np.asarray(restored), source.energy)
        np.testing.assert_array_equal(
            np.ma.getmaskarray(restored), np.ma.getmaskarray(original)
        )
        assert np.ma.getmaskarray(restored).sum() == (
            1690 if name in ("subset", "masked_table") else 0
        )
