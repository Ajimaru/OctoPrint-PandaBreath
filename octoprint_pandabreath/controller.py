#
# Portions of this file are derived from MIT-licensed upstream work.
# Per the MIT License, the original copyright notices below are retained.
#
#   Upstream: BIQU-Panda-Breath-Mod (file: Panda.py)
#     URL:       https://github.com/jeng37/BIQU-Panda-Breath-Mod
#     License:   MIT
#     Copyright: Copyright (c) [2026] [Jeng]
#
#   Upstream: chamber_control (file: chamber_control.py)
#     URL:       https://github.com/bula87/chamber_control
#     License:   MIT
#     Copyright: Copyright (c) 2026 Wojciech K
#
# Full upstream LICENSE texts are reproduced under licenses/ in the
# repository root (BIQU-Panda-Breath-Mod-LICENSE, chamber_control-LICENSE).
"""
ChamberController — UI-side state + command dispatcher for the chamber heater.

The mode names (auto/manual/dry/standby) and their integer encoding
(1/2/3/0) are taken from the upstream projects referenced in the file
header; the integer mapping itself lives in protocol.py.

Earlier revisions of this module ran a local hysteresis regulator that
toggled the heater based on target/chamber temperatures. That was
removed once we confirmed the Panda firmware regulates the chamber on
its own (using ``hotbedtemp`` / ``filtertemp`` thresholds in auto-mode):
two regulators fighting each other re-enabled the heater after the user
clicked OFF. The controller now only forwards explicit user actions and
maintains a UI snapshot — the device is the single source of truth for
when the heater is on.
"""

import collections
import logging
import threading
import time

MODE_AUTO = "auto"
MODE_MANUAL = "manual"
MODE_DRY = "dry"
MODE_STANDBY = "standby"
VALID_MODES = (MODE_AUTO, MODE_MANUAL, MODE_DRY, MODE_STANDBY)

# Device ``printer_state`` codes (from the WebSocket status frame):
#   2 = binding   — the Panda Breath is still establishing the link
#   3 = bound     — link established / printer reachable
#   4 = unreachable — the paired printer cannot be reached
# Heating is only safe while the printer is bound (3): when binding (2) or
# unreachable (4) the chamber must not heat, because the device cannot
# coordinate with the printer it is paired to.
PRINTER_STATE_BINDING = 2
PRINTER_STATE_BOUND = 3
PRINTER_STATE_UNREACHABLE = 4
# Seconds a link that was bound may be down before the chamber gets locked.
# Firmware V1.0.4 drops the link to a Klipper printer many times a day and is
# back after 10 s; locking at once would end a dry cycle for nothing.
PRINTER_LINK_GRACE = 30.0

# Device-enforced input ranges, reverse-engineered from the V1.0.4 Home
# Assistant MQTT discovery configs (and confirmed by WebUI clamping). The
# firmware rejects / clamps out-of-range values on its own; we mirror the
# limits here so the plugin gives the same feedback before sending a frame.
# (target_temp's upper bound is additionally capped by the configurable
# ``max_temp`` safety setting, applied in ``set_target``.)
DEVICE_TARGET_MIN = 0.0
DEVICE_TARGET_MAX = 60.0
DEVICE_FILTER_THRESHOLD_MIN = 0.0
DEVICE_FILTER_THRESHOLD_MAX = 120.0
DEVICE_HEATER_THRESHOLD_MIN = 40.0
DEVICE_HEATER_THRESHOLD_MAX = 120.0
DEVICE_DRY_TARGET_MIN = 40.0
DEVICE_DRY_TARGET_MAX = 60.0
# The discovery config declares custom_timer min=1, but the device itself
# accepted and held 0 in testing. We use 1 as the lower bound to match the
# device's own HA contract; 0 is a documented edge case.
DEVICE_DRY_TIMER_MIN = 1
DEVICE_DRY_TIMER_MAX = 99

# Temperature-history ring buffer size. At one sample per HISTORY_SAMPLE_SPACING
# seconds this covers ~30 minutes; samples older than that are silently dropped.
HISTORY_MAX_SAMPLES = 360
# Minimum spacing between history samples. update() runs on every state change
# (often ~2/s), not just the 5 s keepalive, so throttle to keep the 360-sample
# ring spanning ~30 min rather than ~3 min.
HISTORY_SAMPLE_SPACING = 5.0


