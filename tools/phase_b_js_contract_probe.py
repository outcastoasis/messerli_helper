from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from urllib.parse import urljoin, urlsplit

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.integrations.messerli_web.client import (  # noqa: E402
    MesserliWebConfig,
    MesserliWebGateway,
)
from app.services.credential_service import CredentialService  # noqa: E402
from app.storage.json_store import JsonStorage  # noqa: E402


TERMS = (
    "DeleteZeit",
    "SearchAuftrag",
    "GetAuftraegeByDatum",
    "GetDetailsByAuftrag",
    "ZeitpunkteingabeFormat",
    "ZeitdauereingabeFormat",
    "DiffZeitEingabeFormat",
)


def excerpts(text: str) -> list[str]:
    result: list[str] = []
    for term in TERMS:
        for match in re.finditer(re.escape(term), text, re.IGNORECASE):
            start = max(0, match.start() - 240)
            end = min(len(text), match.end() + 360)
            snippet = " ".join(text[start:end].split())
            result.append(snippet)
            if len(result) >= 30:
                return result
    return result


def main(data_dir: Path) -> int:
    preferences = JsonStorage(data_dir).load_preferences()
    password = CredentialService().get_password(preferences.web_username) or ""
    if not password:
        raise RuntimeError("Kein Passwort im Windows Credential Manager.")
    config = MesserliWebConfig(
        preferences.web_base_url,
        preferences.certificate_mode,
        preferences.certificate_fingerprint,
    )
    output: list[dict[str, object]] = []
    try:
        with MesserliWebGateway(config) as gateway:
            gateway.login(preferences.web_username, password)
            page = gateway.request("GET", "/Zeit", follow_redirects=True)
            page.raise_for_status()
            candidates = [(page.url, page.text)]
            for source in re.findall(
                r"<script[^>]+src=[\"']([^\"']+)[\"']", page.text, re.IGNORECASE
            ):
                url = urljoin(page.url, source)
                if urlsplit(url).netloc.casefold() != urlsplit(page.url).netloc.casefold():
                    continue
                response = gateway.request("GET", url, follow_redirects=True)
                if response.ok:
                    candidates.append((response.url, response.text))
            for url, text in candidates:
                found = excerpts(text)
                if found:
                    output.append({"resource": urlsplit(url).path, "excerpts": found})
    finally:
        password = ""
    print(json.dumps(output, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(Path(sys.argv[1])))
