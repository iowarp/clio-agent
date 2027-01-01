"""Hand the access key to a page a launcher opens, through a one-use code.

Every caller needs the server's key (:mod:`clio_agent.gact.auth`). ``clio web`` has it from the
server's owner-only record and must give it to a browser without the person typing anything. The
key itself is not put in the address: an address is an argument of the browser's process, which
others on the computer may list. A code is, in the part of the address no server is sent
(``/#sign-in=<code>``). It works once, for five minutes, and the app exchanges it at once.
"""

from __future__ import annotations

import hashlib
import secrets
import threading
import time
from typing import Any

from fastapi import FastAPI, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field

from clio_agent.gact.auth import SIGN_IN_PATH

#: Long enough for a browser to start cold.
CODE_LIFETIME_S = 300.0
_MOST_CODES = 64


class SignInCodes:
    """The codes handed out and not used yet, by their digest."""

    def __init__(self) -> None:
        self._until: dict[str, float] = {}
        self._lock = threading.Lock()

    def issue(self) -> str:
        """A new code; the oldest goes when too many wait."""
        code, now = secrets.token_urlsafe(32), time.monotonic()
        with self._lock:
            self._until = {key: until for key, until in self._until.items() if until > now}
            while len(self._until) >= _MOST_CODES:
                self._until.pop(next(iter(self._until)))
            self._until[_digest(code)] = now + CODE_LIFETIME_S
        return code

    def redeem(self, code: str) -> bool:
        """Whether ``code`` was good; it is not again."""
        with self._lock:
            until = self._until.pop(_digest(code), 0.0)
        return until > time.monotonic()


def _digest(code: str) -> str:
    return hashlib.sha256(code.encode()).hexdigest()


class SignInRequest(BaseModel):
    """The code from the address a launcher opened."""

    model_config = ConfigDict(extra="forbid")

    code: str = Field(min_length=1, max_length=200)


def register_sign_in_routes(app: FastAPI) -> None:
    """Register the two halves of opening the web app signed in."""

    codes = SignInCodes()

    @app.post("/v1/sign-in/codes", status_code=status.HTTP_201_CREATED)
    async def new_code() -> dict[str, Any]:
        """A one-use code for a page to be opened. The caller has the access key."""

        return {"code": codes.issue(), "expires_in_s": CODE_LIFETIME_S}

    @app.post(SIGN_IN_PATH)
    async def sign_in(body: SignInRequest) -> dict[str, Any]:
        """The access key for a good code: the only route that gives it, once per code."""

        if not codes.redeem(body.code):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail={
                    "error": "sign_in_code_used",
                    "message": "This link was used already or is too old. Run `clio web` again.",
                },
            )
        return {"bearer_token": getattr(app.state, "bearer_token", None)}


__all__ = ["CODE_LIFETIME_S", "SignInCodes", "register_sign_in_routes"]
