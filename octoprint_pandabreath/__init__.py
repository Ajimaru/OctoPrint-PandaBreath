#
# This file contains no material derived from third-party projects.
# Derived material — and the corresponding MIT attribution headers —
# lives in the sibling modules protocol.py and controller.py, which
# port frame layouts and field names from:
#
#   - https://github.com/jeng37/BIQU-Panda-Breath-Mod  (MIT)
#   - https://github.com/bula87/chamber_control         (MIT)
#
# Full upstream LICENSE texts are reproduced under licenses/ in the
# repository root (BIQU-Panda-Breath-Mod-LICENSE, chamber_control-LICENSE).
"""OctoPrint plugin: direct control of the BIQU Panda Breath chamber heater."""

import json
import logging
import os
import re
import sys
import threading
import time
import urllib.parse
from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as _pkg_version
from typing import TYPE_CHECKING
from urllib.error import URLError
from urllib.request import urlopen

import flask
import octoprint.plugin
from flask_babel import gettext
from octoprint.access import ADMIN_GROUP
from octoprint.access.permissions import Permissions
from octoprint.events import Events
from octoprint.settings import valid_boolean_trues
from octoprint.util import RepeatedTimer

from .controller import (
    DEVICE_DRY_TARGET_MAX,
    DEVICE_DRY_TARGET_MIN,
    DEVICE_DRY_TIMER_MAX,
    DEVICE_DRY_TIMER_MIN,
    MODE_AUTO,
    ChamberController,
)
from .frame_log import FrameLog
from .mqtt_bridge import MqttBridge, paho_available
from .protocol import PandaProtocolAdapter

# Version lives in pyproject.toml; read it back from the package metadata.
try:
    PLUGIN_VERSION = _pkg_version("OctoPrint-PandaBreath")
except PackageNotFoundError:
    PLUGIN_VERSION = "0.0.0+unknown"

# Minimum device firmware that exposes the MQTT control interface.
MQTT_MIN_FW = (1, 0, 4)

# A printer heater (bed/hotend) at or above this actual temperature counts
# as "still hot" for the drying interlock, even with no target set — so a
# dry cycle cannot be armed while the printer is heating up or cooling down.
PRINTER_HOT_THRESHOLD_C = 50.0

# ---- User-defined custom drying presets --------------------------------
# These are a pure plugin convenience: a saved {name, target, hours} triple
# that fills the existing Custom target/timer fields. The device knows
# nothing about them. Limits guard the settings file against bloat/abuse.
CUSTOM_PRESET_MAX = 20
CUSTOM_PRESET_NAME_MAX = 32
# Whitelist: letters (incl. accented via \w + UNICODE), digits, spaces,
# hyphen and underscore. 1..32 chars. Rejects anything that could carry
# markup/control characters even though Knockout escapes on output.
CUSTOM_PRESET_NAME_RE = re.compile(
    rf"^[\w \-]{{1,{CUSTOM_PRESET_NAME_MAX}}}$", re.UNICODE
)


def validate_custom_preset(name, target, hours):
    """
    Validate + normalise a custom-preset triple.

    Returns a clean ``{"name", "target", "hours"}`` dict or raises
    ``ValueError`` with a user-safe message. Target/timer reuse the device
    dry-mode bounds so a saved preset can always be applied.
    """
    name = "" if name is None else str(name).strip()
    if not name:
        raise ValueError("preset name must not be empty")
    if not CUSTOM_PRESET_NAME_RE.match(name):
        raise ValueError(
            "preset name may use letters, digits, spaces, '-' and '_' "
            f"(max {CUSTOM_PRESET_NAME_MAX} chars)"
        )
    try:
        target = float(target)
        hours = int(float(hours))
    except (TypeError, ValueError) as exc:
        raise ValueError("preset target/timer must be numeric") from exc
    if not DEVICE_DRY_TARGET_MIN <= target <= DEVICE_DRY_TARGET_MAX:
        raise ValueError(
            f"dry target must be {DEVICE_DRY_TARGET_MIN:.0f}-{DEVICE_DRY_TARGET_MAX:.0f}"
        )
    if not DEVICE_DRY_TIMER_MIN <= hours <= DEVICE_DRY_TIMER_MAX:
        raise ValueError(
            f"dry timer must be {DEVICE_DRY_TIMER_MIN}-{DEVICE_DRY_TIMER_MAX} h"
        )
    return {"name": name, "target": target, "hours": hours}


def _parse_fw_version(raw):
    """
    Parse a 'V1.0.4'/'1.0.4' string into a (1, 0, 4) tuple, or None.

    Numeric tuple compare avoids the string-compare trap where
    'V1.0.10' < 'V1.0.4'.
    """
    if not raw:
        return None
    s = str(raw).strip().lstrip("vV")
    parts = s.split(".")
    try:
        return tuple(int(p) for p in parts[:3])
    except (ValueError, TypeError):
        return None


# BTT's 04.x firmware line (first: 04.00.00.02, set up through the BIQU Hub
# app) drops the Web UI WebSocket, Home Assistant and Klipper printer binding,
# all of which this plugin relies on.
INCOMPATIBLE_FW_MAJOR = 4
# One folder per released firmware. Read from here instead of the documentation,
# which BTT moved to another wiki in December 2026.
FW_FOLDERS_URL = "https://api.github.com/repos/bigtreetech/Panda_Breath/contents/Firmware"
# Release notes, linked from the "available" badge.
FW_HISTORY_URL = (
    "https://neo.bttwiki.com/en/docs/panda-series/module/panda-breath/#firmware-history"
)


def fw_is_compatible(raw):
    """Return whether a firmware version belongs to a line the plugin supports."""
    parsed = _parse_fw_version(raw)
    return parsed is not None and parsed[0] < INCOMPATIBLE_FW_MAJOR


def parse_fw_folders(entries):
    """
    Find the newest firmware versions in BTT's firmware folder listing.

    Args:
        entries: Decoded GitHub contents listing. Every released firmware has a
            folder named after its version, e.g. "1.0.5" or "04.00.00.02";
            anything else in there is ignored.

    Returns:
        ``(latest_compatible, latest_incompatible)``: the newest version the
        plugin supports, written like the device reports it ("V1.0.5"), and the
        newest version it does not support, each None if there is none.
    """
    if not isinstance(entries, list):
        return None, None
    compatible = []
    incompatible = []
    for entry in entries:
        if not isinstance(entry, dict) or entry.get("type") != "dir":
            continue
        match = re.fullmatch(r"[Vv]?(\d+(?:\.\d+)+)", str(entry.get("name", "")))
        if not match:
            continue
        version = match.group(1)
        key = tuple(int(part) for part in version.split("."))
        if fw_is_compatible(version):
            compatible.append((key, "V" + version))
        else:
            incompatible.append((key, version))
    return (
        max(compatible)[1] if compatible else None,
        max(incompatible)[1] if incompatible else None,
    )


def fw_supports_mqtt(raw):
    """
    True if the firmware string is known and >= MQTT_MIN_FW.

    Returns False for unknown (None) versions — callers must distinguish
    'too old' from 'not yet known' themselves where it matters; for the
    hard gate on bridge start, unknown means 'do not start yet'.
    """
    parsed = _parse_fw_version(raw)
    if parsed is None:
        return False
    # The 04.x line dropped Home Assistant support altogether.
    if parsed[0] >= INCOMPATIBLE_FW_MAJOR:
        return False
    # Pad to 3 components for a clean tuple compare.
    parsed = parsed + (0,) * (3 - len(parsed))
    return parsed >= MQTT_MIN_FW


if TYPE_CHECKING:
    from octoprint.plugin import PluginSettings
    from octoprint.plugin.core import PluginManager


# Permission keys. Resolved at runtime as Permissions.PLUGIN_PANDABREATH_*.
PERMISSION_STATUS = "STATUS"
PERMISSION_CONTROL = "CONTROL"
PERMISSION_ADMIN = "ADMIN"


