"""Lets the tests import the helper module they share with MVD's tests (``snmp_device``)."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tests"))
