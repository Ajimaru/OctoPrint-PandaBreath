<!-- markdownlint-disable MD033 -->

# User Guide

The plugin controls the BIQU **Panda Breath** chamber heater and air filter from OctoPrint:
target temperature, mode (auto, manual, dry) and power, filament drying with presets and a
countdown, and several independent safety guards. Settings are described on the
[Configuration](Configuration.md) page, the safety mechanisms on the [Safety](Safety.md) page.

The interface follows OctoPrint's language setting; English and German are included.

<img src="../assets/img/status.png" width="588" alt="Status subtab with live values and temperature chart">

## How it works

```mermaid
flowchart LR
    subgraph OctoPrint
        plugin["Panda Breath plugin<br/>controller · watchdog · locks"]
        gcode["G-code stream<br/>M141 / M191"]
        events["Print events<br/>start · done · failed"]
    end
    device["Panda Breath<br/>ws://device/ws"]
    broker[("MQTT broker<br/>(optional, V1.0.4+)")]
    ui["Sidebar · tab · navbar E-stop"]
    gcode --> plugin
    events --> plugin
    plugin -- "settings frames, E-stop" --> device
    device -- "status frames" --> plugin
    plugin -. "routine control" .-> broker -.-> device
    plugin -- "live status" --> ui
    ui -- "commands" --> plugin
```

- The plugin connects to the device's own WebSocket, binds to it and polls it with small
  query frames. Status frames carry chamber temperature, target, mode, power and the state
  of the printer the Panda Breath is paired with.
- Every write goes through the controller, which applies the device limits and the safety
  guards: observe-only, the safety lock, the printer-link barrier, the over-temperature
  cutoff and the watchdog.
- With firmware V1.0.4 or newer, routine control can go over [MQTT](MQTT.md); the WebSocket
  stays in charge of setup and every safety-critical path.

## Installation and first setup

This page walks through installing the plugin and bringing it up safely for
the first time. The core principle: **validate in observe-only mode before
you ever let the plugin write to the device.**

### Requirements

- OctoPrint 1.10 or newer.
- A BIQU Panda Breath chamber heater reachable on your network.
- For MQTT control: device firmware **V1.0.4 or newer** (see [MQTT](MQTT.md)).

### Install

Install from the plugin's release archive:

1. In OctoPrint, open **Settings → Plugin Manager → Get More…**.
2. Choose **…from URL** and paste the latest release ZIP URL, or upload a
   downloaded ZIP under **…from an uploaded file**.
3. Restart OctoPrint when prompted.

Releases are published at
<https://github.com/Ajimaru/OctoPrint-PandaBreath/releases>.

### First-time validation workflow

Do not skip this. It confirms the plugin reads your specific device correctly
before any write command can reach the heater.

#### 1. Enter the connection details

Open **Settings → Panda Breath** and set:

- **Transport**: `client` (unless you run a Bambu-emulation setup).
- **Client host**: the Panda Breath device IP or hostname.

Leave **observe-only enabled** (the default).

#### 2. Confirm telemetry

Watch the sidebar and tab status. You should see:

- **Connection**: `online`.
- **Chamber** and **Target** temperatures updating.
- **Paired printer** showing a `printer_state` (binding → bound).

If you enabled the frame-history debug panel, confirm frames are flowing.

> [!TIP]
> **Use the logs.** OctoPrint's log (and the optional persistent frame log) will show the
> bind sequence and any protocol errors. Resolve connection issues here,
> in observe-only, where nothing can be written.

#### 3. Confirm the paired-printer link

