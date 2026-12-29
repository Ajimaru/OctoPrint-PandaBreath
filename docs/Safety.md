# Safety

The chamber heater controlled by this plugin can reach temperatures that
soften or ignite materials and can burn skin. The plugin layers several
independent safety mechanisms so that a single failure — a stale connection,
an unreachable printer, an over-temperature reading — does not leave the
chamber heating unattended. This page documents each mechanism, how it
behaves, and how to recover from it.

> [!WARNING]
> **The plugin is an assistant, not a replacement for the device.** The Panda Breath firmware enforces its own limits. The plugin mirrors
> those limits and adds OctoPrint-side guards, but you remain responsible
> for safe operation, adequate ventilation, and not leaving prints
> unattended.

## Observe-only mode

Observe-only is the **default** and the single most important safety setting.

- The adapter connects, binds, and polls the device, but **suppresses every
  write frame**.
- The controller stops issuing its own heater on/off commands.
- The HTTP API rejects mutating commands with **HTTP 409 (Conflict)**.

Keep observe-only enabled until you have confirmed, from the logs and the
live status, that the plugin reads your device correctly. Only then disable it
to allow write control.

> [!NOTE]
> **Emergency stop still works in observe-only.** The emergency-stop `heater_off` frame is on the observe-safe whitelist, so
> it always reaches the device even while normal writes are suppressed.

## Safety lock

The safety lock is a single internal flag that, when engaged, **forces the
heater off and blocks power-on**. It can be triggered for five distinct
reasons. Turning the heater **off** is always allowed regardless of the lock.
Without the heater a running dry cycle ends as well; start it again once the lock
is released and the power is back on.

| Reason (`last_safety_reason`) | Trigger                                    | Releases                              |
| ----------------------------- | ------------------------------------------ | ------------------------------------- |
| `user`                        | Operator pressed Lock                      | Manually, via Unlock                  |
| `estop`                       | Emergency stop                             | Manually, via Unlock                  |
| `over_temp`                   | Chamber exceeded the configured `max_temp` | Manually, via Unlock                  |
| `timeout`                     | Watchdog saw no data for `timeout_seconds` | Auto, on the next fresh status frame  |
| `printer_link`                | Printer never bound, or link lost for 30 s | Auto, once the printer is bound again |

The two **auto-releasing** locks (`timeout`, `printer_link`) clear themselves
when the underlying condition resolves. The three **manual** locks (`user`,
`estop`, `over_temp`) stay engaged until you press Unlock — they represent a
deliberate or hard-fault state that an operator should acknowledge.

> [!IMPORTANT]
> **Locks do not override each other.** An auto-releasing lock never clobbers a manual one. If you engage a `user`
> lock and the printer link then drops and recovers, the `user` lock
> survives — only the operator can release it.

## Emergency stop

Emergency stop is a hard stop that shuts the heater down **regardless of
observe-only**. It sends a single `heater_off` frame — the same mechanism the
Panda Breath's own WebUI "Work Mode off" toggle uses, which is the only stop
the device firmware exposes. The firmware then stops any running dry cycle and
turns the heater off internally.

- Exposed in the sidebar, the tab's Safety subtab, the **Prepare drying**
  dialog, and optionally the navbar (toggle the navbar button with the
  `navbar_estop_enabled` setting).
- Engages a manual-class lock (`estop`) that must be released manually.
- Never surfaces transport errors: the internal state flips to locked even if
  the wire frame fails to send, so the safety guarantee holds.

## Drying interlock

Dry-mode is for drying filament, not for printing — the chamber's heater
target during a dry cycle is chosen for the filament, not for a print job,
and depending on the printer's kinematics the bed/toolhead may need to sit
in a position that a print would immediately move out of. The drying
interlock keeps those two uses from clashing in both directions.

**Arming the interlock** requires two steps, both from the Drying tab's
**Prepare Drying** dialog:

1. Switch to dry-mode and confirm the checklist — the operator manually
   parks the bed and toolhead(s) in a position safe for the printer's own
   kinematics (the plugin cannot know that position itself; it varies by
   printer — e.g. bed lowered and toolheads parked vs. toolhead raised
   clear of the bed). The dialog itself checks that bed and hotend(s) of
   the paired printer are off and below 50 °C.
2. Confirming arms `drying_locked`. From then on, until the cycle is
   stopped or the mode is switched away from dry:
   - **Prints are refused** when they are started through OctoPrint: in the
     web interface, or by a slicer or app that uses its API. An upload with
     "print" set is refused as a whole, upload the file without it.
   - **Prints started elsewhere are cancelled** as soon as OctoPrint reports
     them, for example one started at the printer's display. The interlock
     stays armed and the chamber keeps heating.
   - **Heating G-code is blocked**: `M104`/`M109` (hotend), `M140`/`M190`
     (bed). Switching a heater off (`S0`) always works.
   - **Movement G-code is blocked**: `G28` (homing), `G0`/`G1` (moves).
   - **Chamber G-code is ignored**: `M141`/`M191` in a start script cannot
     take the chamber out of dry-mode.

