"""Read an actual native assessment parent against measured RXTE M82 photons."""

import argparse
import gzip
import hashlib
import json
from pathlib import Path
import sys

from astropy import units as u
from astropy.io import fits
from astropy.table import Table
import numpy as np


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--mission-file", type=Path, required=True)
    parser.add_argument("--parent", type=Path, required=True)
    parser.add_argument("--export", type=Path, required=True)
    args = parser.parse_args()
    sys.path[:0] = [str(args.root / "scripts"), str(args.root / "python-backend")]
    from check_packaged_modeling import measured_psd_reference
    from tests.mission_rxte import OBSERVATION, SHA256, reference_events

    assert hashlib.sha256(OBSERVATION.read_bytes()).hexdigest() == SHA256
    selected = args.mission_file.read_bytes()
    assert selected == gzip.decompress(OBSERVATION.read_bytes())
    with fits.open(args.mission_file) as hdus:
        assert all(hdu.verify_checksum() == hdu.verify_datasum() == 1 for hdu in hdus)
    parent = json.loads(args.parent.read_text())
    direct, evidence = measured_psd_reference(reference_events(), 0.125, 8)
    assert parent["norm"] == "leahy" and parent["n_averaged"] == direct.m
    np.testing.assert_array_equal(parent["freq"], direct.freq)
    np.testing.assert_allclose(parent["power"], direct.power, rtol=2e-12, atol=1e-12)
    table = Table.read(args.export, format="ascii.ecsv")
    assert table.meta["result_identity"]["result_id"] == parent["result_id"]
    np.testing.assert_array_equal(table["freq"], direct.freq)
    np.testing.assert_allclose(table["power"], direct.power, rtol=2e-12, atol=1e-12)
    np.testing.assert_allclose(table["power_err"], direct.power_err, rtol=2e-12, atol=1e-12)
    np.testing.assert_array_equal(table["n_averaged"], np.full(len(table), direct.m))
    assert table["freq"].unit == u.Hz
    for column in ("power", "power_err"):
        assert u.Unit(table[column].unit or "") == u.dimensionless_unscaled
    evidence.update(
        source_sha256=SHA256,
        selected_sha256=hashlib.sha256(selected).hexdigest(),
        source_dataset_id=parent["inputs"][0]["dataset_id"],
        parent_result_id=parent["result_id"],
        power_max_absolute_difference=float(np.max(abs(np.asarray(parent["power"]) - direct.power))),
        error_max_absolute_difference=float(np.max(abs(np.asarray(table["power_err"]) - direct.power_err))),
    )
    print(json.dumps(evidence))


if __name__ == "__main__":
    main()
