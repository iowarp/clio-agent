"""Which certificates CLIO's own web requests trust: one place for every client.

Networks that inspect HTTPS (many labs and companies) sign every site with their own
certificate authority, and name it for programs in the operating system's store or in
``SSL_CERT_FILE``, ``SSL_CERT_DIR``, ``REQUESTS_CA_BUNDLE`` or ``CURL_CA_BUNDLE``. The HTTP
libraries CLIO uses read those variables *in place of* the certificates they ship, so a file
with fewer authorities than the web needs breaks the sites it leaves out, and without a
variable they never look at the operating system's store. CLIO adds them up instead:

- the certificates shipped with CLIO (``certifi``);
- the operating system's store: read by ``truststore`` on macOS and Windows, and from the
  distribution's bundle file on Linux;
- what each of those variables names, a file or a folder.

Every connection is verified. A variable that names something CLIO cannot use is an error of
every HTTPS connection (:class:`CertificateSettingError`), said where the request is made and
by ``clio doctor``; plain HTTP to this computer keeps working.

``certifi`` and ``truststore`` load on first use: the script client imports this module.
"""

from __future__ import annotations

import os
import re
import ssl
import sys
import threading
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Any, NoReturn

if TYPE_CHECKING:
    import requests

    from clio_agent.runtime.status import IntegrationStatus

#: The variables that name certificates; each is read, none replaces another.
SETTINGS: tuple[str, ...] = (
    "SSL_CERT_FILE",
    "SSL_CERT_DIR",
    "REQUESTS_CA_BUNDLE",
    "CURL_CA_BUNDLE",
)

#: CA bundles a Linux distribution provides.
LINUX_CA_BUNDLES: tuple[str, ...] = (
    "/etc/ssl/certs/ca-certificates.crt",  # Debian, Ubuntu, Arch, Alpine
    "/etc/pki/tls/certs/ca-bundle.crt",  # Fedora, RHEL, CentOS
    "/etc/ssl/ca-bundle.pem",  # openSUSE
    "/etc/pki/tls/cacert.pem",  # OpenELEC
    "/etc/pki/ca-trust/extracted/pem/tls-ca-bundle.pem",  # RHEL 7+
    "/etc/ssl/cert.pem",  # Alpine, macOS
)

#: The names OpenSSL looks for in a certificate folder.
_HASHED = re.compile(r"[0-9a-fA-F]{8}\.\d+")


class CertificateReason(StrEnum):
    """Why a certificate setting cannot be used."""

    missing = "certificate_setting_missing"
    unreadable = "certificate_setting_unreadable"
    no_certificates = "certificate_setting_no_certificates"


_WHY = {
    CertificateReason.missing: "which does not exist",
    CertificateReason.unreadable: "which CLIO may not read",
    CertificateReason.no_certificates: "which holds no certificate CLIO can read (PEM)",
}


class CertificateSettingError(ssl.SSLError):
    """A variable names certificates CLIO cannot use, so no HTTPS connection is made."""

    reason: CertificateReason

    def __init__(self, reason: CertificateReason, setting: str, path: str) -> None:
        self.reason, self.setting, self.path = reason, setting, path
        super().__init__(
            ssl.SSL_ERROR_SSL,
            f"{setting} names {path}, {_WHY[reason]}. Correct or unset it and restart CLIO "
            f"({reason})",
        )


@dataclass(frozen=True)
class TrustedCertificates:
    """What CLIO's requests trust."""

    shipped: str
    #: The operating system's bundle file, "macOS" or "Windows", or "" when none was found.
    system: str
    #: Each variable that is set, with the file or folder it names.
    settings: tuple[tuple[str, str], ...]


class _RefusingContext(ssl.SSLContext):
    """A context that opens no connection and says which setting is wrong."""

    error: CertificateSettingError

    def _refuse(self) -> NoReturn:
        raise CertificateSettingError(self.error.reason, self.error.setting, self.error.path)

    def wrap_socket(self, *_args: Any, **_kwargs: Any) -> NoReturn:
        self._refuse()

    def wrap_bio(self, *_args: Any, **_kwargs: Any) -> NoReturn:
        self._refuse()


def _named(environ: Mapping[str, str]) -> tuple[tuple[str, str], ...]:
    """Each variable with a file or folder it names (``SSL_CERT_DIR`` may list several)."""
    return tuple(
        (setting, path)
        for setting in SETTINGS
        for path in (
            environ.get(setting, "").split(os.pathsep)
            if setting == "SSL_CERT_DIR"
            else [environ.get(setting, "")]
        )
        if path.strip()
    )


def _system_store() -> str:
    if sys.platform in ("darwin", "win32"):
        return "macOS" if sys.platform == "darwin" else "Windows"
    return next((path for path in LINUX_CA_BUNDLES if os.access(path, os.R_OK)), "")


