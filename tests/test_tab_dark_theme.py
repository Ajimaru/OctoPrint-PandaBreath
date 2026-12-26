"""The plugin tab has to stay readable on dark themes."""

import re
from pathlib import Path

import octoprint_pandabreath as plugin_module

STATIC_DIR = Path(plugin_module.__file__).parent / "static"


def css_rule(selector):
    """Return the declarations of the rule with this selector."""
    styles = (STATIC_DIR / "css/pandabreath.css").read_text(encoding="utf-8")
    match = re.search(re.escape(selector) + r"[^{}]*\{([^}]*)\}", styles)
    assert match, selector
    return match.group(1)


def test_chart_legend_has_no_white_box():
    script = (STATIC_DIR / "js/pandabreath.js").read_text(encoding="utf-8")
    legend = re.search(r"legend: \{([^}]*)\}", script).group(1)

    assert "backgroundOpacity: 0" in legend
    assert "color: inherit !important" in css_rule("#pandabreath-chart .legend > table")


def test_subtab_buttons_keep_their_contrast():
    subnav = ".pandabreath-tab .pandabreath-subnav > "

    assert "background-color: rgba(" in css_rule(subnav + "li:not(.active) > a:hover")
    assert "color: #fff" in css_rule(subnav + ".active > a")