While a dry cycle runs or is prepared, **Cool down when print ends** has no
effect: the heater then belongs to the filament.

Stopping the cycle (or cancelling from the dialog before it starts) clears
`drying_prepared` and disarms the interlock immediately.

> [!WARNING]
> **The heating/movement block depends on the printer connector.** The G-code block above only works for OctoPrint's built-in **serial**
> connector — it hooks the legacy `octoprint.comm.protocol.gcode.queuing`
> pipeline, which third-party connectors (Moonraker/Klipper bridges, and
> others) bypass entirely by talking straight to their own backend. The
> plugin detects this (`gcode_hook_effective` in the snapshot) and shows
> a warning in the Prepare Drying dialog and the Drying tab when it
> can't back the lock with an enforced block.
>
> **Print starts through OctoPrint stay blocked everywhere**, whatever the
> connector: the printer never gets to see the job. **A print started at the
> printer itself can only be cancelled once it runs.** Klipper finishes the line
> it is working on before it cancels, and that can be a whole start macro with
> homing, heating and bed leveling. On a non-serial connector, treat the lock as
> advisory only and keep the printer's other controls (display, terminal,
> macros, jog) away from other operators while drying.

## Printer-link barrier

The chamber must not heat unless the paired printer is reachable. The device
reports a `printer_state` in every status frame:

| `printer_state` | Meaning                                 | Heating     |
| --------------- | --------------------------------------- | ----------- |
| `2`             | Binding — link still being established  | **Blocked** |
| `3`             | Bound — printer reachable               | Allowed     |
| `4`             | Unreachable — printer cannot be reached | **Blocked** |
| *(absent)*      | Older firmware that omits the field     | Not gated   |

A printer that has not been bound since the plugin started is blocked at once.
**A link that was bound gets 30 seconds to come back**, because firmware V1.0.4
can drop the connection to a Klipper printer several times a day and restores it
after about 10 seconds. Until then the heater keeps its state and the controls
stay usable; the status shows the printer as unreachable. The over-temperature
cutoff, the watchdog and the emergency stop act without this delay.

While the link counts as lost:

- `set_heater(on=True)` is refused with **HTTP 423 (Locked)**.
- If the heater was already running, the plugin engages a `printer_link`
  lock and **forces a `heater_off` frame** to the device.
- The power-on control in the UI is disabled, with an explanatory warning.

When the printer becomes bound (3) again, the `printer_link` lock
auto-releases and power-on is permitted. The heater stays off until you switch
it on again.

## Over-temperature cutoff

Every status frame is checked against the configurable `max_temp` (default
70 °C). If the chamber reading exceeds it, the controller engages an
`over_temp` lock and shuts the heater off. This is a **manual** lock: it
requires an operator Unlock, because exceeding the hard limit indicates the
chamber ran hotter than intended and warrants attention.

`max_temp` also caps the upper bound of any target temperature you set, so the
plugin refuses to *request* a target above the limit in the first place.

## Watchdog (stale-data timeout)

A background watchdog tracks the time since the last received frame. If no
data arrives for `timeout_seconds` (default 15 s), it engages a `timeout`
lock and shuts the heater off — heating blind, with no telemetry, is unsafe.

This lock **auto-releases** on the next fresh status frame, because renewed
data flow means the condition has resolved on its own.

## Permissions

The plugin registers three OctoPrint permissions so administrators can scope
who may do what:

| Permission                  | Allows                                  |
| --------------------------- | --------------------------------------- |
| **View chamber status**     | Reading the chamber state (read-only)   |
| **Control chamber heater**  | Changing target, mode, and heater state |
| **Administer chamber lock** | Locking/unlocking the safety interlock  |

Grant control and admin permissions only to trusted operators.

## Device input limits

The plugin mirrors the firmware's reverse-engineered limits and clamps or
rejects out-of-range input before sending a frame:

| Setting               | Min | Max                               |
| --------------------- | --- | --------------------------------- |
| Chamber target (°C)   | 0   | 60 (further capped by `max_temp`) |
| Filter threshold (°C) | 0   | 120                               |
| Heater threshold (°C) | 40  | 120                               |
| Dry target (°C)       | 40  | 60                                |
| Dry timer (hours)     | 1   | 99                                |

## Recovery checklist

| Symptom                                  | Likely lock      | Action                                                           |
| ---------------------------------------- | ---------------- | ---------------------------------------------------------------- |
| Power-on refused, "printer link" warning | `printer_link`   | Wait for the printer to become reachable; the lock clears itself |
| Heater shut off, no recent status        | `timeout`        | Check the device connection; a fresh frame auto-clears it        |
| Heater shut off after a hot reading      | `over_temp`      | Investigate the cause, then press Unlock                         |
| Locked after pressing Stop               | `estop` / `user` | Press Unlock when ready to resume                                |
| Print start / heating / movement refused | drying interlock | Stop drying (or Cancel in the Prepare Drying dialog)             |
