"""Lossless native extended arrays and exact-only foreign-platform projections."""

from hashlib import sha256
import io
import json
from pathlib import Path
import sys
import zipfile

import numpy as np
import pytest

from services import project_archive
from services.project_archive import ArrayReader, ArrayWriter, SCHEMA, verify
from services.project_service import ProjectService, encode, decode
from services.state_manager import StateManager
from tests.mission_paths import NAS_ROOT
from tests.mission_rxte import SHA256, reference_events
from tests.mission_session import grant, grant_session as grant_session


@pytest.fixture(scope="module")
def observed():
    events = reference_events()
    edges = events.gti[0, 0] + np.arange(793) / 8
    counts = [
        np.diff(np.searchsorted(events.time[mask], edges))
        for mask in (events.pi < 64, events.pi >= 64)
    ]
    assert sum(c.sum() for c in counts) == 3415
    soft, hard = [np.fft.rfft(c)[1:-1] for c in counts]
    cross = 2 * soft.conj() * hard / np.sqrt(counts[0].sum() * counts[1].sum())
    return {"real": events.time, "complex": cross}


def intel_archive(name):
    # Captured with project_numeric_exchange.py. Use a genuine different
    # floating ABI on ARM and Windows, and the original bytes on x86 Linux.
    digests = {
        "portable": "448e575227fa33c10dc7737237b60955bb569f4943447e2b639a2c102e5ecfb7",
        "epoch": "fb378661dd43d0aeb750ce1dcfcb50c25c03aae1ba7e0e742422f9d9103ad58d",
    }
    path = Path(__file__).parent / "fixtures" / f"rxte_x87_{name}.npz"
    assert sha256(path.read_bytes()).hexdigest() == digests[name]
    return zipfile.ZipFile(path)


def archive_value(value):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        writer = ArrayWriter(archive)
        record = encode(value, arrays=writer)
        manifest = {"schema": SCHEMA, "arrays": writer.records}
        archive.writestr("manifest.json", json.dumps(manifest))
    stream.seek(0)
    return stream, record


@pytest.mark.parametrize("kind", ["real", "complex"])
def test_extended_array_preserves_native_dtype_and_values(kind, observed):
    dtype = np.longdouble if kind == "real" else np.clongdouble
    value = observed[kind].astype(dtype)
    before = value.tobytes()
    stream, record = archive_value(value)
    with zipfile.ZipFile(stream) as archive:
        manifest = verify(archive)
        restored = decode(record, arrays=ArrayReader(archive, manifest))
        np.testing.assert_array_equal(restored, value)
        assert restored.dtype == value.dtype
        assert value.tobytes() == before
        descriptor = manifest["arrays"][record["$array_file"]]
        if descriptor.get("numeric_format", {}).get("mantissa") == 63:
            with archive.open(record["$array_file"]) as stream:
                raw = np.load(stream, allow_pickle=False)
            width = value.real.itemsize
            storage = raw.view(np.uint8).reshape(-1, width)
            assert not np.any(storage[:, 10:])


@pytest.mark.parametrize("kind", ["real", "complex"])
def test_exact_extended_values_reopen_on_foreign_numeric_abi(kind, observed):
    with intel_archive("portable") as archive:
        manifest = verify(archive, allocating=True)
        assert manifest["origin"]["observation"] == SHA256
        ref = manifest["refs"][kind]
        record = manifest["arrays"][ref["$array_file"]]
        allocations = []

        def observe(frame, event, function):
            if event == "call" and frame.f_code is np.lib.format.read_array.__code__:
                allocations.append(frame.f_locals["fp"].name)

        previous = sys.getprofile()
        sys.setprofile(observe)
        try:
            restored = decode(ref, arrays=ArrayReader(archive, manifest))
        finally:
            sys.setprofile(previous)
        with archive.open(record["portable_file"]) as stream:
            portable = np.load(stream, allow_pickle=False)
        np.testing.assert_array_equal(restored, portable)
        native = project_archive.compatible_numeric_dtype(record)
        assert allocations == [
            ref["$array_file"] if native is not None else record["portable_file"]
        ]
        assert restored.dtype == (native if native is not None else portable.dtype)
        if kind == "real":
            np.testing.assert_array_equal(restored, observed[kind])
        else:
            # Independent histogram and FFT, allow only reduction roundoff.
            np.testing.assert_allclose(restored, observed[kind], rtol=2e-13, atol=2e-13)