class ChamberController:  # pylint: disable=too-many-instance-attributes
    """
    Pass-through controller for the chamber heater.

    Sits between :class:`PandaProtocolAdapter` (the transport) and the
    plugin's UI/API layer. Forwards user actions (set target, set mode,
    heater on/off, dry-mode commands) to the device, mirrors the
    device's status frames into a UI-friendly snapshot, and owns the
    safety-lock state. Does *not* run a local heater regulator — the
    Panda firmware regulates on its own.

    The controller intentionally holds a flat set of state attributes
    (target, mode, lock, last reason, adapter, listeners); grouping them
    into helper structs would obscure the lock invariants and add
    ceremony without improving readability.
    """

    # pylint: disable-next=too-many-arguments,too-many-positional-arguments
    def __init__(
        self,
        adapter,
        max_temp=70.0,
        timeout_seconds=15.0,
        logger=None,
    ):
        self._adapter = adapter
        self._max_temp = float(max_temp)
        self._timeout = float(timeout_seconds)
        self._log = logger or logging.getLogger(__name__)
        # Optional alternate transport for *operational* commands. When set
        # (the plugin installs the MQTT bridge here), set_target/set_mode/
        # dry/threshold/heater-on-off frames go through it instead of the
        # WebSocket adapter, avoiding the adapter's reconnect-after-write
        # (the WS does not ACK TX frames). The callable takes
        # ``(verb, **params)`` and returns True if it handled the send;
        # any falsey return or absence falls back to the WebSocket.
        #
        # SAFETY: this sink is *never* used for emergency_stop or the
        # lock-driven heater_off — those always go straight to the
        # WebSocket adapter so they cannot depend on broker availability.
        self._control_sink = None

        self._lock = threading.Lock()
        self._target = 0.0
        self._chamber_temp = None
        self._heater_on = False
        self._mode = MODE_AUTO
        self._locked = False
        self._last_safety_reason = None
        self._listeners = []  # type: list
        # Firmware-reported extras. None means "not seen yet".
        self._fw_version = None
        self._dry_target = None
        self._dry_timer_hours = None
        self._dry_remaining_s = None
        # Anchor for live-extrapolating the dry-mode countdown between
        # the device's sparse remaining_seconds updates. The device only
        # ships the value in big snapshot frames (post-reconnect), so
        # between two such snapshots ``_dry_remaining_s`` would stay
        # stale. We remember the last (monotonic_ts, remaining_seconds)
        # pair while a cycle is running and subtract the elapsed wall
        # time in ``snapshot()`` to keep the value fresh for the UI.
        self._dry_remaining_anchor = None
        self._bed_temp_limit = None
        self._filter_threshold = None
        self._is_running = None
        self._printer_type = None
        self._printer_state = None
        # Monotonic time at which the bound link went down, None if it never did.
        self._link_lost_at = None
        # Set by prepare_drying() once the operator has manually parked the
        # bed/toolhead in a safe position for this printer's kinematics (the
        # plugin cannot know that position itself — it varies by printer
        # architecture, e.g. bed lowered and toolheads parked on a
        # moving-bed design vs. toolhead raised and clear on a bed-slinger).
        # Cleared on stop_drying() and on any set_mode() away from dry.
        # While True (and mode == dry) the plugin-level interlock refuses
        # print starts and blocks heating/movement GCODE.
        self._drying_prepared = False
        # Catch-all for low-frequency diagnostic fields (network blocks,
        # paired-printer identity, language) — kept loose so adding a new
        # field doesn't require a controller change.
        self._diagnostics = {}
        # Temperature-history ring (entries: (epoch_ts, chamber, target)).
        self._history = collections.deque(maxlen=HISTORY_MAX_SAMPLES)
        # Wall-clock of the last appended history sample. Updates arrive far
        # more often than every 5 s (every state change calls update, not just
        # the keepalive), so we throttle appends to keep ~30 min in the 360-
        # sample ring instead of compressing it to a few minutes.
        self._last_history_at = 0.0
        # Recent ``response`` frames — small ring so the UI can show the
        # last handful of command acknowledgements (set_hostname, etc.).
        self._responses = collections.deque(maxlen=20)

    # ---- listeners --------------------------------------------------

    def add_listener(self, callback):
        """Register ``callback(snapshot)`` for every state change."""
        self._listeners.append(callback)

    def set_control_sink(self, sink):
        """
        Install (or clear with ``None``) the alternate command transport.

        ``sink(verb, **params) -> bool``: return True if the send was
        handled, falsey to fall back to the WebSocket adapter. Used by the
        MQTT bridge so operational commands skip the WS reconnect cycle.
        Never receives safety frames (see ``__init__`` note).
        """
        self._control_sink = sink

    def _send(self, verb, **params):
        """
        Route an operational command through the sink, else the adapter.

        Falls back to the WebSocket adapter when no sink is installed, the
        sink declines (returns falsey), or the sink raises — so a broker
        hiccup degrades to the WS path rather than dropping the command.
        """
        sink = self._control_sink
        if sink is not None:
            try:
                if sink(verb, **params):
                    return
            except Exception:  # noqa: BLE001  # pylint: disable=broad-exception-caught
                self._log.warning(
                    "ChamberController: control sink failed for %s, "
                    "falling back to WebSocket",
                    verb,
                    exc_info=True,
                )
        self._adapter.send_command(verb, **params)

    def _notify(self):
        snapshot = self.snapshot()
        for cb in list(self._listeners):
            try:
                cb(snapshot)
            except Exception:  # noqa: BLE001  # pylint: disable=broad-exception-caught
                # Listener callbacks are arbitrary user code (plugin
                # message dispatch, UI updates) — one misbehaving
                # listener must not block the others or stop the
                # controller from accepting further updates.
                self._log.exception("ChamberController listener failed")

    # ---- public API -------------------------------------------------

    def snapshot(self):
        """Return a thread-safe dict of current controller state."""
        with self._lock:
            dry_remaining = self._extrapolated_dry_remaining()
            return {
                "chamber_temp": self._chamber_temp,
                "target_temp": self._target,
                "heater_on": self._heater_on,
                "mode": self._mode,
                "locked": self._locked,
                "connected": self._adapter.is_connected(),
                "last_safety_reason": self._last_safety_reason,
                "max_temp": self._max_temp,
                "observe_only": self._is_observe_only(),
                "fw_version": self._fw_version,
                "dry_target": self._dry_target,
                "dry_timer_hours": self._dry_timer_hours,
                "dry_remaining_s": dry_remaining,
                "bed_temp_limit": self._bed_temp_limit,
                "filter_threshold": self._filter_threshold,
                "printer_type": self._printer_type,
                "printer_state": self._printer_state,
                "diagnostics": dict(self._diagnostics),
                "responses": list(self._responses),
                "is_running": self._is_running,
                "drying_prepared": self._drying_prepared,
                "drying_locked": self._mode == MODE_DRY and self._drying_prepared,
            }

    def _extrapolated_dry_remaining(self):
        """
        Return ``_dry_remaining_s`` adjusted for wall-clock drift.

        Must be called while ``self._lock`` is held. While a dry cycle
        runs the device only ships ``remaining_seconds`` in big snapshot
        frames (post-reconnect), so the cached value goes stale by up to
        many minutes. We extrapolate from the last (ts, value) anchor
        captured during ``on_status`` — bounded below at 0 so the UI
        never sees negative values.
        """
        base = self._dry_remaining_s
        anchor = self._dry_remaining_anchor
        if base is None or anchor is None or not self._is_running:
            return base
        anchor_ts, anchor_remaining = anchor
        elapsed = int(time.monotonic() - anchor_ts)
        if elapsed <= 0:
            return base
        return max(anchor_remaining - elapsed, 0)

    def history_samples(self):
        """Return a list of recent (ts, chamber, target) samples."""
        with self._lock:
            return list(self._history)

    def _is_observe_only(self):
        return bool(getattr(self._adapter, "is_observe_only", lambda: False)())

    def _ensure_unlocked(self):
        """
        Raise ``PermissionError`` if the safety lock is engaged.

        Reads ``_locked`` under ``self._lock`` so the check cannot race a
        concurrent lock()/unlock()/printer-link transition — the same
        atomicity rule ``_check_printer_link`` documents for its own
        state changes.
        """
        with self._lock:
            if self._locked:
                raise PermissionError("system locked")

    def set_target(self, value):
        """
        Push a new target temperature to the device.

        The Panda firmware has its own regulator (with the configured
        ``hotbedtemp`` / ``filtertemp`` thresholds in auto-mode); the
        plugin's job is to forward the user's intent, not to second-
        guess the on-device controller.
        """
        value = float(value)
        if value < DEVICE_TARGET_MIN:
            raise ValueError(f"target must be >= {DEVICE_TARGET_MIN:.0f}")
        # Upper bound is the lower of the device limit and the operator's
        # configurable safety cap.
        upper = min(DEVICE_TARGET_MAX, self._max_temp)
        if value > upper:
            raise ValueError(f"target exceeds max {upper:.1f}")
        self._ensure_unlocked()
        if self._is_observe_only():
            raise PermissionError("observe-only mode")
        self._send("set_target", value=value)
        with self._lock:
            self._target = value
        self._notify()

    def set_mode(self, mode):
        """Switch the work-mode on the device (auto/manual/dry)."""
        if mode not in VALID_MODES:
            raise ValueError("invalid mode")
        self._ensure_unlocked()
        if self._is_observe_only():
            raise PermissionError("observe-only mode")
        with self._lock:
            self._mode = mode
            if mode != MODE_DRY:
                # Leaving dry-mode always drops the prepared/armed state —
                # the parked position was only meaningful for the drying
                # interlock that just ended.
                self._drying_prepared = False
        self._send("set_mode", mode=mode)
        self._notify()

    def is_drying_locked(self):
        """
        True while the print/heat/movement interlock must be enforced.

        Requires both mode == dry and an operator-confirmed
        prepare_drying() — merely selecting dry-mode does not park the
        bed/toolhead by itself, so the interlock only arms once the
        operator has confirmed the printer is in a safe position.
        """
        with self._lock:
            return self._mode == MODE_DRY and self._drying_prepared

    def is_drying(self):
        """
        True while the chamber belongs to the filament.

        That is with the interlock armed, or during a dry cycle that was
        started without it (over MQTT or the API).
        """
        with self._lock:
            return self._mode == MODE_DRY and bool(
                self._drying_prepared or self._is_running
            )

    def prepare_drying(self):
        """
        Arm the drying interlock after the operator has parked the printer.

        Purely a plugin-side confirmation flag — sends nothing to the
        device. The actual parking (bed/toolhead position) is printer-
        specific and must be done by the operator beforehand; the plugin
        cannot know the safe position for arbitrary kinematics. Only
        meaningful in dry-mode; raises if the mode is not dry so the UI
        cannot arm the interlock in the wrong context.
        """
        self._ensure_unlocked()
        with self._lock:
            if self._mode != MODE_DRY:
                raise ValueError("switch to dry-mode before preparing drying")
            self._drying_prepared = True
        self._notify()

    def cancel_prepare_drying(self):
        """Disarm the drying interlock without changing mode."""
        with self._lock:
            self._drying_prepared = False
        self._notify()

    def _printer_link_ok(self):
        """
        True when the paired printer link is safe for heating.

        Heating requires a bound printer (printer_state == 3). A reported
        binding (2) or unreachable (4) code gates heating (returns False):
        at once if the printer was never bound, else once the link has been
        down for ``PRINTER_LINK_GRACE``.

        A state of ``None`` means the firmware has never reported the field
        (older firmware that omits it); this is treated as safe-by-default
        and does NOT gate heating. Only an explicitly reported non-bound
        code gates.
        """
        state = self._printer_state
        if state is None:
            # Field never reported (older firmware) — do not gate.
            return True
        if state == PRINTER_STATE_BOUND:
            return True
        return (
            self._link_lost_at is not None
            and time.monotonic() - self._link_lost_at < PRINTER_LINK_GRACE
        )

    def set_heater(self, on):
        """Turn the heater on or off, honouring lock and observe-only."""
        if on:
            # Check lock + printer link in one lock acquisition so the
            # decision cannot straddle a concurrent lock()/printer-state
            # transition.
            with self._lock:
                if self._locked:
                    raise PermissionError("system locked")
                if not self._printer_link_ok():
                    # Refuse to power the chamber without a printer link —
                    # the same guarantee the status loop enforces by forcing
                    # the heater off.
                    raise PermissionError("printer link not ready")
        if self._is_observe_only():
            raise PermissionError("observe-only mode")
        self._command_heater(bool(on))
        self._notify()

    def lock(self, reason="user"):
        """Engage the safety lock; shuts heater off unless observe-only."""
        with self._lock:
            self._locked = True
            self._last_safety_reason = reason
        # Outside observe-only mode, locking forces the heater off. In
        # observe-only mode the safety lock still flips (so the UI shows
        # the warning) but we do not push a heater_off frame to the
        # device — the operator may be debugging exactly that scenario.
        if not self._is_observe_only():
            self._command_heater(False, safety=True)
        self._notify()

    def emergency_stop(self, reason="estop"):
        """
        Hard stop: shut down the heater regardless of observe-only.

        Matches the Panda WebUI's behaviour for its own "Work Mode off"
        toggle, which is the only stop mechanism the device firmware
        exposes — a single ``work_on:false`` frame. The firmware
        internally stops any running dry cycle and turns the heater off
        on its own; sending additional frames (set_temp=0, isrunning=0)
        is redundant and not what the operator clicked on the device's
        own UI.
        """
        with self._lock:
            self._locked = True
            self._last_safety_reason = reason
            self._set_heater_on(False)
        # Bypass the observe-only suppression: heater_off is on the
        # observe-safe whitelist so the safety frame always reaches the
        # device, even when normal write traffic is suppressed.
        try:
            self._adapter.send_command("heater_off")
        except Exception:  # noqa: BLE001  # pylint: disable=broad-exception-caught
            # Emergency stop must not surface adapter/transport errors —
            # the internal state is already flipped to locked above, and
            # the user-facing safety guarantee holds regardless of
            # whether the wire frames made it out.
            self._log.exception("ChamberController: emergency_stop frame send failed")
        self._notify()

    def unlock(self):
        """Release the safety lock; does not change heater state."""
        with self._lock:
            self._locked = False
            self._last_safety_reason = None
        self._notify()

    def set_custom_dry(self, value, hours):
        """
        Set both custom dry target and timer atomically + commit.

        Sends ``filament_temp`` → ``filament_timer`` → ``commit_dry``
        in one transaction. Matches what the WebUI does when the user
        edits both fields and the captured commit-after-each-write
        contract, but combined into a single user-facing apply so the
        operator doesn't pay two reconnect cycles for one change.
        """
        value = float(value)
        hours = int(float(hours))
        if not DEVICE_DRY_TARGET_MIN <= value <= DEVICE_DRY_TARGET_MAX:
            raise ValueError(
                f"dry target must be {DEVICE_DRY_TARGET_MIN:.0f}-"
                f"{DEVICE_DRY_TARGET_MAX:.0f}"
            )
        if not DEVICE_DRY_TIMER_MIN <= hours <= DEVICE_DRY_TIMER_MAX:
            raise ValueError(
                f"dry timer must be {DEVICE_DRY_TIMER_MIN}-{DEVICE_DRY_TIMER_MAX} h"
            )
        self._ensure_unlocked()
        if self._is_observe_only():
            raise PermissionError("observe-only mode")
        self._send("set_dry_target", value=value)
        self._send("set_dry_timer", hours=hours)
        self._send("commit_dry")
        # Optimistically reflect the applied values. The device only echoes
        # the new custom_temp/custom_timer in a post-reconnect snapshot, not
        # in its periodic status frames, so without this the Drying-status
        # readouts would keep showing the device's previous values (e.g. the
        # 50 °C / 12 h defaults) until the next reconnect. Same approach as
        # the is_running flag.
        with self._lock:
            self._dry_target = value
            self._dry_timer_hours = hours
            self._dry_remaining_s = hours * 3600
            # Reset the extrapolation anchor so the countdown starts from the
            # freshly applied timer rather than drifting off a stale base.
            if self._is_running:
                self._dry_remaining_anchor = (time.monotonic(), hours * 3600)
            else:
                self._dry_remaining_anchor = None
        self._notify()

    def select_preset_pla(self):
        """Select the device's built-in PLA dry preset."""
        self._ensure_unlocked()
        if self._is_observe_only():
            raise PermissionError("observe-only mode")
        self._send("preset_pla")

    def select_preset_petg(self):
        """Select the device's built-in PETG/ABS dry preset."""
        self._ensure_unlocked()
        if self._is_observe_only():
            raise PermissionError("observe-only mode")
        self._send("preset_petg")

    def set_filter_threshold(self, value):
        """
        Set the filter-fan activation threshold (in °C).

        The Panda turns its filter fan on once the paired printer's
        hotbed temperature crosses this value. Only meaningful in
        Auto-mode where the device acts on hotbed readings.
        """
        value = float(value)
        if not DEVICE_FILTER_THRESHOLD_MIN <= value <= DEVICE_FILTER_THRESHOLD_MAX:
            raise ValueError(
                f"filter threshold must be {DEVICE_FILTER_THRESHOLD_MIN:.0f}-"
                f"{DEVICE_FILTER_THRESHOLD_MAX:.0f}"
            )
        self._ensure_unlocked()
        if self._is_observe_only():
            raise PermissionError("observe-only mode")
        self._send("set_filter_threshold", value=value)

    def set_heater_threshold(self, value):
        """Set the chamber-heater activation threshold (in °C)."""
        value = float(value)
        if not DEVICE_HEATER_THRESHOLD_MIN <= value <= DEVICE_HEATER_THRESHOLD_MAX:
            raise ValueError(
                f"heater threshold must be {DEVICE_HEATER_THRESHOLD_MIN:.0f}-"
                f"{DEVICE_HEATER_THRESHOLD_MAX:.0f}"
            )
        self._ensure_unlocked()
        if self._is_observe_only():
            raise PermissionError("observe-only mode")
        self._send("set_heater_threshold", value=value)

    def start_drying(self):
        """
        Trigger the dry-mode timer / heater on the device.

        Mirrors the WebUI "Start Drying" button — a bare ``isrunning=1``
        write, no commit frame.
        """
        self._ensure_unlocked()
        if self._is_observe_only():
            raise PermissionError("observe-only mode")
        self._send("start_drying")
        # The WebSocket does not ACK writes and the device echoes isrunning
        # only in a post-reconnect snapshot (never in the periodic status
        # frames — see the captures, isrunning stays 0). Optimistically
        # reflect the running state so the UI (Stop button, dry status)
        # updates immediately, same approach as the dry-remaining anchor.
        with self._lock:
            self._is_running = True
        self._notify()

    def stop_drying(self):
        """Stop an in-progress dry cycle on the device."""
        self._ensure_unlocked()
        if self._is_observe_only():
            raise PermissionError("observe-only mode")
        self._send("stop_drying")
        # Optimistic mirror — see start_drying. Without this the UI would
        # wait forever for an isrunning=0 echo that already reads 0.
        with self._lock:
            self._is_running = False
            self._drying_prepared = False
        self._notify()

    def scan_printers(self):
        """
        Ask the device to (re-)scan the LAN for printers.

        Read-only from the heater's perspective — whitelisted in the
        adapter's observe-safe command set, so this works even with
        write frames otherwise suppressed.
        """
        self._adapter.send_command("scan_printers")

    def refresh_settings(self):
        """
        Force a fresh snapshot from the device.

        Drops the WebSocket and lets the adapter reconnect — the device
        only emits a full settings payload right after connect, so a
        plain ``get_settings`` on an established session is ignored.
        Costs a few seconds of disconnect time but is the only reliable
        refresh mechanism.
        """
        self._adapter.force_reconnect()

    def is_locked(self):
        """Return whether the safety lock is currently engaged."""
        return self._locked

    # ---- status pipeline -------------------------------------------

    def on_status(self, payload):
        """Consume a decoded status frame and re-run the control loop."""
        chamber_temp = payload.get("chamber_temp")
        heater_on = payload.get("heater_on")
        target_temp = payload.get("target_temp")
        mode = payload.get("mode")
        # Auto-release watchdog-induced locks: a fresh status frame means
        # the data flow recovered, so the safety reason is no longer
        # valid. Manual locks (reason='user') and emergency stops
        # (reason='estop') stay engaged until the operator releases them.
        # Check-and-clear happens atomically under the lock — a separate
        # read followed by unlock() could wrongly release a user/estop
        # lock engaged in the gap.
        with self._lock:
            released_watchdog_lock = (
                self._locked and self._last_safety_reason == "timeout"
            )
            if released_watchdog_lock:
                self._locked = False
                self._last_safety_reason = None
        if released_watchdog_lock:
            self._log.info(
                "ChamberController: data flow recovered, releasing watchdog lock"
            )
        with self._lock:
            if chamber_temp is not None:
                try:
                    self._chamber_temp = float(chamber_temp)
                except (TypeError, ValueError):
                    pass
            if heater_on is not None:
                self._set_heater_on(heater_on)
            # Sync mode + target from the device snapshot. Without this
            # the controller's internal state drifts from the device on
            # startup (default mode=auto) or when the user changes the
            # mode via the device's own WebUI, leaving the UI showing a
            # stale mode.
            if mode is not None and mode in VALID_MODES:
                self._mode = mode
            if target_temp is not None:
                try:
                    self._target = float(target_temp)
                except (TypeError, ValueError):
                    pass
            # Pass-through firmware extras — protocol.py has already
            # cast them; store as-is and let the UI decide.
            #
            # NB: ``is_running`` is deliberately NOT taken from the device
            # here. The Panda reports ``isrunning:0`` in every periodic
            # status frame even while a dry cycle is active (confirmed across
            # 13k captured frames and live) — it only reflects the true state
            # in a post-reconnect snapshot the plugin doesn't force on
            # start/stop. So the plugin owns this flag itself: set
            # optimistically in start_drying/stop_drying and cleared when the
            # heater goes off or the extrapolated countdown reaches zero
            # (below). Honouring the device value would clobber that within
            # seconds.
            for key in (
                "fw_version",
                "dry_target",
                "dry_timer_hours",
                "dry_remaining_s",
                "bed_temp_limit",
                "filter_threshold",
                "printer_type",
            ):
                if key in payload:
                    setattr(self, "_" + key, payload[key])
            # Refresh the dry-remaining anchor whenever a snapshot brings
            # us a fresh remaining_seconds. Drop it when the cycle is
            # not running so we don't extrapolate against a paused or
            # post-reset value.
            if "dry_remaining_s" in payload and self._is_running:
                self._dry_remaining_anchor = (
                    time.monotonic(),
                    int(payload["dry_remaining_s"]),
                )
            elif not self._is_running:
                self._dry_remaining_anchor = None
            # Plugin-owned end-of-cycle detection: since the device never
            # echoes isrunning=0 on its own, clear the running flag once the
            # extrapolated countdown reaches zero so the UI stops showing an
            # active cycle after the timer elapses.
            if self._is_running and self._extrapolated_dry_remaining() == 0:
                self._is_running = False
                self._dry_remaining_anchor = None
            # Network / pairing / language diagnostics — merged into the
            # rolling diagnostics dict so the latest known value sticks
            # even when subsequent status frames are slimmer.
            for key in (
                "language",
                "net_sta_ip",
                "net_sta_hostname",
                "net_sta_state",
                "net_ap_ssid",
                "net_ap_ip",
                "net_ap_on",
                "net_wifi_ssid",
                "printer_name",
                "printer_host",
                "printer_port",
                "printer_scan",
                "printer_list",
                # HA/MQTT broker mirror (V1.0.4+); password never included.
                "ha_ip",
                "ha_port",
                "ha_user",
                "ha_state",
            ):
                if key in payload:
                    self._diagnostics[key] = payload[key]
            if "response" in payload and isinstance(payload["response"], dict):
                self._responses.append(payload["response"])
            # Append a history sample whenever we have a chamber reading, but
            # no more often than HISTORY_SAMPLE_SPACING so the ring spans the
            # intended ~30 min window (update() fires far faster than that).
            if self._chamber_temp is not None:
                now = time.time()
                if now - self._last_history_at >= HISTORY_SAMPLE_SPACING:
                    self._last_history_at = now
                    self._history.append((now, self._chamber_temp, self._target))
        if "printer_state" in payload:
            self._set_printer_state(payload["printer_state"])
        self._check_safety_limits()
        self._notify()

    def watchdog_tick(self):
        """Called periodically. Detects stale data and a lost printer link."""
        last_rx = self._adapter.last_rx_timestamp()
        if last_rx == 0:
            return
        if time.time() - last_rx > self._timeout and not self._locked:
            self._log.warning(
                "ChamberController: no data for %.1fs — %s",
                self._timeout,
                self._lock_effect(),
            )
            self.lock(reason="timeout")
        # The time a lost link has left must also run out without status frames.
        self._check_printer_link()

    # ---- internals --------------------------------------------------

    def _set_heater_on(self, on):
        """
        Take over the heater power. Call with ``self._lock`` held.

        Power off also ends a dry cycle. The firmware does that on its own but
        does not report it, so the plugin's flag has to go as well.
        """
        self._heater_on = bool(on)
        if not on:
            self._is_running = False

    def _set_printer_state(self, state):
        """Take over the reported printer link state, noting when a link goes down."""
        with self._lock:
            previous, self._printer_state = self._printer_state, state
            if previous == PRINTER_STATE_BOUND and state != PRINTER_STATE_BOUND:
                self._link_lost_at = time.monotonic()
        if state != previous:
            # All that the log tells about a short loss.
            self._log.debug("ChamberController: printer_state %s -> %s", previous, state)

    def _lock_effect(self):
        """Tell for the log what engaging a lock does."""
        if self._is_observe_only():
            return "locking (observe-only: heater left as it is)"
        return "locking and shutting heater off"

    def _check_safety_limits(self):
        with self._lock:
            temp = self._chamber_temp
        if temp is not None and temp > self._max_temp:
            self._log.error(
                "ChamberController: chamber %.1f exceeds hard limit %.1f — locking",
                temp,
                self._max_temp,
            )
            self.lock(reason="over_temp")
        self._check_printer_link()

    def _check_printer_link(self):
        """
        Force the heater off while the printer link is not bound.

        When the device reports ``binding`` (2) or ``unreachable`` (4),
        the chamber must not heat. This engages a ``printer_link`` safety
        lock (which forces the heater off) and auto-releases once the
        printer is bound again — mirroring the watchdog-timeout lock.
        Nothing switches the heater on again, so a link that was bound
        gets ``PRINTER_LINK_GRACE`` seconds to come back first.
        """
        # Decide AND apply the lock-state transition atomically under the
        # lock, then run side effects (logging / heater_off / notify)
        # afterwards. Reading the state, releasing the lock, and only then
        # calling lock()/unlock() would race a concurrent manual lock/unlock:
        # e.g. a user lock acquired in the gap could be clobbered by the
        # printer_link lock, or wrongly cleared by the auto-release below.
        engaged_link_lock = False
        released_link_lock = False
        with self._lock:
            link_ok = self._printer_link_ok()
            state = self._printer_state
            if not link_ok:
                # Engage the link lock only when not already locked. If
                # another lock (user/estop/over-temp/timeout) is engaged it
                # already keeps the heater off, and we must not clobber its
                # reason — otherwise the auto-release below would wrongly
                # free it.
                if not self._locked:
                    self._locked = True
                    self._last_safety_reason = "printer_link"
                    engaged_link_lock = True
            elif self._locked and self._last_safety_reason == "printer_link":
                # Link recovered: release our own lock (leave manual/estop/
                # over-temp/timeout locks untouched).
                self._locked = False
                self._last_safety_reason = None
                released_link_lock = True

        if engaged_link_lock:
            self._log.warning(
                "ChamberController: printer link not bound (printer_state=%s) — %s",
                state,
                self._lock_effect(),
            )
            # Mirror lock(): force the heater off outside observe-only mode.
            if not self._is_observe_only():
                self._command_heater(False, safety=True)
            self._notify()
        elif released_link_lock:
            self._log.info(
                "ChamberController: printer link bound again, releasing printer-link lock"
            )
            self._notify()

    def _command_heater(self, on, safety=False):
        """
        Send a heater on/off frame.

        ``safety=True`` (lock-driven heater-off) always goes straight to
        the WebSocket adapter — it must not depend on the MQTT broker.
        Normal user toggles (``safety=False``) use the control sink when
        installed, falling back to the WebSocket.
        """
        with self._lock:
            self._set_heater_on(on)
        cmd = "heater_on" if on else "heater_off"
        if safety:
            self._adapter.send_command(cmd)
        else:
            self._send(cmd)
