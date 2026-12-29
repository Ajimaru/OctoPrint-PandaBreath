# Development Guide

How the Panda Breath plugin is built, how it talks to the device, and the API the frontend uses.
Function-level documentation generated from the docstrings and JSDoc comments is on the
[Code Reference][code-reference] page.

## Setup

```bash
git clone https://github.com/Ajimaru/OctoPrint-PandaBreath.git
cd OctoPrint-PandaBreath
python -m venv .venv && source .venv/bin/activate
pip install octoprint pre-commit
pip install -e ".[test]"         # pytest + pytest-cov: pyproject's addopts use --cov
pre-commit install

pytest
pre-commit run --all-files
```

`pre-commit run --all-files` reports `don't commit to branch` as **Failed** while `main`,
`master`, `dev` or `testing` is checked out: the `no-commit-to-branch` hook blocks direct
commits to those branches on purpose. Work on a feature branch, or skip that hook for a
one-off check: `SKIP=no-commit-to-branch pre-commit run --all-files`.

Python lines are limited to 90 characters, comments, docstrings and strings included
(`ruff.toml`, `.flake8` and `.editorconfig` agree). The `ruff-check` hook and CI reject
longer lines, and `ruff format` does not wrap comments or strings, so break those by hand:
long strings by implicit concatenation, long dict values in parentheses. `# noqa: E501` is
only for what cannot be broken, such as URLs, long regexes or hex test data.

Every module, public class, function and method needs a docstring, and every named
JavaScript function, class and method a JSDoc block: they are what the
[Code Reference][code-reference] shows. The `check-code-docs` hook and CI reject code
without them; anonymous callbacks passed as object properties (`success:`, `read:`, ...)
are exempt. Check the whole plugin with `python .github/scripts/check_code_docs.py`.

CI runs the tests on OctoPrint 1.x and 2.x with every supported Python version (3.9–3.15).

## Project layout

| Path                                   | Responsibility                                                                                  |
| -------------------------------------- | ----------------------------------------------------------------------------------------------- |
| `octoprint_pandabreath/__init__.py`    | Plugin: settings, permissions, SimpleAPI, events, G-code and API-request hooks, watchdog.       |
| `octoprint_pandabreath/controller.py`  | `ChamberController`: UI snapshot, command dispatcher, device limits, safety locks.              |
| `octoprint_pandabreath/protocol.py`    | `PandaProtocolAdapter`: WebSocket transport (client or server mode), bind, polling, frame parsing. |
| `octoprint_pandabreath/mqtt_bridge.py` | Optional MQTT bridge for firmware V1.0.4+.                                                      |
| `octoprint_pandabreath/frame_log.py`   | Persistent JSONL frame log with retention.                                                      |
| `octoprint_pandabreath/static/js/`     | View model for tab, sidebar, navbar E-stop and settings.                                        |
| `tests/`                               | pytest suite: controller, protocol, MQTT bridge, presets, drying interlock, frame log. `tests/js`: view model, `node --test tests/js/*.test.js`. |
| `licenses/`                            | Licenses of the MIT-licensed upstream projects parts of the protocol code derive from.          |
| `translations/`                        | Babel catalogs (see `translations/README.txt`).                                                 |

## Architecture

```mermaid
flowchart TB
    subgraph plugin["Panda Breath plugin"]
        api["SimpleAPI<br/>GET snapshot · POST commands"]
        hooks["Hooks<br/>gcode.queuing · api.before_request"]
        ctrl["ChamberController<br/>limits · locks · snapshot"]
        wd["Watchdog<br/>stale-data timeout"]
        adapter["PandaProtocolAdapter<br/>WebSocket"]
        mqtt["MqttBridge<br/>(V1.0.4+)"]
        flog["Frame log"]
    end
    vm["Browser view model"] -- "HTTP" --> api --> ctrl
    hooks --> ctrl
    wd --> ctrl
    ctrl -- "safety and setup frames" --> adapter
    ctrl -. "routine control" .-> mqtt
    adapter <-- "ws://device/ws" --> device["Panda Breath"]
    mqtt <-. "panda_breath topics" .-> broker[("MQTT broker")]
    adapter --> flog
    adapter -- "status" --> ctrl
    ctrl -- "push: snapshot" --> vm
```

