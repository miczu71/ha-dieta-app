"""Cienki adapter nad ``garminconnect`` do zapisu ważeń w Garmin Connect (nieoficjalne API).

Wyjątki biblioteki mogą nieść e-mail, ciało odpowiedzi albo dane sesji, więc nie przechodzą dalej: komunikat
naszego wyjątku to tylko typ i status HTTP, bez łańcucha przyczyn. Logger biblioteki jest wyciszony.
"""

from __future__ import annotations

import logging
import struct
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol

from garminconnect import Garmin, GarminConnectAuthenticationError, GarminConnectTooManyRequestsError

logging.getLogger("garminconnect").setLevel(logging.CRITICAL + 1)

_AUTH_STATUSES = (401, 403)
_RATE_STATUSES = (427, 429)  # 427: niestandardowa blokada logowania Garmina
_FILE_STATUSES = (400, 409, 412, 413, 422)  # przy wysyłce: odrzucony ten konkretny plik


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


def _map_upload(exc: Exception) -> GarminWriteError:
    """Jak ``_map``, ale błąd dotyczący samego pomiaru (status albo kodowanie FIT) to ``Rejected``."""
    status = getattr(getattr(exc, "response", None), "status_code", None)
    mapped = _map(exc)
    if status in _FILE_STATUSES or isinstance(exc, (struct.error, OverflowError)):
        return Rejected(str(mapped))
    return mapped


def _call[T](operation: Callable[[], T], mapper: Callable[[Exception], GarminWriteError] = _map) -> T:
    try:
        return operation()
    except GarminWriteError:
        raise
    except Exception as exc:  # noqa: BLE001 — także surowe wyjątki ``requests``
        raise mapper(exc) from None


def _dump_tokens(api: Any) -> str:
    """Tokeny po logowaniu; bez tokenu DI (zapasowe logowanie samym ciasteczkiem) nie da się wysyłać."""
    if not api.client.di_token:
        raise WriteError("logowanie bez tokenu DI")
    return str(api.client.dumps())


def _refresh_expiring(api: Any) -> None:
    """Odświeża wygasający token jawnie (prywatne API przypiętej wersji 0.3.21).

    Biblioteka połyka błąd odświeżania i idzie dalej ze starym tokenem, więc 429 albo brak sieci wyglądałyby
    jak odrzucone logowanie. Tylko 400/401 z odświeżania oznacza, że trzeba zalogować się od nowa.
    """
    if not api.client._token_expires_soon():
        return
    try:
        api.client._refresh_di_token()
    except GarminConnectAuthenticationError as exc:
        status = str(exc).rsplit(" ", 1)[-1]  # "DI token refresh failed: <status>"
        if status in ("400", "401") or not status.isdigit():
            raise AuthFailed(f"odświeżenie tokenu ({type(exc).__name__})") from None
        kind = RateLimited if int(status) in _RATE_STATUSES else WriteError
        raise kind(f"odświeżenie tokenu (http {status})") from None
    except Exception as exc:  # noqa: BLE001
        raise _map(exc) from None


class _Session:
    def __init__(self, api: Any) -> None:
        self._api = api

    def upload(self, when: str, fields: Mapping[str, float | None]) -> None:
        _refresh_expiring(self._api)
        reply = _call(lambda: self._api.add_body_composition(when, **fields), _map_upload)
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
            return _dump_tokens(api)

        return _call(run)

    def resume(self, challenge: MfaChallenge, code: str) -> str:
        def run() -> str:
            challenge.api.resume_login(challenge.state, code)
            return _dump_tokens(challenge.api)

        return _call(run)

    def open(self, tokens_json: str) -> Uploader:
        def run() -> _Session:
            # Celowo nie ``api.login(tokens)``: błąd sieci przy odświeżaniu wygląda tam jak złe hasło
            # i robi dodatkowe zapytania o profil.
            api = self._factory()
            try:
                api.client.loads(tokens_json)
            except Exception as exc:  # noqa: BLE001 — nieczytelne tokeny: pomoże tylko nowe logowanie
                raise AuthFailed(f"nieczytelne tokeny ({type(exc).__name__})") from None
            return _Session(api)

        return _call(run)
