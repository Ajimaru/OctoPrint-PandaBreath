# Security Policy

## Supported versions

Security fixes are provided for the latest released version. Please make sure
you are running the most recent release before reporting an issue.

## Security model

How PandaBreath handles the chamber heater, credentials and connections:

- **Observe-only by default.** Until observe-only mode is switched off, the
  plugin suppresses every write to the device and its API rejects commands
  that would change the heater.
- **Permissions.** Reading the chamber state, controlling the heater and
  locking the safety interlock each need their own plugin permission (admins
  only by default). The plugin's API requires a logged-in user.
- **Device connection.** The plugin talks to the Panda Breath over its local
  WebSocket (`ws://<host>/ws`, optionally `wss://` with your own CA and client
  certificate). Keep the device on a trusted network.
- **Credentials.** The device access code, serial number and host, the TLS
  file paths and the MQTT broker host and credentials are admin-only settings
  that OctoPrint does not send to other users.
- **MQTT bridge.** Off by default. When control over MQTT is allowed, inbound
  commands go through the same validation as API commands; an emergency stop
  is refused over MQTT and stays on the WebSocket.
- **Temperature limit.** Every target is capped at the configured maximum
  temperature (70 °C by default).
- **Outbound requests.** The latest firmware version is read over HTTPS from a
  fixed BIGTREETECH documentation page on GitHub.

## Reporting a vulnerability

**Please do not open a public GitHub issue for security vulnerabilities.**

Report it privately through GitHub's
[private vulnerability reporting](https://github.com/Ajimaru/OctoPrint-PandaBreath/security/advisories/new)
or by email to **ajimaru_gdr [at] pm [dot] me**. Include:

- A description of the vulnerability and its potential impact.
- Steps to reproduce or a proof-of-concept (if safe to share).
- Any suggested mitigations you are aware of.

You will receive an acknowledgement of your report, followed by a status update
once it has been reviewed. If the issue is confirmed, a patch and coordinated
disclosure will follow as quickly as possible.

## Scope

Issues in scope for this project:

- Authentication or authorization bypasses in the plugin's API endpoints or
  the MQTT bridge.
- Heater control that bypasses observe-only mode, the safety interlock or the
  temperature limit.
- Arbitrary file or network access.
- Unsafe command execution.
- Information disclosure, such as the device access code or broker
  credentials.
- Denial of service.

Out of scope:

- Vulnerabilities in OctoPrint itself — please report those to the
  [OctoPrint project](https://github.com/OctoPrint/OctoPrint/security).
- Vulnerabilities in the Panda Breath firmware — please report those to
  [BIQU / BigTreeTech](https://github.com/bigtreetech).
- Issues that require physical access to the OctoPrint host or to the device.
