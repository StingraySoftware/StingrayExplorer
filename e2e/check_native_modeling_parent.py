"""Direct Stingray and independent real RXTE PSD/constant MLE reference."""

import argparse
import json
from pathlib import Path
import sys

import numpy as np
from scipy.stats import gamma

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "python-backend"))


def main():
    from check_packaged_modeling import measured_psd_reference
    from tests.mission_rxte import SHA256, reference_events

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--parent", required=True, type=Path)
    parser.add_argument("--fit", required=True, type=Path)
    parser.add_argument("--family", choices=("modeling", "posterior"), required=True)
    args = parser.parse_args()
    parent = json.loads(args.parent.read_text())
    fitted = json.loads(args.fit.read_text())
    direct, evidence = measured_psd_reference(reference_events(), 1 / 128, 8.0)
    assert parent["norm"] == "leahy" and parent["n_averaged"] == direct.m == 12
    np.testing.assert_array_equal(parent["freq"], direct.freq)
    np.testing.assert_allclose(parent["power"], direct.power, rtol=2e-12, atol=1e-12)
    assert fitted["parent"]["result_id"] == parent["result_id"] and fitted["model"] == "constant"
    indices = fitted["input_snapshot"]["frequency_indices"]
    powers = np.asarray(direct.power[indices], dtype=np.float64)
    np.testing.assert_array_equal(fitted["freq"], direct.freq[indices])
    np.testing.assert_allclose(fitted["power"], powers, rtol=2e-12, atol=1e-12)
    mean = float(powers.mean())
    np.testing.assert_allclose(fitted["parameters"][0]["value"], mean, rtol=1e-6)
    model = np.asarray(fitted["model_power"], dtype=np.float64)
    ll = gamma.logpdf(powers, direct.m, scale=model / direct.m).sum()
    np.testing.assert_allclose(fitted["statistics"]["log_likelihood"], ll, rtol=1e-11, atol=1e-9)
    print(json.dumps({"status": "passed", "source_sha256": SHA256, "family": args.family,
                      "direct_stingray_and_fft": evidence, "mean_power_mle": mean,
                      "independent_gamma_log_likelihood": float(ll)}))


if __name__ == "__main__":
    main()