- **The device regulates the chamber itself.** In auto mode it uses its own `hotbedtemp`
  and `filtertemp` thresholds. The controller only forwards explicit user actions and keeps
  a snapshot; an earlier local regulator was removed because two regulators fought each
  other.
- **Writes are gated** in the controller: observe-only (HTTP 409), the safety lock (HTTP
  423), the printer-link barrier and the device input limits. Emergency stop bypasses
  observe-only.
- **Short losses of the printer link are waited out.** Moonraker pings its WebSocket clients
  every 10 s. Firmware V1.0.4 sometimes closes its connection on such a ping and reconnects 10 s
  later. A link that was bound therefore counts as lost only after `PRINTER_LINK_GRACE` (30 s);
  every status frame and the watchdog check this.
- **MQTT never carries safety frames.** A broker outage can never block a heater-off; the
  WebSocket stays the safety and setup path.
- The **drying interlock** refuses print starts in `octoprint.server.api.before_request` (all
  connectors). OctoPrint has no hook for a print start as such, so a job started past the API is
  cancelled on the `PrintStarted` event, or when the printer state becomes "Printing": the
  Moonraker connector sends no `PrintStarted` for a job started at the printer. The cancel runs in
  its own thread, because on Klipper it can take minutes and `on_event` must not block. Heating,
  movement and chamber G-code is replaced by `M105` in `octoprint.comm.protocol.gcode.queuing`
  (serial connector only). Do not drop a command there (`return (None,)`): OctoPrint sends the
  next line of a script only after an "ok", so the script after a cancel would hang.

### WebSocket protocol

