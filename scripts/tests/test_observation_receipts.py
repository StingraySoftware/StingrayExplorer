"""The observation benchmark must hash scientific values across project reopen."""

import gzip
import hashlib
import importlib.util
from pathlib import Path

import numpy as np


ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("benchmark_observation", ROOT / "scripts/benchmark_observation.py")
benchmark = importlib.util.module_from_spec(spec)
spec.loader.exec_module(benchmark)


def test_rxte_reopened_array_receipts():
    # The pinned XTE_SE extension starts after five 2880-byte blocks.
    # Read its first (double TIME) column independently on the Intel runner,
    # where Astropy and Stingray may not be installed.
    raw = (ROOT / "files/data/xte_gx_test.evt.gz").read_bytes()
    assert hashlib.sha256(raw).hexdigest() == "34fe9cbfe71bf89b5bec24e93adc113557c3a09349e90f51476beb8a24bfbf6d"
    table = gzip.decompress(raw)
    times = np.ndarray((3518,), dtype=">f8", buffer=table, offset=14400, strides=(14,))
    arrivals = times.astype(np.longdouble) + np.longdouble(2) ** -21
    counts = np.histogram(arrivals, bins=512)[0]
    transform = np.fft.rfft(counts).astype(np.clongdouble)
    for values in (arrivals, transform, arrivals[1::2], transform[::-1]):
        before = values.tobytes()
        restored = values.copy()
        if np.finfo(values.dtype).nmant == 63:
            # See project_archive._write_x87. Only storage padding changes.
            restored.view(np.uint8).reshape(-1, values.real.itemsize)[:, 10:] = 0
        np.testing.assert_array_equal(values, restored)
        receipt = benchmark.array_receipt(values)
        assert values.tobytes() == before
        assert receipt["sha256"] == hashlib.sha256(restored.tobytes()).hexdigest()
        assert receipt == benchmark.array_receipt(restored)
        assert receipt != benchmark.array_receipt(values[::-1])


if __name__ == "__main__":
    test_rxte_reopened_array_receipts()
