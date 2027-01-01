"""Which certificates CLIO's own web requests trust, and the doctor's row about them.

What makes the TLS context is :mod:`clio_tls`, which the ``clio-coder`` wheel carries as well.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from clio_tls import (
    LINUX_CA_BUNDLES,
    SETTINGS,
    CertificateReason,
    CertificateSettingError,
    TrustedCertificates,
    requests_session,
    tls_context,
    trusted_certificates,
)

if TYPE_CHECKING:
    from clio_agent.runtime.status import IntegrationStatus


def probe_certificates() -> IntegrationStatus:
    """The ``certificates`` row of ``clio doctor``: what CLIO's requests trust."""
    from clio_agent.runtime.status import IntegrationState, IntegrationStatus  # noqa: PLC0415

    try:
        trusted = trusted_certificates()
    except CertificateSettingError as exc:
        return IntegrationStatus(
            name="certificates",
            state=IntegrationState.MISCONFIGURED,
            summary=f"CLIO opens no HTTPS connection: {exc.setting} names {exc.path}, {exc.why}.",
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
