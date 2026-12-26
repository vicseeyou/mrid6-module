"""Shared visual theme for the MRID6 desktop apps."""

from __future__ import annotations

import gi

gi.require_version("Gdk", "4.0")
gi.require_version("Gtk", "4.0")
from gi.repository import Gdk, Gtk

from app_icon import APP_ICON_PATH


def app_icon_picture(size: int) -> Gtk.Picture:
    """Return the 驯龙高手 icon rendered from long.svg at a fixed square size."""
    picture = Gtk.Picture.new_for_filename(APP_ICON_PATH)
    picture.set_content_fit(Gtk.ContentFit.CONTAIN)
    picture.set_can_shrink(True)
    picture.set_size_request(size, size)
    picture.set_halign(Gtk.Align.CENTER)
    picture.set_valign(Gtk.Align.CENTER)
    return picture


STYLE = b"""
.page-root { padding: 24px 28px 28px; }
.hero-banner { background: linear-gradient(135deg, alpha(@theme_selected_bg_color, 0.26), alpha(@theme_selected_bg_color, 0.05)); border-radius: 20px; padding: 18px 22px; }
.hero-icon { background: alpha(@theme_selected_bg_color, 0.85); border-radius: 14px; padding: 10px; }
.hero-title { font-size: 28px; font-weight: 800; }
.hero-subtitle { color: alpha(@theme_fg_color, 0.68); font-size: 13px; }
.page-title { font-size: 24px; font-weight: 750; }
.page-subtitle { color: alpha(@theme_fg_color, 0.62); font-size: 13px; }
.panel-card { background: @theme_base_color; border: 1px solid alpha(@theme_fg_color, 0.12); border-radius: 18px; padding: 22px; }
.card-title { font-size: 18px; font-weight: 700; }
.card-icon { color: @theme_selected_bg_color; }
.section-title { font-size: 15px; font-weight: 650; }
.state-value { font-size: 15px; font-weight: 600; }
.field-label { color: alpha(@theme_fg_color, 0.72); }
.summary-box { background: alpha(@theme_fg_color, 0.05); border-radius: 12px; padding: 12px 14px; }
.status-ok { color: #2e8b57; font-weight: 600; }
.status-warn { color: #b36b00; font-weight: 600; }
.pill { border-radius: 999px; padding: 4px 12px; font-size: 12px; font-weight: 600; background: alpha(@theme_fg_color, 0.08); }
.pill-ok { color: #2e8b57; background: rgba(46, 139, 87, 0.14); }
.pill-warn { color: #b36b00; background: rgba(179, 107, 0, 0.14); }
.peer-list { font-family: monospace; font-size: 12px; }
.footer-note { color: alpha(@theme_fg_color, 0.5); font-size: 12px; }
.repair-row { padding: 14px 16px; }
"""


def install_style(dark: bool = False) -> None:
    display = Gdk.Display.get_default()
    if display is None:
        return
    provider = Gtk.CssProvider()
    provider.load_from_data(STYLE)
    Gtk.StyleContext.add_provider_for_display(
        display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
    )
