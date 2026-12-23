"""Lets the tests import the helper modules next to them (``fake_tailscale``), and keeps
building an app cheap: nearly every test builds one or more, and calls only a few routes."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

import cheap_apps

cheap_apps.install()
