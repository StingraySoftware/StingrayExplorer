"""Write/read real project interchange fixtures without recomputing saved results.

Used in CI to exchange artifacts between independent Linux and Windows jobs.
"""

import argparse
import hashlib
import json
from pathlib import Path
import platform
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "python-backend"))


def checksum(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def typed_measurements(events):
    """Preserve both unsigned boundary words using actual channel selections."""
    import numpy as np

    # In this 64-photon window exactly the first and last samples have PI 64.
    # Bit 63 corresponds to the first photon. All 64 fall inside the common GTI.
    rows = slice(3071, 3135)
    stop = events.gti[0, 1]
    masks = np.stack((events.pi[rows] == 64, events.time[rows] < stop))
    words = np.packbits(masks, axis=1).view(">u8").ravel().astype(np.uint64)
    np.testing.assert_array_equal(
        words, np.array([2**63 + 1, 2**64 - 1], dtype=np.uint64)
    )
    # The two photons straddling GTI stop exercise both signs and the mask.
    edge = np.searchsorted(events.time, stop)
    times = events.time[edge - 1 : edge + 1]
    residuals = np.asarray(times - stop, dtype=">f8")
    assert residuals[0] < 0 < residuals[1]
    return dict(
        unsigned=words,
        big_endian=residuals,
        masked=np.ma.array(times, mask=times >= stop, fill_value=-99),
    )


def verify_fourier(state):
    """Check the two saved spectra before exchange, independently of serialization."""
    import numpy as np
    from stingray import AveragedCrossspectrum, Powerspectrum
    from tests.mission_rxte import reference_events

    raw = reference_events()
    edges = raw.gti[0, 0] + np.arange(793) / 8
    curves, counts = [], []
    for mask in (raw.pi < 64, raw.pi >= 64):
        band = raw.apply_mask(mask, inplace=False)
        curves.append(band.to_lc(dt=0.125))
        counts.append(np.diff(np.searchsorted(band.time, edges)))
        np.testing.assert_array_equal(curves[-1].counts, counts[-1])
    assert sum(c.sum() for c in counts) == 3415
    np.testing.assert_array_equal(state.get_lightcurve_data("curve").counts, counts[0])
    direct = AveragedCrossspectrum.from_lightcurve(
        *curves, segment_size=8, norm="leahy", silent=True
    )
    for name, reference, n, m, second in (
        ("power", Powerspectrum(curves[0], norm="leahy"), 792, 1, 0),
        ("cross", direct, 64, 12, 1),
    ):
        spectrum = state.get_spectrum_data(name)
        assert spectrum.m == m and spectrum.norm == "leahy"
        blocks = [c[: n * m].reshape(m, n) for c in counts]
        fft = [np.fft.rfft(c, axis=1)[:, 1:-1] for c in blocks]
        expected = 2 * np.sum(fft[0].conj() * fft[second], axis=0)
        expected /= np.sqrt(blocks[0].sum() * blocks[second].sum())
        np.testing.assert_array_equal(spectrum.freq, np.fft.rfftfreq(n, 0.125)[1:-1])
        # Allow last-bit FFT and summation differences, including near nulls.
        for field in ("freq", "power", "power_err"):
            np.testing.assert_allclose(
                getattr(spectrum, field),
                getattr(reference, field),
                rtol=2e-13,
                atol=2e-13,
            )
        np.testing.assert_allclose(spectrum.power, expected, rtol=2e-13, atol=2e-13)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["write", "read"])
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    import numpy as np
    from tests.mission_rxte import SHA256, load_observation, reference_events
    from services.project_service import ProjectService
    from services.state_manager import StateManager
    from services.spectrum_service import SpectrumService
    from services.lightcurve_service import LightcurveService
    from services.utility_helpers import issue_file_grant
    import os

    # Synthetic test-only secret, never part of the project or its evidence.
    os.environ["STINGRAY_FILE_GRANT_SECRET"] = (
        "platform-fixture-test-secret-at-least-32-bytes"
    )
    directory = args.directory.resolve()
    directory.mkdir(parents=True, exist_ok=True)

    def grant(path, access):
        return issue_file_grant(str(path), access=access).grant

    if args.mode == "write":
        path = directory / f"{platform.system()}.srproj"
        # Refuse incomplete earlier exchanges before creating another member.
        # Keep exclusive creation for races after this preflight.
        for suffix in ("", ".npz", ".json"):
            if os.path.lexists(str(path) + suffix):
                raise FileExistsError(
                    f"Exchange output already exists: {path.name}{suffix}"
                )
        state = StateManager()
        events = load_observation(StateManager())
        for name, mask in (("a", events.pi < 64), ("b", events.pi >= 64)):
            state.add_event_data(name, events.apply_mask(mask, inplace=False))
        results = [
            SpectrumService(state_manager=state).create_power_spectrum(
                "a", 0.125, output_name="power"
            ),
            SpectrumService(state_manager=state).create_averaged_cross_spectrum(
                "a", "b", 0.125, 8, output_name="cross"
            ),
            LightcurveService(state_manager=state).create_lightcurve_from_event_list(
                "a", 0.125, "curve"
            ),
        ]
        for result in results:
            assert result["success"], result
        verify_fourier(state)
        state.add_analysis_result(
            "typed",
            {
                **typed_measurements(events),
                "provenance": {
                    "original_input": state.get_event_identity("a"),
                    "observation_sha256": SHA256,
                    "other_band": state.get_event_identity("b"),
                },
            },
        )
        renderer = {
            "Power Spectrum": {
                "result": results[0]["data"],
                "warnings": results[0]["warnings"],
                "resultInputs": {"name": "a", "dt": 0.125, "norm": "leahy"},
                "resultIdentity": {
                    "resultId": state.get_spectrum_data("power").result_identity[
                        "result_id"
                    ],
                    "backendSessionId": state.session_id,
                },
            }
        }
        workspace = {"version": 1, "fields": {"draft": "unfinished.", "selection": "a"}}
        saved = ProjectService(state_manager=state).save(
            str(path), grant(path, "write"), renderer, workspace
        )
        assert saved["success"], saved
        expected = dict(
            times=state.get_event_data("a").time,
            other_times=state.get_event_data("b").time,
            counts=state.get_lightcurve_data("curve").counts,
        )
        expected.update({name: obj.power for name, obj in state.get_spectrum_data()})
        for name, obj in state.get_spectrum_data():
            expected[name + "_freq"] = obj.freq
            expected[name + "_err"] = obj.power_err
        with Path(str(path) + ".npz").open("xb") as stream:
            np.savez(stream, **expected)
        identity = dict(
            sha256=checksum(path),
            observation_sha256=SHA256,
            event={
                name: state.get_event_identity(name)
                for name in state.list_event_names()
            },
            curve=state.get_lightcurve_identity("curve"),
            spectra={
                name: obj.result_identity for name, obj in state.get_spectrum_data()
            },
            renderer=renderer,
            workspace=workspace,
        )
        with Path(str(path) + ".json").open("x", encoding="utf-8") as stream:
            json.dump(identity, stream)
        print("PASS wrote", path.name, identity["sha256"])
        return
    paths = sorted(directory.rglob("*.srproj"))
    assert paths, "No project fixtures found"
    for path in paths:
        expected = json.loads(Path(str(path) + ".json").read_text(encoding="utf-8"))
        assert checksum(path) == expected["sha256"]
        state = StateManager()
        opened = ProjectService(state_manager=state).reopen(
            str(path), grant(path, "read")
        )
        assert opened["success"], opened
        measured = "observation_sha256" in expected
        with np.load(str(path) + ".npz", allow_pickle=False) as arrays:
            np.testing.assert_array_equal(
                state.get_event_data("a").time, arrays["times"]
            )
            np.testing.assert_array_equal(
                state.get_lightcurve_data("curve").counts, arrays["counts"]
            )
            if measured:
                np.testing.assert_array_equal(
                    state.get_event_data("b").time, arrays["other_times"]
                )
            for name, obj in state.get_spectrum_data():
                np.testing.assert_array_equal(obj.power, arrays[name])
                if measured:
                    np.testing.assert_array_equal(obj.freq, arrays[name + "_freq"])
                    np.testing.assert_array_equal(obj.power_err, arrays[name + "_err"])
                assert obj.result_identity == expected["spectra"][name]
        for name, identity in expected["event"].items():
            assert state.get_event_identity(name) == identity
        assert state.get_lightcurve_identity("curve") == expected["curve"]
        assert opened["data"]["renderer"] == expected["renderer"]
        assert opened["data"]["workspace"] == expected["workspace"]
        typed = state.get_analysis_result("typed")
        assert typed["unsigned"].dtype == np.dtype("uint64")
        np.testing.assert_array_equal(
            typed["unsigned"], np.array([2**63 + 1, 2**64 - 1], dtype=np.uint64)
        )
        assert typed["big_endian"].dtype.str == ">f8"
        if measured:
            assert (
                typed["provenance"]["observation_sha256"]
                == expected["observation_sha256"]
                == SHA256
            )
            assert typed["provenance"]["other_band"] == expected["event"]["b"]
            original = typed_measurements(reference_events())
            np.testing.assert_array_equal(typed["big_endian"], original["big_endian"])
            np.testing.assert_array_equal(typed["masked"].data, original["masked"].data)
        else:
            # Keep readback of historical CI archives.
            np.testing.assert_array_equal(typed["big_endian"], [1.25, -2.5])
        np.testing.assert_array_equal(typed["masked"].mask, [False, True])
        assert typed["masked"].fill_value == -99
        assert typed["provenance"]["original_input"] == expected["event"]["a"]
        assert checksum(path) == expected["sha256"], (
            "Reopening changed the source archive"
        )
        print(
            "PASS reopened unchanged",
            path.name,
            "on",
            platform.system(),
            expected["sha256"],
        )


if __name__ == "__main__":
    main()
