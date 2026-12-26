"""The meeting server's API, as Solin uses it (Qt-free, blocking: call it off the UI thread).

The server (the hub; the solin-hub repository) creates meeting codes. Solin asks for one
with the sha256 of a fresh secret, and keeps the secret: it proves ownership of the code
from then on (start time and active/retired state, the meeting's tunnel, TURN
credentials). Host requests also require an app key.
"""

from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass

from solin.core.hub.http import TIMEOUT_S, HubError, HubTransport
from solin.core.hub.settings import HubServer

MAX_SYNC = 300  # the server's limit per request


@dataclass(frozen=True, slots=True)
class TurnCredentials:
    urls: tuple[str, ...]
    username: str
    credential: str


@dataclass(frozen=True, slots=True)
class CodeState:
    code: str
    secret: str
    starts_at: str  # ISO, or "" (no countdown)
    active: bool  # False: the link says "no longer valid"
    title: str = ""  # the congregation's name, shown while visitors wait
    kind: str = ""  # midweek / weekend / extra / unscheduled, or "" (the permanent link, no meeting)


def new_secret() -> str:
    return secrets.token_urlsafe(32)


def owner_of(secret: str) -> str:
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


class HubClient:
    def __init__(self, server: HubServer, *, timeout: float = TIMEOUT_S) -> None:
        self._transport = HubTransport(server, timeout=timeout)

    def create_code(self, secret: str, starts_at: str = "", *, title: str = "", kind: str = "") -> str:
        """A new code, owned by ``secret``."""

        data = self._transport.post(
            "/api/codes",
            {"owner": owner_of(secret), "startsAt": starts_at, "title": title, "kind": kind},
        )
        code = str(data.get("code") or "") if isinstance(data, dict) else ""
        if not code:
            raise HubError(f"{self._transport.server.domain} gave no code")
        return code

    def sync_codes(self, codes: list[CodeState]) -> set[str]:
        """Tell the server each code's start time and state; returns the codes it does not know as ours."""

        rejected: set[str] = set()
        for start in range(0, len(codes), MAX_SYNC):
            batch = codes[start : start + MAX_SYNC]
            data = self._transport.post(
                "/api/codes/sync",
                {
                    "codes": [
                        {
                            "code": c.code,
                            "secret": c.secret,
                            "startsAt": c.starts_at,
                            "active": c.active,
                            "title": c.title,
                            "kind": c.kind,
                        }
                        for c in batch
                    ]
                },
            )
            rejected |= (
                {str(code) for code in (data.get("rejected") or [])} if isinstance(data, dict) else set()
            )
        return rejected

    def turn_credentials(self, code: str, secret: str) -> TurnCredentials | None:
        """TURN credentials for this meeting, or None when the server has no TURN relay."""

        try:
            data = self._transport.post("/api/turn", {"code": code, "secret": secret})
        except HubError as error:
            if error.status == 404:
                return None
            raise
        try:
            return TurnCredentials(
                urls=tuple(str(u) for u in data["urls"]),
                username=str(data["username"]),
                credential=str(data["credential"]),
            )
        except (KeyError, TypeError) as error:
            raise HubError(f"{self._transport.server.domain} gave no TURN credentials") from error
