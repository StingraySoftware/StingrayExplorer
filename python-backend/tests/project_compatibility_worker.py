"""Subprocess fixture generator/consumer for real installed-version checks."""

import argparse
from pathlib import Path
import sys
import tempfile
import zipfile


def check_grouping(source, grouped):
    import numpy as np

    direct = source.rebin(f=2)
    for field in ("power", "freq"):
        np.testing.assert_array_equal(getattr(grouped, field), getattr(direct, field))

    # Independently average complete Fourier pairs. On the 99 s grid, the
    # floating arange edges used by Stingray can miss an input boundary by
    # ~9e-14 bins. Each edge changes at most one sample weight by that
    # fraction. Bound the mean shift by the changed mass times the largest
    # possible deviation from the mean, divided by the remaining mass.
    n = len(source.freq) // 2
    assert len(source.freq) == 2 * n + 1
    eps = np.finfo(float).eps
    edges = np.arange(source.freq[0], source.freq[-1] + source.df, 2 * source.df)
    drift = np.abs(edges[: n + 1] - source.freq[::2]) / np.diff(source.freq).min()
    assert drift.max() < 4 * len(source.freq) * eps
    mass = drift[:-1] + drift[1:]
    peak = np.max(np.abs(source.power))
    limit = (2 * mass / (2 - mass) + 8 * eps) * peak
    pairs = source.power[: 2 * n].reshape(n, 2)
    np.testing.assert_array_less(np.abs(grouped.power - pairs.mean(axis=1)), limit)
    np.testing.assert_allclose(
        grouped.freq,
        source.freq[: 2 * n].reshape(n, 2).mean(axis=1),
        rtol=4 * eps,
        atol=0,
    )
    if np.iscomplexobj(source.power_err):
        # The app propagates the two physical components separately.
        for part in ("real", "imag"):
            errors = getattr(source.power_err, part)[: 2 * n].reshape(n, 2)
            np.testing.assert_allclose(
                getattr(grouped.power_err, part),
                np.sqrt(np.sum(errors**2, axis=1)) / 2,
                rtol=4 * eps,
                atol=0,
            )
    else:
        np.testing.assert_array_equal(grouped.power_err, direct.power_err)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["write", "read"])
    parser.add_argument("path")
    parser.add_argument("--package-dir")
    parser.add_argument("--expected", required=True)
    arguments = parser.parse_args()
    if arguments.package_dir:
        sys.path.insert(0, arguments.package_dir)
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    import os
    import json
    import numpy as np
    import stingray
    from stingray import DynamicalPowerspectrum
    from services.scientific_compatibility import compatible_bispectrum
    from tests.mission_rxte import load_observation, reference_events
    from services.project_service import GROUPS, SCHEMA, ProjectService, encode
    from services.state_manager import StateManager
    from services.spectrum_service import SpectrumService
    from services.lightcurve_service import LightcurveService
    from services.spectrum_products import spectrum_table
    from tests.mission_session import _start_session, grant as make_grant

    assert stingray.__version__ == arguments.expected, stingray.__version__
    path = Path(arguments.path).absolute()
    _start_session()
    state = StateManager()
    service = ProjectService(state_manager=state)
    if arguments.mode == "write":
        for suffix in ("", ".expected.npz", ".identity.json", ".legacy.json"):
            if os.path.lexists(str(path) + suffix):
                raise FileExistsError(f"Existing matrix output: {path.name}{suffix}")
        source = load_observation(StateManager())
        for name, mask in (("a", source.pi < 64), ("b", source.pi >= 64)):
            state.add_event_data(name, source.apply_mask(mask, inplace=False))
        # Exercise the original inline codec in the actual producer runtime.
        legacy = {
            "schema": SCHEMA,
            "stingray_version": stingray.__version__,
            "state": encode({key: getattr(state, "_" + key) for key in GROUPS}),
            "event_ids": state._event_identities,
            "lightcurve_ids": {},
            "renderer": encode({}),
        }
        spectra = SpectrumService(state_manager=state)
        for result in [
            spectra.create_power_spectrum("a", 0.125, output_name="power"),
            spectra.create_cross_spectrum("a", "b", 0.125, output_name="cross"),
            spectra.create_averaged_power_spectrum(
                "a", 0.125, 8, output_name="averaged"
            ),
            spectra.create_averaged_cross_spectrum(
                "a", "b", 0.125, 8, output_name="averaged-cross"
            ),
        ]:
            assert result["success"], result
        result = LightcurveService(
            state_manager=state
        ).create_lightcurve_from_event_list("a", 0.125, "curve")
        assert result["success"], result
        state.add_analysis_result(
            "bispectrum",
            compatible_bispectrum(state.get_lightcurve_data("curve"), maxlag=4),
        )
        result = spectra.create_dynamical_power_spectrum(
            "a", 0.125, 8, norm="frac", output_name="dynamic"
        )
        assert result["success"], result
        dynamic = state.get_spectrum_data("dynamic")
        direct = DynamicalPowerspectrum(
            state.get_lightcurve_data("curve"), segment_size=8, sample_time=0.125
        )
        for field in ("dyn_ps", "time", "freq"):
            np.testing.assert_array_equal(
                getattr(dynamic, field), getattr(direct, field)
            )
        result = service.save(
            str(path),
            make_grant(path, "write"),
            {},
            {"version": 1, "fields": {"draft": "unfinished"}},
        )
        assert result["success"], result
        with Path(str(path) + ".legacy.json").open("x", encoding="utf-8") as file:
            json.dump(legacy, file, allow_nan=False)
        expected = dict(
            other_times=state.get_event_data("b").time,
            mjdref=source.mjdref,
            times=state.get_event_data("a").time,
            counts=state.get_lightcurve_data("curve").counts,
            bispectrum=state.get_analysis_result("bispectrum").bispec,
            dynamic=dynamic.dyn_ps,
            dynamic_time=dynamic.time,
        )
        for name, obj in state.get_spectrum_data():
            expected[name + "_freq"] = obj.freq
            if name != "dynamic":
                expected[name] = obj.power
                expected[name + "_err"] = obj.power_err
        with Path(str(path) + ".expected.npz").open("xb") as file:
            np.savez(file, **expected)
        with Path(str(path) + ".identity.json").open("x", encoding="utf-8") as file:
            json.dump(
                {name: obj.result_identity for name, obj in state.get_spectrum_data()},
                file,
            )
    else:
        result = service.reopen(str(path), make_grant(path, "read"))
        assert result["success"], result
        with np.load(str(path) + ".expected.npz", allow_pickle=False) as arrays:
            expected = dict(arrays)
        np.testing.assert_array_equal(state.get_event_data("a").time, expected["times"])
        measured = "mjdref" in expected
        if measured:
            source = reference_events()
            report = result["data"]["compatibility"]
            assert bool(result["warnings"]) == report["cross_version"]
            assert report["runtime_stingray_version"] == stingray.__version__
            with zipfile.ZipFile(path) as archive:
                manifest = json.loads(archive.read("manifest.json"))
            assert manifest["stingray_version"] == report["source_stingray_version"]
            assert state._event_identities == manifest["event_ids"]
            assert state._lightcurve_identities == manifest["lightcurve_ids"]
            with tempfile.TemporaryDirectory() as folder:
                resaved = Path(folder) / "resaved.srproj"
                saved = service.save(
                    str(resaved),
                    make_grant(resaved, "write"),
                    result["data"]["renderer"],
                    result["data"]["workspace"],
                )
                assert saved["success"], saved
                with zipfile.ZipFile(resaved) as archive:
                    restored_manifest = json.loads(archive.read("manifest.json"))
                assert restored_manifest["compatibility_history"] == [report]
                assert restored_manifest["event_ids"] == manifest["event_ids"]
                assert restored_manifest["stingray_version"] == stingray.__version__
            legacy = Path(str(path) + ".legacy.json")
            older = StateManager()
            restored_legacy = ProjectService(older).reopen(
                str(legacy), make_grant(legacy, "read")
            )
            assert restored_legacy["success"], restored_legacy
            assert older._event_identities == state._event_identities
            old_report = restored_legacy["data"]["compatibility"]
            assert old_report["source_project_schema"] == SCHEMA
            assert old_report["source_stingray_version"] == manifest["stingray_version"]
            assert old_report["runtime_stingray_version"] == stingray.__version__
            for name in ("a", "b"):
                old = older.get_event_data(name)
                assert old.mjdref == source.mjdref
                np.testing.assert_array_equal(old.time, state.get_event_data(name).time)
                np.testing.assert_array_equal(old.gti, source.gti)
            np.testing.assert_array_equal(
                state.get_event_data("b").time, expected["other_times"]
            )
            for name, mask in (("a", source.pi < 64), ("b", source.pi >= 64)):
                restored = state.get_event_data(name)
                assert restored.mjdref == expected["mjdref"] == source.mjdref
                np.testing.assert_array_equal(restored.gti, source.gti)
                for field in ("time", "energy", "pi", "detector_id"):
                    np.testing.assert_array_equal(
                        getattr(restored, field), getattr(source, field)[mask]
                    )
            edges = source.gti[0, 0] + np.arange(793) / 8
            counts = np.diff(np.searchsorted(source.time[source.pi < 64], edges))
            np.testing.assert_array_equal(counts, expected["counts"])
        else:
            # Keep accepting historical matrix artifacts.
            assert state.get_event_data("a").mjdref == np.longdouble(
                "55000.123456789012345"
            )
        np.testing.assert_array_equal(
            state.get_lightcurve_data("curve").counts, expected["counts"]
        )
        np.testing.assert_array_equal(
            state.get_analysis_result("bispectrum").bispec, expected["bispectrum"]
        )
        dynamic = (
            state.get_spectrum_data("dynamic")
            if measured
            else state.get_analysis_result("dynamic")
        )
        np.testing.assert_array_equal(dynamic.dyn_ps, expected["dynamic"])
        identities = json.loads(Path(str(path) + ".identity.json").read_text())
        for name, obj in state.get_spectrum_data():
            assert obj.result_identity == identities[name]
            assert (
                obj.result_identity["provenance"]["stingray_version"]
                == result["data"]["compatibility"]["source_stingray_version"]
            )
            table = spectrum_table(obj)
            if name == "dynamic":
                np.testing.assert_array_equal(obj.time, expected["dynamic_time"])
                np.testing.assert_array_equal(obj.freq, expected["dynamic_freq"])
                np.testing.assert_array_equal(table["power"], obj.dyn_ps.ravel())
                np.testing.assert_array_equal(
                    table["freq"], np.repeat(obj.freq, len(obj.time))
                )
                np.testing.assert_array_equal(
                    table["time"], np.tile(obj.time, len(obj.freq))
                )
                continue
            np.testing.assert_array_equal(obj.power, expected[name])
            if measured:
                np.testing.assert_array_equal(obj.freq, expected[name + "_freq"])
                np.testing.assert_array_equal(obj.power_err, expected[name + "_err"])
                np.testing.assert_array_equal(table["freq"], obj.freq)
                if np.iscomplexobj(obj.power):
                    np.testing.assert_array_equal(table["power_real"], obj.power.real)
                    np.testing.assert_array_equal(table["power_imag"], obj.power.imag)
                else:
                    np.testing.assert_array_equal(table["power"], obj.power)
            rebinned = SpectrumService(state_manager=state).rebin_spectrum(
                name,
                2,
                output_name=name + "-new",
                expected_result_id=obj.result_identity["result_id"],
            )
            assert rebinned["success"], rebinned
            if measured:
                check_grouping(obj, state.get_spectrum_data(name + "-new"))
        rebinned = LightcurveService(state_manager=state).rebin_lightcurve(
            "curve", 2, "new-curve"
        )
        assert rebinned["success"], rebinned
        if measured:
            np.testing.assert_array_equal(
                state.get_lightcurve_data("new-curve").counts,
                counts.reshape(-1, 2).sum(axis=1),
            )
        print(result["data"]["compatibility"])
    print("PASS", arguments.mode, stingray.__version__, path.name)


if __name__ == "__main__":
    main()
