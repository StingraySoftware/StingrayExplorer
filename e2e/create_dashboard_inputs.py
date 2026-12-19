"""Prepare documented FITS selections and the existing measured dashboard references."""

import argparse
from decimal import Decimal
import json
from hashlib import sha256
from pathlib import Path
import sys

import numpy as np
from astropy.io import fits
import stingray

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "python-backend"))

from tests.mission_dashboard import CONFIG, independent_dashboard, observations  # noqa: E402
from tests.mission_rxte import OBSERVATION as RXTE, SHA256 as RXTE_SHA  # noqa: E402
from tests.mission_nicer import OBSERVATION as NICER, SHA256 as NICER_SHA  # noqa: E402


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def select_gti(hdu, start, stop):
    selected = fits.BinTableHDU.from_columns(hdu.columns, header=hdu.header, nrows=1)
    selected.data["START"] = [start]
    selected.data["STOP"] = [stop]
    selected.header.update(TSTART=start, TSTOP=stop)
    return selected


def selection(source, expected, destination, mission):
    start, stop = map(float, expected.gti[0])
    with fits.open(source) as hdus:
        event = hdus[1]
        header = event.header.copy()
        rows = event.data
        raw = rows["TIME"].astype(np.longdouble)
        center = np.longdouble(str(header["TIMEDEL"])) / 2
        timezero = np.longdouble(str(header["TIMEZERO"]))
        if mission == "M82":
            # Same exact binary epoch as mission_rxte.local_epoch_events.
            offset_days = Decimal("5830.99365234375")
            days = np.longdouble(str(offset_days))
            offset = days * 86400
            whole_days = int(days)
            # Keep the fractional MJD reference separate from the large integer
            # day count. Adding and subtracting the whole epoch on binary64
            # hosts would discard several nanoseconds before writing the header.
            fraction = Decimal(str(header["MJDREFF"])) + (offset_days - whole_days)
            carry = int(fraction)
            clock = {
                "MJDREFI": header["MJDREFI"] + whole_days + carry,
                "MJDREFF": float(fraction - carry),
            }
            assert Decimal(str(clock["MJDREFF"])) == fraction - carry
            raw_local = raw - offset
            mask = (raw_local + center >= start) & (raw_local + center < stop)
            gtis = [select_gti(hdu, start, stop) for hdu in hdus if hdu.name == "GTI"]
            local_rows = rows[mask].copy()
            local_rows["TIME"] = raw_local[mask]
        else:
            clock = {"MJDREFI": header["MJDREFI"], "MJDREFF": header["MJDREFF"]}
            # Retain NICER's raw timestamps, physical TIMEZERO and native TT clock.
            absolute = raw + timezero + center
            mask = (absolute >= start) & (absolute < stop)
            local_rows = rows[mask].copy()
            gtis = [select_gti(hdus["GTI"], start - timezero, stop - timezero)]
        assert np.count_nonzero(mask) == len(expected.time)
        event = fits.BinTableHDU(data=local_rows, header=header)
        # FITS START/STOP headers follow the original stored-coordinate convention.
        event.header.update(
            **clock,
            TSTART=start - float(timezero),
            TSTOP=stop - float(timezero),
            SRCSHA=digest(source),
            EXPOSURE=stop - start,
        )
        event.header.add_history(
            "Measured event rows selected within the common Good-Time Interval"
        )
        event.header.add_history(f"Original source product: {source.name}")
        if mission == "M82":
            event.header.add_history(
                "Time rebased by exact MJD offset 5830.99365234375 days"
            )
        for gti in gtis:
            gti.header.update(**clock)
        primary = hdus[0].copy()
        if mission == "NICER":
            primary.header.update(
                **clock,
                TSTART=start - float(timezero),
                TSTOP=stop - float(timezero),
                EXPOSURE=stop - start,
            )
        # Use the common GTI, rather than preserve broader auxiliary detector
        # operating ranges that extend outside the selected event product.
        fits.HDUList([primary, event, *gtis]).writeto(destination, checksum=True)
    with fits.open(destination) as hdus:
        assert all(hdu.verify_checksum() == hdu.verify_datasum() == 1 for hdu in hdus)
        for hdu in hdus[1:]:
            assert all(
                Decimal(str(hdu.header[key])) == Decimal(str(value))
                for key, value in clock.items()
            )


def main(output):
    output.mkdir()
    references = observations()
    # The previously verified reference implementation supplies direct
    # Stingray and independent FFT/count comparisons exactly once per input.
    provenance = {}
    for name, source, expected_sha in (
        ("M82", RXTE, RXTE_SHA),
        ("NICER", NICER, NICER_SHA),
    ):
        assert digest(source) == expected_sha
        path = output / f"{name.lower()}.evt"
        events = references[name]
        selection(source, events, path, name)
        provenance[name] = {
            "source": str(source.relative_to(ROOT)),
            "source_sha256": expected_sha,
            "selected_sha256": digest(path),
            "n_events": len(events.time),
            "gti": events.gti.astype(float).tolist(),
            "timesys": events.timesys,
            "timeref": events.timeref,
            "mjdref": str(events.mjdref),
            "time_resolution": float(events.dt),
            "file": path.name,
        }
    evidence = {
        "stingray": stingray.__version__,
        "config": CONFIG,
        "observations": provenance,
        "panels": {
            name: independent_dashboard(events) for name, events in references.items()
        },
    }
    (output / "reference.json").write_text(
        json.dumps(evidence, indent=2, allow_nan=False) + "\n"
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    main(parser.parse_args().output)
