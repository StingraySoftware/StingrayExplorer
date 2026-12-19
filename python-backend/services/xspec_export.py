"""One exclusive bundle of OGIP Type I spectra and a shared diagonal response."""

import hashlib
import io
import json
from zipfile import ZIP_DEFLATED, ZipFile

import numpy as np
from astropy.io import fits

from .spectral_exchange import export_identity, geometry, publish_exchange_file
from .verified_table import check_export

_GUIDE = """Stingray Explorer XSPEC exchange v1

Extract to a fresh directory. From that directory load a .pha file with
the XSPEC data command. Each file refers to the same unity.rsp. No detector
calibration, background correction or extra area factor is applied here.
The file stem is the measured column in source.json. power_real is the
cospectrum. Use source.json for original units, values and provenance.

XSPEC treats the horizontal axis as keV. For Fourier data the numbers
represent Hz. RATE and STAT_ERR hold the value and error multiplied by
the original bin width with a nominal exposure of one second. These are
fitting coordinates. They do not measure incident photon flux. FITS real
columns are rounded to single precision. Use source.json for analysis
at the original tabular precision.

Exclude QUALITY=1 channels (missing data or missing/nonpositive error).
Their zero placeholders are invalid. Fully usable series also have
four-column text files with low edge, high edge, integrated value and
integrated uncertainty, following the ftflx2xsp convention.
Choose a statistic suitable for the original observable. In particular,
these are not Poisson counts. Neighbouring bins and the real and imaginary
parts may be correlated. No likelihood or significance is implied.
"""


def _real(values):
    with np.errstate(over="ignore", under="ignore"):
        result = np.asarray(values, dtype=np.float32)
    if not np.all(np.isfinite(result)) or not np.allclose(
        result, values, rtol=1e-7, atol=0
    ):
        raise ValueError(
            "Spectrum exceeds OGIP single precision range. Choose JSON or ECSV."
        )
    return result


def _edges(x, half):
    low, high = x - half, x + half
    if not np.allclose(high[:-1], low[1:], rtol=1e-12, atol=0):
        raise ValueError("XSPEC requires contiguous bins")
    # Use one shared representation for adjoining edges despite roundoff.
    edges = np.r_[low[0], high]
    if edges[0] < 0 or np.any(np.diff(_real(edges)) <= 0):
        raise ValueError("XSPEC requires distinct, nonnegative OGIP bin edges")
    return edges


def _response(edges, channels):
    n = len(channels)
    low, high = _real(edges[:-1]), _real(edges[1:])
    one = np.ones(n, dtype=np.int16)
    return [
        (
            "MATRIX",
            dict(
                HDUCLAS1="RESPONSE",
                HDUCLAS2="RSP_MATRIX",
                HDUCLAS3="FULL",
                HDUVERS="1.3.0",
                TLMIN4=1,
                TLMAX4=n,
                NUMGRP=n,
                NUMELT=n,
                LO_THRES=0.0,
            ),
            [
                ("ENERG_LO", "E", low, "keV"),
                ("ENERG_HI", "E", high, "keV"),
                ("N_GRP", "I", one, None),
                ("F_CHAN", "J", channels, None),
                ("N_CHAN", "J", one.astype(np.int32), None),
                ("MATRIX", "E", one.astype(np.float32), None),
            ],
        ),
        (
            "EBOUNDS",
            dict(
                HDUCLAS1="RESPONSE",
                HDUCLAS2="EBOUNDS",
                HDUVERS="1.2.0",
                TLMIN1=1,
                TLMAX1=n,
            ),
            [
                ("CHANNEL", "J", channels, None),
                ("E_MIN", "E", low, "keV"),
                ("E_MAX", "E", high, "keV"),
            ],
        ),
    ]


def _spectrum(channels, rate, stat, bad):
    return [
        (
            "SPECTRUM",
            dict(
                HDUCLAS1="SPECTRUM",
                HDUCLAS2="NET",
                HDUCLAS3="RATE",
                HDUCLAS4="TYPE:I",
                HDUVERS="1.2.1",
                EXPOSURE=1.0,
                TLMIN1=1,
                TLMAX1=len(channels),
                POISSERR=False,
                GROUPING=0,
                SYS_ERR=0.0,
                AREASCAL=1.0,
                BACKSCAL=1.0,
                CORRSCAL=1.0,
                RESPFILE="unity.rsp",
                ANCRFILE="NONE",
                BACKFILE="NONE",
                CORRFILE="NONE",
            ),
            [
                ("CHANNEL", "J", channels, None),
                ("RATE", "E", _real(rate), "count/s"),
                ("STAT_ERR", "E", _real(stat), "count/s"),
                ("QUALITY", "I", bad.astype(np.int16), None),
            ],
        ),
    ]


def _header(header, size):
    return dict(
        header,
        HDUCLASS="OGIP",
        TELESCOP="NONE",
        INSTRUME="NONE",
        FILTER="NONE",
        DETCHANS=size,
        CHANTYPE="PI",
    )