def test_unrepresentable_extended_value_fails_before_allocation():
    with intel_archive("epoch") as archive:
        manifest = json.loads(archive.read("manifest.json"))
        ref = manifest["refs"]["epoch"]
        record = manifest["arrays"][ref["$array_file"]]
        assert "portable_file" not in record
        if project_archive.compatible_numeric_dtype(record) is not None:
            value = ArrayReader(archive, verify(archive, allocating=True))(ref)
            assert value == reference_events().mjdref
            assert np.longdouble(float(value)) != value
            return
        calls = []

        def observe(frame, event, function):
            if event == "call" and frame.f_code is np.lib.format.read_array.__code__:
                calls.append(event)

        previous = sys.getprofile()
        sys.setprofile(observe)
        try:
            with pytest.raises(ValueError, match="cannot be represented exactly"):
                verify(archive, allocating=True)
        finally:
            sys.setprofile(previous)
        assert not calls


@pytest.mark.parametrize(
    ("name", "digest", "spectra"),
    [
        (
            "a",
            "0c989dbf0b461a32309f3087c634c6dd7746d04d851ee2dc12c0de9e042b7079",
            {"measured_a": 395},
        ),
        (
            "b",
            "da1a8853913c7d36e0d6be050611ec193f2f2a5c90e333b79789b6726ba6edea",
            {"measured_a": 395, "measured_b": 197},
        ),
    ],
)
def test_native_rxte_workspace_requires_exact_numeric_abi(
    name, digest, spectra, grant_session
):
    path = (
        NAS_ROOT / "validation-evidence" / "q7-linux-workspace-98e12ac-2026-12-20"
        / "native-ui2" / f"project-{name}.srproj"
    )
    if not path.is_file():
        # Portable qualification may stage the identical native Electron
        # project into a private checkout. The exact archived digest is still
        # checked before opening any member or issuing a real file grant.
        path = Path(__file__).parent / "fixtures/native-linux-workspace" / f"project-{name}.srproj"
    if not path.is_file():
        pytest.skip("Optional native Linux RXTE workspace archive unavailable")
    grant_session.submit(
        _native_rxte_workspace_requires_exact_numeric_abi, path, digest, spectra
    ).result()


def _native_rxte_workspace_requires_exact_numeric_abi(path, digest, spectra):
    assert sha256(path.read_bytes()).hexdigest() == digest
    with zipfile.ZipFile(path) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        exact_only = {
            key: value
            for key, value in manifest["arrays"].items()
            if "numeric_dtype" in value and "portable_file" not in value
        }
        assert len(exact_only) == 1 + 2 * len(spectra)
        assert all(
            record["numeric_format"] == {"mantissa": 63, "maxexp": 16384}
            for record in exact_only.values()
        )
        native = all(
            project_archive.compatible_numeric_dtype(record) is not None
            for record in exact_only.values()
        )

    events = reference_events()
    state = StateManager()
    state.add_event_data("existing", events)
    before = state.workspace_status()
    identity = state.get_event_identity("existing")
    reopened = ProjectService(state).reopen(str(path), grant(path, "read"))
    if native:
        assert reopened["success"], reopened
        loaded = state.get_event_data("example")
        assert loaded.mjdref == events.mjdref
        np.testing.assert_array_equal(loaded.time, events.time)
        for spectrum, bins in spectra.items():
            stored = state.get_spectrum_data(spectrum)
            assert len(stored.freq) == bins
            native_df = np.longdouble(1) / 99
            assert stored.df == native_df
            np.testing.assert_array_equal(
                stored.freq, np.arange(1, bins + 1, dtype=np.longdouble) * native_df
            )
        with zipfile.ZipFile(path) as archive:
            state_manifest = verify(archive)
            restored = decode(state_manifest["state"], arrays=ArrayReader(archive, state_manifest))
            assert restored["event_data"]["example"].mjdref == loaded.mjdref
            for spectrum in spectra:
                original = restored["spectrum_data"][spectrum]
                stored = state.get_spectrum_data(spectrum)
                assert original.result_identity == stored.result_identity
                np.testing.assert_array_equal(original.freq, stored.freq)
                np.testing.assert_array_equal(original.power, stored.power)
    else:
        assert not reopened["success"], reopened
        assert "cannot be represented exactly on this platform" in reopened["message"]
        assert state.workspace_status() == before
        assert state.list_event_names() == ["existing"]
        assert not state.list_spectrum_names()
    assert state.get_event_identity("existing") == identity
    np.testing.assert_array_equal(state.get_event_data("existing").time, events.time)
    assert sha256(path.read_bytes()).hexdigest() == digest


