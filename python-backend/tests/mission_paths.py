"""Locations of genuine optional qualification observations and archives.

Only the explicit test fixture root is configurable. The normal NAS layout
and each consumer's original checksum and identity checks remain unchanged.
"""

from os import getenv
from pathlib import Path

NAS_ROOT = Path(getenv("STINGRAY_TEST_NAS_ROOT") or "/Volumes/data/StingrayExplorer")
MISSION_OBSERVATIONS = NAS_ROOT / "mission-observations"
NICER_TUTORIAL = (
    MISSION_OBSERVATIONS / "nicer" / "1200120106-zenodo-v1"
    / "ni1200120106_0mpu7_cl_bary.evt"
)
