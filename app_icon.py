"""Shared application identity and icon asset path (no GTK import)."""

from __future__ import annotations

import os

APP_ID = "org.mrid6.GpuModeSwitch"
APP_ICON_NAME = APP_ID
APP_ICON_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "long.svg")
