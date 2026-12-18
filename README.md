<!-- markdownlint-disable MD033 MD041 -->
<p align="center">
  <img src="assets/img/pandabreath.svg" alt="OctoPrint‑PandaBreath icon" width="96" />
</p>
<h1 align="center">OctoPrint‑PandaBreath</h1>
<!-- markdownlint-enable MD033 MD041 -->

[![License](https://img.shields.io/github/license/Ajimaru/OctoPrint-PandaBreath?style=flat-square&logo=gnu&logoColor=white)](LICENSE)
[![Python](https://img.shields.io/badge/python-3.9--3.15-blue?style=flat-square&logo=python&logoColor=white)](https://www.python.org)
[![OctoPrint](https://img.shields.io/badge/OctoPrint-1.10.0%2B-blue?style=flat-square&logo=octoprint&logoColor=white)](https://octoprint.org)
[![Release](https://img.shields.io/github/v/release/Ajimaru/OctoPrint-PandaBreath?sort=semver&style=flat-square&logo=github&logoColor=white)](https://github.com/Ajimaru/OctoPrint-PandaBreath/releases/latest)
[![Pre-release](https://img.shields.io/github/v/release/Ajimaru/OctoPrint-PandaBreath?include_prereleases&sort=semver&label=pre-release&style=flat-square&logo=github&logoColor=white)](https://github.com/Ajimaru/OctoPrint-PandaBreath/releases)
[![Downloads](https://img.shields.io/github/downloads/Ajimaru/OctoPrint-PandaBreath/total?style=flat-square&logo=github&logoColor=white)](https://github.com/Ajimaru/OctoPrint-PandaBreath/releases)
[![Made with Love](https://img.shields.io/badge/made_with-%E2%9D%A4%EF%B8%8F-ff69b4?style=flat-square)](https://github.com/Ajimaru/OctoPrint-PandaBreath)

**Controls the BIQU Panda Breath chamber heater directly from OctoPrint.**\
**Target, mode and power, filament drying and layered safety guards in one tab.**

<!-- markdownlint-disable MD033 -->
<p align="center">
  <img src="assets/img/status.png" width="480" alt="Status subtab with live values and temperature chart">
  <br>
  <em>Status – live chamber values and the last 30 minutes as a chart</em>
</p>

<br>

<p align="center">
  <img src="assets/img/sidebar.png" width="300" alt="Sidebar widget with status, auto-mode summary, Lock and E-STOP">
  <br>
  <em>Sidebar – status at a glance, with Lock and emergency stop</em>
</p>

<!-- markdownlint-enable MD033 -->

## Highlights

- 🔥 **Chamber control** – target, mode (auto, manual, dry) and power from OctoPrint
- 🧪 **Filament drying** – PLA, PETG/ABS and custom presets with a live countdown
- 🔒 **Drying interlock** – blocks print starts, heating and movement while drying
- 🛡️ **Safety first** – observe-only default, safety lock, printer-link barrier, over-temperature cutoff and watchdog
- 🚨 **Emergency stop** – in the sidebar, the Safety tab and the navbar
- 📜 **G-code hooks** – `M141` and `M191` from your slicer set the chamber target
- 📡 **MQTT bridge** – optional day-to-day control for firmware V1.0.4+

## About this project

> [!NOTE]
> I built this plugin for my own printer setup with the help
> of AI, and if it helps others, even better. I have tested it to the best of my
> knowledge and ability; every change runs through an automated test suite, CI and security
> scanning (CodeQL, secret scanning). Disclosed here per the OctoPrint plugin
> guidelines. Issues and discussions are welcome.

## Installation

In OctoPrint, open **Settings → Plugin Manager → Get More…**, paste this URL
under **… from URL**, click **Install** and restart OctoPrint:

```text
https://github.com/Ajimaru/OctoPrint-PandaBreath/releases/latest/download/OctoPrint-PandaBreath-latest.zip
```

The link always installs the newest stable release; updates then arrive through
OctoPrint's Software Update. Pre-releases and older versions are on the
[releases page](https://github.com/Ajimaru/OctoPrint-PandaBreath/releases).

## Documentation

Configuration, usage and development notes live in the **[wiki](https://github.com/Ajimaru/OctoPrint-PandaBreath/wiki)**:

- [Configuration](https://github.com/Ajimaru/OctoPrint-PandaBreath/wiki/Configuration) – every setting, G-code integration and drying presets
- [User Guide](https://github.com/Ajimaru/OctoPrint-PandaBreath/wiki/User-Guide) – first setup, tab and sidebar, drying, troubleshooting
- [Safety](https://github.com/Ajimaru/OctoPrint-PandaBreath/wiki/Safety) – observe-only, locks, emergency stop, interlock and limits
- [MQTT](https://github.com/Ajimaru/OctoPrint-PandaBreath/wiki/MQTT) – the optional broker bridge for firmware V1.0.4+
- [Development Guide](https://github.com/Ajimaru/OctoPrint-PandaBreath/wiki/Development-Guide) – architecture, device protocol, HTTP API and code reference

## Code of Conduct

This project follows the [Contributor Covenant](CODE_OF_CONDUCT.md).

## License

MIT – see [LICENSE](LICENSE).

## Support

- 🐛 [Issues](https://github.com/Ajimaru/OctoPrint-PandaBreath/issues) – bug reports and feature requests
- 💬 [Discussions](https://github.com/Ajimaru/OctoPrint-PandaBreath/discussions) – questions, ideas and show-and-tell

## 100% Badge Coverage

Every status and quality badge of this project, grouped by topic.

<!-- markdownlint-disable MD033 -->
<details>
<summary>Show all badges</summary>

### 🏗️ Build & Test

[![CI](https://img.shields.io/github/actions/workflow/status/Ajimaru/OctoPrint-PandaBreath/ci.yml?branch=main&style=flat-square&label=CI&logo=githubactions&logoColor=white)](https://github.com/Ajimaru/OctoPrint-PandaBreath/actions/workflows/ci.yml?query=branch%3Amain)
[![CodeQL](https://img.shields.io/github/actions/workflow/status/Ajimaru/OctoPrint-PandaBreath/codeql.yml?branch=main&style=flat-square&label=CodeQL&logo=github&logoColor=white)](https://github.com/Ajimaru/OctoPrint-PandaBreath/actions/workflows/codeql.yml?query=branch%3Amain)
[![Release](https://img.shields.io/github/actions/workflow/status/Ajimaru/OctoPrint-PandaBreath/release.yaml?style=flat-square&label=release&logo=githubactions&logoColor=white)](https://github.com/Ajimaru/OctoPrint-PandaBreath/actions/workflows/release.yaml)
[![Wiki sync](https://img.shields.io/github/actions/workflow/status/Ajimaru/OctoPrint-PandaBreath/wiki-sync.yml?branch=main&style=flat-square&label=wiki&logo=github&logoColor=white)](https://github.com/Ajimaru/OctoPrint-PandaBreath/actions/workflows/wiki-sync.yml?query=branch%3Amain)

### 🧪 Code Quality

[![Code style: Ruff](https://img.shields.io/badge/code%20style-ruff-261230?style=flat-square&logo=ruff&logoColor=D7FF64)](https://github.com/astral-sh/ruff)
[![Imports: isort](https://img.shields.io/badge/%20imports-isort-%231674b1?style=flat-square&labelColor=ef8336&logo=python&logoColor=white)](https://pycqa.github.io/isort/)
[![Code style: prettier](https://img.shields.io/badge/code_style-prettier-ff69b4?style=flat-square&logo=prettier&logoColor=white)](https://github.com/prettier/prettier)
[![pre-commit](https://img.shields.io/badge/pre--commit-enabled-brightgreen?style=flat-square&logo=pre-commit&logoColor=white)](https://pre-commit.com/)
[![Codacy](https://img.shields.io/codacy/grade/25bef9ed851a46918f55ed04def67286/main?style=flat-square&logo=codacy&logoColor=white)](https://app.codacy.com/gh/Ajimaru/OctoPrint-PandaBreath/dashboard?branch=main)
[![Coverage](https://img.shields.io/codecov/c/github/Ajimaru/OctoPrint-PandaBreath/main?style=flat-square&logo=codecov&logoColor=white)](https://app.codecov.io/gh/Ajimaru/OctoPrint-PandaBreath/tree/main)

### 🔄 Release

[![Versioning: PEP 440](https://img.shields.io/badge/versioning-PEP%20440-blue?style=flat-square&logo=python&logoColor=white)](https://peps.python.org/pep-0440/)
[![Release date](https://img.shields.io/github/release-date/Ajimaru/OctoPrint-PandaBreath?style=flat-square&logo=github&logoColor=white)](https://github.com/Ajimaru/OctoPrint-PandaBreath/releases)
[![Maintenance](https://img.shields.io/maintenance/yes/2026?style=flat-square&logo=github&logoColor=white)](https://github.com/Ajimaru/OctoPrint-PandaBreath/graphs/commit-activity)

### 📊 Activity

[![Open issues](https://img.shields.io/github/issues/Ajimaru/OctoPrint-PandaBreath?style=flat-square&logo=github&logoColor=white)](https://github.com/Ajimaru/OctoPrint-PandaBreath/issues?q=is%3Aissue%20state%3Aopen)
[![Closed issues](https://img.shields.io/github/issues-closed-raw/Ajimaru/OctoPrint-PandaBreath?style=flat-square&logo=github&logoColor=white)](https://github.com/Ajimaru/OctoPrint-PandaBreath/issues?q=is%3Aissue%20state%3Aclosed)
[![Open PRs](https://img.shields.io/github/issues-pr/Ajimaru/OctoPrint-PandaBreath?style=flat-square&logo=github&logoColor=white)](https://github.com/Ajimaru/OctoPrint-PandaBreath/pulls?q=is%3Apr%20is%3Aopen)
[![Closed PRs](https://img.shields.io/github/issues-pr-closed/Ajimaru/OctoPrint-PandaBreath?style=flat-square&logo=github&logoColor=white)](https://github.com/Ajimaru/OctoPrint-PandaBreath/pulls?q=is%3Apr%20is%3Aclosed)
[![Last commit](https://img.shields.io/github/last-commit/Ajimaru/OctoPrint-PandaBreath/main?style=flat-square&logo=github&logoColor=white)](https://github.com/Ajimaru/OctoPrint-PandaBreath/commits/main)
[![Commit activity](https://img.shields.io/github/commit-activity/y/Ajimaru/OctoPrint-PandaBreath?style=flat-square&logo=github&logoColor=white)](https://github.com/Ajimaru/OctoPrint-PandaBreath/graphs/commit-activity)
[![Contributors](https://img.shields.io/github/contributors/Ajimaru/OctoPrint-PandaBreath?style=flat-square&logo=github&logoColor=white)](https://github.com/Ajimaru/OctoPrint-PandaBreath/graphs/contributors)

### 🧾 Metadata

![Code size](https://img.shields.io/github/languages/code-size/Ajimaru/OctoPrint-PandaBreath?style=flat-square&logo=github&logoColor=white)
[![Security policy](https://img.shields.io/badge/security-policy-blue?style=flat-square&logo=github&logoColor=white)](SECURITY.md)
![Languages](https://img.shields.io/github/languages/count/Ajimaru/OctoPrint-PandaBreath?style=flat-square&logo=github&logoColor=white)
![Top language](https://img.shields.io/github/languages/top/Ajimaru/OctoPrint-PandaBreath?style=flat-square&logo=github&logoColor=white)

</details>
<!-- markdownlint-enable MD033 -->

---

![Stars](https://img.shields.io/github/stars/Ajimaru/OctoPrint-PandaBreath?style=social&logo=github)
![Forks](https://img.shields.io/github/forks/Ajimaru/OctoPrint-PandaBreath?style=social&logo=github)
![Watchers](https://img.shields.io/github/watchers/Ajimaru/OctoPrint-PandaBreath?style=social&logo=github)

**Like this plugin?** ⭐ Star the repo and share it with the OctoPrint community!
