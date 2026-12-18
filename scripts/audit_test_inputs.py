"""List tracked test sources needing mission-data and dependency review.

This is a triage inventory. A selector may identify a real measurement, a
calculated reference or an unrelated UI use of randomness. Conversely a
literal array or a shared helper can hide unverified provenance. No file is
certified by absence of a match. Report paths and categories only.
"""

import argparse
from collections import Counter
from pathlib import Path
import re
import subprocess

ROOT = Path(__file__).resolve().parents[1]
LAYERS = ("python-backend/tests", "src", "electron", "scripts/tests", "scripts", "e2e")
EXCLUDED = re.compile(
    r"(?i)(?:^|/)(?:\.|[^/]*(?:password|credential|secret|backend_auth|api_key)|env[./])"
)
INDICATORS = {
    "substitution": re.compile(
        r"\b(?:mock\w*|Mock\w*|MagicMock|AsyncMock|monkeypatch|patch|spyOn|stubGlobal|"
        r"fake\w*|Fake\w*|useFakeTimers|unmock)\b|dialog\.show\w+\s*=(?!=)"
    ),
    "generated": re.compile(
        r"\b(?:simulated?|synthetic|make_event_list|modulated_event_list|create_workspace_fixture|"
        r"default_rng|RandomState|random|make_lightcurve|make_events)\b|\b[\w/]+_fixture\.py"
    ),
    "known_artificial_file": re.compile(
        r"monol_test|nomission\.evt|lcurve(?:A|_new)\.fits|Fake X-1|xmm_test\.fits"
    ),
    "constructed": re.compile(
        r"\b(?:EventList|Lightcurve|BinTableHDU|PrimaryHDU|ImageHDU|fits\.Column)\s*\("
        r"|\b(?:counts|time|times|power|freq|energy|pi)\s*[:=]\s*\["
    ),
    "mission_reference": re.compile(
        r"\bmission_rxte\b|xte_gx_test\.evt|LightCurve_bexvar\.fits"
    ),
}


def inventory():
    files = (
        subprocess.check_output(["git", "ls-files", "-z", "--", *LAYERS], cwd=ROOT)
        .decode()
        .split("\0")
    )
    for filename in sorted(files):
        if not filename or EXCLUDED.search(filename):
            continue
        path = ROOT / filename
        if path.suffix not in {".ts", ".tsx", ".js", ".mjs", ".cjs", ".py", ".sh"}:
            continue
        layer = next(layer for layer in LAYERS if filename.startswith(layer + "/"))
        if layer == "scripts" and not path.name.startswith(
            ("benchmark_", "check_packaged_", "qualification_", "qualify_")
        ):
            continue
        if layer in {"src", "electron"} and not re.search(
            r"/(?:__tests__|tests?|__mocks__)/|\.(?:test|spec)\.", filename
        ):
            continue
        if path.is_symlink() or not path.is_file():
            continue
        body = path.read_text("utf-8")
        yield (
            layer,
            filename,
            [name for name, regex in INDICATORS.items() if regex.search(body)],
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--files", action="store_true", help="List individual paths and review signals"
    )
    args = parser.parse_args()
    rows = list(inventory())
    if args.files:
        for _, name, signals in rows:
            print(
                name,
                ",".join(signals) or "review dependencies and provenance",
                sep="\t",
            )
    print("layer", "files", *INDICATORS, sep="\t")
    for layer in LAYERS:
        selected = [tags for scope, _, tags in rows if scope == layer]
        totals = Counter(tag for tags in selected for tag in tags)
        print(layer, len(selected), *(totals[name] for name in INDICATORS), sep="\t")


if __name__ == "__main__":
    main()
