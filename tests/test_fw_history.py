"""Tests for reading the newest firmware from BTT's firmware folder."""

import io
import json
import logging
from urllib.error import HTTPError

import pytest

import octoprint_pandabreath as pandabreath
from octoprint_pandabreath import fw_is_compatible, parse_fw_folders


def folders(*names):
    """Build a GitHub contents listing of folders."""
    return [{"name": name, "type": "dir"} for name in names]


# Content of the folder as of December 2026.
RELEASED = folders(
    "04.00.00.02", "1.0.1", "1.0.2", "1.0.3", "1.0.4", "1.0.5", "usb_flash"
)


def test_skips_incompatible_04_line():
    """The newest supported version wins; 04.x is reported separately."""
    assert parse_fw_folders(RELEASED) == ("V1.0.5", "04.00.00.02")


def test_v1_only():
    """Without a 04.x folder there is no incompatible version."""
    assert parse_fw_folders(folders("1.0.4", "V1.0.5")) == ("V1.0.5", None)


def test_only_incompatible_versions():
    """04.x folders only: no supported latest version, newest 04.x reported."""
    listing = folders("04.00.00.10", "04.00.00.02")
    assert parse_fw_folders(listing) == (None, "04.00.00.10")


def test_versions_are_compared_as_numbers():
    """1.0.10 is newer than 1.0.9, whatever the order of the listing."""
    assert parse_fw_folders(folders("1.0.10", "1.0.9")) == ("V1.0.10", None)


@pytest.mark.parametrize(
    "entries",
    [
        [],
        folders("usb_flash"),
        [{"name": "1.0.9", "type": "file"}],
        ["1.0.9"],
        {"message": "Not Found"},
        None,
    ],
)
def test_listing_without_versions(entries):
    """Files, other folders and error answers give nothing."""
    assert parse_fw_folders(entries) == (None, None)


class FakePlugin:
    """The parts of the plugin the lookup touches."""

    _fetch_latest_fw = pandabreath.PandabreathPlugin._fetch_latest_fw

    def __init__(self):
        self._logger = logging.getLogger("test.fw_history")
        self._latest_fw_version = None
        self._latest_fw_url = None
        self._latest_incompatible_fw_version = None
        self.messages = []

    def _send_plugin_message(self, message):
        self.messages.append(message)


def test_lookup_reads_the_firmware_folder(monkeypatch):
    """The lookup asks the firmware repository and links the new wiki."""
    urls = []

    def fake_urlopen(url, timeout):
        urls.append(url)
        return io.BytesIO(json.dumps(RELEASED).encode("utf-8"))

    monkeypatch.setattr(pandabreath, "urlopen", fake_urlopen)
    plugin = FakePlugin()
    plugin._fetch_latest_fw()

    assert urls == [
        "https://api.github.com/repos/bigtreetech/Panda_Breath/contents/Firmware"
    ]
    assert plugin._latest_fw_version == "V1.0.5"
    assert plugin._latest_incompatible_fw_version == "04.00.00.02"
    assert plugin._latest_fw_url.startswith("https://neo.bttwiki.com/")
    assert plugin.messages == [
        {
            "kind": "latest_fw",
            "latest_fw_version": "V1.0.5",
            "latest_fw_url": plugin._latest_fw_url,
            "latest_incompatible_fw_version": "04.00.00.02",
        }
    ]


@pytest.mark.parametrize("answer", ["http-error", b"<html>", b"[]"])
def test_failed_lookup_only_warns(monkeypatch, caplog, answer):
    """An unreachable or unreadable listing leaves the versions unknown."""

    def fake_urlopen(url, timeout):
        if answer == "http-error":
            raise HTTPError(url, 404, "Not Found", None, None)
        return io.BytesIO(answer)

    monkeypatch.setattr(pandabreath, "urlopen", fake_urlopen)
    plugin = FakePlugin()
    with caplog.at_level(logging.WARNING, "test.fw_history"):
        plugin._fetch_latest_fw()

    assert len(caplog.records) == 1
    assert plugin._latest_fw_version is None
    assert plugin.messages == []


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
