from __future__ import annotations

import json
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.integrations.messerli_web.client import MesserliWebConfig, MesserliWebGateway
from app.services.credential_service import CredentialService
from app.storage.json_store import JsonStorage


OPEN_STATUSES = {"", "STATUS_OFFEN", "OFFEN", "OPEN"}


def has_field(entry, *names: str) -> bool:
    keys = {str(key).casefold() for key in entry.raw}
    return any(name.casefold() in keys for name in names)


def main(data_dir: Path, day: str) -> int:
    preferences = JsonStorage(data_dir).load_preferences()
    password = CredentialService().get_password(preferences.web_username) or ""
    if not password:
        raise RuntimeError("Kein Passwort im Windows Credential Manager.")
    config = MesserliWebConfig(
        preferences.web_base_url,
        preferences.certificate_mode,
        preferences.certificate_fingerprint,
    )
    try:
        with MesserliWebGateway(config) as gateway:
            status = gateway.login(preferences.web_username, password)
            gateway.set_time = lambda payload: (_ for _ in ()).throw(
                AssertionError("SetZeit ist in dieser Diagnose verboten.")
            )
            gateway.delete_time = lambda remote_id, selected_day: (
                _ for _ in ()
            ).throw(AssertionError("DeleteZeit ist in dieser Diagnose verboten."))
            entries = gateway.get_day(day)
            details = [
                gateway.get_time_entry(entry.remote_id) for entry in entries
            ]
            selectable = [
                entry
                for entry in details
                if not entry.locked
                and not entry.read_only_message.strip()
                and entry.status.strip().upper() in OPEN_STATUSES
            ]
            output = {
                "authenticated": status.authenticated,
                "certificate_verified": status.certificate_verified,
                "day": day,
                "day_entry_count": len(entries),
                "detail_entry_count": len(details),
                "all_recids_match": all(
                    source.remote_id == detail.remote_id
                    for source, detail in zip(entries, details, strict=True)
                ),
                "all_dates_match": all(detail.date == day for detail in details),
                "detail_dates": sorted({detail.date for detail in details}),
                "raw_detail_dates": sorted(
                    {
                        str(detail.raw.get("Datum", ""))
                        for detail in details
                    }
                ),
                "revision_fields_present": sum(
                    has_field(detail, "RevisionCount", "Revision")
                    for detail in details
                ),
                "selectable_count": len(selectable),
                "protected_count": len(details) - len(selectable),
                "write_calls": 0,
            }
    finally:
        password = ""
    print(json.dumps(output, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(Path(sys.argv[1]), sys.argv[2]))
