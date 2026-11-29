"""Erste Ein- und letzte Ausschaltzeit des PCs aus dem Windows-Ereignisprotokoll.

Die Zeiten sind nur Orientierungshilfen in der Zeitleiste. Gelesen werden
System- und Sitzungsereignisse, die ohne Administratorrechte lesbar sind.
Vergangene Tage werden zwischengespeichert, weil Windows alte Ereignisse
irgendwann überschreibt.
"""
from __future__ import annotations

import json
import logging
from dataclasses import asdict, dataclass
from datetime import date
from pathlib import Path
from typing import Callable

from app.utils.powershell import PowerShellError, run_powershell

logger = logging.getLogger(__name__)

# (Quelle, Ereignis-ID) -> "on" (PC wird benutzt) / "off" (PC geht aus/schläft)
# "An" zählt nur, was der Nutzer auslöst (Aufwachen, Anmeldung). Reine
# Systemstarts, z.B. nächtliche Update-Neustarts ohne Anmeldung, zählen nicht.
EVENT_KINDS: dict[tuple[str, int], str] = {
    ("Microsoft-Windows-Winlogon", 7001): "on",  # Anmeldung (Systemprotokoll)
    ("Microsoft-Windows-Winlogon", 7002): "off",  # Abmeldung (Systemprotokoll)
    ("Microsoft-Windows-Power-Troubleshooter", 1): "on",  # Aufwachen
    ("Microsoft-Windows-TerminalServices-LocalSessionManager", 21): "on",  # Anmeldung
    ("Microsoft-Windows-TerminalServices-LocalSessionManager", 25): "on",  # Wiederverbunden
    ("Microsoft-Windows-Kernel-Power", 42): "off",  # Energiesparmodus
    ("Microsoft-Windows-Kernel-General", 13): "off",  # Herunterfahren
    ("EventLog", 6006): "off",  # Ereignisprotokoll beendet
    ("Microsoft-Windows-Kernel-Power", 506): "off",  # Modern Standby begonnen
    ("Microsoft-Windows-TerminalServices-LocalSessionManager", 23): "off",  # Abmeldung
    ("Microsoft-Windows-TerminalServices-LocalSessionManager", 24): "off",  # Getrennt
}

_SCRIPT = r"""
$ErrorActionPreference = 'SilentlyContinue'
$day = [datetime]::ParseExact('__DAY__', 'yyyy-MM-dd', $null)
$next = $day.AddDays(1)
$events = @()
$events += Get-WinEvent -FilterHashtable @{LogName='System'; StartTime=$day; EndTime=$next; Id=1,13,42,506,6006,7001,7002}
$events += Get-WinEvent -FilterHashtable @{LogName='Microsoft-Windows-TerminalServices-LocalSessionManager/Operational'; StartTime=$day; EndTime=$next; Id=21,23,24,25}
$out = @($events | Where-Object { $_ } | ForEach-Object {
    [pscustomobject]@{ t = $_.TimeCreated.ToString('HH:mm'); p = [string]$_.ProviderName; i = [int]$_.Id }
})
ConvertTo-Json -InputObject $out -Compress
"""


@dataclass(frozen=True, slots=True)
class PcActivity:
    day: str
    first_on: str | None = None
    last_off: str | None = None
    still_running: bool = False

    @property
    def has_data(self) -> bool:
        return bool(self.first_on or self.last_off)

    def summary(self) -> str:
        if not self.has_data:
            return ""
        start = self.first_on or "?"
        if self.last_off:
            return f"PC: {start} – {self.last_off}"
        return f"PC: ab {start}" + (" (läuft)" if self.still_running else "")


def compute_pc_activity(
    day: str, events: list[tuple[str, str]], *, is_today: bool
) -> PcActivity:
    """``events``: Liste aus (HH:MM, "on"/"off")."""
    on_times = sorted(time for time, kind in events if kind == "on")
    off_times = sorted(time for time, kind in events if kind == "off")
    first_on = on_times[0] if on_times else None
    last_off = off_times[-1] if off_times else None
    if last_off and on_times and on_times[-1] > last_off:
        # Nach dem letzten "Aus" wurde der PC wieder benutzt.
        last_off = None
    if last_off and first_on and last_off < first_on:
        last_off = None
    return PcActivity(day, first_on, last_off, is_today and last_off is None and bool(first_on))


class PcActivityService:
    CACHE_FILE = "pc_activity.json"

    def __init__(
        self,
        data_dir: Path,
        runner: Callable[[str, float], str] = run_powershell,
        today: Callable[[], date] = date.today,
    ) -> None:
        self.cache_path = Path(data_dir) / self.CACHE_FILE
        self.runner = runner
        self.today = today

    def _load_cache(self) -> dict[str, dict]:
        try:
            data = json.loads(self.cache_path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _store(self, activity: PcActivity) -> None:
        cache = self._load_cache()
        cache[activity.day] = asdict(activity)
        try:
            self.cache_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.cache_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(cache, indent=2, sort_keys=True), encoding="utf-8")
            tmp.replace(self.cache_path)
        except OSError as exc:
            logger.warning("PC activity cache not written: %s", exc)

    def load(self, day: str) -> PcActivity:
        today = self.today()
        requested = date.fromisoformat(day)
        if requested > today:
            return PcActivity(day)
        cached = self._load_cache().get(day)
        if requested < today and isinstance(cached, dict):
            return PcActivity(
                day,
                cached.get("first_on"),
                cached.get("last_off"),
                bool(cached.get("still_running", False)),
            )
        try:
            raw = self.runner(_SCRIPT.replace("__DAY__", day), 20.0)
            payload = json.loads(raw) if raw else []
        except (PowerShellError, ValueError) as exc:
            logger.warning("PC activity for %s not readable: %s", day, exc)
            return PcActivity(day)
        if isinstance(payload, dict):
            payload = [payload]
        events = [
            (str(item.get("t", "")), EVENT_KINDS[(str(item.get("p")), int(item.get("i", 0)))])
            for item in payload
            if isinstance(item, dict)
            and (str(item.get("p")), int(item.get("i", 0) or 0)) in EVENT_KINDS
        ]
        activity = compute_pc_activity(day, events, is_today=requested == today)
        if requested < today and activity.has_data:
            self._store(activity)
        return activity
