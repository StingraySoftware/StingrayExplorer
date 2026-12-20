"""Bind the original independent native Vela reader to its measured references."""

import argparse
from pathlib import Path

from check_native_vela import check, digest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path, help="Private original project and source receipt directory")
    parser.add_argument("--native-output", type=Path, required=True)
    parser.add_argument("--reference", type=Path, required=True)
    parser.add_argument("--receipt-name", default="independent-verification.json")
    args = parser.parse_args()
    assert digest(args.folder / "vela-measured-input.srproj") == "d902ce503bc291e5af83608e281b78b5ea1d1ee4c3b9075027e5abbda7df9871"
    assert digest(args.folder / "source-project-receipt.json") == "6fd35c0df62eff5d1d6977213eb138db357428d170555d8e42ac09db4c4b2bd8"
    assert digest(args.reference) == "f973c0875d0eeaec236e6773736996949f74c5b023a3d8465f2305499bd07cd4"
    check(args.folder, args.native_output, args.reference, args.receipt_name)


if __name__ == "__main__":
    main()
