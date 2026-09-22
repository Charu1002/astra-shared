#!/usr/bin/env python3

import json
from pathlib import Path

import satellite_planner
from satellite_planner import APP, get_user_settings_path


def _login(client, user_id="user-settings-test"):
    with client.session_transaction() as sess:
        sess["user"] = {"sub": user_id, "username": "Settings Test User"}


def test_user_settings_tab_is_rendered_above_documentation():
    template = (Path(APP.root_path) / "templates" / "form.html").read_text(encoding="utf-8")
    assert 'data-tab="user-settings"' in template
    assert ">Settings" in template
    assert "User Settings" not in template
    assert template.index('data-tab="user-settings"') < template.index("/docs/user-manual")
    assert 'id="userCesiumToken"' in template
    assert 'id="userN2yoToken"' in template
    assert 'id="settingsStorageNote"' not in template
    assert 'id="userSettingsStatus"' in template
    assert "Using default application tokens." in template
    assert 'id="resetCesiumTokenBtn"' in template
    assert 'id="resetN2yoTokenBtn"' in template
    assert 'id="resetUserSettingsBtn"' not in template
    assert "Legal / Third-Party Notices" in template
    assert 'href="/docs/license"' not in template
    assert 'href="/docs/third-party-attributions"' in template
    assert 'id="userCesiumToken" name="user_cesium_token" spellcheck="false" autocomplete="new-password"' in template
    assert 'id="userN2yoToken" name="user_n2yo_token" spellcheck="false" autocomplete="new-password"' in template


def test_user_settings_api_saves_loads_and_resets_tokens(monkeypatch):
    user_id = "user-settings-api-test"
    monkeypatch.setattr(satellite_planner, "_validate_user_tokens", lambda cesium, n2yo: {})
    path = get_user_settings_path(user_id)
    if path.exists():
        path.unlink()
    valid_cesium = (
        "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9."
        "eyJqdGkiOiJiN2E5M2E5NS02ODdmLTRmNWEtOGM4ZS02YzNhNmY0M2ZhMWMiLCJpZCI6MzU5NjQ1LCJpYXQiOjE3NjI5NDM0NjN9."
        "JdlFA1qVXDSWl_k9m9BzItqWOpMsCLqalK4gv9iX6-Q"
    )
    valid_n2yo = "2HQPKE-K6Q4WP-JRRDUS-5LOY"

    with APP.test_client() as client:
        _login(client, user_id)
        response = client.post(
            "/api/user-settings",
            json={"CESIUM_TOKEN": f" {valid_cesium} ", "N2YO_TOKEN": f" {valid_n2yo} "},
        )
        assert response.status_code == 200
        assert response.get_json()["success"] is True
        assert response.get_json()["message"] == "Cesium and N2YO tokens are saved in your workspace."

        assert path.exists()
        data = json.loads(path.read_text(encoding="utf-8"))
        assert data == {"CESIUM_TOKEN": valid_cesium, "N2YO_TOKEN": valid_n2yo}

        loaded = client.get("/api/user-settings")
        assert loaded.status_code == 200
        body = loaded.get_json()
        assert body["settings"]["CESIUM_TOKEN"] == valid_cesium
        assert body["settings"]["N2YO_TOKEN"] == valid_n2yo
        assert body["message"] == "Cesium and N2YO tokens are saved in your workspace."
        assert body["effective"]["using_user_cesium_token"] is True
        assert body["effective"]["using_user_n2yo_token"] is True

        followup = client.post("/api/user-settings", json={"CESIUM_TOKEN": "", "N2YO_TOKEN": ""})
        assert followup.status_code == 200
        assert json.loads(path.read_text(encoding="utf-8")) == {
            "CESIUM_TOKEN": valid_cesium,
            "N2YO_TOKEN": valid_n2yo,
        }

        reset = client.delete("/api/user-settings")
        assert reset.status_code == 200
        assert reset.get_json()["success"] is True
        assert not path.exists()


