"""A print must not run while the drying interlock is armed.

API requests that would start one are refused. A job started past them, at the
printer itself or by another plugin, is cancelled as soon as it is reported.
Until the cancel lands, nothing the starting job does may release the interlock
or switch the drying chamber off.
"""

import io
import logging
import threading
from pathlib import Path

import flask
import octoprint
import pytest
from octoprint.events import Events

import octoprint_pandabreath
from octoprint_pandabreath import PandabreathPlugin
from octoprint_pandabreath.controller import ChamberController

PRINT_ENDS = [Events.PRINT_DONE, Events.PRINT_FAILED, Events.PRINT_CANCELLED]


class FakePrinter:
    """Records cancel requests, optionally failing like a broken connector."""

    def __init__(self, error=None):
        self.cancelled = []
        self.state = "PRINTING"
        self._error = error
        self.may_return = threading.Event()
        self.may_return.set()

    def cancel_print(self, **kwargs):
        """Record the request."""
        self.cancelled.append(kwargs)
        self.may_return.wait(5)
        if self._error is not None:
            raise self._error

    def get_state_id(self):
        """Return the state the printer is in by now."""
        return self.state


class FakeSettings:
    """Plugin settings with every print automation switched on."""

    values = {
        "auto_on_print_start": True,
        "auto_off_print_end": True,
        "gcode_integration": True,
        "print_start_target": 40.0,
    }

    def get(self, path):
        """Return the stored value."""
        return self.values[path[0]]

    get_boolean = get


@pytest.fixture
def plugin(adapter):
    """Plugin in dry-mode with a real controller, heater on, nothing armed."""
    controller = ChamberController(adapter)
    controller.set_mode("dry")
    controller.set_heater(True)
    adapter.commands.clear()

    instance = object.__new__(PandabreathPlugin)
    # pylint: disable=protected-access
    instance._controller = controller
    instance._settings = FakeSettings()
    instance._printer = FakePrinter()
    instance._logger = logging.getLogger("test")
    instance._cancel_thread = None
    instance.messages = []
    instance._send_plugin_message = instance.messages.append
    return instance


def wait_for_cancel():
    """Let the thread that cancels the print finish."""
    for thread in threading.enumerate():
        if thread.name == "PandaBreath cancel":
            thread.join(5)


@pytest.mark.skipif(
    getattr(octoprint, "__file__", None) is None, reason="needs OctoPrint"
)
def test_octoprint_knows_the_hooks_and_views_used_here():
    """The print start hook this plugin once used exists in no OctoPrint."""
    octoprint_pandabreath.__plugin_load__()
    names = [f'"{name}"' for name in octoprint_pandabreath.__plugin_hooks__]
    names += [
        f"def {endpoint.partition('.')[2]}("
        # pylint: disable-next=protected-access
        for endpoint in PandabreathPlugin._PRINT_ENDPOINTS
    ]

    files = Path(octoprint.__file__).parent.rglob("*.py")
    source = "\n".join(file.read_text(encoding="utf-8") for file in files)

    assert [name for name in names if name not in source] == []


@pytest.fixture
def api(plugin):
    """OctoPrint's API in miniature, with the plugin's request handler attached."""
    views = flask.Blueprint("api", "api")
    for handler in plugin.hook_before_request(plugin=None):
        views.before_request(handler)
    for rule, name in (
        ("/job", "controlJob"),
        ("/files/<target>", "uploadGcodeFile"),
        ("/files/<storage>/<path:path>", "gcodeFileCommand"),
        ("/connection", "connectionCommand"),
    ):
        views.add_url_rule(rule, name, lambda **_: "handled", methods=["GET", "POST"])
    app = flask.Flask("octoprint")
    app.register_blueprint(views, url_prefix="/api")
    return app.test_client()


