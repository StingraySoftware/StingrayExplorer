"""Independent saved Pulsar products and complete tabular export acceptance.

These tests construct coherent event times independently of the Pulsar kernel,
read projects and ECSV/JSON/FITS without production readers, and check the full
scientific arrays rather than accepting a renderer projection as the product.
"""

from copy import deepcopy
import hashlib
import io
import json
from uuid import uuid4
import zipfile

from astropy import units as u
from astropy.io import fits
from astropy.table import Table
import numpy as np
import pytest
from stingray import EventList

from services.io_utility_service import IOUtilityService
from services.project_service import ProjectService
from services.result_registry import kind_of
from services.state_manager import StateManager
from tests.test_io_utility_service import TEST_SECRET, make_grant


@pytest.fixture(autouse=True)
def file_grant_secret(monkeypatch):
    # Public synthetic fixture; no host credentials or environment values read.
    monkeypatch.setenv("STINGRAY_FILE_GRANT_SECRET", TEST_SECRET)


def _plain(value):
    if isinstance(value, np.ndarray):
        return [_plain(item) for item in value]
    if isinstance(value, np.generic):
        return value.item()
    if isinstance(value, dict):
        return {key: _plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    return value


def _exact_tree(actual, expected):
    if isinstance(expected, np.ndarray):
        assert isinstance(actual, np.ndarray)
        assert actual.dtype == expected.dtype
        assert actual.shape == expected.shape
        np.testing.assert_array_equal(actual, expected)
        if expected.dtype.itemsize <= 8:
            assert actual.tobytes() == expected.tobytes()
    elif isinstance(expected, dict):
        assert actual.keys() == expected.keys()
        for key, item in expected.items():
            _exact_tree(actual[key], item)
    elif isinstance(expected, (list, tuple)):
        assert len(actual) == len(expected)
        for received, original in zip(actual, expected):
            _exact_tree(received, original)
    else:
        assert actual == expected


def _coherent_events(*, offset="0", with_gaps=True):
    """A declared 2-Hz pulse profile plus deterministic uniform background.

    Relative event offsets are exact binary fractions. Large-epoch tests use
    the native long-double dtype and representable ULPs rather than assuming
    that every platform supplies an extended-precision C long double.
    """
    origin = np.longdouble(offset)
    pulse_phase = np.array([9, 10, 11, 12, 13, 39, 40], dtype=np.longdouble) / 64
    pulse = np.concatenate([(cycle + pulse_phase) / 2 for cycle in range(32)])
    background = (np.arange(256, dtype=np.longdouble) + np.longdouble("0.5")) / 16
    relative = np.sort(np.concatenate([pulse, background]))
    intervals = np.array(
        [[0, 6], [8, 16]] if with_gaps else [[0, 16]], dtype=np.longdouble
    )
    keep = np.zeros(len(relative), dtype=bool)
    for start, stop in intervals:
        keep |= (relative >= start) & (relative < stop)
    event_list = EventList(
        time=origin + relative[keep],
        gti=origin + intervals,
        mjdref=np.longdouble("59000.125"),
        dt=0.0,
    )
    event_list.timesys = "tdb"
    event_list.timeref = "solarsystem"
    event_list.ephem = "de440"
    event_list.mission = "synthetic coherent fixture"
    return event_list


def _read_export(path, format_name):
    """Independent readers, including FITS checksums and JSON matrix cells."""
    if format_name == "ecsv":
        table = Table.read(path, format="ascii.ecsv")
        return table, table.meta
    if format_name == "json":
        payload = json.loads(path.read_text())
        assert payload["schema"] == "stingray-explorer.tabular.v1"
        table = Table()
        for name, values in payload["columns"].items():
            array = np.asarray(values)
            if array.dtype.kind == "O":
                mask = np.asarray(
                    [item is None for item in array.flat], dtype=bool
                ).reshape(array.shape)
                assert np.any(mask), "Unexpected object-valued scientific export"
                numeric = np.asarray(
                    [0 if item is None else item for item in array.flat], dtype=float
                ).reshape(array.shape)
                table[name] = np.ma.array(numeric, mask=mask)
            else:
                table[name] = array
            unit = payload["column_units"].get(name)
            if unit:
                table[name].unit = u.Unit(unit)
        return table, payload["metadata"]
    with fits.open(path, memmap=False, checksum=True) as archive:
        for hdu in archive:
            assert hdu.verify_checksum() == 1
            assert hdu.verify_datasum() == 1
        table = Table(archive[1].data)
        for column in archive[1].columns:
            values = np.asarray(table[column.name])
            if values.dtype.kind == "f" and np.any(np.isnan(values)):
                table[column.name] = np.ma.masked_invalid(values)
            if column.unit:
                table[column.name].unit = u.Unit(column.unit)
        metadata = json.loads(archive["METADATA"].data["JSON"][0])
    return table, metadata


def _export(state, name, destination, format_name, *, expected_id=None):
    record = state.get_analysis_result(name)
    return IOUtilityService(state).export_object(
        "analysis_result",
        name,
        format_name,
        str(destination),
        make_grant(destination, "write"),
        expected_result_id=record["result_id"] if expected_id is None else expected_id,
    )


def _read_project(path):
    """Decode inert project arrays independently and verify every byte digest."""
    with zipfile.ZipFile(path) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        assert manifest["schema"] == "stingray-explorer.project.v2"
        assert set(archive.namelist()) == {"manifest.json", *manifest["arrays"]}
        arrays = {}
        for name, record in manifest["arrays"].items():
            raw = archive.read(name)
            assert len(raw) == record["size"]
            assert hashlib.sha256(raw).hexdigest() == record["sha256"]
            value = np.load(io.BytesIO(raw), allow_pickle=False)
            if "numeric_dtype" in record:
                value = value.view(np.dtype(record["numeric_dtype"]))
            arrays[name] = value

        def read(item):
            if isinstance(item, list):
                return [read(child) for child in item]
            if not isinstance(item, dict):
                return item
            if "$dict" in item:
                return {key: read(child) for key, child in item["$dict"].items()}
            if "$tuple" in item:
                return tuple(read(child) for child in item["$tuple"])
            if "$array_file" in item:
                array = arrays[item["$array_file"]]
                return array[()] if item["scalar"] else array
            if "$object" in item:
                return {
                    "$object": item["$object"],
                    "attributes": read(item["attributes"]),
                }
            if "$float" in item:
                return float(item["$float"])
            if "$masked" in item:
                return np.ma.array(read(item["$masked"]), mask=read(item["mask"]))
            raise AssertionError(f"Unexpected inert project value {item.keys()}")

        return {
            "manifest": manifest,
            "state": read(manifest["state"]),
            "renderer": read(manifest["renderer"]),
            "workspace": read(manifest["workspace"]),
        }


def _make_product_state(
    kind, *, with_gaps=True, offset="0", frequency_count=65, event_resolution=0.0
):
    from services.pulsar_service import PulsarService

    state = StateManager()
    source = _coherent_events(offset=offset, with_gaps=with_gaps)
    source.dt = event_resolution
    state.add_event_data("coherent", source)
    request = {
        "event_list_name": "coherent",
        "expected_event_list_id": state.get_event_identity("coherent"),
        "output_name": kind,
        "reference_time": offset,
        "background": False,
        "nbin": 32,
    }
    if kind == "search":
        request.update(
            frequency_min=1.5,
            frequency_max=2.5,
            frequency_count=frequency_count,
            method="z2_n",
            nharm=2,
        )
    else:
        request["frequency"] = 2.0
        if kind == "phaseogram":
            request["nt"] = 20
    response = getattr(PulsarService(state), kind)(request)
    assert response["success"], response
    return state, kind


@pytest.fixture(params=["fold", "search", "phaseogram"])
def product_state(request):
    return _make_product_state(request.param)


def _renderer(state, names):
    from services.pulsar_products import build_pulsar_view

    wrappers = {}
    for name in names:
        record = state.get_analysis_result(name)
        view = build_pulsar_view(record)
        wrappers[name] = {
            "result": view,
            "resultInputs": deepcopy(view["settings"]["requested"]),
            "resultIdentity": {
                "resultId": view["result_id"],
                "backendSessionId": view["backend_session_id"],
                "backendGeneration": None,
                "completedAt": view["created_at"],
            },
            "warnings": list(view["warnings"]),
            "stale": False,
        }
    return wrappers


def _assert_complete_export(record, table, metadata):
    """Every numerical array must occur as an original column or auxiliary axis."""
    assert metadata["schema"] == record["schema"]
    full_metadata = metadata["pulsar_product"]
    assert full_metadata["kind"] == record["kind"]
    np.testing.assert_array_equal(table["index"], np.arange(len(table)))
    for key in (
        "name",
        "result_id",
        "backend_session_id",
        "created_at",
        "source_event_list",
        "settings",
        "algorithm",
        "input_summary",
        "inference",
        "candidates",
        "warnings",
        "limitations",
        "public_api_calls",
        "provenance",
    ):
        assert full_metadata[key] == _plain(record[key])
    auxiliary = full_metadata["axes_and_auxiliary_arrays"]
    for key, values in record["arrays"].items():
        if key in table.colnames:
            assert np.shape(table[key]) == np.shape(values)
            actual = np.ma.asarray(table[key])
            mask = np.ma.getmaskarray(actual)
            if np.any(mask):
                assert key in {"rate", "rate_error", "rate_matrix", "rate_error_matrix"}
                flag_key = (
                    "valid_exposure_matrix"
                    if key.endswith("_matrix")
                    else "valid_exposure"
                )
                valid = np.asarray(record["arrays"][flag_key], dtype=bool)
                np.testing.assert_array_equal(mask, ~valid)
                np.testing.assert_array_equal(
                    actual.data[valid], np.asarray(values)[valid]
                )
            else:
                np.testing.assert_array_equal(np.asarray(actual), values)
        else:
            assert key in auxiliary, f"Full scientific array {key} omitted from export"
            np.testing.assert_array_equal(auxiliary[key], values)
    for key in ("time", "gti"):
        expected = record["input_snapshot"][key]
        encoded = full_metadata["input_snapshot"][key]
        if expected is None:
            assert encoded is None
        else:
            assert encoded["encoding"] == "exact-decimal-numeric-array.v1"
            assert encoded["dtype"] == expected.dtype.str
            assert encoded["shape"] == list(expected.shape)
            assert all(isinstance(value, str) for value in encoded["decimal"])
            restored = np.asarray(encoded["decimal"], dtype=expected.dtype).reshape(
                expected.shape
            )
            np.testing.assert_array_equal(restored, expected)
    for key in ("identity", "metadata", "source_digest"):
        assert full_metadata["input_snapshot"][key] == _plain(
            record["input_snapshot"][key]
        )
    if record["kind"] == "pulsar_search":
        for key in ("local_p_values", "local_log_p_values"):
            original = record["inference"][key]
            actual = np.ma.asarray(table[key])
            missing = np.asarray([item is None for item in original])
            np.testing.assert_array_equal(np.ma.getmaskarray(actual), missing)
            expected = np.asarray([0 if item is None else item for item in original])
            np.testing.assert_array_equal(actual.data[~missing], expected[~missing])


def _phase_exposure(gti, frequency, edges, reference_time):
    """Independent intersection integral, without production phase helpers."""
    origin = np.longdouble(reference_time)
    intervals = np.asarray(gti, dtype=np.longdouble) - origin
    result = np.zeros(len(edges) - 1, dtype=np.longdouble)
    for start, stop in intervals:
        for cycle in range(
            int(np.floor(start * frequency)), int(np.ceil(stop * frequency))
        ):
            for index, (lower, upper) in enumerate(zip(edges[:-1], edges[1:])):
                left = (cycle + np.longdouble(lower)) / frequency
                right = (cycle + np.longdouble(upper)) / frequency
                result[index] += max(
                    np.longdouble(0), min(stop, right) - max(start, left)
                )
    return np.asarray(result, dtype=float)


def _assert_fold_physics(record):
    arrays = record["arrays"]
    snapshot = record["input_snapshot"]
    requested = record["settings"]["requested"]
    origin = np.longdouble(requested["reference_time"])
    relative = np.asarray(snapshot["time"], dtype=np.longdouble) - origin
    phase = np.asarray(relative * requested["frequency"] % 1, dtype=float)
    expected_counts = np.histogram(phase, arrays["phase_edges"])[0]
    np.testing.assert_array_equal(arrays["counts"], expected_counts)
    assert int(np.sum(arrays["counts"])) == len(snapshot["time"])
    exposure = _phase_exposure(
        snapshot["gti"],
        requested["frequency"],
        arrays["phase_edges"],
        requested["reference_time"],
    )
    np.testing.assert_allclose(arrays["exposure"], exposure, rtol=2e-12, atol=2e-12)
    valid = exposure > 0
    np.testing.assert_array_equal(arrays["valid_exposure"], valid)
    np.testing.assert_allclose(
        np.asarray(arrays["rate"])[valid],
        expected_counts[valid] / exposure[valid],
        rtol=2e-12,
        atol=2e-12,
    )
    np.testing.assert_allclose(
        np.asarray(arrays["rate_error"])[valid],
        np.sqrt(expected_counts[valid]) / exposure[valid],
        rtol=2e-12,
        atol=2e-12,
    )
    assert np.isclose(exposure.sum(), np.diff(snapshot["gti"]).sum())


def _assert_search_physics(record):
    arrays = record["arrays"]
    snapshot = record["input_snapshot"]
    requested = record["settings"]["requested"]
    relative = np.asarray(snapshot["time"], dtype=np.longdouble) - np.longdouble(
        requested["reference_time"]
    )
    edges = np.linspace(0, 1, requested["nbin"] + 1)
    n_events = len(relative)
    expected_statistics = []
    for row, frequency in enumerate(arrays["frequencies"]):
        phase = np.asarray(relative * frequency % 1, dtype=float)
        expected_counts = np.histogram(phase, edges)[0]
        np.testing.assert_array_equal(arrays["count_profiles"][row], expected_counts)
        exposure = _phase_exposure(
            snapshot["gti"], frequency, edges, requested["reference_time"]
        )
        np.testing.assert_allclose(
            arrays["exposure_profiles"][row], exposure, rtol=2e-12, atol=2e-12
        )
        if requested["method"] == "epoch_folding":
            expectation = n_events / requested["nbin"]
            expected_statistics.append(
                np.sum((expected_counts - expectation) ** 2 / expectation)
            )
        else:
            harmonics = np.arange(1, requested["nharm"] + 1)
            angles = 2 * np.pi * phase[:, None] * harmonics[None, :]
            cosine, sine = np.cos(angles).sum(axis=0), np.sin(angles).sum(axis=0)
            np.testing.assert_allclose(
                arrays["harmonic_cos_sums"][row], cosine, rtol=2e-12, atol=2e-12
            )
            np.testing.assert_allclose(
                arrays["harmonic_sin_sums"][row], sine, rtol=2e-12, atol=2e-12
            )
            expected_statistics.append(2 * np.sum(cosine**2 + sine**2) / n_events)
    np.testing.assert_allclose(
        arrays["statistics"], expected_statistics, rtol=2e-12, atol=2e-12
    )
    assert record["inference"]["global_p_value"] is None
    assert record["inference"]["global_probability_status"] == (
        "unavailable_without_search_calibration"
    )


def _assert_phaseogram_physics(record):
    _assert_fold_physics(record)
    arrays = record["arrays"]
    snapshot = record["input_snapshot"]
    requested = record["settings"]["requested"]
    origin = np.longdouble(requested["reference_time"])
    relative = np.asarray(snapshot["time"], dtype=np.longdouble) - origin
    phase = np.asarray(relative * requested["frequency"] % 1, dtype=float)
    expected_counts = np.histogram2d(
        np.asarray(relative, dtype=float),
        phase,
        bins=(arrays["time_edges"], arrays["phase_edges"]),
    )[0].astype(np.int64)
    np.testing.assert_array_equal(arrays["counts_matrix"], expected_counts)
    np.testing.assert_array_equal(expected_counts.sum(axis=0), arrays["counts"])
    expected_exposure = np.zeros_like(expected_counts, dtype=float)
    intervals = np.asarray(snapshot["gti"], dtype=np.longdouble) - origin
    for row, (left, right) in enumerate(
        zip(arrays["time_edges"][:-1], arrays["time_edges"][1:])
    ):
        clipped = [
            (max(start, left), min(stop, right))
            for start, stop in intervals
            if start < right and stop > left
        ]
        if clipped:
            expected_exposure[row] = _phase_exposure(
                np.asarray(clipped),
                requested["frequency"],
                arrays["phase_edges"],
                "0",
            )
    np.testing.assert_allclose(
        arrays["exposure_matrix"], expected_exposure, rtol=2e-12, atol=2e-12
    )
    valid = expected_exposure > 0
    assert np.any(~valid), "Fixture must exercise cells outside the observing window"
    np.testing.assert_array_equal(arrays["valid_exposure_matrix"], valid)
    np.testing.assert_allclose(
        np.asarray(arrays["rate_matrix"])[valid],
        expected_counts[valid] / expected_exposure[valid],
        rtol=2e-12,
        atol=2e-12,
    )
    np.testing.assert_allclose(
        np.asarray(arrays["rate_error_matrix"])[valid],
        np.sqrt(expected_counts[valid]) / expected_exposure[valid],
        rtol=2e-12,
        atol=2e-12,
    )
    assert not np.any(np.asarray(arrays["rate_matrix"])[~valid])
    assert not np.any(expected_counts[~valid])


@pytest.mark.parametrize("format_name", ["ecsv", "json", "fits"])
def test_exports_every_array_and_exact_source_clock(
    product_state, tmp_path, format_name
):
    state, name = product_state
    record = deepcopy(state.get_analysis_result(name))
    path = tmp_path / f"complete.{format_name}"
    response = _export(state, name, path, format_name)
    assert response["success"], response
    table, metadata = _read_export(path, format_name)
    _assert_complete_export(record, table, metadata)
    if name == "fold":
        assert len(table) == 32
        _assert_fold_physics(record)
        assert table["exposure"].unit == u.s
        assert table["counts"].unit == u.ct
    elif name == "search":
        assert len(table) == 65
        assert table["frequencies"].unit == u.Hz
        assert np.shape(table["count_profiles"]) == (65, 32)
        _assert_search_physics(record)
    else:
        assert len(table) == 20
        assert np.shape(table["counts_matrix"]) == (20, 32)
        assert table["exposure_matrix"].unit == u.s
        _assert_phaseogram_physics(record)
    _exact_tree(state.get_analysis_result(name), record)


def test_project_bytes_contain_complete_immutable_pulsar_record(
    product_state, tmp_path
):
    state, name = product_state
    original = deepcopy(state.get_analysis_result(name))
    renderer = _renderer(state, [name])
    workspace = {
        "version": 1,
        "fields": {"Pulsar:frequency": "2.", "Pulsar:referenceTime": "0.000"},
        "path": "/pulsar/folding",
    }
    path = tmp_path / "full.srproj"
    saved = ProjectService(state).save(
        str(path), make_grant(path, "write"), renderer, workspace
    )
    assert saved["success"], saved
    decoded = _read_project(path)
    _exact_tree(decoded["state"]["analysis_results"][name], original)
    assert decoded["renderer"] == renderer
    assert decoded["workspace"] == workspace
    assert decoded["manifest"]["event_ids"]["coherent"] == state.get_event_identity(
        "coherent"
    )
    native = decoded["state"]["event_data"]["coherent"]
    assert native["$object"] == "EventList"
    original_source = state.get_event_data("coherent")
    np.testing.assert_array_equal(native["attributes"]["_time"], original_source.time)


@pytest.mark.parametrize("format_name", ["ecsv", "json", "fits"])
def test_reopen_is_read_only_and_reexport_uses_exact_identity(
    product_state, tmp_path, monkeypatch, format_name
):
    from services.pulsar_service import PulsarService
    from services import pulsar_math, pulsar_service

    state, name = product_state
    original = deepcopy(state.get_analysis_result(name))
    renderer = _renderer(state, [name])
    path = tmp_path / "pulsar.srproj"
    saved = ProjectService(state).save(str(path), make_grant(path, "write"), renderer)
    assert saved["success"], saved

    def forbidden(*args, **kwargs):
        raise AssertionError("Fresh reopening must not submit or rerun Pulsar analysis")

    for method in ("fold", "search", "phaseogram"):
        monkeypatch.setattr(PulsarService, method, forbidden)
    for module in (pulsar_math, pulsar_service):
        for method in dir(module):
            if method.startswith("compute_") and callable(getattr(module, method)):
                monkeypatch.setattr(module, method, forbidden)
    restored = StateManager()
    opened = ProjectService(restored).reopen(str(path), make_grant(path, "read"))
    assert opened["success"], opened
    assert opened["data"]["renderer"] == renderer
    _exact_tree(restored.get_analysis_result(name), original)
    assert kind_of("analysis_results", restored.get_analysis_result(name)).key == (
        "pulsar_" + name
    )
    destination = tmp_path / f"reopened.{format_name}"
    response = _export(restored, name, destination, format_name)
    assert response["success"], response
    assert response["data"]["verified"]
    assert response["data"]["verification"]["semantic_round_trip"]
    assert response["data"]["result_id"] == original["result_id"]
    table, metadata = _read_export(destination, format_name)
    assert len(table) > 0
    assert metadata["schema"] == original["schema"]
    assert metadata["result_identity"]["result_id"] == original["result_id"]
    assert (
        metadata["result_identity"]["backend_session_id"]
        == original["backend_session_id"]
    )


@pytest.mark.parametrize("format_name", ["ecsv", "json", "fits"])
def test_export_never_overwrites_existing_scientific_file(
    product_state, tmp_path, format_name
):
    state, name = product_state
    path = tmp_path / f"existing.{format_name}"
    protected = b"previous independent scientific product\n"
    path.write_bytes(protected)
    response = _export(state, name, path, format_name)
    assert not response["success"], response
    assert path.read_bytes() == protected


@pytest.mark.parametrize("expected_id", ["", "stale-result-id"])
def test_stale_export_identity_cannot_publish(product_state, tmp_path, expected_id):
    state, name = product_state
    path = tmp_path / "stale.json"
    response = _export(state, name, path, "json", expected_id=expected_id)
    assert not response["success"], response
    assert not path.exists()


def test_full_copy_is_detached_and_requires_exact_identity(product_state):
    state, name = product_state
    original = deepcopy(state.get_analysis_result(name))
    copied = state.copy_pulsar_product(name, original["result_id"])
    copied["warnings"].append("Detached caller mutation")
    _exact_tree(state.get_analysis_result(name), original)
    with pytest.raises(ValueError):
        state.copy_pulsar_product(name, str(uuid4()))


@pytest.mark.parametrize(
    "case", ["schema", "source_digest", "source_identity", "request_identity"]
)
def test_malformed_full_product_claim_cannot_fall_back_to_generic_table(
    product_state, case
):
    from services.pulsar_products import validate_pulsar_product

    state, name = product_state
    changed = deepcopy(state.get_analysis_result(name))
    if case == "schema":
        changed["schema"] = "stingray-explorer.pulsar-future.v999"
    elif case == "source_digest":
        changed["input_snapshot"]["time"][0] += 0.001
    elif case == "source_identity":
        changed["source_event_list"]["result_id"] = str(uuid4())
    else:
        changed["settings"]["requested"]["expected_event_list_id"] = str(uuid4())
    with pytest.raises((ValueError, TypeError)):
        validate_pulsar_product(changed)
    with pytest.raises((ValueError, TypeError)):
        kind_of("analysis_results", changed)


@pytest.mark.parametrize(
    "case",
    [
        "hidden_mask",
        "nonfinite",
        "negative_counts",
        "effective_frequency",
        "input_summary",
        "global_probability",
        "algorithm",
    ],
)
def test_numerical_and_inference_claims_are_validated_against_recorded_input(
    product_state, case
):
    from services.pulsar_products import validate_pulsar_product

    state, name = product_state
    changed = deepcopy(state.get_analysis_result(name))
    arrays = changed["arrays"]
    count_key = "count_profiles" if name == "search" else "counts"
    if case == "hidden_mask":
        arrays[count_key] = np.ma.array(arrays[count_key], mask=False)
    elif case == "nonfinite":
        key = "statistics" if name == "search" else "rate"
        arrays[key][0] = np.nan
    elif case == "negative_counts":
        arrays[count_key].flat[0] = -1
    elif case == "effective_frequency":
        key = "frequency_min" if name == "search" else "frequency"
        changed["settings"]["effective"][key] += 0.01
    elif case == "input_summary":
        changed["input_summary"]["selected_event_count"] += 1
    elif case == "global_probability":
        changed["inference"]["global_p_value"] = 1e-12
    else:
        changed["algorithm"] = "Unrecorded different scientific algorithm"
    with pytest.raises((ValueError, TypeError)):
        validate_pulsar_product(changed)


def test_coherent_fold_count_redistribution_is_not_only_a_total_count_check():
    from services.pulsar_products import validate_pulsar_product

    state, name = _make_product_state("fold")
    changed = deepcopy(state.get_analysis_result(name))
    arrays = changed["arrays"]
    counts = arrays["counts"]
    source = int(np.flatnonzero(counts > 1)[0])
    target = (source + 7) % len(counts)
    original_total = int(np.sum(counts))
    counts[source] -= 1
    counts[target] += 1
    arrays["rate"] = counts / arrays["exposure"]
    arrays["rate_error"] = np.sqrt(counts) / arrays["exposure"]
    assert int(np.sum(counts)) == original_total
    with pytest.raises((ValueError, TypeError)):
        validate_pulsar_product(changed)


@pytest.mark.parametrize(
    "case", ["identity", "counts", "source", "warnings", "settings"]
)
def test_saved_preview_cannot_disagree_with_complete_product(product_state, case):
    from services.pulsar_products import build_pulsar_view, validate_pulsar_view

    state, name = product_state
    record = state.get_analysis_result(name)
    view = build_pulsar_view(record)
    if case == "identity":
        view["result_id"] = str(uuid4())
    elif case == "source":
        view["input_snapshot"]["source_digest"] = "0" * 64
    elif case == "warnings":
        view["warnings"] = ["This warning was never produced by the analysis"]
    elif case == "settings":
        view["settings"]["requested"]["reference_time"] = "123.456"
    else:
        key = "statistics" if name == "search" else "counts"
        view["arrays"][key][0] += 1
    with pytest.raises((ValueError, TypeError)):
        validate_pulsar_view(view, record)


@pytest.mark.parametrize("field", ["time", "gti", "mjdref", "timesys", "ephem"])
def test_same_identity_source_mutation_cannot_authorize_export(
    product_state, tmp_path, field
):
    state, name = product_state
    source = state.get_event_data("coherent")
    if field == "time":
        source.time[0] += 0.001
    elif field == "gti":
        source.gti[0, 0] += 0.001
    elif field == "mjdref":
        source.mjdref = np.longdouble(source.mjdref) + 1
    elif field == "timesys":
        source.timesys = "tt"
    else:
        source.ephem = "de430"
    destination = tmp_path / "changed-parent.json"
    response = _export(state, name, destination, "json")
    assert not response["success"], response
    assert not destination.exists()


@pytest.mark.parametrize("parent_state", ["removed", "replaced"])
def test_historical_product_remains_exportable_after_source_identity_changes(
    product_state, tmp_path, parent_state
):
    state, name = product_state
    original = deepcopy(state.get_analysis_result(name))
    if parent_state == "removed":
        assert state.remove_event_data("coherent")
    else:
        replacement = _coherent_events(offset="100")
        state.add_event_data("coherent", replacement)
        assert (
            state.get_event_identity("coherent")
            != original["source_event_list"]["result_id"]
        )
    copied = state.copy_pulsar_product(name, original["result_id"])
    _exact_tree(copied, original)
    destination = tmp_path / "historical.json"
    response = _export(state, name, destination, "json")
    assert response["success"], response
    table, metadata = _read_export(destination, "json")
    _assert_complete_export(original, table, metadata)


@pytest.mark.parametrize("format_name", ["ecsv", "json", "fits"])
def test_large_native_clock_retains_exact_input_arrays_in_export(tmp_path, format_name):
    state, name = _make_product_state("fold", offset="1000000000")
    record = deepcopy(state.get_analysis_result(name))
    assert record["input_snapshot"]["time"].dtype == np.dtype(np.longdouble)
    _assert_fold_physics(record)
    path = tmp_path / f"large-clock.{format_name}"
    response = _export(state, name, path, format_name)
    assert response["success"], response
    table, metadata = _read_export(path, format_name)
    _assert_complete_export(record, table, metadata)


@pytest.mark.parametrize("format_name", ["ecsv", "json", "fits"])
def test_complete_search_grid_survives_a_bounded_renderer_preview(
    tmp_path, format_name
):
    from services.pulsar_products import build_pulsar_view

    state, name = _make_product_state("search", frequency_count=1537)
    record = deepcopy(state.get_analysis_result(name))
    view = build_pulsar_view(record)
    assert len(record["arrays"]["frequencies"]) == 1537
    assert len(view["arrays"]["frequencies"]) < 1537
    assert view["display"]["original_frequency_count"] == 1537
    displayed = np.asarray(view["display"]["frequency_indices"])
    np.testing.assert_array_equal(
        view["arrays"]["statistics"], record["arrays"]["statistics"][displayed]
    )
    path = tmp_path / f"full-search.{format_name}"
    response = _export(state, name, path, format_name)
    assert response["success"], response
    table, metadata = _read_export(path, format_name)
    assert len(table) == 1537
    _assert_complete_export(record, table, metadata)


def test_undisplayed_noncandidate_search_profile_is_still_validated():
    from services.pulsar_products import build_pulsar_view, validate_pulsar_product

    state, name = _make_product_state("search", frequency_count=1537)
    original = state.get_analysis_result(name)
    view = build_pulsar_view(original)
    displayed = set(view["display"]["frequency_indices"])
    candidates = {candidate["index"] for candidate in original["candidates"]}
    omitted = next(
        index for index in range(1537) if index not in displayed | candidates
    )
    changed = deepcopy(original)
    row = changed["arrays"]["count_profiles"][omitted]
    source = int(np.flatnonzero(row > 1)[0])
    target = (source + 9) % len(row)
    before = row.sum()
    row[source] -= 1
    row[target] += 1
    assert row.sum() == before
    # Z² is unbinned, so retaining the true harmonic sums and statistics does
    # not repair a forged diagnostic profile. Every original row is checked.
    with pytest.raises((ValueError, TypeError)):
        validate_pulsar_product(changed)


@pytest.mark.parametrize("kind", ["fold", "search", "phaseogram"])
def test_quantized_event_resolution_preserves_descriptive_results_without_probabilities(
    kind,
):
    state, name = _make_product_state(kind, event_resolution=0.125)
    record = state.get_analysis_result(name)
    assert record["input_snapshot"]["metadata"]["dt"] is not None
    inference = record["inference"]
    assert all(value is None for value in inference["local_p_values"])
    assert all(value is None for value in inference["local_log_p_values"])
    assert set(inference["local_probability_status"]) == {
        "unavailable_quantized_event_times"
    }
    assert inference["global_p_value"] is None
    assert any("quantiz" in warning.lower() for warning in record["warnings"])


@pytest.mark.parametrize("kind", ["fold", "phaseogram"])
@pytest.mark.parametrize("format_name", ["ecsv", "json", "fits"])
def test_native_empty_event_list_preserves_exposure_and_missing_bins(
    kind, format_name, tmp_path
):
    from services.pulsar_service import PulsarService

    state = StateManager()
    source = EventList(time=np.array([], dtype=float), gti=[[0.0, 0.2], [1.0, 1.2]])
    assert source.time is None
    state.add_event_data("empty_events", source)
    request = {
        "event_list_name": "empty_events",
        "expected_event_list_id": state.get_event_identity("empty_events"),
        "output_name": "empty_result",
        "reference_time": "0",
        "frequency": 1.0,
        "nbin": 16,
        "background": False,
    }
    if kind == "phaseogram":
        request["nt"] = 8
    response = getattr(PulsarService(state), kind)(request)
    assert response["success"], response
    record = state.get_analysis_result("empty_result")
    assert record["input_snapshot"]["time"].shape == (0,)
    assert record["input_summary"]["selected_event_count"] == 0
    assert np.sum(record["arrays"]["counts"]) == 0
    assert np.isclose(np.sum(record["arrays"]["exposure"]), 0.4)
    assert not np.all(record["arrays"]["valid_exposure"])
    assert all(value is None for value in record["inference"]["local_p_values"])
    path = tmp_path / f"empty.{format_name}"
    exported = _export(state, "empty_result", path, format_name)
    assert exported["success"], exported
    table, metadata = _read_export(path, format_name)
    _assert_complete_export(record, table, metadata)


def test_native_empty_event_list_cannot_publish_a_frequency_search():
    from services.pulsar_service import PulsarService

    state = StateManager()
    state.add_event_data(
        "empty", EventList(time=np.array([], dtype=float), gti=[[0, 1]])
    )
    response = PulsarService(state).search(
        {
            "event_list_name": "empty",
            "expected_event_list_id": state.get_event_identity("empty"),
            "output_name": "search",
            "frequency_min": 1,
            "frequency_max": 2,
            "frequency_count": 8,
            "method": "epoch_folding",
            "nbin": 16,
            "background": False,
        }
    )
    assert not response["success"], response
    assert not state.list_analysis_result_names()


def test_historical_preview_without_full_record_cannot_authorize_export(
    product_state, tmp_path
):
    state, name = product_state
    original = deepcopy(state.get_analysis_result(name))
    renderer = _renderer(state, [name])
    assert state.remove_analysis_result(name)
    path = tmp_path / "preview-only.srproj"
    saved = ProjectService(state).save(str(path), make_grant(path, "write"), renderer)
    assert saved["success"], saved
    restored = StateManager()
    reopened = ProjectService(restored).reopen(str(path), make_grant(path, "read"))
    assert reopened["success"], reopened
    view = reopened["data"]["renderer"][name]["result"]
    assert view["result_id"] == original["result_id"]
    assert view["display"]["full_record_verified"] is False
    assert view["display"]["export_full_product_available"] is False
    destination = tmp_path / "unavailable.json"
    response = IOUtilityService(restored).export_object(
        "analysis_result",
        name,
        "json",
        str(destination),
        make_grant(destination, "write"),
        expected_result_id=original["result_id"],
    )
    assert not response["success"], response
    assert not destination.exists()


@pytest.mark.parametrize(
    "case", ["reference_time", "source_identity", "global_probability"]
)
def test_checksum_valid_semantic_project_corruption_fails_atomically(
    product_state, tmp_path, case
):
    state, name = product_state
    original = tmp_path / "original.srproj"
    saved = ProjectService(state).save(str(original), make_grant(original, "write"), {})
    assert saved["success"], saved
    changed = tmp_path / "changed.srproj"
    with zipfile.ZipFile(original) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        record = manifest["state"]["$dict"]["analysis_results"]["$dict"][name]["$dict"]
        if case == "reference_time":
            record["settings"]["$dict"]["requested"]["$dict"]["reference_time"] = "0.01"
        elif case == "source_identity":
            record["source_event_list"]["$dict"]["result_id"] = str(uuid4())
        else:
            record["inference"]["$dict"]["global_p_value"] = 1e-12
        with zipfile.ZipFile(changed, "w", compression=zipfile.ZIP_STORED) as output:
            for entry in archive.namelist():
                output.writestr(
                    entry,
                    json.dumps(manifest, allow_nan=False).encode()
                    if entry == "manifest.json"
                    else archive.read(entry),
                )
    # Our independent reader verifies every unchanged scientific-array checksum.
    _read_project(changed)
    target = StateManager()
    target.add_analysis_result("existing", {"answer": [42]})
    before = target.workspace_status()
    response = ProjectService(target).reopen(str(changed), make_grant(changed, "read"))
    assert not response["success"], response
    assert target.workspace_status() == before
    assert target.list_analysis_result_names() == ["existing"]
    assert not target.list_event_names()


@pytest.mark.parametrize("format_name", ["ecsv", "json", "fits"])
def test_spin_solution_and_conditional_search_draws_survive_export(
    tmp_path, format_name
):
    from services.pulsar_service import PulsarService

    state, _ = _make_product_state("fold")
    response = PulsarService(state).search({
        "event_list_name": "coherent",
        "expected_event_list_id": state.get_event_identity("coherent"),
        "output_name": "calibrated",
        "frequency_min": 1.99, "frequency_max": 2.01, "frequency_count": 5,
        "fdot": -1e-5, "fddot": 2e-8, "method": "z2_n", "refine_peak": True,
        "calibration": {
            "null_model": "conditional_homogeneous_poisson", "simulations": 99, "seed": 186,
        },
    })
    assert response["success"], response["message"]
    record = state.get_analysis_result("calibrated")
    path = tmp_path / f"calibrated.{format_name}"
    receipt = _export(state, "calibrated", path, format_name)
    assert receipt["success"], receipt
    table, metadata = _read_export(path, format_name)
    _assert_complete_export(record, table, metadata)
    assert metadata["pulsar_product"]["refinement"] == record["refinement"]
    assert record["refinement"]["status"] == "fitted"
    null = metadata["pulsar_product"]["inference"]["calibration"]
    assert len(null["maxima"]) == 99 and null["seed"] == 186


@pytest.mark.parametrize("format_name", ["ecsv", "json", "fits"])
def test_arrival_export_preserves_masked_rows_and_offsets(tmp_path, format_name):
    from services.pulsar_service import PulsarService

    state = StateManager()
    pulses = np.repeat([0.1875, 0.3125, 8.1875, 8.3125], 100)
    state.add_event_data("source", EventList(time=pulses, gti=[[0, 4], [8, 12]]))
    result = PulsarService(state).phaseogram({
        "event_list_name": "source",
        "expected_event_list_id": state.get_event_identity("source"),
        "output_name": "pulse_times",
        "frequency": 1.0, "nt": 3, "nbin": 8, "measure_arrivals": True,
    })
    assert result["success"], result["message"]
    record = state.get_analysis_result("pulse_times")
    path = tmp_path / f"pulse_times.{format_name}"
    receipt = _export(state, "pulse_times", path, format_name)
    assert receipt["success"], receipt
    table, metadata = _read_export(path, format_name)
    _assert_complete_export(record, table, metadata)
    assert metadata["pulsar_product"]["arrival_times"] == record["arrival_times"]
    for column in ("time_offset", "time_error", "phase", "phase_error", "cycle"):
        values = np.ma.asarray(table["toa_" + column])
        np.testing.assert_array_equal(np.ma.getmaskarray(values), [False, True, False])
        np.testing.assert_array_equal(values.compressed(), [r[column] for r in record["arrival_times"] if column in r])
    assert table["toa_time_error"].unit == u.s
    np.testing.assert_allclose(table["toa_time_offset"][[0, 2]], [2.25, 10.25])


@pytest.mark.parametrize("format_name", ["ecsv", "json", "fits"])
def test_harmonic_order_survives_search_export(tmp_path, format_name):
    from services.pulsar_service import PulsarService

    state, _ = _make_product_state("fold")
    result = PulsarService(state).search({
        "event_list_name": "coherent",
        "expected_event_list_id": state.get_event_identity("coherent"),
        "output_name": "adaptive",
        "frequency_min": 1.97, "frequency_max": 2.03, "frequency_count": 5,
        "method": "h_test", "nharm": 4,
    })
    assert result["success"], result["message"]
    record = state.get_analysis_result("adaptive")
    path = tmp_path / f"adaptive.{format_name}"
    receipt = _export(state, "adaptive", path, format_name)
    assert receipt["success"], receipt
    table, metadata = _read_export(path, format_name)
    _assert_complete_export(record, table, metadata)
    np.testing.assert_array_equal(table["selected_harmonics"], record["arrays"]["selected_harmonics"])


@pytest.mark.parametrize("format_name", ["ecsv", "json", "fits"])
def test_explicit_spin_ephemeris_preserved_in_fold_export(tmp_path, format_name):
    from services.pulsar_service import PulsarService
    from tests.test_spin_ephemeris import TEXT, inspect, source
    from tests.test_pulsar_service import request_body

    state = source()
    result = PulsarService(state).fold(request_body(state, **inspect(state)["data"]))
    assert result["success"], result["message"]
    record = state.get_analysis_result("fold")
    path = tmp_path / f"solution.{format_name}"
    receipt = _export(state, "fold", path, format_name)
    assert receipt["success"], receipt
    table, metadata = _read_export(path, format_name)
    _assert_complete_export(record, table, metadata)
    assert metadata["pulsar_product"]["settings"]["requested"]["spin_ephemeris"] == TEXT