def test_user_settings_api_resets_tokens_individually(monkeypatch):
    user_id = "user-settings-single-reset-test"
    monkeypatch.setattr(satellite_planner, "_validate_user_tokens", lambda cesium, n2yo: {})
    path = get_user_settings_path(user_id)
    if path.exists():
        path.unlink()

    valid_cesium = (
        "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9."
        "eyJqdGkiOiJiN2E5M2E5NS02ODdmLTRmNWEtOGM4ZS02YzNhNmY0M2ZhMWMiLCJpZCI6MzU5NjQ1LCJpYXQiOjE3NjI5NDM0NjN9."
        "JdlFA1qVXDSWl_k9m9BzItqWOpMsCLqalK4gv9iX6-Q"
    )
    valid_n2yo = "2HQPKE-K6Q4WP-JRRDUS-5LOY"

    with APP.test_client() as client:
        _login(client, user_id)
        saved = client.post("/api/user-settings", json={"CESIUM_TOKEN": valid_cesium, "N2YO_TOKEN": valid_n2yo})
        assert saved.status_code == 200

        reset_cesium = client.delete("/api/user-settings/cesium")
        body = reset_cesium.get_json()
        assert reset_cesium.status_code == 200
        assert body["message"] == "Cesium token reset to default. N2YO custom token is still active."
        assert body["settings"]["CESIUM_TOKEN"] == ""
        assert body["settings"]["N2YO_TOKEN"] == valid_n2yo
        assert json.loads(path.read_text(encoding="utf-8")) == {"N2YO_TOKEN": valid_n2yo}

        reset_cesium_again = client.delete("/api/user-settings/cesium")
        assert reset_cesium_again.status_code == 200
        assert reset_cesium_again.get_json()["message"] == "Cesium is already using the default token."

        reset_n2yo = client.delete("/api/user-settings/n2yo")
        body = reset_n2yo.get_json()
        assert reset_n2yo.status_code == 200
        assert body["message"] == "N2YO token reset to default. Using default application tokens."
        assert body["settings"] == {"CESIUM_TOKEN": "", "N2YO_TOKEN": ""}
        assert not path.exists()


def test_user_settings_refresh_shows_blank_token_fields_with_default_n2yo(monkeypatch):
    user_id = "user-settings-default-token"
    path = get_user_settings_path(user_id)
    if path.exists():
        path.unlink()
    monkeypatch.setattr(satellite_planner, "get_n2yo_token", lambda: "DEFAULT-N2YO")

    with APP.test_client() as client:
        _login(client, user_id)
        response = client.get("/api/user-settings")

    body = response.get_json()
    assert response.status_code == 200
    assert body["settings"]["CESIUM_TOKEN"] == ""
    assert body["settings"]["N2YO_TOKEN"] == ""
    assert body["effective"]["using_user_cesium_token"] is False
    assert body["effective"]["using_user_n2yo_token"] is False


def test_user_settings_js_keeps_saved_user_tokens_visible_as_password_fields():
    script = (Path(APP.root_path) / "static" / "js" / "user-settings.js").read_text(encoding="utf-8")

    assert "cesiumInput.value = cesiumValue;" in script
    assert "n2yoInput.value = n2yoValue;" in script
    assert "setTokenInputsPasswordMode();" in script
    assert "Keep saved user tokens visible in password form" in script
    assert "formatTokenStateMessage" in script
    assert "Cesium token is saved in your workspace. N2YO is using the default token." in script
    assert "N2YO token is saved in your workspace. Cesium is using the default token." in script
    assert "User tokens are stored locally in your workspace." not in script


def test_new_project_reset_does_not_clear_user_settings_token_fields():
    script = (Path(APP.root_path) / "static" / "js" / "project-manager.js").read_text(encoding="utf-8")
    reset_body = script.split("function resetFormToDefaults()", 1)[1].split("function saveProject", 1)[0]

    assert "if (el.closest('#tab-user-settings')) return;" in reset_body