def _plugin_permission(key):
    return getattr(Permissions, "PLUGIN_PANDABREATH_" + key, None)


def _safe_error_message(exc):
    """
    Reduce an exception to a single short line safe to return to a client.

    The controller raises ``ValueError``/``PermissionError`` with our own,
    deliberately user-facing validation strings (e.g. ``"observe-only mode"``,
    ``"target exceeds max 60.0"``). Passing the full ``str(exc)`` straight into
    an HTTP response would, for any other exception, risk leaking internal
    detail (CodeQL: "Information exposure through an exception"). Take only the
    first line and cap the length so nothing beyond the intended message —
    multi-line stack/repr text — can reach the user.
    """
    text = str(exc).splitlines()[0] if str(exc) else exc.__class__.__name__
    return text[:200]


class PandabreathPlugin(
    octoprint.plugin.StartupPlugin,
    octoprint.plugin.ShutdownPlugin,
    octoprint.plugin.SettingsPlugin,
    octoprint.plugin.AssetPlugin,
    octoprint.plugin.TemplatePlugin,
    octoprint.plugin.SimpleApiPlugin,
    octoprint.plugin.BlueprintPlugin,
    octoprint.plugin.EventHandlerPlugin,
):
    """
    Wire the Panda Breath protocol adapter and chamber controller into OctoPrint.

    Hooks into OctoPrint's lifecycle, settings, API, event bus, GCODE-
    queuing hook and API-request hook.
    """

    # OctoPrint injects these attributes after construction (see
    # ``Plugin.__init__`` in ``octoprint.plugin.core``, which sets them to
    # ``None`` placeholders). Redeclaring them here under ``TYPE_CHECKING``
    # tells Pylance the real runtime types without changing behaviour.
    if TYPE_CHECKING:
        _logger: logging.Logger
        _settings: "PluginSettings"
        _plugin_manager: "PluginManager"
        _printer: object
        _identifier: str
        _plugin_name: str
        _plugin_version: str
        _basefolder: str

    def __init__(self):
        """Initialise plugin state; OctoPrint injects framework attributes later."""
        super().__init__()
        self._adapter = None
        self._controller = None
        self._watchdog = None
        self._frame_log = None  # type: FrameLog | None
        self._mqtt_bridge = None  # type: MqttBridge | None
        self._stack_lock = threading.Lock()
        # Serializes whole stop+start cycles. Two quick settings saves each
        # spawn a restart thread; without this their _stop_stack/_start_stack
        # calls can interleave so the second _start_stack overwrites
        # self._adapter while the first adapter is still running — a leaked
        # thread that keeps pushing status into a dead controller.
        self._restart_lock = threading.Lock()
        self._cancel_thread = None  # see _cancel_blocked_print()
        # Throttle frame broadcasts: an idle Panda emits status frames
        # every few seconds, but a chatty bind sequence can burst. Cap
        # the per-second push rate so a busy plugin-message channel
        # cannot starve other plugins.
        self._frame_push_lock = threading.Lock()
        self._frame_push_last = 0.0
        self._latest_fw_version = None  # e.g. "V1.0.4"
        self._latest_fw_url = None  # link to the release notes
        # Newer firmware the plugin cannot work with (04.x line), if any
        self._latest_incompatible_fw_version = None

    # ---- SettingsPlugin ---------------------------------------------

    def get_settings_defaults(self):
        """Return defaults for every settings key the plugin reads."""
        return {
            # The Panda exposes its own ws server at ws:<ip>/ws — client
            # mode talks to it directly. Server mode is for the Bambu-
            # emulation style setups from BIQU-Panda-Breath-Mod.
            "transport": "client",
            "bind_host": "127.0.0.1",
            "bind_port": 8765,
            # Host/IP of the Panda device. The transport scheme (ws: vs
            # wss) and the /ws suffix are derived from tls_enabled at
            # connect time — the user only needs to enter the address.
            "client_host": "",
            "host_ip": "",
            "serial_number": "",
            "access_code": "",
            # Observe-only is the safe default. The adapter connects,
            # binds and polls but suppresses every write frame, the
            # controller stops issuing its own heater on/off commands,
            # and the HTTP API rejects mutating commands with 409.
            # Disable this only after verifying real-hardware behaviour
            # from the logs.
            "observe_only": True,
            # TLS — only relevant if the device or your network policy
            # actually requires wss://. Leave disabled otherwise.
            "tls_enabled": False,
            "tls_ca_file": "",
            "tls_cert_file": "",
            "tls_key_file": "",
            "tls_insecure": False,
            "max_temp": 70.0,
            "timeout_seconds": 15.0,
            "reconnect_delay": 5.0,
            "gcode_integration": True,
            "auto_on_print_start": False,
            "auto_off_print_end": True,
            "print_start_target": 40.0,
            # User-defined drying presets: list of {name, target, hours}.
            # Pure UI convenience that fills the Custom target/timer fields;
            # the device does not store these. Managed via the
            # save_custom_preset / delete_custom_preset API commands.
            "custom_presets": [],
            # Show the emergency-stop button in the OctoPrint navbar.
            # Enabled by default — the operator can hide it from settings.
            "navbar_estop_enabled": True,
            # Expose the frame-history debug panel in the sidebar. Off by
            # default — only operators troubleshooting protocol issues
            # need it.
            "debug_panel_enabled": False,
            # Persistent WebSocket frame log on disk. Off by default — the
            # in-memory ring buffer is enough for live inspection. Turn this
            # on when you need a longer-running capture for reverse
            # engineering.
            "frame_log_enabled": False,
            # Days of frame-log files to retain. Older files are removed on
            # plugin start and on the daily rollover.
            "frame_log_retention_days": 7,
            # ---- MQTT control bridge (firmware V1.0.4+) ----------------
            # Off by default. Only usable when the device reports firmware
            # V1.0.4 or newer (the MQTT interface does not exist before
            # that) — the UI greys the toggle out otherwise. Day-to-day
            # control then flows over MQTT (acknowledged, no reconnect);
            # the WebSocket stays the safety + setup backbone.
            "mqtt_enabled": False,
            "mqtt_host": "",
            "mqtt_port": 1883,
            "mqtt_username": "",
            # nosec B105: empty default for a user-supplied settings field,
            # not a hardcoded secret (the broker password is entered in the UI).
            "mqtt_password": "",  # nosec B105
            # Plugin-owned topic namespace for the snapshot the plugin
            # publishes and the command topic it listens on. The device's
            # own native topics (panda_breath/<id>/...) are used separately
            # for reading state and sending control frames.
            "mqtt_base_topic": "octoprint/pandabreath",
            # Append appearance.name to the base topic automatically so that
            # multiple OctoPrint instances share the same broker without
            # colliding.  When False, mqtt_base_topic is used verbatim.
            "mqtt_use_appearance_name": True,
            # Allow inbound commands on <base>/command to drive the chamber.
            # Off → the bridge is publish/telemetry only.
            "mqtt_allow_control": True,
        }

    def get_settings_restricted_paths(self):
        """Mark device-pairing and TLS settings as admin-only."""
        # access_code is the device pairing secret; serial_number identifies
        # the hardware; host_ip is operationally sensitive. TLS material
        # may leak filesystem layout if exposed. All admin-only.
        return {
            "admin": [
                ["access_code"],
                ["serial_number"],
                ["host_ip"],
                ["tls_ca_file"],
                ["tls_cert_file"],
                ["tls_key_file"],
                # MQTT broker credentials are secrets too.
                ["mqtt_host"],
                ["mqtt_username"],
                ["mqtt_password"],
            ]
        }

    def on_settings_save(self, data):
        """Persist the new settings and bounce the adapter/controller stack."""
        octoprint.plugin.SettingsPlugin.on_settings_save(self, data)
        self._logger.info("PandaBreath: settings changed — restarting adapter")
        # Do not block the HTTP worker on adapter teardown (websocket close
        # + thread join can take seconds).
        threading.Thread(
            target=self._restart_stack,
            name="PandaBreathRestart",
            daemon=True,
        ).start()

    # ---- StartupPlugin / ShutdownPlugin -----------------------------

    def on_after_startup(self):
        """Bring up the protocol stack and the safety watchdog."""
        # Same serialization as _restart_stack — a settings save that lands
        # during startup must not interleave its stop/start with ours.
        with self._restart_lock:
            self._refresh_frame_log()
            self._start_stack()
        self._start_watchdog()
        threading.Thread(target=self._fetch_latest_fw, daemon=True).start()

    def _fetch_latest_fw(self):
        """Fetch the latest firmware versions from BTT's firmware folder."""
        try:
            # nosec B310: FW_FOLDERS_URL is a fixed https:// literal, not
            # user-controlled, so no file:/custom-scheme risk applies.
            # nosemgrep
            with urlopen(FW_FOLDERS_URL, timeout=10) as resp:  # nosec B310
                entries = json.loads(resp.read().decode("utf-8"))
        except (URLError, OSError, ValueError) as exc:
            self._logger.warning(
                "PandaBreath: could not fetch latest firmware info: %s",
                exc,
            )
            return
        latest, incompatible = parse_fw_folders(entries)
        if latest is None and incompatible is None:
            self._logger.warning(
                "PandaBreath: no firmware versions found in %s", FW_FOLDERS_URL
            )
            return
        self._latest_fw_version = latest
        self._latest_fw_url = FW_HISTORY_URL
        self._latest_incompatible_fw_version = incompatible
        self._logger.info(
            "PandaBreath: latest firmware is %s (%s)",
            latest,
            FW_HISTORY_URL,
        )
        if incompatible:
            self._logger.info(
                "PandaBreath: newer firmware %s is not compatible with this plugin "
                "(no Web UI, Home Assistant or Klipper binding)",
                incompatible,
            )
        # Push the now-known versions to any connected frontend.
        self._send_plugin_message(
            {
                "kind": "latest_fw",
                "latest_fw_version": latest,
                "latest_fw_url": FW_HISTORY_URL,
                "latest_incompatible_fw_version": incompatible,
            }
        )

    def on_shutdown(self):
        """Tear down the watchdog and protocol stack on OctoPrint shutdown."""
        self._stop_watchdog()
        self._stop_stack()
        if self._frame_log is not None:
            self._frame_log.close()
            self._frame_log = None

    # ---- AssetPlugin / TemplatePlugin -------------------------------

    def get_assets(self):
        """Static assets shipped with the plugin (JS/CSS)."""
        return {
            "js": ["js/pandabreath.js", "js/settings_help.js"],
            "css": ["css/pandabreath.css", "css/settings_help.css"],
        }

    def get_template_configs(self):
        """
        Declare sidebar, settings and navbar templates.

        The navbar entry is always registered; its visibility is bound to
        the ``navbar_estop_enabled`` setting via ``data_bind`` so toggling
        the option takes effect without an OctoPrint reload.
        """
        return [
            {
                "type": "tab",
                "name": "Panda Breath",
                "template": "pandabreath_tab.jinja2",
                "custom_bindings": True,
            },
            {
                "type": "sidebar",
                "name": "Panda Breath",
                "icon": "fire",
                "template": "pandabreath_sidebar.jinja2",
                "custom_bindings": True,
            },
            {"type": "settings", "name": "Panda Breath", "custom_bindings": False},
            {
                "type": "navbar",
                "template": "pandabreath_navbar.jinja2",
                "custom_bindings": True,
                "classes": ["dropdown"],
                "data_bind": (
                    "visible: settings.settings.plugins.pandabreath.navbar_estop_enabled"
                ),
            },
        ]

    def get_template_vars(self):
        """Expose the plugin version to the settings header."""
        return {"version": self._plugin_version}

    def is_template_autoescaped(self):
        """
        Opt in to template autoescaping.

        Without this OctoPrint wraps the templates in ``autoesc false`` and
        logs a warning on every start; OctoPrint 2.1 enforces autoescaping
        anyway. The templates only output ``_()`` strings and KO bindings.
        """
        return True

    # ---- Permissions hook -------------------------------------------

    # pylint: disable-next=unused-argument
    def get_additional_permissions(self, *args, **kwargs):
        """
        Register the plugin's STATUS / CONTROL / ADMIN permissions.

        ``*args, **kwargs`` are required by the
        ``octoprint.access.permissions`` hook contract — OctoPrint may
        pass forward-compat arguments here.
        """
        return [
            {
                "key": PERMISSION_STATUS,
                "name": gettext("View chamber status"),
                "description": gettext("Allows reading Panda Breath chamber state."),
                "default_groups": [ADMIN_GROUP],
                "roles": ["status"],
                "dangerous": False,
            },
            {
                "key": PERMISSION_CONTROL,
                "name": gettext("Control chamber heater"),
                "description": gettext("Allows changing target, mode and heater state."),
                "default_groups": [ADMIN_GROUP],
                "roles": ["control"],
                "dangerous": True,
            },
            {
                "key": PERMISSION_ADMIN,
                "name": gettext("Administer chamber lock"),
                "description": gettext("Allows locking/unlocking the safety interlock."),
                "default_groups": [ADMIN_GROUP],
                "roles": ["admin"],
                "dangerous": True,
            },
        ]

    # ---- SimpleApiPlugin --------------------------------------------

    def is_api_protected(self):
        """Require an authenticated user for every API call."""
        # All commands carry side-effects on a heater — never anonymous.
        return True

    def get_api_commands(self):
        """Declare the SimpleApiPlugin command set and required fields."""
        return {
            "set_target": ["value"],
            "set_mode": ["mode"],
            "set_heater": ["on"],
            "set_custom_dry": ["value", "hours"],
            "save_custom_preset": ["name", "value", "hours"],
            "delete_custom_preset": ["name"],
            "preset_pla": [],
            "preset_petg": [],
            "start_drying": [],
            "stop_drying": [],
            "prepare_drying": [],
            "cancel_prepare_drying": [],
            "set_filter_threshold": ["value"],
            "set_heater_threshold": ["value"],
            "scan_printers": [],
            "refresh_settings": [],
            "lock": [],
            "unlock": [],
            "emergency_stop": [],
        }

    def on_api_get(self, request):
        """Return the current controller snapshot (with optional frames)."""
        perm = _plugin_permission(PERMISSION_STATUS)
        if perm is not None and not perm.can():
            return flask.abort(403)
        if self._controller is None:
            return flask.jsonify({"available": False})
        snapshot = self._controller.snapshot()
        snapshot["available"] = True
        snapshot["latest_fw_version"] = self._latest_fw_version
        snapshot["latest_fw_url"] = self._latest_fw_url
        snapshot["latest_incompatible_fw_version"] = self._latest_incompatible_fw_version
        self._decorate_mqtt_status(snapshot)
        # Always attach the full history on REST GET so the tab can
        # populate the chart on first paint. Push messages send only the
        # incremental sample to keep the channel cheap.
        snapshot["history"] = self._controller.history_samples()
        # User-defined drying presets live in plugin settings, not the
        # controller. Attach them so the Drying tab can populate the dropdown
        # on first paint. Not sent in the 2 Hz push — they only change on an
        # explicit save/delete, which refreshes the tab anyway.
        snapshot["custom_presets"] = self._custom_presets()
        # ?debug=1 attaches the frame ring buffer for the debug panel.
        if request.values.get("debug") in ("1", "true", "yes"):
            snapshot["frames"] = (
                self._adapter.get_frame_history() if self._adapter is not None else []
            )
            snapshot["frame_log"] = self._frame_log_status()
        return flask.jsonify(snapshot)

    def _frame_log_status(self):
        """Return a UI-friendly summary of on-disk frame logs."""
        log = self._frame_log
        if log is None:
            return {"enabled": False, "files": []}
        files = [
            {"name": name, "size": size, "mtime": mtime}
            for name, size, mtime in log.list_files()
        ]
        return {
            "enabled": True,
            "directory": log.directory(),
            "files": files,
        }

    # ---- Custom drying presets --------------------------------------

    def _custom_presets(self):
        """Return the stored custom presets as a list (never None)."""
        presets = self._settings.get(["custom_presets"])
        return presets if isinstance(presets, list) else []

    def _save_custom_preset(self, name, target, hours):
        """
        Validate and persist a custom preset. Same name replaces in place;
        otherwise it is appended (subject to CUSTOM_PRESET_MAX). Returns the
        full updated list. Raises ``ValueError`` on bad input or overflow.

        Persists directly via the settings API instead of on_settings_save
        so saving a preset does not bounce the adapter (no reconnect).
        """
        preset = validate_custom_preset(name, target, hours)
        presets = [dict(p) for p in self._custom_presets()]
        for i, existing in enumerate(presets):
            if existing.get("name") == preset["name"]:
                presets[i] = preset
                break
        else:
            if len(presets) >= CUSTOM_PRESET_MAX:
                raise ValueError(
                    f"at most {CUSTOM_PRESET_MAX} custom presets are allowed"
                )
            presets.append(preset)
        self._settings.set(["custom_presets"], presets)
        self._settings.save()
        return presets

    def _delete_custom_preset(self, name):
        """Remove the preset with the given name (no-op if absent). Returns
        the updated list."""
        name = "" if name is None else str(name).strip()
        presets = [dict(p) for p in self._custom_presets() if p.get("name") != name]
        self._settings.set(["custom_presets"], presets)
        self._settings.save()
        return presets

    # ---- BlueprintPlugin (frame log download) -----------------------

    def is_blueprint_protected(self):
        """All blueprint routes require an authenticated user."""
        return True

    @octoprint.plugin.BlueprintPlugin.route("/frame_logs", methods=["GET"])
    def blueprint_list_frame_logs(self):
        """Return the current frame-log file list as JSON."""
        perm = _plugin_permission(PERMISSION_STATUS)
        if perm is not None and not perm.can():
            return flask.abort(403)
        return flask.jsonify(self._frame_log_status())

    @octoprint.plugin.BlueprintPlugin.route(
        "/frame_logs/<string:filename>", methods=["GET"]
    )
    def blueprint_download_frame_log(self, filename):
        """Download a specific frame-log file."""
        perm = _plugin_permission(PERMISSION_STATUS)
        if perm is not None and not perm.can():
            return flask.abort(403)
        log = self._frame_log
        if log is None:
            return flask.abort(404)
        path = log.path_for(filename)
        if path is None or not os.path.isfile(path):
            return flask.abort(404)
        # ``send_from_directory`` re-checks the path stays inside the
        # directory, defence-in-depth on top of ``path_for``.
        return flask.send_from_directory(
            log.directory(),
            filename,
            as_attachment=True,
            mimetype="application/x-ndjson",
        )

    @octoprint.plugin.BlueprintPlugin.route(
        "/frame_logs/<string:filename>", methods=["DELETE"]
    )
    def blueprint_delete_frame_log(self, filename):
        """Delete a specific frame-log file."""
        perm = _plugin_permission(PERMISSION_ADMIN)
        if perm is not None and not perm.can():
            return flask.abort(403)
        log = self._frame_log
        if log is None:
            return flask.abort(404)
        path = log.path_for(filename)
        if path is None or not os.path.isfile(path):
            return flask.abort(404)
        try:
            os.remove(path)
        except OSError:
            # Don't leak filesystem details (paths, errno text) to the client;
            # the full error goes to the server log instead.
            self._logger.exception(
                "PandaBreath: failed to delete frame log '%s'", filename
            )
            return flask.make_response(
                flask.jsonify({"error": "could not delete frame log"}),
                500,
            )
        return flask.jsonify(self._frame_log_status())

    @octoprint.plugin.BlueprintPlugin.route("/frame_logs", methods=["DELETE"])
    def blueprint_delete_all_frame_logs(self):
        """Delete every frame-log file in the data directory."""
        perm = _plugin_permission(PERMISSION_ADMIN)
        if perm is not None and not perm.can():
            return flask.abort(403)
        log = self._frame_log
        if log is None:
            return flask.jsonify({"deleted": 0, "errors": []})
        deleted = 0
        errors = []
        # Close the current handle so the file we're about to remove
        # isn't held open while we unlink it (Windows would otherwise
        # refuse); ``write()`` reopens lazily on the next frame.
        try:
            log.close()
        except Exception:  # pylint: disable=broad-exception-caught
            self._logger.debug(
                "PandaBreath: frame log close before bulk delete failed",
                exc_info=True,
            )
        for name, _size, _mtime in log.list_files():
            path = log.path_for(name)
            if path is None or not os.path.isfile(path):
                continue
            try:
                os.remove(path)
                deleted += 1
            except OSError:
                # See blueprint_delete_frame_log: keep filesystem error
                # detail out of the response, log it server-side.
                self._logger.exception(
                    "PandaBreath: failed to delete frame log '%s'", name
                )
                errors.append({"name": name, "error": "could not delete"})
        return flask.jsonify(
            {
                "deleted": deleted,
                "errors": errors,
                "status": self._frame_log_status(),
            }
        )

    def on_api_command(self, command, data):
        """Dispatch a SimpleApiPlugin command to the chamber controller."""
        required = (
            PERMISSION_ADMIN
            if command in ("lock", "unlock", "emergency_stop")
            else PERMISSION_CONTROL
        )
        perm = _plugin_permission(required)
        if perm is not None and not perm.can():
            return flask.abort(403)

        # Custom presets are pure plugin settings (no device I/O, no
        # controller needed). Handle them before the controller checks and
        # return the updated list so the UI can refresh the dropdown.
        if command in ("save_custom_preset", "delete_custom_preset"):
            try:
                if command == "save_custom_preset":
                    presets = self._save_custom_preset(
                        data.get("name"), data.get("value"), data.get("hours")
                    )
                else:
                    presets = self._delete_custom_preset(data.get("name"))
            except (ValueError, TypeError) as exc:
                return flask.make_response(
                    flask.jsonify({"error": _safe_error_message(exc)}), 400
                )
            return flask.jsonify({"custom_presets": presets})

        if self._controller is None:
            return flask.make_response(
                flask.jsonify({"error": "PandaBreath not initialised"}),
                503,
            )
        # Drying interlock: the chamber's dry-mode is for drying filament,
        # not for printing. While the OctoPrint printer this Panda is paired
        # with is running a job (or starting/pausing/cancelling one), reject
        # the commands that would arm a dry cycle. The frontend disables
        # the buttons too, but a direct API call must not bypass this.
        if (
            command in ("start_drying", "prepare_drying")
            or (command == "set_mode" and data.get("mode") == "dry")
        ) and self._printer_is_busy():
            return flask.make_response(
                flask.jsonify(
                    {
                        "error": (
                            "Cannot start drying while the printer is "
                            "running a job, heating or still hot."
                        )
                    }
                ),
                409,
            )
        try:
            if not self._apply_control_command(command, data, source="api"):
                return flask.make_response(
                    flask.jsonify({"error": "unknown command"}), 400
                )
        except PermissionError as exc:
            # 409 for observe-only (configuration conflict), 423 for safety
            # lock (resource is locked). Both are HTTP-semantic correct.
            message = _safe_error_message(exc)
            status = 409 if "observe-only" in message else 423
            return flask.make_response(flask.jsonify({"error": message}), status)
        except (ValueError, TypeError) as exc:
            return flask.make_response(
                flask.jsonify({"error": _safe_error_message(exc)}), 400
            )
        return flask.jsonify(self._controller.snapshot())

    def _apply_control_command(self, command, data, source="api"):
        """
        Map a control verb onto the controller. Shared by HTTP + MQTT.

        Returns True if the command was recognised and dispatched, False
        for an unknown command. Raises ``ValueError``/``TypeError`` for bad
        input and ``PermissionError`` for lock/observe-only — callers
        translate those into their own error responses. Requires
        ``self._controller`` to be set (checked by callers).

        ``emergency_stop`` is intentionally reachable here, but the MQTT
        bridge never forwards it (e-stop stays on the WebSocket); only the
        HTTP navbar button does.
        """
        c = self._controller
        if c is None:
            # Stack torn down between the caller's check and here (settings
            # restart). Treat as not-dispatched; callers already guard too.
            return False
        if command == "set_target":
            c.set_target(data.get("value"))
        elif command == "set_mode":
            c.set_mode(data.get("mode"))
        elif command == "set_heater":
            c.set_heater(bool(data.get("on")))
        elif command == "set_custom_dry":
            c.set_custom_dry(data.get("value"), data.get("hours"))
        elif command == "preset_pla":
            c.select_preset_pla()
        elif command == "preset_petg":
            c.select_preset_petg()
        elif command == "start_drying":
            c.start_drying()
        elif command == "stop_drying":
            c.stop_drying()
        elif command == "prepare_drying":
            c.prepare_drying()
        elif command == "cancel_prepare_drying":
            c.cancel_prepare_drying()
        elif command == "set_filter_threshold":
            c.set_filter_threshold(data.get("value"))
        elif command == "set_heater_threshold":
            c.set_heater_threshold(data.get("value"))
        elif command == "scan_printers":
            c.scan_printers()
        elif command == "refresh_settings":
            c.refresh_settings()
        elif command == "lock":
            # The reason is the documented ``user`` for every operator-
            # triggered lock; the transport (api/mqtt) only goes to the log.
            self._logger.info("PandaBreath: safety lock engaged via %s", source)
            c.lock(reason="user")
        elif command == "unlock":
            c.unlock()
        elif command == "emergency_stop":
            self._logger.warning("PandaBreath: EMERGENCY STOP triggered via %s", source)
            c.emergency_stop(reason="estop")
        else:
            return False
        return True

    def _on_mqtt_command(self, action, data):
        """
        Inbound MQTT command handler passed to MqttBridge.

        Runs on paho's network thread. Routes through the same validated
        dispatch as the HTTP API so ranges, lock and observe-only all
        apply. Refuses e-stop over MQTT (safety stays on the WebSocket)
        and the dry interlock while a print job is busy.
        """
        if self._controller is None:
            return
        if action == "emergency_stop":
            self._logger.warning(
                "PandaBreath: refused emergency_stop over MQTT (use the WebSocket/navbar)"
            )
            return
        if (
            action in ("start_drying",)
            or (action == "set_mode" and data.get("mode") == "dry")
        ) and self._printer_is_busy():
            self._logger.info("PandaBreath: MQTT dry command ignored — printer busy")
            return
        if not self._apply_control_command(action, data, source="mqtt"):
            self._logger.warning("PandaBreath: unknown MQTT command '%s'", action)

    # ---- EventHandlerPlugin -----------------------------------------

    def on_event(self, event, payload):  # pylint: disable=unused-argument
        """React to print-lifecycle events: drying interlock, auto-on / auto-off."""
        # ``payload`` is part of the EventHandlerPlugin contract; we do not
        # use it but must accept it.
        if self._controller is None:
            return
        get_bool = self._settings.get_boolean
        # OctoPrint's Moonraker connector reports a job that was started at the
        # printer only by the new state. The event can be late, so ask for it.
        started = event == Events.PRINT_STARTED or (
            event == Events.PRINTER_STATE_CHANGED
            and self._printer.get_state_id() == "PRINTING"
        )
        if started and self._controller.is_drying_locked():
            # Must come before auto-on: that would leave dry-mode, which
            # disarms the interlock.
            self._cancel_blocked_print()
        elif event == Events.PRINT_STARTED and get_bool(["auto_on_print_start"]):
            target = float(self._settings.get(["print_start_target"]))
            try:
                self._controller.set_mode(MODE_AUTO)
                self._controller.set_target(target)
            except (ValueError, PermissionError):
                # set_mode/set_target only raise these — anything else is
                # a bug we want to see in the traceback.
                self._logger.exception(
                    "PandaBreath: failed to apply auto-on at print start"
                )
        elif (
            event in (Events.PRINT_DONE, Events.PRINT_FAILED, Events.PRINT_CANCELLED)
            and get_bool(["auto_off_print_end"])
            # The heater belongs to the filament now, not to the print that
            # ended — cancelling a blocked print ends up here as well.
            and not self._controller.is_drying()
        ):
            try:
                self._controller.set_target(0.0)
                self._controller.set_heater(False)
            except (ValueError, PermissionError):
                self._logger.exception(
                    "PandaBreath: failed to apply auto-off at print end"
                )

    # ---- Drying interlock: print jobs --------------------------------

    # The views of OctoPrint's API that can start a print.
    _PRINT_ENDPOINTS = ("api.controlJob", "api.gcodeFileCommand", "api.uploadGcodeFile")

    def hook_before_request(self, *args, **kwargs):  # pylint: disable=unused-argument
        """
        Return the handlers OctoPrint runs before every API request.

        Signature dictated by OctoPrint's ``octoprint.server.api.before_request``
        hook contract.
        """
        return [self._refuse_print_request]

    def _refuse_print_request(self):
        """
        Refuse an API request that starts a print while the interlock is armed.

        Covers the web interface, slicers and all other API clients with every
        connector: the printer never gets to see the job. Returns None to let
        OctoPrint handle the request.
        """
        request = flask.request
        if (
            self._controller is None
            or request.method != "POST"
            or request.endpoint not in self._PRINT_ENDPOINTS
            or not self._controller.is_drying_locked()
        ):
            return None
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            data = request.values  # an upload
        starts_job = request.endpoint == "api.controlJob" and data.get("command") in (
            "start",
            "restart",
        )
        if not starts_job and data.get("print") not in valid_boolean_trues:
            return None
        self._logger.warning(
            "PandaBreath: refused to start a print, the drying interlock is armed"
        )
        self._send_plugin_message({"kind": "print_blocked", "result": "refused"})
        return flask.make_response(
            flask.jsonify(
                {
                    "error": (
                        "Cannot start a print while drying is prepared or "
                        "running in the Panda Breath. Stop drying first."
                    )
                }
            ),
            409,
        )

    def _cancel_blocked_print(self):
        """
        Cancel a print that got past _refuse_print_request().

        That is one started at the printer itself or by another plugin. On the
        serial connection hook_gcode_queuing holds back heating and movement
        until the cancel lands. Klipper first finishes the line it is working
        on, which can be a start macro of several minutes, and the call returns
        only then. Hence the thread: OctoPrint sends the events to all plugins
        from a single one.
        """
        if self._cancel_thread is not None and self._cancel_thread.is_alive():
            return  # the start and the new state report the same job
        self._logger.warning(
            "PandaBreath: print started while the drying interlock is armed, "
            "cancelling it"
        )
        self._send_plugin_message({"kind": "print_blocked", "result": "cancelling"})
        self._cancel_thread = threading.Thread(
            target=self._cancel_print, name="PandaBreath cancel", daemon=True
        )
        self._cancel_thread.start()

    def _cancel_print(self):
        """Cancel the running print and tell the operator if that fails."""
        try:
            self._printer.cancel_print(tags={"source:plugin", "plugin:pandabreath"})
        except Exception:  # pylint: disable=broad-exception-caught
            # Third-party connectors run here; whatever they raise, the
            # operator has to learn that the print may still be running.
            self._logger.exception("PandaBreath: could not cancel the blocked print")
            self._send_plugin_message({"kind": "print_blocked", "result": "failed"})

    # ---- connector probe ---------------------------------------------

    # Connector ids (OctoPrint's ``connection_state["connector"]``) whose
    # GCODE actually flows through the serial_connector plugin's
    # ``octoprint.comm.protocol.gcode.queuing`` hook — the hook
    # hook_gcode_queuing below relies on. Third-party connectors (Moonraker,
    # Prusa Connect, ...) send GCODE straight to their own backend and never
    # invoke it, so the movement/heater block in hook_gcode_queuing is a
    # no-op there; print jobs are refused everywhere, see
    # _refuse_print_request(). See _gcode_hook_effective() and the
    # ``gcode_hook_effective`` snapshot field the UI warns on.
    _SERIAL_CONNECTOR_IDS = ("serial",)

    def _gcode_hook_effective(self):
        """
        Best-effort check: does hook_gcode_queuing actually see this
        printer's GCODE?

        OctoPrint 2.0's connector architecture has no connector-agnostic
        hook for commands()/home()/jog() — only the built-in serial
        connector still routes through the legacy
        octoprint.comm.protocol.gcode.queuing hook. Anything else (Moonraker,
        etc.) bypasses it entirely, so the heating/movement block below
        cannot be relied on there. Fails open (True) if the connector can't
        be determined — matches the rest of this module's fail-open stance
        and avoids a false "unprotected" warning on ordinary serial setups
        where introspection hiccups.
        """
        printer = getattr(self, "_printer", None)
        if printer is None:
            return True
        try:
            state = printer.connection_state
            connector = state.get("connector") if isinstance(state, dict) else None
        except Exception:  # pylint: disable=broad-exception-caught
            self._logger.debug("PandaBreath: connector-type probe failed", exc_info=True)
            return True
        if connector is None:
            return True
        return connector in self._SERIAL_CONNECTOR_IDS

    # ---- GCODE hook (M141 / M191, drying interlock) -------------------

    # GCODE codes that move or home an axis — blocked while the drying
    # interlock is armed so a parked bed/toolhead cannot be driven back
    # into the chamber's heating path.
    _DRYING_BLOCKED_MOVEMENT_GCODES = ("G28", "G0", "G1")
    # GCODE codes that command a heater — blocked for the same reason
    # (M104/M109 hotend, M140/M190 bed).
    _DRYING_BLOCKED_HEATER_GCODES = ("M104", "M109", "M140", "M190")
    # … except for switching a heater off, which is always allowed.
    _HEATER_OFF = re.compile(
        r"M(?:104|109|140|190)(?:\s+T\d+)?\s+S0+(?:\.0*)?(?:\s+T\d+)?", re.IGNORECASE
    )
    # GCODE codes that re-target the chamber. While drying they are blocked as
    # well: they switch to auto-mode, and leaving dry-mode disarms the interlock.
    _CHAMBER_GCODES = ("M141", "M191")
    # Sent instead of a command the printer must not get: a temperature report,
    # which does nothing. Dropping the command is no option, OctoPrint sends the
    # next line of a script only after the "ok" for the last one. A dropped line
    # in the script after a cancel kept it in "Cancelling" until a timeout.
    _HARMLESS_GCODE = "M105"

    def hook_gcode_queuing(  # pylint: disable=unused-argument
        self,
        comm_instance,
        phase,
        cmd,
        cmd_type,
        gcode,
        *args,
        **kwargs,
    ):
        """
        Intercept M141/M191 from the gcode stream and re-target the chamber;
        also enforce the drying interlock against heating/movement GCODE.

        The full signature is dictated by OctoPrint's
        ``octoprint.comm.protocol.gcode.queuing`` hook contract; all positional
        arguments must be accepted even when we only consume ``cmd`` and
        ``gcode``. The optional ``subcode``/``tags`` keyword arguments are
        absorbed by ``**kwargs`` since this hook does not use them.

        Returns None to send the command as it is, or what to send instead.
        """
        if self._controller is None or self._HEATER_OFF.fullmatch(cmd.strip()):
            return None
        if gcode in (
            self._DRYING_BLOCKED_MOVEMENT_GCODES
            + self._DRYING_BLOCKED_HEATER_GCODES
            + self._CHAMBER_GCODES
        ):
            try:
                locked = self._controller.is_drying_locked()
            except Exception:  # pylint: disable=broad-exception-caught
                locked = False
                self._logger.debug(
                    "PandaBreath: drying-lock probe failed in gcode hook",
                    exc_info=True,
                )
            if locked:
                self._logger.info(
                    "PandaBreath: blocked %s while drying interlock armed",
                    gcode,
                )
                # The bed/toolhead was parked by the operator via "Prepare
                # Drying" and must not move or heat until drying is stopped.
                return self._HARMLESS_GCODE
        if not self._settings.get_boolean(["gcode_integration"]):
            return None
        if gcode not in self._CHAMBER_GCODES:
            return None
        target = self._parse_s_value(cmd)
        if target is None:
            return None
        try:
            self._controller.set_mode(MODE_AUTO)
            self._controller.set_target(target)
        except (ValueError, PermissionError):
            self._logger.exception("PandaBreath: failed to apply %s", gcode)
        # The printer firmware usually does not handle M141/M191.
        return self._HARMLESS_GCODE

    @staticmethod
    def _parse_s_value(cmd):
        for token in cmd.split():
            if token.startswith(("S", "s")):
                try:
                    return float(token[1:])
                except ValueError:
                    return None
        return None

    # ---- Softwareupdate hook ---------------------------------------

    def get_update_information(self):
        """Software-update hook payload for OctoPrint's update manager."""
        pip_url = (
            "https://github.com/ajimaru/"
            "OctoPrint-PandaBreath/archive/{target_version}.zip"
        )
        return {
            "pandabreath": {
                "displayName": "PandaBreath Plugin",
                "displayVersion": self._plugin_version,
                "type": "github_release",
                "user": "ajimaru",
                "repo": "OctoPrint-PandaBreath",
                "current": self._plugin_version,
                # Pre-releases are offered only on the pre-release channel; its key must
                # differ from the stable branch, or OctoPrint treats the channel as
                # stable.
                "stable_branch": {
                    "name": "Stable",
                    "branch": "main",
                    "commitish": ["main"],
                },
                "prerelease_branches": [
                    {
                        "name": "Pre-release",
                        "branch": "prerelease",
                        "commitish": ["main", "dev"],
                    }
                ],
                "pip": pip_url,
            }
        }

    # ---- internals --------------------------------------------------

    def _printer_is_busy(self):
        """
        Return True while the OctoPrint printer is running a job OR heating.

        Two conditions block arming a dry cycle:

        * An active job — the whole window from print start (including the
          transient starting/resuming phases) through pausing/cancelling and
          a held pause.
        * The printer is heating or still hot — any bed/hotend heater with a
          target above 0 °C, or an actual temperature at/above
          ``PRINTER_HOT_THRESHOLD_C`` (covers manual preheat and cool-down,
          not just printing).

        Dry-mode is for drying filament; it must not run while the chamber is
        needed for a print or while the printer is hot. ``self._printer`` is
        injected by OctoPrint; guard defensively in case it isn't ready yet.
        """
        printer = getattr(self, "_printer", None)
        if printer is None:
            return False
        try:
            if (
                printer.is_printing()
                or printer.is_starting()
                or printer.is_pausing()
                or printer.is_paused()
                or printer.is_resuming()
                or printer.is_cancelling()
            ):
                return True
        except Exception:  # pylint: disable=broad-exception-caught
            # The PrinterInterface predicates should never raise, but a
            # missing/older method must not break command dispatch — treat
            # an unknown state as not-busy so we fail open on availability
            # (the frontend gate and the operator remain the backstop).
            self._logger.debug("PandaBreath: printer-busy probe failed", exc_info=True)
        return self._printer_is_heating()

    def _printer_is_heating(self):
        """
        Return True if any printer heater has a target set or is hot.

        Reads ``get_current_temperatures()`` and inspects the bed and hotend
        (``tool*``) entries. The Panda's own ``chamber`` entry is ignored —
        only the paired printer's heaters gate drying. Fails open (returns
        False) if temperatures are unavailable.
        """
        printer = getattr(self, "_printer", None)
        if printer is None:
            return False
        try:
            temps = printer.get_current_temperatures() or {}
        except Exception:  # pylint: disable=broad-exception-caught
            self._logger.debug("PandaBreath: temperature probe failed", exc_info=True)
            return False
        for name, entry in temps.items():
            # Only the paired printer's heaters count; skip the Panda chamber.
            if name == "chamber" or not isinstance(entry, dict):
                continue
            target = entry.get("target") or 0
            actual = entry.get("actual") or 0
            try:
                if float(target) > 0 or float(actual) >= PRINTER_HOT_THRESHOLD_C:
                    return True
            except (TypeError, ValueError):
                continue
        return False

    @staticmethod
    def _build_client_url(host, tls_enabled):
        """
        Assemble a ws: or wss: URL from a bare host or partial URL.

        Accepts plain IPs, host:port pairs, and full URLs — anything the
        user might paste. The scheme is forced to match tls_enabled, and
        a /ws path is appended when none is given.
        """
        host = host.strip()
        scheme = "wss" if tls_enabled else "ws"
        # Strip any existing ws, wss, http, https scheme prefix so we can
        # re-attach the scheme that matches the current TLS toggle.
        # nosemgrep
        for prefix in ("wss://", "ws://", "https://", "http://"):
            if host.lower().startswith(prefix):
                host = host[len(prefix) :]
                break
        # Separate path so we don't double the suffix.
        path = "/ws"
        if "/" in host:
            host, _, tail = host.partition("/")
            if tail:
                path = "/" + tail
        return f"{scheme}://{host}{path}"

    def _start_stack(self):
        with self._stack_lock:
            s = self._settings
            transport = s.get(["transport"]) or "client"
            client_host = (s.get(["client_host"]) or "").strip()
            tls_enabled = s.get_boolean(["tls_enabled"])
            # In client mode an empty host means the user has not configured
            # the device yet — starting the adapter would spam reconnect
            # warnings into the log every few seconds. Stay idle until the
            # host is filled in (on_settings_save will restart the stack).
            if transport == "client" and not client_host:
                self._logger.info(
                    "PandaBreath: client_host not set — adapter idle until configured"
                )
                return
            client_url = self._build_client_url(client_host, tls_enabled)
            adapter = PandaProtocolAdapter(
                mode=transport,
                host=s.get(["bind_host"]),
                port=int(s.get(["bind_port"])),
                client_url=client_url,
                serial_number=s.get(["serial_number"]) or None,
                access_code=s.get(["access_code"]) or None,
                host_ip=s.get(["host_ip"]) or None,
                on_status=self._on_status,
                on_connection_change=self._on_connection_change,
                on_frame=self._on_frame,
                on_frame_persist=self._on_frame_persist,
                logger=self._logger,
                reconnect_delay=float(s.get(["reconnect_delay"])),
                observe_only=s.get_boolean(["observe_only"]),
                debug_enabled_getter=lambda: self._settings.get_boolean(
                    ["debug_panel_enabled"]
                ),
                tls_enabled=s.get_boolean(["tls_enabled"]),
                tls_ca_file=s.get(["tls_ca_file"]) or None,
                tls_cert_file=s.get(["tls_cert_file"]) or None,
                tls_key_file=s.get(["tls_key_file"]) or None,
                tls_insecure=s.get_boolean(["tls_insecure"]),
            )
            controller = ChamberController(
                adapter=adapter,
                max_temp=float(s.get(["max_temp"])),
                timeout_seconds=float(s.get(["timeout_seconds"])),
                logger=self._logger,
            )
            controller.add_listener(self._push_status)
            self._adapter = adapter
            self._controller = controller
            adapter.start()
            self._logger.info(
                "PandaBreath: stack started (transport=%s, bind=%s:%s, observe_only=%s)",
                transport,
                s.get(["bind_host"]),
                s.get(["bind_port"]),
                s.get_boolean(["observe_only"]),
            )
        # MQTT bridge is started outside the stack lock: it has its own
        # network thread and must not hold the lock while connecting.
        self._start_mqtt_bridge()

    _DEFAULT_BASE_TOPIC = "octoprint/pandabreath"

    def _resolve_mqtt_base_topic(self, s):
        """Return the effective MQTT base topic.

        When mqtt_use_appearance_name is True and appearance.name is set,
        appends the URL-encoded instance name to the base topic so that
        multiple OctoPrint instances on the same broker stay separate.
        Otherwise uses mqtt_base_topic verbatim.
        """
        base = (s.get(["mqtt_base_topic"]) or self._DEFAULT_BASE_TOPIC).rstrip("/")
        if not s.get_boolean(["mqtt_use_appearance_name"]):
            return base
        appearance_name = (
            self._settings.global_get(["appearance", "name"]) or ""
        ).strip()
        if appearance_name:
            return base + "/" + urllib.parse.quote(appearance_name, safe="")
        return base

    def _start_mqtt_bridge(self):
        """
        Bring up the MQTT bridge if enabled and fw-supported.

        Deliberately gated three ways:
        * setting ``mqtt_enabled`` on,
        * paho-mqtt importable,
        * device firmware known and >= V1.0.4.

        The firmware is read from the controller snapshot. If it is not yet
        known (WebSocket still connecting) we skip and rely on the next
        settings save / reconnect to retry, rather than starting a bridge
        the device cannot serve.
        """
        s = self._settings
        if not s.get_boolean(["mqtt_enabled"]):
            return
        if self._mqtt_bridge is not None:
            return
        if not paho_available():
            self._logger.warning(
                "PandaBreath: mqtt_enabled but paho-mqtt not installed — bridge inactive."
            )
            return
        host = (s.get(["mqtt_host"]) or "").strip()
        if not host:
            self._logger.warning(
                "PandaBreath: mqtt_enabled but no broker host set — bridge inactive"
            )
            return
        fw = None
        if self._controller is not None:
            fw = self._controller.snapshot().get("fw_version")
        if fw is None:
            self._logger.info(
                "PandaBreath: mqtt_enabled and broker configured, waiting "
                "for first device status frame to confirm firmware before "
                "starting MQTT bridge"
            )
            return
        if not fw_supports_mqtt(fw):
            self._logger.warning(
                "PandaBreath: MQTT requires firmware V1.0.4+ — device "
                "reports %r; bridge not started",
                fw,
            )
            return
        try:
            bridge = MqttBridge(
                host=host,
                port=int(s.get(["mqtt_port"]) or 1883),
                username=s.get(["mqtt_username"]) or None,
                password=s.get(["mqtt_password"]) or None,
                base_topic=self._resolve_mqtt_base_topic(s),
                command_handler=self._on_mqtt_command,
                allow_control=s.get_boolean(["mqtt_allow_control"]),
                logger=self._logger,
            )
            bridge.start()
            if self._controller is not None:
                self._controller.add_listener(bridge.publish_state)
                # Route operational commands over MQTT (acknowledged, no
                # WS reconnect). Safety frames stay on the WebSocket — the
                # controller never sends those through the sink.
                self._controller.set_control_sink(bridge.control_sink)
            self._mqtt_bridge = bridge
            self._logger.info("PandaBreath: MQTT bridge started (control over MQTT)")
        except Exception:  # pylint: disable=broad-exception-caught
            self._logger.exception("PandaBreath: failed to start MQTT bridge")
            self._mqtt_bridge = None

    def _stop_mqtt_bridge(self):
        bridge = self._mqtt_bridge
        self._mqtt_bridge = None
        # Detach the control sink first so any in-flight command falls back
        # to the WebSocket rather than a stopping bridge.
        if self._controller is not None:
            self._controller.set_control_sink(None)
        if bridge is not None:
            try:
                bridge.stop()
            except Exception:  # pylint: disable=broad-exception-caught
                self._logger.exception("PandaBreath: MQTT bridge stop failed")

    def _stop_stack(self):
        # Bridge first: it holds a controller-listener reference and its own
        # network thread; stop it before the controller goes away.
        self._stop_mqtt_bridge()
        with self._stack_lock:
            adapter = self._adapter
            self._adapter = None
            self._controller = None
        if adapter is not None:
            try:
                adapter.stop()
            except Exception:  # pylint: disable=broad-exception-caught
                # Teardown must not propagate: adapter.stop() drives socket
                # close + thread join, both of which can raise from a wide
                # set of backend libraries (websockets, ssl, OS errors).
                self._logger.exception("PandaBreath: adapter stop failed")

    def _restart_stack(self):
        with self._restart_lock:
            self._refresh_frame_log()
            self._stop_stack()
            self._start_stack()

    def _refresh_frame_log(self):
        """
        Open / close / re-open the on-disk frame log to match settings.

        Called on startup and on every settings save so the user can
        toggle the disk capture without restarting OctoPrint.

        The debug panel is the master gate for all debug-only behaviour:
        disk capture only runs when the panel is enabled *and* the
        dedicated ``frame_log_enabled`` toggle is on. With the panel off,
        no frames are persisted regardless of that toggle.
        """
        enabled = self._settings.get_boolean(
            ["debug_panel_enabled"]
        ) and self._settings.get_boolean(["frame_log_enabled"])
        if not enabled:
            if self._frame_log is not None:
                self._frame_log.close()
                self._frame_log = None
            return
        retention = int(self._settings.get(["frame_log_retention_days"]) or 7)
        data_dir = self.get_plugin_data_folder()
        # Recreate only when first enabling — the writer handles its own
        # daily rotation and the retention cleanup runs on each rollover.
        if self._frame_log is None:
            self._frame_log = FrameLog(
                directory=data_dir,
                retention_days=retention,
                logger=self._logger,
            )
        else:
            # Retention may have changed — close + reopen is cheap.
            self._frame_log.close()
            self._frame_log = FrameLog(
                directory=data_dir,
                retention_days=retention,
                logger=self._logger,
            )

    def _on_status(self, payload):
        if self._controller is not None:
            self._controller.on_status(payload)

    def _on_connection_change(self, connected):
        state = "connected" if connected else "disconnected"
        self._logger.info("PandaBreath: peer %s", state)
        if self._controller is not None:
            self._push_status(self._controller.snapshot())

    def _decorate_mqtt_status(self, snapshot):
        """Attach MQTT gate/state fields to a snapshot. Shared by GET+push."""
        snapshot["mqtt_enabled"] = self._settings.get_boolean(["mqtt_enabled"])
        snapshot["mqtt_active"] = self._mqtt_bridge is not None
        snapshot["mqtt_supported"] = fw_supports_mqtt(snapshot.get("fw_version"))
        # True unless the active printer connector is known to bypass
        # hook_gcode_queuing (see _gcode_hook_effective) — the UI uses this
        # to warn that the drying interlock can't back its heating/movement
        # block with a server-side GCODE block on this connector; only print
        # jobs are refused with every connector.
        snapshot["gcode_hook_effective"] = self._gcode_hook_effective()

    def _push_status(self, snapshot):
        snapshot["latest_fw_version"] = self._latest_fw_version
        snapshot["latest_fw_url"] = self._latest_fw_url
        self._decorate_mqtt_status(snapshot)
        self._send_plugin_message({"kind": "status", "snapshot": snapshot})
        # Deferred bridge start: the firmware version only becomes known
        # once the WebSocket delivers a snapshot, which may be after
        # _start_stack ran. Retry here when the device now qualifies.
        if (
            self._mqtt_bridge is None
            and self._settings.get_boolean(["mqtt_enabled"])
            and fw_supports_mqtt(snapshot.get("fw_version"))
        ):
            self._start_mqtt_bridge()

    def _on_frame_persist(self, direction, frame):
        """Write the untruncated frame to the on-disk log if enabled."""
        log = self._frame_log
        if log is None:
            return
        try:
            log.write(direction, frame)
        except Exception:  # pylint: disable=broad-exception-caught
            self._logger.exception("PandaBreath: frame log write failed")

    def _on_frame(self, direction, frame):
        # Live frames only feed the Debug sub-tab, and every client drops
        # them while the debug panel is off (pandabreath.js) - so with the
        # panel off, don't broadcast them at all. Same master gate as the
        # disk capture in _refresh_frame_log. The protocol's frame ring
        # buffer is unaffected, so the panel still shows recent frames once
        # it is enabled.
        if not self._settings.get_boolean(["debug_panel_enabled"]):
            return
        # Rate-limit to ~5 broadcasts/s. UI catches up via the debug API
        # on next refresh if we drop a burst.
        now = time.monotonic()
        with self._frame_push_lock:
            if now - self._frame_push_last < 0.2:
                return
            self._frame_push_last = now
        self._send_plugin_message(
            {
                "kind": "frame",
                "ts": time.time(),
                "dir": direction,
                "frame": frame,
            }
        )

    def _send_plugin_message(self, payload):
        perm = _plugin_permission(PERMISSION_STATUS)
        try:
            if perm is not None:
                self._plugin_manager.send_plugin_message(
                    self._identifier, payload, permissions=[perm]
                )
            else:
                self._plugin_manager.send_plugin_message(self._identifier, payload)
        except Exception:  # pylint: disable=broad-exception-caught
            # OctoPrint's plugin_manager dispatches into the SockJS layer;
            # surfacing any failure there must not break controller updates.
            self._logger.exception("PandaBreath: failed to broadcast plugin message")

    # ---- watchdog ---------------------------------------------------

    def _start_watchdog(self):
        self._stop_watchdog()
        timer = RepeatedTimer(
            2.0,
            self._watchdog_tick,
            run_first=False,
            condition=lambda: self._controller is not None,
            on_condition_false=lambda: None,
        )
        timer.daemon = True
        timer.start()
        self._watchdog = timer

    def _stop_watchdog(self):
        timer = self._watchdog
        self._watchdog = None
        if timer is not None:
            try:
                timer.cancel()
            except Exception:  # pylint: disable=broad-exception-caught
                # RepeatedTimer.cancel() touches threading internals; a
                # failure here must not block shutdown of the rest of the
                # stack.
                self._logger.exception("PandaBreath: watchdog cancel failed")

    def _watchdog_tick(self):
        controller = self._controller
        if controller is None:
            return
        try:
            controller.watchdog_tick()
        except Exception:  # pylint: disable=broad-exception-caught
            # The watchdog is a safety-critical timer: a single exception
            # must never silence subsequent ticks.
            self._logger.exception("PandaBreath: watchdog tick failed")


