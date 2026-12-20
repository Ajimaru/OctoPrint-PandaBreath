"""Tests for reading the newest firmware from BTT's Panda Breath docs."""

import pytest

from octoprint_pandabreath import fw_is_compatible, parse_fw_history

# Shape of the docs as of December 2026: the 04.x line comes first, without "V".
DOCS_WITH_04 = """# **Panda Breath**

## Revision Log
| v1.00 | December 12th, 2025 | Initial Version |

## Firmware History

### [04.00.00.02](https://github.com/bigtreetech/Panda_Breath/tree/master/Firmware/04.00.00.02)

- Added support for binding with the BIQU Hub App.

### [V1.0.5](https://github.com/bigtreetech/Panda_Breath/tree/master/Firmware/1.0.5)

- Added binding support for P3C based on version 1.0.4 functionality

### [V1.0.4](https://github.com/bigtreetech/Panda_Breath/tree/master/Firmware/1.0.4)

- Add compatibility with Home Assistant.

## Feature Requests

### [V9.9.9](https://example.com) must not count: not in the history section
"""

DOCS_V1_ONLY = """## Firmware History

### [V1.0.5](https://github.com/bigtreetech/Panda_Breath/tree/master/Firmware/1.0.5)

### [V1.0.4](https://github.com/bigtreetech/Panda_Breath/tree/master/Firmware/1.0.4)
"""


def test_skips_incompatible_04_line():
    """The newest supported version wins; 04.x is reported separately."""
    assert parse_fw_history(DOCS_WITH_04) == ("V1.0.5", "04.00.00.02")


def test_v1_only_history():
    """Without a 04.x entry there is no incompatible version."""
    assert parse_fw_history(DOCS_V1_ONLY) == ("V1.0.5", None)


def test_only_incompatible_versions():
    """A history of 04.x entries only has no supported latest version."""
    docs = "## Firmware History\n\n### [04.00.00.02](https://x)\n"
    assert parse_fw_history(docs) == (None, "04.00.00.02")


def test_missing_section():
    """Docs without a firmware history give nothing."""
    assert parse_fw_history("# Panda Breath\n\n## Other\n") == (None, None)


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("V1.0.4", True),
        ("1.0.5", True),
        ("V2.0.0", True),
        ("04.00.00.02", False),
        ("V4.0.0", False),
        ("", False),
        (None, False),
        ("garbage", False),
    ],
)
def test_fw_is_compatible(raw, expected):
    """Only the pre-04 firmware lines count as compatible."""
    assert fw_is_compatible(raw) is expected