def test_user_settings_js_badges_use_backend_effective_state_only():
    script = (Path(APP.root_path) / "static" / "js" / "user-settings.js").read_text(encoding="utf-8")

    assert "currentEffective" in script
    assert "Boolean(currentEffective.using_user_cesium_token)" in script
    assert "Boolean(currentEffective.using_user_n2yo_token)" in script
    assert "using_user_cesium_token || cesiumInput.value.trim()" not in script
    assert "using_user_n2yo_token || n2yoInput.value.trim()" not in script


def test_user_settings_js_uses_token_specific_reset_buttons():
    script = (Path(APP.root_path) / "static" / "js" / "user-settings.js").read_text(encoding="utf-8")

    assert "resetCesiumTokenBtn" in script
    assert "resetN2yoTokenBtn" in script
    assert "fetch(`/api/user-settings/${tokenName}`, { method: 'DELETE' })" in script
    assert "resetCesiumBtn.addEventListener('click', () => resetTokenSetting('cesium', resetCesiumBtn));" in script
    assert "resetN2yoBtn.addEventListener('click', () => resetTokenSetting('n2yo', resetN2yoBtn));" in script


def test_user_settings_js_keeps_normal_status_messages_neutral():
    script = (Path(APP.root_path) / "static" / "js" / "user-settings.js").read_text(encoding="utf-8")

    assert "setStatus(data.message || formatTokenStateMessage(data.effective), 'success')" not in script
    assert "setStatus(data.message || 'Token reset to default.', 'success')" not in script
    assert "setStatus(err.message || 'Failed to save settings', 'error')" in script
    assert "setStatus(err.message || 'Failed to reset token setting', 'error')" in script


def test_user_settings_js_prefers_backend_message_for_invalid_replacement():
    script = (Path(APP.root_path) / "static" / "js" / "user-settings.js").read_text(encoding="utf-8")

    assert "throw new Error(data.message || details || data.error || 'Failed to save settings');" in script
    assert "throw new Error(details || data.error || 'Failed to save settings');" not in script


def test_coverage_viewer_uses_request_time_cesium_token(monkeypatch):
    user_id = "user-settings-cesium-viewer"
    monkeypatch.setattr(satellite_planner, "CESIUM_TOKEN", "stale-global-token")
    monkeypatch.setattr(satellite_planner, "get_cesium_token", lambda: "saved-user-token")
    us = satellite_planner.get_user_state(user_id)
    us.precomputed_timesteps = [{"grid": [], "bounds": {}}]

    with APP.test_client() as client:
        _login(client, user_id)
        response = client.get("/globe?replay_mode=1")

    assert response.status_code == 200
    body = response.get_data(as_text=True)
    assert 'data-cesium-token="saved-user-token"' in body
    assert "stale-global-token" not in body


def test_polygon_cesium_config_returns_request_time_token(monkeypatch):
    user_id = "user-settings-polygon-draw"
    monkeypatch.setattr(satellite_planner, "CESIUM_TOKEN", "stale-global-token")
    monkeypatch.setattr(satellite_planner, "get_cesium_token", lambda: "saved-user-token")

    with APP.test_client() as client:
        _login(client, user_id)
        response = client.get("/polygon/cesium_config")

    assert response.status_code == 200
    body = response.get_json()
    assert body["cesiumToken"] == "saved-user-token"
    assert body["cesiumBaseUrl"] == "/cesium/"


def test_refresh_runtime_tokens_updates_module_globals(monkeypatch):
    monkeypatch.setattr(satellite_planner, "CESIUM_TOKEN", "old-cesium")
    monkeypatch.setattr(satellite_planner, "N2YO_KEY", "old-n2yo")
    monkeypatch.setattr(satellite_planner, "get_cesium_token", lambda: "new-cesium")
    monkeypatch.setattr(satellite_planner, "get_n2yo_token", lambda: "new-n2yo")

    satellite_planner._refresh_runtime_tokens()

    assert satellite_planner.CESIUM_TOKEN == "new-cesium"
    assert satellite_planner.N2YO_KEY == "new-n2yo"