The chamber will not heat unless the paired printer is **bound**
(`printer_state` 3). If the status shows *binding* or *unreachable*, fix the
pairing first — see the [printer-link barrier](Safety.md#printer-link-barrier).

#### 4. Enable write control

Only once telemetry is stable and the printer is bound:

1. Disable **observe-only**.
2. Start with a **conservative target** well under your `max_temp`.
3. Verify the heater responds and the chamber tracks the target.

#### 5. (Optional) Enable automation and MQTT

With write control validated, you can enable:

- **G-code integration** (`M141`/`M191`) — see [Configuration](Configuration.md#g-code-integration-m141--m191).
- **Auto on/off** around prints.
- The **MQTT bridge** — see [MQTT](MQTT.md).

### TLS setups

If your device or network requires `wss://`, enable **TLS** and provide the
CA/cert/key paths under [TLS settings](Configuration.md#tls). Use
`tls_insecure` only for short-lived testing, never in production.

### Uninstall

Remove the plugin from **Settings → Plugin Manager** and restart OctoPrint.
The plugin stores no device state outside OctoPrint's own settings.

## Using the plugin

### Sidebar

<img src="../assets/img/sidebar.png" width="300" alt="Sidebar widget with status, auto-mode summary, Lock and E-STOP">

A read-only status view: chamber temperature, power, mode, connection and paired printer,
plus a summary for the current mode (manual setpoint, auto thresholds, or dry preset and
countdown). Power reads **HEATING** while the chamber is being heated and **ON (idle)** once
it has reached its target or, in auto mode, while it waits for the printer's bed. **Lock**, **Unlock** and **E-STOP** sit at the bottom.

### Panda Breath tab

| Subtab   | Content                                                                                       |
| -------- | --------------------------------------------------------------------------------------------- |
| Status   | Live status table and a temperature chart of about the last 30 minutes.                       |
| Chamber  | Power, mode, target and the auto-mode thresholds.                                             |
| Drying   | Filament presets, custom target and timer, start/stop, live countdown, **Prepare drying**.     |
| Safety   | Lock, unlock and E-stop with the safety banner.                                               |
| Network  | Paired printer and reachability, the device's LAN and AP settings, firmware, recent responses. |
| Debug    | Frame ring buffer and persistent frame log (only when the debug panel is enabled).            |

<img src="../assets/img/chamber.png" width="588" alt="Chamber subtab with power, mode, target and auto thresholds">

### Filament drying

<img src="../assets/img/drying.png" width="588" alt="Drying subtab with presets, custom target and timer">

Pick **PLA**, **PETG / ABS** or **Custom** (target 40–60 °C plus a timer), switch the chamber
to dry mode and press **Prepare drying**. The dialog asks you to park the bed and toolhead
and checks that bed and hotend are off and below 50 °C; confirming arms the
[drying interlock](Safety.md#drying-interlock), which blocks print starts, heating and
movement until the cycle stops. Custom target and timer can be saved as named presets.
Dry mode is not available while the printer is running a job, heating or still hot.

<img src="../assets/img/prepare-drying.png" width="420" alt="Prepare drying dialog during a dry cycle, with countdown, Stop drying and E-STOP">

The dialog stays open while the filament dries. It has its own **E-STOP**, because it covers
the ones in the sidebar and the navbar.

### Emergency stop

<img src="../assets/img/safety.png" width="588" alt="Safety subtab with Lock, Unlock and E-STOP">

Available in the sidebar, the Safety subtab, the **Prepare drying** dialog and optionally the
navbar. It sends a single `work_on: false` frame, the same stop the device's own web interface uses, which also ends
a running dry cycle. A local safety lock is engaged; an admin must **Unlock** to resume.

### G-code control

With **G-code integration** on, your slicer can drive the chamber:

```gcode
M141 S40   ; set chamber target to 40 °C
M191 S40   ; set chamber target to 40 °C and wait
```

The commands are handled by the plugin and not forwarded to the printer firmware.

## Troubleshooting

Most problems show up in two places: the **live status** in the OctoPrint UI
and the **OctoPrint log** (`octoprint.log`). The plugin logs everything under
the `PandaBreath:` prefix, so filtering the log for that string is the fastest
way to diagnose an issue.

> [!TIP]
> **Validate in observe-only.** If you are debugging connection or telemetry problems, keep
> [observe-only](Safety.md#observe-only-mode) enabled. It removes any chance
> that the plugin writes to the device while you investigate.

### Connection problems

#### Status shows "offline" / no telemetry

- **`client_host not set — adapter idle`** in the log: you have not entered
  the device host. Set **Client host** in [Configuration](Configuration.md#connection).
- Wrong IP/hostname, or the device is on a different subnet: verify you can
  reach the device from the OctoPrint host (e.g. `ping`, or open the device's
  own web UI).
- TLS mismatch: if the device needs `wss://`, enable
  [TLS](Configuration.md#tls). If it does not, make sure TLS is **off**.

#### Connection drops and reconnects repeatedly

- Network instability between OctoPrint and the device.
- `reconnect_delay` controls the backoff; the adapter will keep retrying.
- Check the persistent [frame log](Configuration.md#diagnostics) for the
  point of failure.

### Printer-link problems

#### Status shows "binding" and never reaches "bound"

The Panda Breath is trying to pair with its printer but cannot complete the
link. While in this state the chamber **cannot heat** — this is by design (the
[printer-link barrier](Safety.md#printer-link-barrier)).

- Confirm the paired printer is powered on and reachable on the network.
- For Bambu-emulation/server-mode setups, verify the serial number and access
  code are correct so the bind frame is accepted.

#### Status shows "unreachable"

The paired printer cannot be reached. If the status is back to normal within 30
seconds, there is nothing to do: firmware V1.0.4 can drop the connection to a
Klipper printer for about 10 seconds, several times a day, and the plugin waits
for it to come back.

After 30 seconds heating is blocked and any running heater is forced off. Restore
the printer's network connection; the `printer_link` lock auto-releases once the
device reports *bound* again.

Short losses are not in the log. To see them, set the level of
`octoprint.plugins.pandabreath` to `DEBUG` under **Settings → Logging**.

#### Power button is disabled with a warning

This is expected when the printer was never bound, or its link has been down for
more than 30 seconds. The warning explains it: power is disabled until the paired
printer is connected. See the
[printer-link barrier](Safety.md#printer-link-barrier).

### Heater shuts off unexpectedly

Check `last_safety_reason` (shown in the status / diagnostics):

| Log / reason                                 | Cause                                     | Recovery                                                   |
| -------------------------------------------- | ----------------------------------------- | ---------------------------------------------------------- |
| `no data for … — locking` (`timeout`)        | Watchdog: no frames for `timeout_seconds` | Restore the connection; a fresh frame auto-clears the lock |
| `chamber … exceeds hard limit` (`over_temp`) | Chamber exceeded `max_temp`               | Investigate the heat source, then **Unlock**               |
| `printer link not bound` (`printer_link`)    | Printer never bound, or lost for 30 s     | Restore the printer link; auto-clears when bound           |
| `EMERGENCY STOP triggered` (`estop`)         | Emergency stop pressed                    | **Unlock** when ready                                      |

A lock that clears itself does not switch the heater on again, and a dry cycle
that it ended has to be started anew. See
[Safety → Recovery checklist](Safety.md#recovery-checklist) for the full table.

### MQTT problems

#### MQTT does not start

- **`mqtt_enabled but no broker host set`**: enter the broker host in
  [MQTT settings](MQTT.md).
- **`mqtt_enabled but paho-mqtt not installed`**: the `paho-mqtt` dependency
  is missing; reinstall the plugin so its dependencies are pulled in.
- **`MQTT requires firmware V1.0.4+`**: your device firmware predates the
  MQTT control interface. Update the firmware or use the WebSocket transport.
- **`mqtt_enabled and broker configured, waiting`**: the bridge is waiting for
  the device to report its firmware version before starting. This clears once
  a status frame arrives.

#### Commands ignored over MQTT

- **`MQTT dry command ignored — printer busy`**: dry-mode commands are
  refused while the paired printer is running a job, heating or still hot —
  the chamber is needed for printing, not drying.
- **`refused emergency_stop over MQTT`**: emergency stop is intentionally not
  accepted over MQTT; use the WebSocket/UI path for safety-critical stops.
- **`unknown MQTT command`**: the published command name is not recognised;
  check your topic/payload against [MQTT](MQTT.md).

### Firmware version checks

- **`could not fetch latest firmware info`** / **`no firmware versions found`**:
  at startup the plugin reads the released versions from the
  [firmware folder of BIGTREETECH](https://github.com/bigtreetech/Panda_Breath/tree/master/Firmware)
  on GitHub, and that failed or listed no version. This is non-fatal — it only
  affects the "update available" hint, not control.

### Frame logging for deep debugging

When you need to understand exactly what the device sent, enable the
persistent [frame log](Configuration.md#diagnostics):

- Set `frame_log_enabled` to capture frames to disk.
- Files are retained for `frame_log_retention_days` (default 7).
- Combine with the sidebar **debug panel** for a live ring-buffer view.

If you suspect a frame-log write problem, look for **`frame log write
failed`** in the log.

### Filing an issue

If you cannot resolve a problem, open an issue at
<https://github.com/Ajimaru/OctoPrint-PandaBreath/issues> and include:

- The relevant `PandaBreath:` lines from `octoprint.log`.
- Your transport mode, firmware version, and whether observe-only was on.
- The live status values (connection, printer_state, last_safety_reason).
