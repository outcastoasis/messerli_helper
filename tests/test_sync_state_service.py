import json

from app.services.sync_state_service import SyncLink, SyncStateService


def test_links_are_saved_atomically_and_loaded(tmp_path) -> None:
    service = SyncStateService(tmp_path)
    service.set_link(
        "local-1",
        SyncLink(123, 2, "2026-09-07", "LOCAL-HASH", "REMOTE-HASH"),
    )

    assert service.load_links()["local-1"].remote_id == 123
    payload = json.loads(service.links_file.read_text(encoding="utf-8"))
    assert payload["schema_version"] == 1
    assert not service.links_file.with_suffix(".json.tmp").exists()


def test_remove_links_for_remote_id_removes_only_matching_links(tmp_path) -> None:
    service = SyncStateService(tmp_path)
    first = SyncLink(101, 1, "2026-09-07", "A")
    second = SyncLink(102, 1, "2026-09-07", "B")
    service.set_link("local-1", first)
    service.set_link("local-2", second)

    service.remove_links_for_remote_id(101)

    assert service.load_links() == {"local-2": second}