PRINT_REQUESTS = [
    ("/api/job", {"json": {"command": "start"}}),
    ("/api/job", {"json": {"command": "restart"}}),
    ("/api/files/local/a/b.gcode", {"json": {"command": "select", "print": True}}),
    ("/api/files/printer/b.gcode", {"json": {"command": "select", "print": "yes"}}),
    ("/api/files/local", {"data": {"file.name": "b.gcode", "print": "true"}}),
]
OTHER_REQUESTS = [
    ("/api/job", {"json": {"command": "cancel"}}),
    ("/api/job", {"json": {"command": "pause", "action": "pause"}}),
    ("/api/job", {"data": b"no json"}),
    ("/api/job", {"json": ["start"]}),
    ("/api/files/local/b.gcode", {"json": {"command": "select"}}),
    ("/api/files/local/b.gcode", {"json": {"command": "select", "print": False}}),
    ("/api/files/local", {"data": {"file.name": "b.gcode", "print": "false"}}),
    ("/api/files/local", {"data": {"file": (io.BytesIO(b"G28"), "b.gcode")}}),
    ("/api/connection", {"json": {"command": "start"}}),
]


@pytest.mark.parametrize("path, content", PRINT_REQUESTS)
def test_print_requests_are_refused_while_armed(plugin, api, path, content):
    plugin._controller.prepare_drying()

    answer = api.post(path, **content)

    assert answer.status_code == 409
    assert "drying" in answer.get_json()["error"]
    assert plugin.messages == [{"kind": "print_blocked", "result": "refused"}]


@pytest.mark.parametrize("path, content", PRINT_REQUESTS)
def test_print_requests_pass_without_lock(plugin, api, path, content):
    assert api.post(path, **content).data == b"handled"
    assert plugin.messages == []


@pytest.mark.parametrize("path, content", OTHER_REQUESTS)
def test_other_requests_pass_while_armed(plugin, api, path, content):
    plugin._controller.prepare_drying()

    assert api.post(path, **content).data == b"handled"
    assert plugin.messages == []


def test_reading_passes_while_armed(plugin, api):
    plugin._controller.prepare_drying()

    assert api.get("/api/job").data == b"handled"
    assert api.get("/api/files/local?print=true").data == b"handled"


def test_requests_pass_before_startup(plugin, api):
    plugin._controller = None

    assert api.post("/api/job", json={"command": "start"}).data == b"handled"


def test_print_start_is_cancelled_while_armed(plugin, adapter):
    plugin._controller.prepare_drying()

    plugin.on_event(Events.PRINT_STARTED, {})
    wait_for_cancel()

    tags = {"source:plugin", "plugin:pandabreath"}
    assert plugin._printer.cancelled == [{"tags": tags}]
    assert plugin.messages == [{"kind": "print_blocked", "result": "cancelling"}]
    # "Heat chamber when print starts" would leave dry-mode and disarm the lock.
    assert plugin._controller.is_drying_locked()
    assert adapter.commands == []


def test_a_print_reported_only_by_the_state_is_cancelled(plugin):
    """OctoPrint's Moonraker connector sends no PrintStarted for these.

    A job started at a Klipper printer, or sent there by the slicer, only changes
    the state to "Printing".
    """
    plugin._controller.prepare_drying()

    plugin.on_event(Events.PRINTER_STATE_CHANGED, {"state_id": "PRINTING"})
    wait_for_cancel()

    assert len(plugin._printer.cancelled) == 1


@pytest.mark.parametrize("state", ["OPERATIONAL", "STARTING", "CANCELLING", "PAUSED"])
def test_other_states_cancel_nothing(plugin, state):
    plugin._controller.prepare_drying()
    plugin._printer.state = state

    # The event may be late: what counts is the state by now.
    plugin.on_event(Events.PRINTER_STATE_CHANGED, {"state_id": "PRINTING"})
    wait_for_cancel()

    assert plugin._printer.cancelled == []


def test_state_changes_without_lock_cancel_nothing(plugin, adapter):
    plugin.on_event(Events.PRINTER_STATE_CHANGED, {"state_id": "PRINTING"})

    assert plugin._printer.cancelled == []
    assert adapter.commands == []


def test_a_job_reported_twice_is_cancelled_once(plugin):
    plugin._controller.prepare_drying()
    plugin._printer.may_return.clear()

    plugin.on_event(Events.PRINT_STARTED, {})
    plugin.on_event(Events.PRINTER_STATE_CHANGED, {"state_id": "PRINTING"})
    plugin._printer.may_return.set()
    wait_for_cancel()

    assert len(plugin._printer.cancelled) == 1


