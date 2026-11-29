from __future__ import annotations

import re
import ssl
from dataclasses import dataclass
from urllib.parse import urljoin, urlsplit, urlunsplit

import certifi
import requests
from requests.adapters import HTTPAdapter
from urllib3 import PoolManager

from app.constants import (
    CERTIFICATE_MODE_AUTOMATIC,
    CERTIFICATE_MODE_PINNED,
    CERTIFICATE_MODE_STRICT,
)
from app.integrations.messerli_web.errors import (
    CertificateError,
    ConfigurationError,
    OriginPolicyError,
)


def normalize_fingerprint(value: str) -> str:
    normalized = re.sub(r"[^0-9A-Fa-f]", "", value)
    if len(normalized) != 64 or not re.fullmatch(r"[0-9A-Fa-f]{64}", normalized):
        raise ConfigurationError("Der SHA-256-Zertifikatsfingerabdruck ist ungültig.")
    return normalized.upper()


@dataclass(frozen=True, slots=True)
class OriginPolicy:
    base_url: str

    def __post_init__(self) -> None:
        parsed = urlsplit(self.base_url)
        if parsed.scheme.lower() != "https" or not parsed.hostname:
            raise ConfigurationError("Die Messerli-Webadresse muss eine HTTPS-Origin sein.")
        if parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ConfigurationError("Die Messerli-Webadresse enthält unzulässige Bestandteile.")
        if parsed.path not in {"", "/"}:
            raise ConfigurationError("Die Messerli-Webadresse darf keinen Pfad enthalten.")

    @property
    def origin(self) -> tuple[str, str, int]:
        parsed = urlsplit(self.base_url)
        return ("https", parsed.hostname.lower(), parsed.port or 443)

    @property
    def normalized_base_url(self) -> str:
        scheme, host, port = self.origin
        netloc = host if port == 443 else f"{host}:{port}"
        return urlunsplit((scheme, netloc, "", "", ""))

    def url(self, path: str) -> str:
        candidate = urljoin(self.normalized_base_url + "/", path.lstrip("/"))
        self.validate_url(candidate)
        return candidate

    def validate_url(self, url: str) -> None:
        parsed = urlsplit(url)
        candidate = (
            parsed.scheme.lower(),
            (parsed.hostname or "").lower(),
            parsed.port or (443 if parsed.scheme.lower() == "https" else 80),
        )
        if candidate != self.origin:
            raise OriginPolicyError("Weiterleitung zu einer anderen HTTPS-Origin blockiert.")

    def validate_redirect(self, source_url: str, location: str) -> str:
        target = urljoin(source_url, location)
        self.validate_url(target)
        return target


class PinnedCertificateAdapter(HTTPAdapter):
    """TLS adapter that accepts only one exact SHA-256 certificate fingerprint."""

    def __init__(self, fingerprint: str, **kwargs) -> None:
        self.fingerprint = normalize_fingerprint(fingerprint)
        super().__init__(**kwargs)

    def init_poolmanager(self, connections, maxsize, block=False, **pool_kwargs):
        context = ssl.create_default_context()
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        pool_kwargs.update(
            ssl_context=context,
            assert_fingerprint=self.fingerprint,
            cert_reqs=ssl.CERT_NONE,
        )
        self.poolmanager = PoolManager(
            num_pools=connections,
            maxsize=maxsize,
            block=block,
            **pool_kwargs,
        )

    def cert_verify(self, conn, url, verify, cert) -> None:
        # urllib3 performs assert_fingerprint on this very connection. CA validation
        # is intentionally replaced, never merely disabled without that binding.
        conn.cert_reqs = ssl.CERT_NONE
        conn.ca_certs = None
        conn.ca_cert_dir = None
        conn.cert_file = None
        conn.key_file = None


def build_session(mode: str, fingerprint: str = "") -> requests.Session:
    if mode not in {
        CERTIFICATE_MODE_STRICT,
        CERTIFICATE_MODE_PINNED,
        CERTIFICATE_MODE_AUTOMATIC,
    }:
        raise ConfigurationError(f"Unbekannter Zertifikatsmodus: {mode}")
    session = requests.Session()
    session.trust_env = False
    session.headers.update(
        {
            "Accept": "application/json, text/plain, */*",
            "User-Agent": "MesserliHelper/1",
        }
    )
    if mode == CERTIFICATE_MODE_PINNED:
        session.mount("https://", PinnedCertificateAdapter(fingerprint))
    else:
        session.verify = certifi.where()
    return session


def certificate_error(exc: BaseException) -> CertificateError:
    return CertificateError(f"TLS-Zertifikatsprüfung fehlgeschlagen: {exc}")

