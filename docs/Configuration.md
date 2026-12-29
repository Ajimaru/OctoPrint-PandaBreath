<!-- markdownlint-disable MD033 -->

# Configuration

All settings live under **Settings → Panda Breath** in OctoPrint. This page
documents every setting, its default, and what it does. Safety-related
settings are cross-referenced to the [Safety](Safety.md) page.

The options are on the **Settings** tab. The **Info** tab links to this wiki
and credits the projects the device protocol is based on.

<img src="../assets/img/settings.png" width="640" alt="Panda Breath settings dialog">

## Connection

The plugin talks to the Panda Breath over a WebSocket. You only enter the
device address — the scheme (`ws://` vs `wss://`) and the `/ws` suffix are
derived from the TLS toggle automatically.

| Setting           | Default     | Description                                                                                                          |
| ----------------- | ----------- | -------------------------------------------------------------------------------------------------------------------- |
| `transport`       | `client`    | `client` connects to the device's own WebSocket; `server` is only for Bambu-emulation (BIQU-Panda-Breath-Mod) setups |
| `client_host`     | *(empty)*   | Host/IP of the Panda Breath device (client mode)                                                                     |
| `bind_host`       | `127.0.0.1` | Local bind address (server mode)                                                                                     |
| `bind_port`       | `8765`      | Local bind port (server mode)                                                                                        |
| `host_ip`         | *(empty)*   | Device IP used in bind frames                                                                                        |
| `serial_number`   | *(empty)*   | Device serial, for Bambu-emulation bind                                                                              |
| `access_code`     | *(empty)*   | Device access code, for Bambu-emulation bind                                                                         |
| `reconnect_delay` | `5.0`       | Seconds to wait before reconnecting after a drop                                                                     |

> [!NOTE]
> **Server mode is niche.** Most users run **client mode**. Server mode exists for the
> Bambu-emulation style setups and needs the serial/access-code
> credentials so the device accepts the bind frame.

## TLS

Only relevant if your device or network policy requires `wss://`.

| Setting         | Default   | Description                                  |
| --------------- | --------- | -------------------------------------------- |
| `tls_enabled`   | `false`   | Use `wss://` for the WebSocket               |
| `tls_ca_file`   | *(empty)* | CA bundle path                               |
| `tls_cert_file` | *(empty)* | Client certificate path                      |
| `tls_key_file`  | *(empty)* | Client key path                              |
| `tls_insecure`  | `false`   | Skip certificate verification (testing only) |

## Safety settings

See [Safety](Safety.md) for how these are enforced.

| Setting                | Default | Description                                                             |
| ---------------------- | ------- | ----------------------------------------------------------------------- |
| `observe_only`         | `true`  | Suppress all write frames; read-only. **Keep enabled until validated.** |
| `max_temp`             | `70.0`  | Hard chamber limit; caps targets and triggers the over-temp lock        |
| `timeout_seconds`      | `15.0`  | Watchdog stale-data threshold                                           |
| `navbar_estop_enabled` | `true`  | Show the emergency-stop button in the navbar                            |

## Automation

| Setting               | Default | Description                                             |
| --------------------- | ------- | ------------------------------------------------------- |
| `gcode_integration`   | `true`  | Honour `M141`/`M191` from the G-code stream (see below) |
| `auto_on_print_start` | `false` | Turn the chamber on when a print starts                 |
| `auto_off_print_end`  | `true`  | Cool down when a print ends                             |
| `print_start_target`  | `40.0`  | Target applied on print start (when auto-on is enabled) |

## Diagnostics

| Setting                    | Default | Description                                       |
| -------------------------- | ------- | ------------------------------------------------- |
| `debug_panel_enabled`      | `false` | Show the frame-history debug panel in the sidebar |
| `frame_log_enabled`        | `false` | Persist the WebSocket frame log to disk           |
| `frame_log_retention_days` | `7`     | Days of frame-log files to keep                   |

> [!TIP]
> **Frame log is for reverse-engineering.** The in-memory ring buffer is enough for live inspection. Turn on the
> persistent frame log only when you need a longer capture to debug
> protocol behaviour — it adds disk I/O and noise.

## Drying presets

`custom_presets` stores user-defined drying presets as a list of
`{name, target, hours}` entries. They are a pure plugin convenience that
fills the Custom target/timer fields — the device does not know about them.
Manage them from the Drying tab or via the `save_custom_preset` /
`delete_custom_preset` API commands (max 20 presets; names limited to
letters, digits, spaces, `-` and `_`, 32 chars; target/timer bounds mirror
the [device dry-mode limits](Safety.md#device-input-limits)).

## MQTT

The MQTT bridge settings (`mqtt_enabled`, broker host/port/credentials,
base topic, appearance-name suffix, allow-control) are documented on the
dedicated [MQTT](MQTT.md) page.

## G-code integration (M141 / M191)

When `gcode_integration` is enabled, the plugin intercepts chamber
temperature commands from the G-code stream and re-targets the Panda Breath
chamber instead of forwarding them to the printer firmware (which usually
cannot handle them):

| G-code         | Meaning                          | Plugin behaviour                                                             |
| -------------- | -------------------------------- | ---------------------------------------------------------------------------- |
| `M141 S<temp>` | Set chamber temperature          | Switches to **auto** mode, sets the target to `<temp>`                       |
| `M191 S<temp>` | Set chamber temperature and wait | Same re-targeting; the wait semantics are handled by the slicer/printer side |

Neither command is forwarded to the printer, which gets a harmless `M105`
(temperature report) instead. The `S` value is parsed as a float; the resulting target is
still subject to `max_temp` and the device limits.

> [!WARNING]
> **Subject to safety gates.** A G-code-driven target is applied through the same controller path as the
> UI. If the safety lock is engaged or the printer link is not bound, the
> re-target is refused exactly as a manual change would be.

This same `gcode.queuing` hook also enforces the printer-side half of the
[drying interlock](Safety.md#drying-interlock): once armed, `M104`/`M109`/
`M140`/`M190` (heating), `G28`/`G0`/`G1` (movement/homing) and
`M141`/`M191` (chamber) are replaced by `M105` regardless of
`gcode_integration`'s setting. Switching a heater off (`S0`) always works. This
only applies while OctoPrint's built-in **serial** connector is active — see the
interlock's own warning for connectors (e.g. Moonraker/Klipper) that bypass this
hook.

The HTTP API and its commands are documented in the [Development Guide](Development-Guide.md#http-api).