__plugin_name__ = "PandaBreath"
__plugin_description__ = (
    "Direct WebSocket control of the BIQU Panda Breath chamber heater."
)
__plugin_version__ = PLUGIN_VERSION
__plugin_license__ = "MIT"
__plugin_url__ = "https://github.com/ajimaru/OctoPrint-PandaBreath"
__plugin_author__ = "Ajimaru"
__plugin_pythoncompat__ = ">=3.9,<3.16"

__plugin_implementation__ = None
__plugin_hooks__ = None


def __plugin_load__():  # mandatory OctoPrint loader hook name
    """OctoPrint plugin entry point — wires implementation and hooks."""
    # Set the module-level attributes that OctoPrint's plugin loader reads
    # after this function returns. Done via ``setattr`` on the module
    # object so the assignment is explicit and no ``global`` statement is
    # needed.
    impl = PandabreathPlugin()
    module = sys.modules[__name__]
    module.__plugin_implementation__ = impl
    module.__plugin_hooks__ = {
        "octoprint.plugin.softwareupdate.check_config": impl.get_update_information,
        "octoprint.comm.protocol.gcode.queuing": impl.hook_gcode_queuing,
        "octoprint.access.permissions": impl.get_additional_permissions,
        "octoprint.server.api.before_request": impl.hook_before_request,
    }
