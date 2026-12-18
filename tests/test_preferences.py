from app.models.preferences import AppPreferences


def test_preferences_round_trip_preserves_tutorial_completed() -> None:
    preferences = AppPreferences(
        tutorial_completed=True,
        feature_tutorial_seen_version="1.0.3",
    )

    loaded = AppPreferences.from_dict(preferences.to_dict())

    assert loaded.tutorial_completed is True
    assert loaded.feature_tutorial_seen_version == "1.0.3"


def test_preferences_default_tutorial_completed_is_false() -> None:
    loaded = AppPreferences.from_dict({})

    assert loaded.tutorial_completed is False
    assert loaded.feature_tutorial_seen_version == ""
    # Keine Firmenadresse im Code: die Webadresse wird im Verbindungsdialog gesetzt.
    assert loaded.web_base_url == ""
    assert loaded.certificate_fingerprint == ""
    assert loaded.transfer_mode == "keyboard"
    assert "password" not in loaded.to_dict()


def test_existing_web_settings_survive_and_old_background_fields_are_ignored() -> None:
    loaded = AppPreferences.from_dict(
        {
            "web_base_url": "https://zerf.example.test",
            "web_username": "tester",
            "certificate_fingerprint": "AB" * 32,
            "background_sync_enabled": True,
            "background_sync_days": ["2026-09-14"],
        }
    )

    assert loaded.web_base_url == "https://zerf.example.test"
    assert loaded.web_username == "tester"
    assert loaded.certificate_fingerprint == "AB" * 32
    saved = loaded.to_dict()
    assert "background_sync_enabled" not in saved
    assert "background_sync_days" not in saved