def _encode_fits(spec):
    stream = io.BytesIO()
    hdus = [fits.PrimaryHDU()]
    for name, header, fields in spec:
        hdu = fits.BinTableHDU.from_columns(
            [
                fits.Column(name=column, format=fmt, array=values, unit=unit)
                for column, fmt, values, unit in fields
            ],
            name=name,
        )
        hdu.header.update(_header(header, len(hdu.data)))
        hdus.append(hdu)
    fits.HDUList(hdus).writeto(stream, checksum=True)
    return stream.getvalue()


def _verify_fits(raw, spec):
    with fits.open(io.BytesIO(raw), memmap=False) as hdus:
        hdus.verify("exception")
        for hdu in hdus:
            if hdu.verify_checksum() != 1 or hdu.verify_datasum() != 1:
                raise ValueError("OGIP FITS checksum changed")
        for hdu, (name, header, fields) in zip(hdus[1:], spec, strict=True):
            if hdu.name != name or any(
                hdu.header.get(k) != v
                for k, v in _header(header, len(hdu.data)).items()
            ):
                raise ValueError("OGIP extension or keyword changed")
            for column, (key, fmt, values, unit) in zip(
                hdu.columns, fields, strict=True
            ):
                if (column.name, column.format, column.unit) != (
                    key,
                    fmt,
                    unit,
                ) or not np.array_equal(hdu.data[key], values):
                    raise ValueError("OGIP columns, units or scientific values changed")


def _products(obj, payload, warnings):
    columns = payload["columns"]
    axis, half, pairs = geometry(obj, payload["object_type"], columns)
    edges = _edges(np.asarray(columns[axis], dtype=float), half)
    channels = np.arange(1, len(half) + 1, dtype=np.int32)
    files = {"unity.rsp": _response(edges, channels)}
    text = {}
    usable = 0
    for key, error in pairs:
        if error not in columns:
            raise ValueError(f"XSPEC requires an uncertainty column for {key}")
        y, err = (np.asarray(columns[k], dtype=float) for k in (key, error))
        if y.shape != half.shape or err.shape != half.shape or np.any(err < 0):
            raise ValueError(f"Invalid measurements or uncertainties for {key}")
        bad = ~np.isfinite(y) | ~np.isfinite(err) | (err == 0)
        usable += np.count_nonzero(~bad)
        with np.errstate(over="raise", under="raise", invalid="raise"):
            rate = np.where(bad, 0, y) * (2 * half)
            stat = np.where(bad, 0, err) * (2 * half)
        files[key + ".pha"] = _spectrum(channels, rate, stat, bad)
        if bad.any():
            warnings.append(
                f"{key} has {bad.sum()} unusable channels. Exclude QUALITY=1."
            )
        else:
            text[key + ".txt"] = np.column_stack((edges[:-1], edges[1:], rate, stat))
    if not usable:
        raise ValueError(
            "XSPEC requires a finite measurement with a positive uncertainty"
        )
    return files, text


def _check_archive(raw, files, text, source):
    with ZipFile(io.BytesIO(raw)) as archive:
        if sorted(archive.namelist()) != sorted(
            [*files, *text, "source.json", "README.txt"]
        ):
            raise ValueError("XSPEC archive members changed")
        if (
            archive.read("source.json") != source
            or archive.read("README.txt") != _GUIDE.encode()
        ):
            raise ValueError("XSPEC metadata changed")
        for name, spec in files.items():
            _verify_fits(archive.read(name), spec)
        for name, values in text.items():
            if not np.array_equal(
                np.loadtxt(io.BytesIO(archive.read(name)), ndmin=2), values
            ):
                raise ValueError("XSPEC integrated columns changed")


def export_xspec(publication, obj, payload, expected_id, warnings):
    identity = export_identity(obj, payload, expected_id, "XSPEC")
    source = json.dumps(
        payload, ensure_ascii=True, allow_nan=False, separators=(",", ":")
    ).encode()
    if len(source) > 8 * 1024**2:
        raise ValueError("XSPEC source table exceeds 8 MiB. Choose JSON or ECSV.")
    files, text = _products(obj, payload, warnings)
    buffer = io.BytesIO()
    with ZipFile(buffer, "w", compression=ZIP_DEFLATED) as archive:
        archive.writestr("source.json", source)
        archive.writestr("README.txt", _GUIDE)
        for name, spec in files.items():
            archive.writestr(name, _encode_fits(spec))
        for name, values in text.items():
            stream = io.BytesIO()
            np.savetxt(stream, values, fmt="%.17g")
            archive.writestr(name, stream.getvalue())
    digest = hashlib.sha256(source).hexdigest()
    _, limitation = check_export(source, digest)
    receipt = publish_exchange_file(
        publication,
        payload,
        identity,
        warnings,
        "xspec",
        ".zip",
        buffer.getvalue(),
        lambda reopened: _check_archive(reopened, files, text, source),
        [
            "OGIP headers, quality, rates, errors, checksums and unity response",
            "Source JSON and all available integrated text vectors",
        ],
    )
    receipt["source_sha256"] = digest
    if limitation:
        receipt["import_limitation"] = limitation
    return receipt
