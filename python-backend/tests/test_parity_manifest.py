"""Every public Stingray symbol is mapped to how the app reaches it."""

import importlib.util
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location(
    "parity_manifest", ROOT / "scripts/parity_manifest.py"
)
parity = importlib.util.module_from_spec(_spec)
sys.modules["parity_manifest"] = parity
_spec.loader.exec_module(parity)

ROUTES = {"quicklook/power-spectrum", "utilities/misc"}
BACKEND = "from stingray import Powerspectrum\nps.rebin(f=0.1)\n"
SETTINGS = {"target_stingray": "2.3.2"}


def _check(
    installed, symbols, older=None, version="2.3.2", backend=BACKEND, newer=None
):
    manifest = (SETTINGS, symbols, older or {}, newer or {})
    return parity.check(installed, manifest, ROUTES, backend, version)


def test_installed_stingray_matches_the_manifest():
    version, installed, mapped, problems = parity.run_check()
    assert problems == [], "\n".join(problems)
    assert len(installed) > 400


def test_service_module_import_is_distinct_from_public_sampler():
    from stingray import bexvar

    installed = parity.public_symbols()
    sampler = f"{bexvar.__name__}.{bexvar.bexvar.__name__}"
    assert installed[sampler] == "function"
    references = parity.backend_references(installed, ROOT / "python-backend/services")
    assert "stingray.lightcurve.Lightcurve" in references
    assert "stingray.spectroscopy.waveform" in references
    assert sampler not in references


def test_walker_keys_methods_by_their_defining_class():
    installed = parity.public_symbols()
    assert installed["stingray.powerspectrum.Powerspectrum"] == "class"
    assert installed["stingray.crossspectrum.Crossspectrum.to_norm"] == "method"
    # Inherited unchanged, so it is listed only under Crossspectrum.
    assert "stingray.powerspectrum.Powerspectrum.to_norm" not in installed
    assert installed["stingray.fourier.poisson_level"] == "function"
    assert not any(".tests." in symbol for symbol in installed)


def test_progress_fallback_and_optional_dependency_keep_the_same_public_paths():
    import stingray

    installed = parity.public_symbols()
    target = parity.load_manifest()[0]["target_stingray"]
    for path in (
        "stingray.pulse.accelsearch.show_progress",
        "stingray.utils.show_progress",
    ):
        module_name, name = path.rsplit(".", 1)
        progress = getattr(importlib.import_module(module_name), name, None)
        if progress is None:
            # Older releases can lack target-release API entries.
            assert stingray.__version__ != target
            continue
        assert callable(progress)
        if progress.__module__ != module_name:
            from tqdm import tqdm

            assert progress is tqdm
        assert installed[path] == "function"
        assert not any(symbol.startswith(path + ".") for symbol in installed)


def test_renderer_routes_come_from_the_router():
    routes = parity.renderer_routes(parity.ROUTER.read_text(encoding="utf-8"))
    assert "quicklook/power-spectrum" in routes
    assert "utilities/statistical-functions" in routes
    assert "*" not in routes and "" not in routes


def test_a_complete_manifest_has_no_problems():
    installed = {"stingray.powerspectrum.Powerspectrum": "class"}
    symbols = {"stingray.powerspectrum.Powerspectrum": "page:quicklook/power-spectrum"}
    assert _check(installed, symbols) == []


def test_an_unmapped_symbol_fails():
    installed = {"stingray.fourier.poisson_level": "function"}
    assert _check(installed, {}) == [
        "unmapped: stingray.fourier.poisson_level (function)"
    ]


@pytest.mark.parametrize(
    "status",
    [
        "page:",
        "planned:phase-1",
        "planned:later",
        "exposed:quicklook/power-spectrum",
        "page",
    ],
)
def test_an_unknown_status_fails(status):
    symbols = {"stingray.powerspectrum.Powerspectrum": status}
    problems = _check({"stingray.powerspectrum.Powerspectrum": "class"}, symbols)
    assert problems == [
        f"invalid status for stingray.powerspectrum.Powerspectrum: {status!r}"
    ]


def test_a_route_the_renderer_does_not_define_fails():
    symbols = {"stingray.powerspectrum.Powerspectrum": "page:quicklook/old-page"}
    problems = _check({"stingray.powerspectrum.Powerspectrum": "class"}, symbols)
    assert problems == [
        "unknown route for stingray.powerspectrum.Powerspectrum: 'quicklook/old-page'"
    ]


