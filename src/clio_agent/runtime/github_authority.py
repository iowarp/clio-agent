"""The certificate authority with which CLIO answers the agent's Git in GitHub's place.

Git speaks to GitHub over TLS, so CLIO adds the sign-in to a request of the agent's Git only
where it ends that connection itself (:mod:`.github_forward`). It does so with a certificate
of an authority of its own. Nothing trusts that authority but the Git of a child CLIO starts,
and that Git for GitHub's addresses alone (``http.https://github.com/.sslCAInfo``).

The authority is made when this process first needs it and is kept in it alone: every child that
trusts it was told so by this process. The certificate for a host is made the same way.
"""

from __future__ import annotations

import datetime
import os
import ssl
import sys
import tempfile
import threading
from pathlib import Path
from typing import TYPE_CHECKING

from clio_agent.runtime.clear_secrets import (
    github_authority_folder,
    private_file,
    private_folder,
)

if TYPE_CHECKING:
    from cryptography import x509
    from cryptography.hazmat.primitives.asymmetric.ec import EllipticCurvePrivateKey

_AUTHORITY_DAYS = 3650
_HOST_DAYS = 90
_RENEW_DAYS = 30
_LOCK = threading.Lock()
_AUTHORITY: tuple[EllipticCurvePrivateKey, x509.Certificate] | None = None
_CONTEXTS: dict[str, tuple[datetime.datetime, ssl.SSLContext]] = {}


def _now() -> datetime.datetime:
    return datetime.datetime.now(datetime.UTC)


def _named(common: str) -> x509.Name:
    from cryptography import x509  # noqa: PLC0415 - only where Git reaches GitHub
    from cryptography.x509.oid import NameOID  # noqa: PLC0415

    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, common)])


def _certificate(
    subject: str,
    key: EllipticCurvePrivateKey,
    issuer: tuple[EllipticCurvePrivateKey, x509.Certificate] | None,
) -> x509.Certificate:
    """An authority without ``issuer``, else the certificate it gives the host ``subject``."""

    from cryptography import x509  # noqa: PLC0415
    from cryptography.hazmat.primitives import hashes  # noqa: PLC0415
    from cryptography.x509.oid import ExtendedKeyUsageOID  # noqa: PLC0415

    signer = issuer[0] if issuer else key
    days = _HOST_DAYS if issuer else _AUTHORITY_DAYS
    usage = dict.fromkeys(
        (
            *("content_commitment", "key_encipherment", "data_encipherment", "key_agreement"),
            *("encipher_only", "decipher_only"),
        ),
        False,
    )
    builder = (
        x509.CertificateBuilder()
        .subject_name(_named(subject))
        .issuer_name(issuer[1].subject if issuer else _named(subject))
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(_now() - datetime.timedelta(days=1))
        .not_valid_after(_now() + datetime.timedelta(days=days))
        .add_extension(
            x509.BasicConstraints(ca=issuer is None, path_length=None if issuer else 0), True
        )
        .add_extension(
            x509.KeyUsage(
                digital_signature=issuer is not None,
                key_cert_sign=issuer is None,
                crl_sign=issuer is None,
                **usage,
            ),
            True,
        )
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), False)
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(signer.public_key()), False
        )
    )
    if issuer:
        builder = builder.add_extension(
            x509.SubjectAlternativeName([x509.DNSName(subject)]), False
        ).add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), False)
    return builder.sign(signer, hashes.SHA256())


def _pem(key: EllipticCurvePrivateKey, certificate: x509.Certificate) -> bytes:
    from cryptography.hazmat.primitives import serialization  # noqa: PLC0415

    return key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ) + certificate.public_bytes(serialization.Encoding.PEM)


def _new_key() -> EllipticCurvePrivateKey:
    from cryptography.hazmat.primitives.asymmetric import ec  # noqa: PLC0415

    return ec.generate_private_key(ec.SECP256R1())


def _written(folder: Path, text: bytes) -> Path:
    """``text`` in a new file of ``folder`` that this user alone reads."""

    descriptor, name = tempfile.mkstemp(prefix=".new-", dir=folder)
    path = Path(name)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(text)
        private_file(path)
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    return path


def _authority() -> tuple[EllipticCurvePrivateKey, x509.Certificate]:
    """This process's authority, made when there is none (the caller holds the lock)."""

    global _AUTHORITY  # noqa: PLW0603 - one for the process
    if _AUTHORITY is None:
        key = _new_key()
        _AUTHORITY = (key, _certificate("CLIO on this computer", key, None))
    return _AUTHORITY


def certificate_text() -> str:
    """The authority's public certificate (PEM), which the agent's Git trusts for GitHub."""

    from cryptography.hazmat.primitives import serialization  # noqa: PLC0415

    with _LOCK:
        certificate = _authority()[1]
    return certificate.public_bytes(serialization.Encoding.PEM).decode("ascii")


def _load(context: ssl.SSLContext, text: bytes) -> None:
    if sys.platform.startswith("linux"):
        held = os.memfd_create("clio-certificate")
        with os.fdopen(held, "wb") as memory:
            memory.write(text)
            memory.flush()
            context.load_cert_chain(f"/proc/self/fd/{held}")
        return
    path = _written(private_folder(github_authority_folder()), text)
    try:
        context.load_cert_chain(path)
    finally:
        path.unlink(missing_ok=True)


def server_context(host: str) -> ssl.SSLContext:
    """The TLS context that answers for ``host``."""

    with _LOCK:
        authority = _authority()
        until, context = _CONTEXTS.get(host, (_now(), None))
        if context is not None and until > _now():
            return context
        key = _new_key()
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        # The library reads a key from a file alone; this one is gone when it has.
        _load(context, _pem(key, _certificate(host, key, authority)))
        until = _now() + datetime.timedelta(days=_HOST_DAYS - _RENEW_DAYS)
        _CONTEXTS[host] = (until, context)
        return context


__all__ = ["certificate_text", "server_context"]
