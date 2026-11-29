"""Kurze PowerShell-Abfragen ohne sichtbares Konsolenfenster."""
from __future__ import annotations

import base64
import subprocess
import sys

CREATE_NO_WINDOW = 0x08000000


class PowerShellError(RuntimeError):
    """PowerShell liess sich nicht starten, brach ab oder antwortete nicht."""


def run_powershell(script: str, timeout: float = 30.0) -> str:
    """Führt ``script`` aus und liefert stdout (UTF-8)."""
    prelude = "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8;\n"
    encoded = base64.b64encode((prelude + script).encode("utf-16-le")).decode("ascii")
    flags = CREATE_NO_WINDOW if sys.platform == "win32" else 0
    try:
        completed = subprocess.run(
            [
                "powershell.exe",
                "-NoProfile",
                "-NonInteractive",
                "-ExecutionPolicy",
                "Bypass",
                "-EncodedCommand",
                encoded,
            ],
            capture_output=True,
            timeout=timeout,
            creationflags=flags,
        )
    except FileNotFoundError as exc:
        raise PowerShellError(
            "Windows PowerShell wurde nicht gefunden. Die Abfrage ist nur unter Windows möglich."
        ) from exc
    except subprocess.TimeoutExpired as exc:
        raise PowerShellError("timeout") from exc
    stdout = completed.stdout.decode("utf-8", errors="replace").strip()
    if completed.returncode != 0 and not stdout:
        stderr = completed.stderr.decode("utf-8", errors="replace").strip()
        raise PowerShellError(stderr.splitlines()[-1] if stderr else "PowerShell-Fehler")
    return stdout
