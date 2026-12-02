"""Atrapy Garmina wspólne dla testów serwisu, synchronizacji i tras. Dane syntetyczne."""

import base64
import json
from datetime import date, timedelta

from dieta import garmin
from dieta.garmin import HttpResult

PID = 1
KEY = "SYNTH-KEY-0123456789abcdef"
NOW = 1_800_000_000
DAY = 86_400


def jwt(exp: int) -> str:
    payload = base64.urlsafe_b64encode(json.dumps({"exp": exp}).encode()).decode().rstrip("=")
    return f"eyJhbGciOiJIUzI1NiJ9.{payload}.c2ln"


def summaries(days: list[date]) -> HttpResult:
    data = [
        {
            "calendarDate": d.isoformat(),
            "calories": {"burnedTotal": 2000},
            "steps": {},
            "includesWellnessData": True,
            "wellnessChronology": {"endTimestampLocal": _end_of_data(d)},
        }
        for d in days
    ]
    return HttpResult(200, json.dumps({"data": data}))


def _end_of_data(day: date) -> str:
    """Zamknięty dzień kończy się następną północą, trwający godziną ostatnich danych."""
    if day < date.fromtimestamp(NOW):
        return f"{(day + timedelta(days=1)).isoformat()}T00:00:00.0"
    return f"{day.isoformat()}T18:09:00.0"


class Clock:
    def __init__(self) -> None:
        self.t = NOW

    def __call__(self) -> float:
        return self.t


class FakeGarmin:
    """Kolejki odpowiedzi; pusta kolejka wymiany = 200 z nowym tokenem, dni = 200 z dwoma dniami."""

    def __init__(self) -> None:
        self.token_res: list[HttpResult] = []
        self.summary_res: list[HttpResult] = []
        self.exchanged_keys: list[str] = []
        self.queries: list[dict[str, str]] = []
        self.on_summary = lambda: None
        self.tokens = 0

    def __call__(self, method, url, *, params=None, headers=None) -> HttpResult:  # type: ignore[no-untyped-def]
        if url == garmin.URL_TOKEN:
            self.exchanged_keys.append(headers["Authorization"].removeprefix("ApiKey "))
            if self.token_res:
                return self.token_res.pop(0)
            self.tokens += 1
            return HttpResult(200, jwt(NOW + 365 * DAY + self.tokens))
        self.queries.append(dict(params or {}))
        self.on_summary()
        if self.summary_res:
            return self.summary_res.pop(0)
        today = date.fromtimestamp(NOW)
        return summaries([today - timedelta(days=1), today])
