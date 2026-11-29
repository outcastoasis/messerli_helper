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
    assert loaded.web_base_url == "https://webapp.rebsamen.net"
    assert loaded.transfer_mode == "keyboard"
    assert loaded.background_sync_enabled is False
    assert loaded.background_sync_days == []
    assert "password" not in loaded.to_dict()


def test_background_sync_preferences_keep_only_unique_iso_days() -> None:
    loaded = AppPreferences.from_dict(
        {
            "background_sync_enabled": True,
            "background_sync_days": [
                "2026-09-14",
                "invalid",
                "2026-09-14",
                "2026-09-15",
            ],
        }
    )

    assert loaded.background_sync_enabled is True
    assert loaded.background_sync_days == ["2026-09-14", "2026-09-15"]