The framing is derived from two MIT-licensed upstream projects,
[BIQU-Panda-Breath-Mod](https://github.com/jeng37/BIQU-Panda-Breath-Mod) and
[chamber_control](https://github.com/bula87/chamber_control); their licenses are in
`licenses/`.

| Frame                                                    | Direction       | Purpose                                                 |
| -------------------------------------------------------- | --------------- | ------------------------------------------------------- |
| `{"printer": {"ip", "sn", "access_code"}}`               | plugin → device | Bind; without it the device ignores settings frames.    |
| `{"query": 1}`                                           | plugin → device | Poll the current status.                                |
| `{"settings": {"work_on", "work_mode", "set_temp", …}}`  | both            | Write settings; status reports use the same shape.      |
| `{"printer": {"state": N}}`                              | device → plugin | Paired printer: 2 binding, 3 bound, 4 unreachable.      |
| `{"response": {"type": …, "ok": 1}}`                     | device → plugin | Acknowledgement of changes made in the device's web UI. |

Work modes on the wire: 0 standby, 1 auto, 2 manual, 3 dry. Status fields include
`warehouse_temper` (chamber), `set_temp`, `work_on`, `work_mode`, `fw_version`,
`custom_temp`/`custom_timer` (dry target and hours) and `hotbedtemp`/`filtertemp` (auto
thresholds). Frames larger than 4 KiB are rejected.

## HTTP API

SimpleAPI under `/api/plugin/pandabreath`. `GET` returns the controller snapshot. Commands
use `POST` with `{"command": ..., ...}`.

### Permissions

| Permission                   | Allows                                             |
| ---------------------------- | -------------------------------------------------- |
| `PLUGIN_PANDABREATH_STATUS`  | Reading the chamber state (sidebar, `GET`).        |
| `PLUGIN_PANDABREATH_CONTROL` | Target, mode, heater, drying, thresholds, presets. |
| `PLUGIN_PANDABREATH_ADMIN`   | Lock, unlock and emergency stop.                   |

All three are assigned to the Admins group by default.

### Commands

The plugin exposes a `SimpleApiPlugin` interface. Commands that mutate state
require the **Control** (or **Administer**) permission and are subject to the
safety lock and observe-only mode.

| Command                        | Parameters               | Notes                                                                                   |
| ------------------------------ | ------------------------ | --------------------------------------------------------------------------------------- |
| `set_target`                   | `value`                  | Chamber target (°C)                                                                     |
| `set_mode`                     | `mode`                   | `auto` / `manual` / `dry` / `standby`                                                   |
| `set_heater`                   | `on`                     | Power on/off; on is gated by the [printer-link barrier](Safety.md#printer-link-barrier) |
| `set_custom_dry`               | `value`, `hours`         | Dry target + timer in one transaction                                                   |
| `preset_pla` / `preset_petg`   | —                        | Apply a built-in dry preset                                                             |
| `start_drying` / `stop_drying` | —                        | Control the dry cycle                                                                   |
| `prepare_drying`               | —                        | Arm the [drying interlock](Safety.md#drying-interlock) (dry-mode only)                  |
| `cancel_prepare_drying`        | —                        | Disarm the drying interlock without changing mode                                       |
| `set_filter_threshold`         | `value`                  | Filter-fan activation threshold                                                         |
| `set_heater_threshold`         | `value`                  | Heater activation threshold                                                             |
| `scan_printers`                | —                        | Trigger a printer scan                                                                  |
| `refresh_settings`             | —                        | Re-read device settings                                                                 |
| `save_custom_preset`           | `name`, `value`, `hours` | Save (or replace) a user-defined drying preset                                          |
| `delete_custom_preset`         | `name`                   | Delete a user-defined drying preset                                                     |
| `lock` / `unlock`              | —                        | Engage/release the safety lock (Administer permission)                                  |
| `emergency_stop`               | —                        | Hard stop, bypasses observe-only (Administer permission)                                |

Mutating commands return **409** under observe-only and **423** when locked.

## Capturing frames

To see what a new firmware changed, turn on `frame_log_enabled` and `debug_panel_enabled`
(see [Configuration](Configuration.md#diagnostics)), reconnect so the device re-sends its
full settings, use each control once and download the day's `frames_*.jsonl` from the
persistent frame log in the Debug subtab (or `GET /plugin/pandabreath/frame_logs`). Record
one file per firmware and compare them.

## Translations

English and German are included; the interface follows OctoPrint's language setting.

- Templates mark text with `{{ _("…") }}`, the JavaScript with `gettext()`. Sentences with
  values use placeholders, `_.sprintf(gettext("… %(name)s …"), {name: …})`, never concatenated
  pieces. In templates a literal `%` is written `%%`.
- `gettext` only exists once OctoPrint has started: call it inside functions or getters, never
  while a script loads.
- Strings OctoPrint itself translates (Save, Cancel, …) take OctoPrint's German wording. All
  catalogs are merged at runtime, so a different translation would also change OctoPrint's own
  interface.
- The catalogs are `translations/messages.pot` and
  `translations/<locale>/LC_MESSAGES/messages.po` with its compiled `.mo`. Both files are copied
  to `octoprint_pandabreath/translations/`: templates read the `.mo`, the JavaScript strings
  come from the `.po`. `translations/README.txt` has the pybabel commands.
- The Translations job of the CI workflow fails when `messages.pot` or a catalog no longer
  matches the sources.

## Releases

The version lives only in `pyproject.toml`. Pushing a tag `vX.Y.Z` that matches it runs
`release.yaml`, which builds wheel, sdist and the plugin zip and creates a draft release;
publish it by hand. Tags with `a`, `b`, `rc` or `dev` become pre-releases.

## Documentation and wiki sync

`docs/` is the source of this wiki: every `docs/*.md` file is a wiki page and the filename is
the page name. The `wiki-sync` workflow copies them to the wiki on every push to the release
or the development branch that touches the docs, the screenshots or the code, and regenerates
the [Code Reference][code-reference] from the docstrings and JSDoc comments,
leaving out the `test/` and `tests/` folders. Edits made directly in the wiki are
overwritten by the next sync; change the file under `docs/` instead, and link another page as
`Page.md`: the sync turns that into a wiki link. `Home`, `_Sidebar` and `_Footer` live only
in the wiki. Preview the generated pages locally with:

```bash
python .github/scripts/build_wiki.py /tmp/wiki-preview
```

[code-reference]: https://github.com/Ajimaru/OctoPrint-PandaBreath/wiki/Code-Reference