def _load(context: ssl.SSLContext, setting: str, path: str) -> None:
    """Add what ``path`` holds to ``context``, or raise the typed reason it cannot be."""
    where = Path(path)
    try:
        if not where.is_dir():
            context.load_verify_locations(cafile=path)
            return
        files = sorted(file for file in where.iterdir() if file.is_file())
    except FileNotFoundError as exc:
        raise CertificateSettingError(CertificateReason.missing, setting, path) from exc
    except ssl.SSLError as exc:
        raise CertificateSettingError(CertificateReason.no_certificates, setting, path) from exc
    except OSError as exc:
        raise CertificateSettingError(CertificateReason.unreadable, setting, path) from exc
    # Each file is loaded, not the folder: the macOS and Windows stores take loaded
    # certificates only, and a folder nobody ran `openssl rehash` on still counts.
    loaded = 0
    for file in [file for file in files if _HASHED.fullmatch(file.name)] or files:
        try:
            context.load_verify_locations(cafile=str(file))
            loaded += 1
        except OSError:  # a key or a note beside the certificates (ssl.SSLError is an OSError)
            continue
    if not loaded:
        raise CertificateSettingError(CertificateReason.no_certificates, setting, path)


def _build(settings: tuple[tuple[str, str], ...]) -> ssl.SSLContext:
    import certifi  # noqa: PLC0415

    system = _system_store()
    if sys.platform in ("darwin", "win32"):
        import truststore  # noqa: PLC0415

        context: ssl.SSLContext = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    else:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        # An authority below a root counts when it is the one named, as for curl.
        context.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN
        if system:
            context.load_verify_locations(cafile=system)
    context.load_verify_locations(cafile=certifi.where())
    for setting, path in settings:
        _load(context, setting, path)
    return context


_shared: dict[tuple[tuple[str, str], ...], ssl.SSLContext] = {}
_shared_lock = threading.Lock()


def _own_context() -> ssl.SSLContext:
    """A new context nobody else holds."""
    settings = _named(os.environ)
    try:
        return _build(settings)
    except CertificateSettingError as exc:
        refusing = _RefusingContext(ssl.PROTOCOL_TLS_CLIENT)
        refusing.error = exc
        return refusing


def tls_context() -> ssl.SSLContext:
    """The TLS context for an HTTPS client of CLIO: ``httpx.Client(verify=tls_context())``.

    It verifies the server and its name against every certificate this module names. With a
    setting CLIO cannot use, the context raises :class:`CertificateSettingError` when a
    connection is opened, which each HTTP library reports as its connection error.
    """
    if sys.platform in ("darwin", "win32"):
        # truststore holds a lock of the context for a whole handshake: one shared by every
        # client would let one slow server stop the others, the event loop included.
        return _own_context()
    settings = _named(os.environ)
    with _shared_lock:
        context = _shared.get(settings)
        if context is None:
            context = _own_context()
            if not isinstance(context, _RefusingContext):  # the file may be put there later
                _shared[settings] = context
        return context


def requests_session() -> requests.Session:
    """A ``requests`` session that trusts the same certificates; close it after use."""
    import requests  # noqa: PLC0415
    from requests.adapters import HTTPAdapter  # noqa: PLC0415

    class _Adapter(HTTPAdapter):
        # urllib3 writes to the context it is given, so it gets its own.
        def init_poolmanager(self, *args: Any, **kwargs: Any) -> None:
            super().init_poolmanager(*args, **{"ssl_context": _own_context(), **kwargs})

        def proxy_manager_for(self, proxy: str, **kwargs: Any) -> Any:
            return super().proxy_manager_for(proxy, **{"ssl_context": _own_context(), **kwargs})

    session = requests.Session()
    session.mount("https://", _Adapter())
    return session


def trusted_certificates() -> TrustedCertificates:
    """What CLIO's requests trust now.

    Raises:
        CertificateSettingError: A variable names certificates CLIO cannot use.
    """
    import certifi  # noqa: PLC0415

    settings = _named(os.environ)
    _build(settings)
    return TrustedCertificates(certifi.where(), _system_store(), settings)


def probe_certificates() -> IntegrationStatus:
    """The ``certificates`` row of ``clio doctor``: what CLIO's requests trust."""
    from clio_agent.runtime.status import IntegrationState, IntegrationStatus  # noqa: PLC0415

    try:
        trusted = trusted_certificates()
    except CertificateSettingError as exc:
        return IntegrationStatus(
            name="certificates",
            state=IntegrationState.MISCONFIGURED,
            summary=f"CLIO opens no HTTPS connection: {exc.setting} names {exc.path}, "
            f"{_WHY[exc.reason]}.",
            config_source=f"env:{exc.setting}",
            next_action=f"Correct or unset {exc.setting} and restart CLIO.",
            details={"reason": str(exc.reason), "setting": exc.setting, "path": exc.path},
            required=False,
        )
    parts = ["the certificates shipped with CLIO"]
    if trusted.system:
        parts.append(f"the operating system's ({trusted.system})")
    parts += [f"{setting} ({path})" for setting, path in trusted.settings]
    return IntegrationStatus(
        name="certificates",
        state=IntegrationState.READY,
        summary=f"HTTPS connections trust {', '.join(parts)}.",
        config_source=", ".join(dict.fromkeys(f"env:{name}" for name, _ in trusted.settings))
        or "default",
        next_action="None.",
        details={
            "shipped": trusted.shipped,
            "system": trusted.system,
            "settings": [{"setting": name, "path": path} for name, path in trusted.settings],
        },
        required=False,
    )


__all__ = [
    "LINUX_CA_BUNDLES",
    "SETTINGS",
    "CertificateReason",
    "CertificateSettingError",
    "TrustedCertificates",
    "probe_certificates",
    "requests_session",
    "tls_context",
    "trusted_certificates",
]
