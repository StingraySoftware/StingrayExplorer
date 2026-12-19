"""Scalar labels for Explorer's generic count tables, including older v1 files."""

import json

from astropy.io import fits


def curve_cards(metadata):
    """Only copy active scientific fields representable in plain FITS cards."""
    cards = {}
    for key, card in (("mission", "TELESCOP"), ("instr", "INSTRUME"), ("err_dist", "ERR_DIST")):
        value = metadata.get(key)
        if isinstance(value, str):
            text = value.strip()
            if text and text.isascii() and text.isprintable():
                cards[card] = text
    return cards


def read_explorer_metadata(hdul):
    """Return bounded v1 metadata, an empty dict if absent, or None if malformed."""
    tables = [hdu for hdu in hdul if hdu.name == "METADATA"]
    if not tables:
        return {}
    meta = tables[0]
    header = meta.header
    # The original writer emits one fixed-width ASCII record. Bound JSON
    # decoding independently of the size of the observation or its GTIs.
    size = header.get("NAXIS1", 0)
    if (
        len(tables) == 1
        and isinstance(meta, fits.BinTableHDU)
        and header.get("HDUCLASS") == "STINGRAY"
        and header.get("HDUCLAS1") == "METADATA"
        and header.get("SCHEMA") == "stingray-explorer.metadata.v1"
        and header.get("NAXIS2") == 1
        and header.get("TFIELDS") == 1
        and header.get("TTYPE1") == "JSON"
        and header.get("TFORM1") == f"{size}A"
        and "TDIM1" not in header
        and 0 < size <= 1024 * 1024
    ):
        try:
            values = json.loads(meta.data["JSON"][0])
            if isinstance(values, dict):
                return values
        except (ValueError, RecursionError, TypeError):
            pass
    return None


def legacy_curve_cards(hdul, messages):
    """Read three scalar fields only. Never restore object IDs or paths."""
    values = read_explorer_metadata(hdul)
    if values is not None:
        return curve_cards(values)
    messages.append(
        "Could not read the legacy Explorer labels and error model from a single "
        "v1 metadata record up to 1 MiB. Check the header and inferred error model."
    )
    return {}
