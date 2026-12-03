"""Independently read native PSD-fit exports without application codec helpers."""

import argparse
import json
from pathlib import Path

from astropy.io import fits
from astropy.table import Table
import numpy as np
from scipy.stats import gamma


def read_export(kind: str, path: Path) -> tuple[Table, dict]:
    if kind == "ecsv":
        table = Table.read(path, format="ascii.ecsv")
        return table, table.meta
    if kind == "fits":
        table = Table.read(path, format="fits", hdu=1)
        with fits.open(path, memmap=False) as hdus:
            metadata = json.loads(hdus["METADATA"].data["JSON"][0])
        return table, metadata
    if kind == "json":
        payload = json.loads(path.read_text())
        assert payload["schema"] == "stingray-explorer.tabular.v1"
        table = Table(payload["columns"])
        for name, unit in payload["column_units"].items():
            if unit is not None:
                table[name].unit = unit
        return table, payload["metadata"]
    raise ValueError(f"Unsupported independent reader: {kind}")


def validate(expected: dict, kind: str, path: Path) -> dict:
    table, metadata = read_export(kind, path)
    frequency = np.asarray(expected["freq"], dtype=float)
    powers = np.asarray(expected["power"], dtype=float)
    averages = np.broadcast_to(np.asarray(expected["m"], dtype=float), powers.shape)
    columns = {
        "freq": frequency,
        "power": powers,
        "m": averages,
        "model_power": np.asarray(expected["model_power"], dtype=float),
        "ratio": np.asarray(expected["ratio"], dtype=float),
        **{
            f"component_{name}": np.asarray(values, dtype=float)
            for name, values in expected["components"].items()
        },
    }
    assert len(table) == len(frequency)
    assert table["freq"].unit.to_string() == "Hz"
    for name, values in columns.items():
        np.testing.assert_array_equal(np.asarray(table[name]), values)
    assert metadata["result_identity"]["result_id"] == expected["result_id"]
    saved = metadata["psd_fit"]
    curve_keys = {"freq", "power", "model_power", "ratio", "components"}
    assert saved == {
        key: value for key, value in expected.items() if key not in curve_keys
    }

    parameters = {row["name"]: row["value"] for row in expected["parameters"]}
    components = {"noise": np.full_like(frequency, parameters["noise"])}
    if "continuum_amplitude" in parameters:
        components["continuum"] = parameters["continuum_amplitude"] * frequency ** (
            -parameters["continuum_index"]
        )
    if "lorentzian_amplitude" in parameters:
        half_width_squared = (parameters["lorentzian_fwhm"] / 2) ** 2
        components["lorentzian"] = (
            parameters["lorentzian_amplitude"]
            * half_width_squared
            / (
                (frequency - parameters["lorentzian_frequency"]) ** 2
                + half_width_squared
            )
        )
    for name, values in components.items():
        np.testing.assert_allclose(
            values, expected["components"][name], rtol=1e-12, atol=1e-13
        )
    model = np.sum(list(components.values()), axis=0)
    np.testing.assert_allclose(model, expected["model_power"], rtol=1e-12, atol=1e-13)
    np.testing.assert_allclose(
        powers / model, expected["ratio"], rtol=1e-12, atol=1e-13
    )
    independent_log_likelihood = float(
        np.sum(gamma.logpdf(powers, a=averages, scale=model / averages))
    )
    np.testing.assert_allclose(
        independent_log_likelihood,
        expected["statistics"]["log_likelihood"],
        rtol=1e-11,
        atol=1e-9,
    )
    return {
        "format": kind,
        "rows": len(table),
        "result_id": expected["result_id"],
        "parent_result_id": expected["parent"]["result_id"],
        "numeric_columns_exact": True,
        "metadata_exact": True,
        "independent_model_and_gamma_likelihood": True,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--expected", required=True, type=Path)
    parser.add_argument("--export", action="append", required=True)
    arguments = parser.parse_args()
    fit = json.loads(arguments.expected.read_text())
    results = []
    for item in arguments.export:
        format_name, filename = item.split("=", 1)
        results.append(validate(fit, format_name, Path(filename)))
    print(json.dumps({"status": "passed", "exports": results}))
