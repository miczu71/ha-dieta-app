"""Łączenie konta Garmin i synchronizacja dni aktywności (logika nad ``garmin`` + ``Store``).

Na dysku (``garmin_account``) są klucz API Personal API i token JWT; widok i logi nigdy ich nie pokazują.
Metody są synchroniczne i blokują siecią: wołaj je przez ``asyncio.to_thread``.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Literal

from . import garmin
from .store import ActivityDay, GarminAccount, Store
from .targets import tdee_off_key

WINDOW_DAYS = 30
BACKFILL_DAYS = 120  # jednorazowo po migracji v17: cel kroków dla historii wykresów
TOKEN_MARGIN_S = 60

log = logging.getLogger(__name__)


def reconnect_pushed_key(person_id: int) -> str:
    return f"garmin_reconnect_pushed:{person_id}"


def backfill_key(person_id: int) -> str:
    return f"garmin_backfill_v17:{person_id}"


class _Detached(Exception):
    """Konto odłączone albo podmienione w trakcie operacji sieciowej: nic więcej nie zapisujemy."""


@dataclass(frozen=True)
class Outcome:
    """Wynik operacji: kod komunikatu i opcjonalnie liczba zapisanych dni."""

    code: str
    n: int | None = None


@dataclass(frozen=True)
class GarminView:
    """Dane dla szablonu: bez klucza i tokenu."""

    status: str | None
    last_sync_ts: int | None
    last_error: str | None
    count: int
    use_tdee: bool


def _is_complete(day: date, data_until: str | None, today: date) -> bool:
    """Dzień sprzed dziś, którego dane sięgają końca doby (23:59 albo później)."""
    until = garmin.parse_data_until(data_until)
    if day >= today or until is None:
        return False
    return until[0] > day or (until[0] == day and until[1] >= "23:59")


class GarminService:
    def __init__(
        self,
        store: Store,
        *,
        http: garmin.Http = garmin.default_http,
        now: Callable[[], float] = time.time,
    ) -> None:
        self._store = store
        self._http = http
        self._now = now

    # --- widok ---------------------------------------------------------------------------------

    def view(self, person_id: int) -> GarminView:
        acc = self._store.garmin_account(person_id)
        return GarminView(
            status=acc.status if acc else None,
            last_sync_ts=acc.last_sync_ts if acc else None,
            last_error=acc.last_error if acc else None,
            count=self._store.activity_day_count(person_id),
            use_tdee=self._store.get_meta(tdee_off_key(person_id)) != "1",
        )

    # --- pomocnicze ----------------------------------------------------------------------------

    def _require(self, person_id: int, api_key: str) -> None:
        acc = self._store.garmin_account(person_id)
        if acc is None or acc.api_key != api_key:
            raise _Detached

    def _exchange(self, person_id: int, api_key: str) -> str:
        token = garmin.exchange_token(api_key, http=self._http)
        self._require(person_id, api_key)
        self._store.set_garmin_token(person_id, token.token, token.exp_ts)
        return token.token

    def _fail(
        self, person_id: int, api_key: str, status: Literal["linked", "reconnect"], exc: Exception, code: str
    ) -> Outcome:
        try:
            self._require(person_id, api_key)
        except _Detached:
            return Outcome("not_connected")
        self._store.set_garmin_status(person_id, status, last_error=str(exc))
        return Outcome(code)

    def _fetch(self, person_id: int, acc: GarminAccount, start: date, today: date) -> list[garmin.GarminDay]:
        now_ts = self._now()
        if acc.token is None or acc.token_exp_ts is None or now_ts >= acc.token_exp_ts - TOKEN_MARGIN_S:
            token = self._exchange(person_id, acc.api_key)
            return garmin.daily_summaries(token, start, today, http=self._http)
        try:
            return garmin.daily_summaries(acc.token, start, today, http=self._http)
        except garmin.GarminAuthError:
            token = self._exchange(person_id, acc.api_key)  # token z bazy odrzucony: jedna wymiana
            return garmin.daily_summaries(token, start, today, http=self._http)

    # --- operacje ------------------------------------------------------------------------------

    def connect(self, person_id: int, api_key: str) -> Outcome:
        key = api_key.strip()
        try:
            token = garmin.exchange_token(key, http=self._http)
        except garmin.GarminAuthError:
            return Outcome("bad_key")
        except garmin.GarminRateLimited:
            return Outcome("rate_limited")
        except garmin.GarminError as exc:
            log.warning("garmin connect: %s", exc)
            return Outcome("error")
        self._store.save_garmin_account(
            GarminAccount(
                person_id=person_id,
                api_key=key,
                token=token.token,
                token_exp_ts=token.exp_ts,
                status="linked",
                last_sync_ts=None,
                last_error=None,
            )
        )
        self._store.set_meta(reconnect_pushed_key(person_id), "")
        return self.sync(person_id)

    def sync(self, person_id: int) -> Outcome:
        acc = self._store.garmin_account(person_id)
        if acc is None:
            return Outcome("not_connected")
        if acc.status == "reconnect":
            return Outcome("reconnect")
        now_ts = self._now()
        today = date.fromtimestamp(now_ts)
        backfill = not self._store.get_meta(backfill_key(person_id))
        start = today - timedelta(days=BACKFILL_DAYS if backfill else WINDOW_DAYS)
        try:
            days = self._fetch(person_id, acc, start, today)
        except _Detached:
            return Outcome("not_connected")
        except garmin.GarminAuthError as exc:
            return self._fail(person_id, acc.api_key, "reconnect", exc, "reconnect")
        except garmin.GarminRateLimited as exc:
            return self._fail(person_id, acc.api_key, "linked", exc, "rate_limited")
        except garmin.GarminError as exc:
            log.warning("garmin sync (osoba %s): %s", person_id, exc)
            return self._fail(person_id, acc.api_key, "linked", exc, "error")
        synced = int(now_ts)
        rows = [
            ActivityDay(
                day=date.fromisoformat(d.date),
                total_kcal=d.total_kcal,
                active_kcal=d.active_kcal,
                bmr_kcal=d.bmr_kcal,
                steps=d.steps,
                steps_goal=d.steps_goal,
                active_minutes=d.active_minutes,
                wellness=d.wellness,
                data_until=d.data_until,
                complete=_is_complete(date.fromisoformat(d.date), d.data_until, today),
                synced_ts=synced,
            )
            for d in days
        ]
        try:
            self._require(person_id, acc.api_key)
            self._store.upsert_activity_days(person_id, rows)
            if backfill:
                self._require(person_id, acc.api_key)
                self._store.set_meta(backfill_key(person_id), "1")
            self._require(person_id, acc.api_key)
            self._store.set_garmin_last_sync(person_id, synced)
            self._require(person_id, acc.api_key)
            self._store.set_garmin_status(person_id, "linked", last_error=None)
        except _Detached:
            return Outcome("not_connected")
        return Outcome("ok", len(rows))

    def set_use_tdee(self, person_id: int, on: bool) -> Outcome:
        self._store.set_meta(tdee_off_key(person_id), "" if on else "1")
        return Outcome("tdee_on" if on else "tdee_off")

    def disconnect(self, person_id: int) -> Outcome:
        self._store.delete_garmin_account(person_id)  # dni aktywności zostają jako historia
        return Outcome("disconnected")
