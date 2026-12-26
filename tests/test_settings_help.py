"""Tests for the "?" help icons in the settings dialog."""

from pathlib import Path

from jinja2 import Environment
from markupsafe import Markup

import octoprint_pandabreath as plugin_module

PACKAGE_DIR = Path(plugin_module.__file__).parent
TEMPLATE = PACKAGE_DIR / "templates" / "pandabreath_settings.jinja2"
PREFIX = "pandabreath_help"


def test_help_assets_are_registered_and_shipped():
    plugin = plugin_module.PandabreathPlugin.__new__(plugin_module.PandabreathPlugin)
    assets = plugin.get_assets()

    assert "js/settings_help.js" in assets["js"]
    assert "css/settings_help.css" in assets["css"]
    script = (PACKAGE_DIR / "static/js/settings_help.js").read_text(encoding="utf-8")
    styles = (PACKAGE_DIR / "static/css/settings_help.css").read_text(encoding="utf-8")
    assert f'const PREFIX = "{PREFIX}";' in script
    assert f"#{PREFIX}_bubble" in styles


def test_settings_use_the_help_icons_only():
    html = TEMPLATE.read_text(encoding="utf-8")

    assert f'<span class="{PREFIX}"' in html
    assert "{{ help(" in html
    assert "(?)" not in html
    assert 'data-toggle="tooltip"' not in html


def test_settings_sections_have_a_thin_line():
    html = TEMPLATE.read_text(encoding="utf-8")
    styles = (PACKAGE_DIR / "static/css/settings_help.css").read_text(encoding="utf-8")
    section = PREFIX.replace("_help", "_section")

    # Only the header above the settings keeps the thick line.
    assert html.count("<hr") == 1
    assert f'<h5 class="{section}"' in html
    assert f".{section}" in styles


def test_the_client_mode_shows_its_address_placeholder():
    html = TEMPLATE.read_text(encoding="utf-8")
    start = html.index('<option value="client">')
    option = html[start : html.index("</option>", start)]

    # OctoPrint's gettext marks its result as safe, unlike a plain string.
    env = Environment(autoescape=True)
    shown = env.from_string(option).render(_=Markup)
    assert "ws://&lt;panda&gt;/ws" in shown
    assert "<panda>" not in shown
