"""Re-exercise the original independent GTI reference calculations on the native Python."""

import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile


REFERENCE_SHA256 = "b06b86a16c999d1d122a6d551b5a2aca2f9cea77885dd0217234adf067760798"
HERE = Path(__file__).resolve().parent


def intervals(rows):
    return [[row["start"], row["stop"]] for row in rows]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--native-output", type=Path, required=True)
    parser.add_argument("--reference", type=Path, required=True)
    args = parser.parse_args()
    assert hashlib.sha256(args.reference.read_bytes()).hexdigest() == REFERENCE_SHA256
    expected = json.loads(args.reference.read_text())
    evidence = json.loads((args.native_output / "evidence.json").read_text())
    assert evidence["complete"] and evidence["renderer_errors"] == []
    assert evidence["gti_numeric_warning_count"] == 0 and evidence["source_unchanged"]
    assert evidence["reference_sha256"] == REFERENCE_SHA256
    # Invoke exactly the retained independent source/reference calculators, on
    # this installation's real measured FITS and Stingray numerical library.
    with tempfile.TemporaryDirectory(dir=args.native_output, prefix="direct-gti-") as temporary:
        base, extended = (Path(temporary) / name for name in ("base.json", "extended.json"))
        subprocess.run([sys.executable, "-B", str(HERE / "reference_gti.py"), str(base)], check=True)
        subprocess.run([sys.executable, "-B", str(HERE / "extend_reference.py"), str(base), str(extended)], check=True)
        direct = json.loads(extended.read_text())
    # The unrounded decimal string can encode a different native long-double
    # representation; the binary64 wire coordinate and every scientific
    # interval/count/exposure result must be exact against both references.
    excluded = {"prior_reference_sha256", "mjdref_exact"}
    for key in expected.keys() - excluded:
        assert direct[key] == expected[key], key
    inspected = evidence["inspected"]["data"]
    assert inspected["event_count"] == direct["raw_event_count"]
    assert inspected["mjdref"] == direct["mjdref_wire"]
    assert intervals(inspected["intervals"]) == direct["raw_gti_s"]
    assert intervals(evidence["fixed"]["data"]["intervals"]) == direct["fixed_rows"]
    assert [intervals(item["intervals"]) for item in evidence["split"]["data"]["chunks"]] == direct["exposure_chunks"]
    assert [intervals(item["intervals"]) for item in evidence["multi"]["data"]["chunks"]] == direct["multi"]["chunks"]
    assert evidence["multi"]["plot"]["x"] == direct["multi"]["lengths"]
    summary = {"status": "passed", "source_sha256": direct["source_sha256"], "reference_sha256": REFERENCE_SHA256,
               "stingray_version": direct["stingray_version"], "direct_native_mjdref_exact": direct["mjdref_exact"],
               "prior_mjdref_exact": expected["mjdref_exact"], "direct_mjdref_wire": direct["mjdref_wire"],
               "fixed_rows": direct["fixed_rows"], "exposure_chunks": direct["exposure_chunks"], "multi": direct["multi"]}
    with (args.native_output / "independent-verification.json").open("x") as output:
        json.dump(summary, output, indent=2, allow_nan=False)
    print(json.dumps(summary, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