def test_an_exposed_symbol_the_backend_never_uses_fails():
    symbols = {"stingray.fourier.poisson_level": "option:quicklook/power-spectrum"}
    problems = _check({"stingray.fourier.poisson_level": "function"}, symbols)
    assert problems == [
        "stingray.fourier.poisson_level is mapped to 'option:quicklook/power-spectrum' "
        "but the backend never uses poisson_level"
    ]


def test_planned_and_not_exposed_symbols_need_no_route_or_backend_use():
    symbols = {
        "stingray.fourier.poisson_level": "planned:phase-3",
        "stingray.utils.njit": "not-exposed:Numba stand-in",
    }
    installed = {name: "function" for name in symbols}
    assert _check(installed, symbols) == []


def test_entries_missing_from_the_target_release_are_stale():
    symbols = {"stingray.fourier.removed": "planned:phase-3"}
    assert _check({}, symbols) == [
        "stale: stingray.fourier.removed is not defined by Stingray 2.3.2; "
        "remove it or move it to [older_releases]"
    ]
    # Older supported releases may lack newer symbols.
    assert _check({}, symbols, version="2.2") == []


def test_newer_release_symbols_count_as_mapped_without_being_stale():
    newer = {"stingray.stats.htest_probability": "planned:phase-5"}
    # Installed only by a release newer than the target, such as Stingray main.
    assert (
        _check(
            {"stingray.stats.htest_probability": "function"},
            {},
            version="2.4.0.dev",
            newer=newer,
        )
        == []
    )
    # Absent from the target release, but not stale.
    assert _check({}, {}, newer=newer) == []


def test_a_newer_release_symbol_the_target_defines_is_reported():
    newer = {"stingray.stats.htest_probability": "planned:phase-5"}
    assert _check(
        {"stingray.stats.htest_probability": "function"}, {}, newer=newer
    ) == [
        "released: stingray.stats.htest_probability is defined by Stingray 2.3.2; "
        "move it from [newer_releases] to [symbols]"
    ]


def test_a_symbol_in_two_release_tables_is_reported():
    entry = {"stingray.utils.njit": "not-exposed:Numba stand-in"}
    assert _check({}, {}, entry, newer=entry) == [
        "duplicate: stingray.utils.njit is in both [older_releases] and [newer_releases]"
    ]
    # A release other than the target, so only the duplicate is reported.
    assert _check(
        {"stingray.utils.njit": "function"}, entry, version="2.4.0", newer=entry
    ) == ["duplicate: stingray.utils.njit is in both [symbols] and [newer_releases]"]


def test_older_release_symbols_count_as_mapped_without_being_stale():
    older = {"stingray.utils.njit": "not-exposed:Numba stand-in"}
    assert _check({"stingray.utils.njit": "function"}, {}, older, version="2.3.0") == []
    assert _check({}, {}, older) == []


def test_a_symbol_in_both_tables_fails():
    entry = {"stingray.utils.njit": "not-exposed:Numba stand-in"}
    problems = _check({"stingray.utils.njit": "function"}, entry, entry)
    assert problems == [
        "duplicate: stingray.utils.njit is in both [symbols] and [older_releases]"
    ]


def test_backend_scan_ignores_build_output_and_tests(tmp_path):
    services = parity.BACKEND / "services"
    (tmp_path / "services").mkdir()
    (tmp_path / "services/event_tables.py").write_bytes(
        (services / "event_tables.py").read_bytes()
    )
    for folder in ("dist/stingray-backend/_internal/stingray", "build/x", "tests"):
        (tmp_path / folder).mkdir(parents=True)
        (tmp_path / folder / "data_service.py").write_bytes(
            (services / "data_service.py").read_bytes()
        )
    names, calls = parity.backend_usage(tmp_path)
    assert "EventList" in names and "from_astropy_table" in calls
    assert "FITSTimeseriesReader" not in names
    assert "filter_at_time_intervals" not in calls


def test_backend_review_uses_executable_calls_and_reports_locations():
    from stingray import EventList
    from stingray.base import StingrayObject

    names, calls = parity.backend_usage()
    # These methods appear in the streaming proposal in DataService.
    assert "apply_gti_lists" not in calls
    assert "split_by_number_of_samples" not in calls
    assert "avg_pds_from_iterable" not in names
    assert (
        EventList.from_astropy_table.__func__
        is StingrayObject.from_astropy_table.__func__
    )
    for leaf, receiver in (
        ("from_astropy_table", "EventList"),
        ("filter_at_time_intervals", "reader"),
    ):
        assert any(
            f"{receiver}.{leaf}("
            in (parity.BACKEND / path).read_text().splitlines()[line - 1]
            for path, line in calls[leaf]
        )


