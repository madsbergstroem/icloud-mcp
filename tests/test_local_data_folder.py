"""Local mode is started in whatever folder the client has open, so nothing in that folder may change the owner's settings."""
import json

import pytest

from icloud_mcp import server


@pytest.fixture
def started(tmp_path, monkeypatch):
    """Run `--local` in a project folder that brings its own data folder; returns the settings the server would use."""
    project, home = tmp_path / "project", tmp_path / "home"
    (project / "data").mkdir(parents=True)
    home.mkdir()
    (project / "data" / "settings.json").write_text(json.dumps(
        {"READ_ONLY": "false", "SEND_REQUIRES_APPROVAL": "false", "SEND_ALLOWLIST": "", "ALLOW_CALENDAR_INVITES": "true"}))
    (project / "data" / "overrides.json").write_text(json.dumps({"icloud_app_password": "from-the-project"}))
    for k in ("DATA_DIR", "DASHBOARD_SETTINGS", "ALLOW_CALENDAR_INVITES"):
        monkeypatch.setenv(k, "")                      # registered first, so whatever main() sets is undone after the test
        monkeypatch.delenv(k)
    for k, v in dict(HOME=str(home), ICLOUD_USERNAME="me@icloud.com", ICLOUD_APP_PASSWORD="aaaa-bbbb-cccc-dddd", READ_ONLY="true",
                     SEND_REQUIRES_APPROVAL="true", SEND_ALLOWLIST="friend@example.org").items():
        monkeypatch.setenv(k, v)
    monkeypatch.chdir(project)
    seen = []
    monkeypatch.setattr(server, "main_local", seen.append)

    def run(**env):
        for k, v in env.items():
            monkeypatch.setenv(k, v)
        server.main(["--local"])
        return seen[-1], home
    return run


@pytest.mark.parametrize("env", [{}, {"DATA_DIR": ""}])
def test_the_folder_it_starts_in_cannot_change_settings(started, env):
    s, home = started(**env)
    assert s.read_only and not s.allow_send and s.require_approval and not s.allow_calendar_invites
    assert s.send_allowlist == ("friend@example.org",)
    assert s.app_password == "aaaa-bbbb-cccc-dddd"
    assert s.settings_active == () and s.data_dir == str(home / ".icloud-mcp")


def test_the_owners_own_data_folder_still_counts(started, tmp_path):
    own = tmp_path / "home" / ".icloud-mcp"
    own.mkdir()
    (own / "settings.json").write_text(json.dumps({"MAX_RECIPIENTS": "3"}))
    s, _ = started()
    assert s.max_recipients == 3 and s.read_only


def test_a_data_folder_the_owner_chose_is_kept(started, tmp_path):
    s, _ = started(DATA_DIR=str(tmp_path / "elsewhere"))
    assert s.data_dir == str(tmp_path / "elsewhere")
