"""Render the host-owned guide for trusting a Solin installation."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from html import escape
from pathlib import Path
from string import Template

from .certificates import TLSIdentity, verification_code
from .security import RemoteScope


@dataclass(frozen=True, slots=True)
class RemoteTrustCertificate:
    der: bytes
    fingerprint: str

    @classmethod
    def from_identity(cls, identity: TLSIdentity) -> "RemoteTrustCertificate":
        return cls(identity.trust_certificate_der(), identity.trust_anchor_fingerprint_sha256)


class RemoteDeviceSetupPage:
    def __init__(self, assets: Path) -> None:
        self._template = Template((assets / "setup" / "index.html").read_text(encoding="utf-8"))
        shared_styles = assets / "shared" / "styles"
        self.stylesheet = b"\n".join(
            path.read_bytes()
            for path in (
                shared_styles / "tokens.css",
                shared_styles / "base.css",
                assets / "setup" / "style.css",
            )
        )

    def render(
        self,
        *,
        locale: str,
        messages: Mapping[str, str],
        applications: Sequence[tuple[RemoteScope, str]],
        certificate: RemoteTrustCertificate | None,
        certificate_url: str,
        user_agent: str,
        theme: str,
    ) -> str:
        app_links = [
            f'<a class="setup-link" href="{escape(url)}">'
            f"{escape(messages['open_app'].replace('{app}', messages[scope.value]))}</a>"
            for scope, url in applications
        ]
        fingerprint = certificate.fingerprint if certificate else ""
        platform = user_agent.lower()
        is_apple_mobile = any(device in platform for device in ("iphone", "ipad", "ipod"))
        return self._template.substitute(
            {key: escape(value) for key, value in messages.items()},
            locale=escape(locale),
            theme="light" if theme == "light" else "dark",
            trust_hidden="" if certificate else "hidden",
            unavailable_hidden="hidden" if certificate else "",
            certificate_url=escape(certificate_url) if certificate else "",
            fingerprint=escape(fingerprint),
            verification_code=escape(verification_code(fingerprint)),
            android_open="open" if "android" in platform else "",
            apple_open="open" if is_apple_mobile else "",
            applications_hidden="" if app_links else "hidden",
            no_applications_hidden="hidden" if app_links else "",
            application_links="\n".join(app_links),
        )