def test_portable_complex_nan_does_not_hide_loss_of_the_other_component():
    with intel_archive("epoch") as archive:
        manifest = json.loads(archive.read("manifest.json"))
        ref = manifest["refs"]["masked"]
        record = manifest["arrays"][ref["$array_file"]]
        assert "portable_file" not in record
        if project_archive.compatible_numeric_dtype(record) is None:
            with pytest.raises(ValueError, match="cannot be represented exactly"):
                verify(archive, allocating=True)
            return
        value = ArrayReader(archive, verify(archive))(ref)
        events = reference_events()
        outside = events.time[events.time >= events.gti[-1, 1]]
        assert value.size and np.isnan(value.real).all()
        np.testing.assert_array_equal(
            value.imag, events.mjdref + outside.astype(np.longdouble) / 86400
        )
    assert project_archive.exact_portable_dtype(value) is None


@pytest.mark.parametrize("layout", ["fortran", "strided"])
def test_portable_projection_streams_multiple_chunks_in_array_order(layout):
    events = reference_events()
    # Four seconds of the measured photon grid per row, spanning the
    # first 96 seconds. Even the strided view crosses the real chunk size.
    lightcurve = events.to_lc(dt=1 / 4096, tstart=events.gti[0, 0], tseg=96)
    value = lightcurve.time.astype(np.longdouble).reshape(24, -1)
    value = np.asfortranarray(value) if layout == "fortran" else value[:, ::2]
    assert value.nbytes > project_archive.CHUNK
    dtype = project_archive.exact_portable_dtype(value)
    assert dtype == np.dtype("float64")
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        writer = ArrayWriter(archive)
        name = writer.write_array(value, cast_dtype=dtype)
        manifest = {"schema": SCHEMA, "arrays": writer.records}
        archive.writestr("manifest.json", json.dumps(manifest))
    with zipfile.ZipFile(stream) as archive:
        manifest = verify(archive)
        restored = ArrayReader(archive, manifest)(
            {"$array_file": name, "scalar": False}
        )
        np.testing.assert_array_equal(restored, value)


@pytest.mark.parametrize("nested", [False, True])
def test_mismatched_portable_reference_is_rejected(nested):
    # Both original members and their digests are intact. Damage only the
    # link between the timestamps and the exact binary64 companion.
    with intel_archive("portable") as archive:
        manifest = verify(archive)
        refs = manifest["refs"]
        record = manifest["arrays"][refs["real"]["$array_file"]]
        other = refs["complex"]["$array_file"]
        record["portable_file"] = (
            other if nested else manifest["arrays"][other]["portable_file"]
        )
        reader = ArrayReader(archive, manifest)
        message = "nested portable" if nested else "portable array shape or dtype"
        with pytest.raises(ValueError, match=message):
            reader._read_portable(refs["real"]["$array_file"], record)
        assert not reader.cache