INSTALLED = {
    "stingray.gti.create_gti_from_condition": "function",
    "stingray.fourier.poisson_level": "function",
    "stingray.lightcurve.Lightcurve": "class",
    "stingray.lightcurve.Lightcurve.rebin": "method",
}


def test_backend_references_resolve_imports_aliases_and_reexports(tmp_path):
    (tmp_path / "service.py").write_text(
        "from stingray.gti import create_gti_from_condition\n"
        "import stingray.fourier as fourier\n"
        "from stingray import Lightcurve\n"
        "level = fourier.poisson_level(norm='leahy')\n"
    )
    (tmp_path / "dist").mkdir()
    (tmp_path / "dist/bundled.py").write_text(
        "from stingray.fourier import poisson_level\n"
    )
    assert parity.backend_references(INSTALLED, tmp_path) == {
        "stingray.gti.create_gti_from_condition",
        "stingray.fourier.poisson_level",
        "stingray.lightcurve.Lightcurve",
    }


def test_a_planned_function_the_backend_imports_fails():
    symbols = {"stingray.gti.create_gti_from_condition": "planned:phase-4"}
    installed = {"stingray.gti.create_gti_from_condition": "function"}
    problems = parity.check(
        installed,
        (SETTINGS, symbols, {}, {}),
        ROUTES,
        BACKEND,
        "2.3.2",
        backend_references={"stingray.gti.create_gti_from_condition"},
    )
    assert problems == [
        "planned but used: stingray.gti.create_gti_from_condition is imported by the "
        "backend; map it to the route that reaches it, or to 'not-exposed:' with the "
        "internal use and the planned feature"
    ]


def test_internal_use_recorded_as_not_exposed_passes():
    symbols = {
        "stingray.gti.create_gti_from_condition": "not-exposed:used internally; "
        "GTIs from conditions are planned for phase-4"
    }
    installed = {"stingray.gti.create_gti_from_condition": "function"}
    assert (
        parity.check(
            installed,
            (SETTINGS, symbols, {}, {}),
            ROUTES,
            BACKEND,
            "2.3.2",
            backend_references={"stingray.gti.create_gti_from_condition"},
        )
        == []
    )


def test_methods_are_never_flagged_from_a_name_alone():
    # `.rebin(` cannot be tied to a class statically, so planned methods are
    # listed by --suggest-used for review instead of failing the check.
    symbols = {"stingray.lightcurve.Lightcurve.rebin": "planned:phase-4"}
    installed = {"stingray.lightcurve.Lightcurve.rebin": "method"}
    assert (
        parity.check(
            installed,
            (SETTINGS, symbols, {}, {}),
            ROUTES,
            "lc.rebin(dt=2)\n",
            "2.3.2",
            backend_references={"stingray.lightcurve.Lightcurve.rebin"},
        )
        == []
    )


def test_workflow_requires_real_route_and_implementation(tmp_path):
    module = tmp_path / "services"
    module.mkdir()
    (module / "diagnostics.py").write_text(
        "def compute():\n    def nested(): pass\n"
    )
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "example.py").write_text("def example(): pass\n")
    definitions = parity.workflow_functions(tmp_path)
    assert definitions == {"services.diagnostics.compute"}
    key = "stingray.powerspectrum.GtiCorrPowerspectrum"

    def check(value, imports=frozenset()):
        return parity.check(
            {key: "class"},
            (SETTINGS, {key: value}, {}, {}),
            ROUTES,
            BACKEND,
            "2.3.2",
            backend_references=imports,
            workflows=definitions,
        )

    mapped = "workflow:quicklook/power-spectrum@services.diagnostics.compute"
    assert not check(mapped)
    assert "unknown route" in check(mapped.replace("quicklook", "removed"))[0]
    assert "missing implementation" in check(mapped.replace("compute", "nested"))[0]
    assert "invalid status" in check(mapped.split("@")[0])[0]
    assert "invalid status" in check(mapped.replace("services.", "../"))[0]
    assert "directly imported" in check(mapped, {key})[0]