def test_user_settings_api_rejects_overlong_token():
    with APP.test_client() as client:
        _login(client, "user-settings-long-token")
        response = client.post("/api/user-settings", json={"CESIUM_TOKEN": "x" * 4097})
    assert response.status_code == 400
    assert "too long" in response.get_json()["error"]


def test_user_settings_api_rejects_invalid_tokens_without_saving(monkeypatch):
    user_id = "user-settings-invalid-token"
    path = get_user_settings_path(user_id)
    if path.exists():
        path.unlink()

    monkeypatch.setattr(
        satellite_planner,
        "_validate_user_tokens",
        lambda cesium, n2yo: {"CESIUM_TOKEN": "Cesium rejected this token."},
    )

    with APP.test_client() as client:
        _login(client, user_id)
        response = client.post(
            "/api/user-settings",
            json={"CESIUM_TOKEN": "bad-token", "N2YO_TOKEN": ""},
        )

    body = response.get_json()
    assert response.status_code == 400
    assert body["success"] is False
    assert "CESIUM_TOKEN" in body["errors"]
    assert not path.exists()


def test_user_settings_api_saves_valid_token_when_other_token_is_invalid(monkeypatch):
    user_id = "user-settings-partial-save"
    path = get_user_settings_path(user_id)
    if path.exists():
        path.unlink()

    valid_cesium = (
        "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9."
        "eyJqdGkiOiJiN2E5M2E5NS02ODdmLTRmNWEtOGM4ZS02YzNhNmY0M2ZhMWMiLCJpZCI6MzU5NjQ1LCJpYXQiOjE3NjI5NDM0NjN9."
        "JdlFA1qVXDSWl_k9m9BzItqWOpMsCLqalK4gv9iX6-Q"
    )

    monkeypatch.setattr(
        satellite_planner,
        "_validate_user_tokens",
        lambda cesium, n2yo: {"N2YO_TOKEN": "Invalid API Key."},
    )

    with APP.test_client() as client:
        _login(client, user_id)
        response = client.post(
            "/api/user-settings",
            json={"CESIUM_TOKEN": valid_cesium, "N2YO_TOKEN": "BAD-N2YO-KEY"},
        )

    body = response.get_json()
    assert response.status_code == 200
    assert body["success"] is True
    assert body["partial_success"] is True
    assert body["errors"] == {"N2YO_TOKEN": "Invalid API Key."}
    assert body["settings"]["CESIUM_TOKEN"] == valid_cesium
    assert body["settings"]["N2YO_TOKEN"] == ""
    assert body["effective"]["using_user_cesium_token"] is True
    assert body["effective"]["using_user_n2yo_token"] is False
    assert body["message"] == (
        "Cesium token is saved in your workspace. N2YO is using the default token. "
        "N2YO API key was rejected: Invalid API Key."
    )
    assert json.loads(path.read_text(encoding="utf-8")) == {"CESIUM_TOKEN": valid_cesium}


def test_invalid_cesium_replacement_keeps_previous_saved_token(monkeypatch):
    user_id = "user-settings-invalid-cesium-replacement"
    path = get_user_settings_path(user_id)
    if path.exists():
        path.unlink()
    previous_cesium = "old.valid.cesium"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"CESIUM_TOKEN": previous_cesium}), encoding="utf-8")

    monkeypatch.setattr(
        satellite_planner,
        "_validate_user_tokens",
        lambda cesium, n2yo: {"CESIUM_TOKEN": "Invalid Cesium token."},
    )

    with APP.test_client() as client:
        _login(client, user_id)
        response = client.post("/api/user-settings", json={"CESIUM_TOKEN": "bad-token", "N2YO_TOKEN": ""})

    body = response.get_json()
    assert response.status_code == 400
    assert body["settings"]["CESIUM_TOKEN"] == previous_cesium
    assert body["effective"]["using_user_cesium_token"] is True
    assert body["message"] == (
        "Invalid Cesium token. The new token was not saved. Your previous saved Cesium token is still active."
    )
    assert json.loads(path.read_text(encoding="utf-8")) == {"CESIUM_TOKEN": previous_cesium}


