"""The emergency stop has to stay visible and within reach."""

import re
from pathlib import Path

import octoprint_pandabreath as plugin_module

PACKAGE = Path(plugin_module.__file__).parent


def test_navbar_button_stays_red_under_the_pointer():
    """OctoPrint styles navbar links with #navbar, a weaker selector loses."""
    styles = (PACKAGE / "static/css/pandabreath.css").read_text(encoding="utf-8")
    rules = re.findall(r"([^{}]*\.pandabreath-estop-btn:hover[^{}]*)\{([^}]*)\}", styles)
    assert len(rules) == 1

    selectors, declarations = rules[0]
    hover = re.sub(r"/\*.*?\*/", "", selectors, flags=re.DOTALL).split(",")
    assert all(s.strip().startswith("#navbar #navbar_plugin_") for s in hover)
    # The shorthand also removes the light gradient, background-color would not.
    assert re.search(r"\bbackground: #", declarations)


def test_drying_dialog_has_its_own_button():
    """The dialog covers the buttons of the page for the whole dry cycle."""
    markup = (PACKAGE / "templates/pandabreath_tab.jinja2").read_text(encoding="utf-8")
    dialog = markup[markup.index('id="pandabreath_prepare_drying_modal"') :]
    footer = dialog[dialog.index('class="modal-footer"') :]
    # In front of the parts that are only visible in one of the steps.
    always_visible = footer[: footer.index("visible:")]

    assert "click: confirmEmergencyStop" in always_visible
    assert "enable:" not in always_visible
