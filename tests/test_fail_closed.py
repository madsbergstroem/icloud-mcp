"""A slip in a safety setting stops the server instead of quietly turning the protection off."""
import dataclasses
import subprocess
import sys

import pytest

from icloud_mcp import server
from icloud_mcp.config import Settings
from test_config import good  # noqa: F401


@pytest.mark.parametrize("typo", ["ture", "True.", "enabled", "y", "true # keep on", "true -> every message waits for you"])
def test_a_misspelt_switch_stops_the_server(good, monkeypatch, typo):  # noqa: F811
    monkeypatch.setenv("SEND_REQUIRES_APPROVAL", typo)
    with pytest.raises(SystemExit, match="SEND_REQUIRES_APPROVAL"):
        Settings.from_env()


@pytest.mark.parametrize("value,expected", [("true", True), (" ON ", True), ("Yes", True), ("1", True), ("", True),
                                            ("false", False), ("No", False), ("off", False), ("0", False)])
def test_the_usual_spellings_still_work(good, monkeypatch, value, expected):  # noqa: F811
    monkeypatch.setenv("SEND_REQUIRES_APPROVAL", value)
    assert Settings.from_env().require_approval is expected


@pytest.mark.parametrize("value,allowed,waits", [("approve", True, True), ("true", True, False), ("false", False, False), ("", False, False)])
def test_calendar_invites_keep_their_third_value(good, monkeypatch, value, allowed, waits):  # noqa: F811
    monkeypatch.setenv("ALLOW_CALENDAR_INVITES", value)
    s = Settings.from_env()
    assert (s.allow_calendar_invites, s.invites_require_approval) == (allowed, waits)


@pytest.mark.parametrize("typo", ["of", "none", "false", "readonly", "edti"])
def test_a_misspelt_dashboard_mode_stops_the_server(good, monkeypatch, typo):  # noqa: F811
    monkeypatch.setenv("DASHBOARD_SETTINGS", typo)
    with pytest.raises(SystemExit, match="DASHBOARD_SETTINGS"):
        Settings.from_env()


@pytest.mark.parametrize("name", ["IMAP_SECURITY", "SMTP_SECURITY"])
def test_a_misspelt_mail_security_mode_stops_the_server(good, monkeypatch, name):  # noqa: F811
    for mode in ("ssl", "STARTTLS", "none", ""):
        monkeypatch.setenv(name, mode)
        Settings.from_env().validate_for_server()
    for typo in ("tls", "sssl", "start-tls"):
        monkeypatch.setenv(name, typo)
        for validate in (Settings.validate_for_server, Settings.validate_for_local):
            with pytest.raises(SystemExit, match=name):
                validate(Settings.from_env())


def test_a_misspelt_caldav_auth_stops_the_server(good, monkeypatch):  # noqa: F811
    for mode in ("auto", "BASIC", ""):
        monkeypatch.setenv("CALDAV_AUTH", mode)
        Settings.from_env().validate_for_server()
    monkeypatch.setenv("CALDAV_AUTH", "bacis")
    for validate in (Settings.validate_for_server, Settings.validate_for_local):
        with pytest.raises(SystemExit, match="CALDAV_AUTH"):
            validate(Settings.from_env())


def test_a_misspelt_keychain_switch_does_not_read_the_keychain(good, monkeypatch):  # noqa: F811
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: pytest.fail("read the Keychain"))
    monkeypatch.delenv("ICLOUD_APP_PASSWORD")
    monkeypatch.setenv("ICLOUD_KEYCHAIN", "flase")
    with pytest.raises(SystemExit, match="ICLOUD_KEYCHAIN"):
        Settings.from_env()


def test_the_lock_needs_approval_that_stays_on(good):  # noqa: F811
    locked = dataclasses.replace(good, approval_locked=True, dashboard_settings="off")
    locked.validate_for_server()
    dataclasses.replace(locked, dashboard_settings="view").validate_for_server()
    with pytest.raises(SystemExit, match="SEND_REQUIRES_APPROVAL is off"):
        dataclasses.replace(locked, require_approval=False).validate_for_server()
    with pytest.raises(SystemExit, match="dashboard could turn approval off"):
        dataclasses.replace(locked, dashboard_settings="edit").validate_for_server()


def test_without_the_lock_nothing_changes(good):  # noqa: F811
    assert good.approval_locked is False
    dataclasses.replace(good, require_approval=False).validate_for_server()


def test_the_lock_is_checked_when_the_server_starts(good, monkeypatch):  # noqa: F811
    monkeypatch.setattr("sys.argv", ["icloud-mcp"])
    monkeypatch.setattr(server, "create_server", lambda s: pytest.fail("the server was built"))
    monkeypatch.setenv("APPROVAL_LOCKED", "true")
    monkeypatch.setenv("SEND_REQUIRES_APPROVAL", "false")
    monkeypatch.setenv("DASHBOARD_SETTINGS", "off")
    with pytest.raises(SystemExit, match="APPROVAL_LOCKED"):
        server.main()


def test_a_dashboard_setting_that_turned_approval_off_counts_too(good, monkeypatch, tmp_path):  # noqa: F811
    (tmp_path / "settings.json").write_text('{"SEND_REQUIRES_APPROVAL": "false"}')
    monkeypatch.setenv("APPROVAL_LOCKED", "true")
    monkeypatch.setenv("DASHBOARD_SETTINGS", "view")
    with pytest.raises(SystemExit, match="settings.json"):
        Settings.from_env().validate_for_server()
    monkeypatch.setenv("DASHBOARD_SETTINGS", "off")
    Settings.from_env().validate_for_server()