def test_invalid_n2yo_replacement_keeps_previous_saved_key(monkeypatch):
    user_id = "user-settings-invalid-n2yo-replacement"
    path = get_user_settings_path(user_id)
    if path.exists():
        path.unlink()
    previous_n2yo = "OLDN2Y-VALID1-TOKEN2-KEY3"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"N2YO_TOKEN": previous_n2yo}), encoding="utf-8")

    monkeypatch.setattr(
        satellite_planner,
        "_validate_user_tokens",
        lambda cesium, n2yo: {"N2YO_TOKEN": "Invalid API Key."},
    )

    with APP.test_client() as client:
        _login(client, user_id)
        response = client.post("/api/user-settings", json={"CESIUM_TOKEN": "", "N2YO_TOKEN": "BAD-N2YO-KEY"})

    body = response.get_json()
    assert response.status_code == 400
    assert body["settings"]["N2YO_TOKEN"] == previous_n2yo
    assert body["effective"]["using_user_n2yo_token"] is True
    assert body["message"] == (
        "Invalid N2YO API key. The new key was not saved. Your previous saved N2YO API key is still active."
    )
    assert json.loads(path.read_text(encoding="utf-8")) == {"N2YO_TOKEN": previous_n2yo}


def test_invalid_replacement_for_both_tokens_uses_combined_message(monkeypatch):
    user_id = "user-settings-invalid-both-replacement"
    path = get_user_settings_path(user_id)
    if path.exists():
        path.unlink()
    previous = {"CESIUM_TOKEN": "old.valid.cesium", "N2YO_TOKEN": "OLDN2Y-VALID1-TOKEN2-KEY3"}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(previous), encoding="utf-8")

    monkeypatch.setattr(
        satellite_planner,
        "_validate_user_tokens",
        lambda cesium, n2yo: {"CESIUM_TOKEN": "Invalid Cesium token.", "N2YO_TOKEN": "Invalid API Key."},
    )

    with APP.test_client() as client:
        _login(client, user_id)
        response = client.post("/api/user-settings", json={"CESIUM_TOKEN": "bad-token", "N2YO_TOKEN": "bad-key"})

    body = response.get_json()
    assert response.status_code == 400
    assert body["message"] == (
        "Invalid Cesium token and N2YO API key. New values were not saved. Your previous saved tokens are still active."
    )
    assert json.loads(path.read_text(encoding="utf-8")) == previous


def test_token_format_validation_messages_are_user_friendly():
    assert (
        satellite_planner._validate_cesium_token_format("not-a-jwt")
        == "Invalid Cesium token. Please enter a valid Cesium ion access token."
    )
    assert "JWT" not in satellite_planner._validate_cesium_token_format("not-a-jwt")
    assert satellite_planner._validate_n2yo_token_format("bad-n2yo-key")
    assert satellite_planner._validate_n2yo_token_format("2HQPKE-K6Q4WP-JRRDUS-5LOY") is None


def test_cesium_online_validation_uses_ion_asset_endpoint(monkeypatch):
    captured = {}

    class FakeResponse:
        status_code = 200

        def json(self):
            return {"url": "https://assets.cesium.com/example"}

    def fake_get(url, **kwargs):
        captured["url"] = url
        captured["kwargs"] = kwargs
        return FakeResponse()

    monkeypatch.setitem(__import__("sys").modules, "requests", type("Requests", (), {"get": staticmethod(fake_get)}))

    error = satellite_planner._validate_cesium_token_online("valid-token")

    assert error is None
    assert captured["url"] == "https://api.cesium.com/v1/assets/1/endpoint"
    assert captured["kwargs"]["params"] == {"access_token": "valid-token"}
