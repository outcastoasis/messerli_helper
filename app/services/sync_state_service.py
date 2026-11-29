from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True, slots=True)
class SyncLink:
    remote_id: int
    remote_revision: int
    date: str
    last_payload_hash: str
    last_remote_payload_hash: str = ""

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "SyncLink":
        return cls(
            remote_id=int(payload["remote_id"]),
            remote_revision=int(payload.get("remote_revision", 0)),
            date=str(payload["date"]),
            last_payload_hash=str(payload.get("last_payload_hash", "")),
            last_remote_payload_hash=str(payload.get("last_remote_payload_hash", "")),
        )


class SyncStateService:
    SCHEMA_VERSION = 1

    def __init__(self, data_dir: Path) -> None:
        self.sync_dir = Path(data_dir) / "sync"
        self.links_file = self.sync_dir / "links.json"

    def load_links(self) -> dict[str, SyncLink]:
        if not self.links_file.exists():
            return {}
        try:
            with self.links_file.open("r", encoding="utf-8") as handle:
                payload = json.load(handle)
        except (OSError, json.JSONDecodeError) as exc:
            raise RuntimeError("Synchronisationszuordnung ist beschädigt.") from exc
        entries = payload.get("entries", {})
        if not isinstance(entries, dict):
            raise RuntimeError("Synchronisationszuordnung enthält keine Einträge.")
        links: dict[str, SyncLink] = {}
        for local_id, raw in entries.items():
            if not isinstance(raw, dict):
                continue
            try:
                links[str(local_id)] = SyncLink.from_dict(raw)
            except (KeyError, TypeError, ValueError):
                continue
        return links

    def save_links(self, links: dict[str, SyncLink]) -> None:
        self.sync_dir.mkdir(parents=True, exist_ok=True)
        payload = {
            "schema_version": self.SCHEMA_VERSION,
            "entries": {
                local_id: asdict(link)
                for local_id, link in sorted(links.items())
            },
        }
        temporary = self.links_file.with_suffix(".json.tmp")
        with temporary.open("w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2, ensure_ascii=False)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, self.links_file)

    def set_link(self, local_id: str, link: SyncLink) -> None:
        links = self.load_links()
        links[local_id] = link
        self.save_links(links)

    def remove_link(self, local_id: str) -> None:
        links = self.load_links()
        if local_id in links:
            del links[local_id]
            self.save_links(links)

    def remove_links_for_remote_id(self, remote_id: int) -> None:
        links = self.load_links()
        retained = {
            local_id: link
            for local_id, link in links.items()
            if link.remote_id != remote_id
        }
        if len(retained) != len(links):
            self.save_links(retained)
