"""Klient Garmin Personal API: wymiana klucza API na token i dzienne podsumowania kalorii/kroków.

Tylko stdlib; wywoływane w wątku. Jedyną funkcją dotykającą sieci jest ``default_http``
(szew testowy: parametr ``http``). Przekierowań nie podąża — nagłówek ``Authorization`` nie może
polecieć na inny adres.

Sekrety: klucz API przechodzi tylko w nagłówku ``Authorization``; token nie trafia do reprezentacji.
Komunikaty wyjątków nie zawierają klucza, tokenu ani adresów URL.
"""

from __future__ import annotations

import base64
import http.client
import json
import math
import re
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping
from contextlib import closing
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from dieta.http_limit import ResponseTooLarge, read_limited

BASE = "https://personal.connectapi.garmin.com"
URL_TOKEN = BASE + "/personalapitoken-service/personal-api/personal-api-key/token"
URL_SUMMARIES = BASE + "/usersummary-service/v2/dailysummaries"

TIMEOUT_S = 20
MAX_BYTES = 5_000_000

_ISO_DAY = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
# ``data_until``: ``2030-01-02T00:00:00.0``, bywa też ze spacją i strefą (``2030-01-01 23:00 +01``)
_DATA_UNTIL = re.compile(
    r"(\d{4}-\d{2}-\d{2})[T ]((?:[01]\d|2[0-3]):[0-5]\d)(?::\d{2}(?:\.\d+)?)?\s*(?:Z|[+-]\d{2}(?::?\d{2})?)?"
)


class GarminError(Exception):
    """Błąd klienta Garmin. Komunikat jest bezpieczny do zapisu w meta/logu."""


class GarminAuthError(GarminError):
    """Odrzucone uwierzytelnienie (401/403): klucz zły lub wygasły."""


class GarminRateLimited(GarminError):
    """Limit zapytań Garmin (429)."""


@dataclass(frozen=True)
class HttpResult:
    status: int
    body: str = field(repr=False)


Http = Callable[..., HttpResult]  # http(method, url, *, params=None, headers=None)


@dataclass(frozen=True)
class GarminToken:
    token: str = field(repr=False)
    exp_ts: int | None


@dataclass(frozen=True)
class GarminDay:
    date: str  # calendarDate, "RRRR-MM-DD"
    total_kcal: int | None  # calories.burnedTotal
    active_kcal: int | None  # calories.burnedActive
    bmr_kcal: int | None  # calories.burnedResting
    steps: int | None  # movement.steps.value
    steps_goal: int | None  # movement.steps.goal; 0 = brak celu
    active_minutes: int | None  # intensityMinutes.moderate + vigorous
    wellness: bool  # includesWellnessData is True
    data_until: str | None  # wellnessChronology.endTimestampLocal, napis bez zmian


def parse_data_until(value: str | None) -> tuple[date, str] | None:
    """Data i godzina ``HH:MM`` z ``GarminDay.data_until``; None dla braku i nierozpoznanego napisu."""
    match = _DATA_UNTIL.fullmatch(value or "")
    if match is None:
        return None
    try:
        return date.fromisoformat(match[1]), match[2]
    except ValueError:
        return None


# --- warstwa sieciowa -------------------------------------------------------------------------------


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Przekierowanie kończy się ``HTTPError`` 3xx — wynik trafia do ``HttpResult``."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[no-untyped-def]
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


def default_http(
    method: str,
    url: str,
    *,
    params: Mapping[str, Any] | None = None,
    headers: Mapping[str, str] | None = None,
) -> HttpResult:
    """Jedyne miejsce dotykające sieci. Bez przekierowań; 3xx/4xx/5xx zwraca jako wynik."""
    if params:
        url = f"{url}{'&' if '?' in url else '?'}{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(url, headers=dict(headers or {}), method=method)
    try:
        with closing(_OPENER.open(req, timeout=TIMEOUT_S)) as resp:
            text = read_limited(resp, MAX_BYTES).decode("utf-8", errors="replace")
            return HttpResult(resp.status, text)
    except urllib.error.HTTPError as exc:
        try:
            text = read_limited(exc, MAX_BYTES).decode("utf-8", errors="replace")
        except ResponseTooLarge:
            exc.close()
            raise GarminError("odpowiedź za duża") from None
        except (OSError, http.client.HTTPException):
            text = ""
        result = HttpResult(exc.code, text)
        exc.close()
        return result
    except ResponseTooLarge:
        raise GarminError("odpowiedź za duża") from None
    except (urllib.error.URLError, OSError, http.client.HTTPException, ValueError):
        raise GarminError("błąd sieci") from None