def test_a_slow_cancel_does_not_hold_up_the_events(plugin):
    """Klipper finishes the running start macro before it answers.

    OctoPrint sends the events to all plugins from one thread, so waiting here
    would stop every plugin for that long.
    """
    plugin._controller.prepare_drying()
    plugin._printer.may_return.clear()

    plugin.on_event(Events.PRINT_STARTED, {})

    try:
        assert "PandaBreath cancel" in [t.name for t in threading.enumerate()]
        assert plugin.messages == [{"kind": "print_blocked", "result": "cancelling"}]
    finally:
        plugin._printer.may_return.set()
        wait_for_cancel()


def test_failed_cancel_keeps_the_lock_and_is_reported(plugin, caplog):
    plugin._controller.prepare_drying()
    plugin._printer = FakePrinter(error=RuntimeError("no connection"))

    plugin.on_event(Events.PRINT_STARTED, {})
    wait_for_cancel()

    assert "could not cancel" in caplog.text
    assert [m["result"] for m in plugin.messages] == ["cancelling", "failed"]
    assert plugin._controller.is_drying_locked()


def test_print_start_without_lock_heats_the_chamber(plugin, adapter):
    plugin.on_event(Events.PRINT_STARTED, {})

    assert plugin._printer.cancelled == []
    assert adapter.command_names() == ["set_mode", "set_target"]


@pytest.mark.parametrize("event", PRINT_ENDS)
def test_print_end_keeps_the_heater_on_while_armed(plugin, adapter, event):
    plugin._controller.prepare_drying()

    plugin.on_event(event, {})

    assert adapter.commands == []


@pytest.mark.parametrize("event", PRINT_ENDS)
def test_print_end_keeps_a_running_dry_cycle(plugin, adapter, event):
    """A cycle started over MQTT or the API runs without the dialog's lock."""
    plugin._controller.start_drying()
    adapter.commands.clear()

    plugin.on_event(event, {})

    assert adapter.commands == []


def test_print_end_switches_off_when_not_drying(plugin, adapter):
    plugin.on_event(Events.PRINT_DONE, {})

    assert adapter.command_names() == ["set_target", "heater_off"]


def queue(plugin, command):
    """What OctoPrint gets to send instead of `command`, None for itself."""
    gcode = command.split()[0]
    return plugin.hook_gcode_queuing(None, "queuing", command, None, gcode)


@pytest.mark.parametrize(
    "command",
    ["G28", "G1 X5", "M104 S200", "M109 R50", "M140 S0.5", "M190 S60", "M104 T1 S200"],
)
def test_blocked_commands_are_replaced(plugin, command):
    """A dropped command would leave OctoPrint waiting for its "ok".

    The script that runs after a cancel often homes. OctoPrint 2.0.3 then stayed in
    "Cancelling" for 30 seconds per dropped command.
    """
    plugin._controller.prepare_drying()

    assert queue(plugin, command) == "M105"


@pytest.mark.parametrize("command", ["M104 S0", "M104 T0 S0", "M140 S0", "M109 S0.0"])
def test_heaters_can_always_be_switched_off(plugin, command):
    plugin._controller.prepare_drying()

    assert queue(plugin, command) is None


def test_waiting_for_a_cold_bed_is_blocked(plugin):
    """With R the printer waits until 0 °C are reached, which never happens."""
    plugin._controller.prepare_drying()

    assert queue(plugin, "M190 R0") == "M105"


@pytest.mark.parametrize("command", ["M141 S40", "M191 S40", "M141 S0"])
def test_chamber_gcode_does_not_release_the_lock(plugin, adapter, command):
    """Start G-code often sets the chamber before the cancel has landed."""
    plugin._controller.prepare_drying()

    assert queue(plugin, command) == "M105"
    assert plugin._controller.is_drying_locked()
    assert adapter.commands == []


def test_chamber_gcode_works_without_lock(plugin, adapter):
    assert queue(plugin, "M141 S40") == "M105"
    assert adapter.command_names() == ["set_mode", "set_target"]
