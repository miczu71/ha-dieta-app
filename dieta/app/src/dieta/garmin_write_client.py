"""Cienki adapter nad ``garminconnect`` do zapisu ważeń w Garmin Connect (nieoficjalne API).

Wyjątki biblioteki mogą nieść e-mail, ciało odpowiedzi albo dane sesji, więc nie przechodzą dalej: komunikat
naszego wyjątku to tylko typ i status HTTP, bez łańcucha przyczyn. Logger biblioteki jest wyciszony.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol

from garminconnect import Garmin, GarminConnectAuthenticationError, GarminConnectTooManyRequestsError

logging.getLogger("garminconnect").setLevel(logging.CRITICAL + 1)

_AUTH_STATUSES = (401, 403)
_RATE_STATUSES = (427, 429)  # 427: niestandardowa blokada logowania Garmina


class GarminWriteError(Exception):
    """Błąd zapisu do Garmina; komunikat bez treści z biblioteki."""


class AuthFailed(GarminWriteError):
    """Odrzucone dane logowania, kod MFA albo tokeny."""


class RateLimited(GarminWriteError):
    """Garmin ogranicza liczbę zapytań (429/427)."""


class WriteError(GarminWriteError):
    """Każdy inny błąd: sieć, serwer, odrzucony plik."""


class Rejected(WriteError):
    """Garmin przyjął połączenie, ale odrzucił ten konkretny pomiar."""


@dataclass(frozen=True)
class MfaChallenge:
    """Logowanie czekające na kod MFA; ``state`` zawiera ciasteczka sesji (traktować jak hasło)."""

    api: Any = field(repr=False)
    state: Any = field(repr=False)


class Uploader(Protocol):
    def upload(self, when: str, fields: Mapping[str, float | None]) -> None: ...

    def tokens(self) -> str: ...


class WriteClient(Protocol):
    def login(self, email: str, password: str) -> str | MfaChallenge: ...

    def resume(self, challenge: MfaChallenge, code: str) -> str: ...

    def open(self, tokens_json: str) -> Uploader: ...


def _map(exc: Exception) -> GarminWriteError:
    status = getattr(getattr(exc, "response", None), "status_code", None)
    text = type(exc).__name__ + (f" (http {status})" if isinstance(status, int) else "")
    if isinstance(exc, GarminConnectTooManyRequestsError) or status in _RATE_STATUSES:
        return RateLimited(text)
    if isinstance(exc, GarminConnectAuthenticationError) or status in _AUTH_STATUSES:
        return AuthFailed(text)
    return WriteError(text)


def _call[T](operation: Callable[[], T]) -> T:
    try:
        return operation()
    except Exception as exc:  # noqa: BLE001 — także surowe wyjątki ``requests``
        raise _map(exc) from None


class _Session:
    def __init__(self, api: Any) -> None:
        self._api = api

    def upload(self, when: str, fields: Mapping[str, float | None]) -> None:
        reply = _call(lambda: self._api.add_body_composition(when, **fields))
        detail = reply.get("detailedImportResult") if isinstance(reply, dict) else None
        if isinstance(detail, dict) and detail.get("failures"):
            raise Rejected("odrzucony plik (detailedImportResult.failures)")

    def tokens(self) -> str:
        return _call(lambda: str(self._api.client.dumps()))


class GarminWriteClient:
    def __init__(self, factory: Callable[..., Any] = Garmin) -> None:
        self._factory = factory

    def login(self, email: str, password: str) -> str | MfaChallenge:
        def run() -> str | MfaChallenge:
            api = self._factory(email, password, return_on_mfa=True)
            status, state = api.login()
            api.password = None  # instancja może czekać na kod MFA: bez hasła w pamięci
            if status == "needs_mfa":
                return MfaChallenge(api, state)
            return str(api.client.dumps())

        return _call(run)

    def resume(self, challenge: MfaChallenge, code: str) -> str:
        def run() -> str:
            challenge.api.resume_login(challenge.state, code)
            return str(challenge.api.client.dumps())

        return _call(run)

    def open(self, tokens_json: str) -> Uploader:
        def run() -> _Session:
            # Celowo nie ``api.login(tokens)``: błąd sieci przy odświeżaniu wygląda tam jak złe hasło
            # i robi dodatkowe zapytania o profil.
            api = self._factory()
            api.client.loads(tokens_json)
            return _Session(api)

        return _call(run)