def _check_status(res: HttpResult) -> None:
    if res.status == 200:
        return
    if res.status in (401, 403):
        raise GarminAuthError(f"odrzucone uwierzytelnienie: http {res.status}")
    if res.status == 429:
        raise GarminRateLimited(f"limit zapytań: http {res.status}")
    raise GarminError(f"Garmin: http {res.status}")


# --- token ------------------------------------------------------------------------------------------


def _clean_key(api_key: str) -> str:
    key = api_key.strip()
    if not key or not all(33 <= ord(ch) <= 126 for ch in key):
        raise GarminAuthError("klucz API ma nieprawidłowy format")
    return key


def _jwt_exp(token: str) -> int | None:
    parts = token.split(".")
    if len(parts) != 3:
        return None
    segment = parts[1]
    try:
        claims = json.loads(base64.urlsafe_b64decode(segment + "=" * (-len(segment) % 4)))
    except ValueError:
        return None
    exp = claims.get("exp") if isinstance(claims, dict) else None
    if isinstance(exp, bool) or not isinstance(exp, (int, float)):
        return None
    if isinstance(exp, float) and not math.isfinite(exp):
        return None
    return int(exp)


def exchange_token(api_key: str, *, http: Http = default_http) -> GarminToken:
    """Wymienia klucz API Personal API na token (odpowiedź to goły tekst JWT)."""
    key = _clean_key(api_key)
    res = http("POST", URL_TOKEN, headers={"Authorization": f"ApiKey {key}", "Accept": "*/*"})
    _check_status(res)
    token = res.body.strip()
    if not token or any(ch.isspace() for ch in token):
        raise GarminError("nieoczekiwana odpowiedź")
    return GarminToken(token=token, exp_ts=_jwt_exp(token))


# --- dane -------------------------------------------------------------------------------------------


def _num(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not math.isfinite(value) or value < 0:
        return None
    return round(value)


def _get(obj: object, *path: str) -> object:
    for key in path:
        if not isinstance(obj, dict):
            return None
        obj = obj.get(key)
    return obj


def _rows(body: str) -> list[object]:
    try:
        payload = json.loads(body)
    except ValueError:
        raise GarminError("nieoczekiwana odpowiedź") from None
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, list):
        raise GarminError("nieoczekiwana odpowiedź")
    return data


def _day(row: object) -> GarminDay | None:
    if not isinstance(row, dict):
        return None
    raw = row.get("calendarDate")
    if not isinstance(raw, str) or not _ISO_DAY.fullmatch(raw):
        return None
    try:
        date.fromisoformat(raw)
    except ValueError:
        return None
    moderate = _num(_get(row, "intensityMinutes", "moderate"))
    vigorous = _num(_get(row, "intensityMinutes", "vigorous"))
    minutes = [v for v in (moderate, vigorous) if v is not None]
    until = _get(row, "wellnessChronology", "endTimestampLocal")
    return GarminDay(
        date=raw,
        total_kcal=_num(_get(row, "calories", "burnedTotal")),
        active_kcal=_num(_get(row, "calories", "burnedActive")),
        bmr_kcal=_num(_get(row, "calories", "burnedResting")),
        steps=_num(_get(row, "movement", "steps", "value")),
        steps_goal=_num(_get(row, "movement", "steps", "goal")) or None,
        active_minutes=sum(minutes) if minutes else None,
        wellness=row.get("includesWellnessData") is True,
        data_until=until if isinstance(until, str) else None,
    )


def daily_summaries(token: str, start: date, end: date, *, http: Http = default_http) -> list[GarminDay]:
    """Dzienne podsumowania w zakresie [start, end], rosnąco po dacie."""
    if end < start:
        raise ValueError("koniec przed początkiem zakresu")
    res = http(
        "GET",
        URL_SUMMARIES,
        params={"startDate": start.isoformat(), "endDate": end.isoformat()},
        headers={"Authorization": f"Bearer {token}"},
    )
    _check_status(res)
    rows = _rows(res.body)
    days = [d for d in (_day(row) for row in rows) if d is not None]
    if rows and not days:
        raise GarminError("nieoczekiwany kształt wierszy")
    return sorted(days, key=lambda d: d.date)
