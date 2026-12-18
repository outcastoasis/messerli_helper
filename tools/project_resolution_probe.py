from __future__ import annotations

import json
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.integrations.messerli_web.client import MesserliWebConfig, MesserliWebGateway
from app.services.credential_service import CredentialService
from app.services.day_service import DayService
from app.services.sync_service import SyncService
from app.services.sync_state_service import SyncStateService
from app.storage.json_store import JsonStorage


def main(data_dir: Path, day: str) -> int:
    storage = JsonStorage(data_dir)
    preferences = storage.load_preferences()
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
            blocks = DayService(storage).load_day(day)
            inspection = SyncService(
                gateway, SyncStateService(data_dir)
            ).inspect(day, blocks)
            output = {
                "authenticated": status.authenticated,
                "certificate_verified": status.certificate_verified,
                "remote_count": len(inspection.remote_entries),
                "actions": [
                    {
                        "from": action.desired.start_time if action.desired else "",
                        "to": action.desired.end_time if action.desired else "",
                        "kind": action.kind,
                        "canonical_project": (
                            action.desired.project_number if action.desired else ""
                        ),
                        "project_recid_present": bool(
                            action.desired and action.desired.project_recid
                        ),
                        "reason": action.reason,
                    }
                    for action in inspection.sync_plan.actions
                ],
            }
    finally:
        password = ""

    print(json.dumps(output, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(Path(sys.argv[1]), sys.argv[2]))
