"""Zapis planu tygodnia do Cookidoo: przepisy w kalendarzu „Mój tydzień” i brakujące składniki na liście.

Usuwamy WYŁĄCZNIE to, co sami zapisaliśmy w ``cookidoo_push``; wpisy użytkownika zostają. ``sync`` uruchamia
się tylko po kliknięciu (Zatwierdź, Cofnij, „Wyślij ponownie”) i nie rzuca: błąd trafia do ``meta``.
"""

from __future__ import annotations

import json
import logging
import threading
from collections import Counter
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Literal, Protocol

from dieta.match import DEFAULT_BASICS
from dieta.settings import Settings
from dieta.shopping import WEEK_DAYS, line_qty, line_title, shopping_list
from dieta.sources.cookidoo import URL_PREFIX, CookidooError
from dieta.store import CookidooPush, PlanSession, Store

SIG_PREFIX = "cookidoo_push_sig:"
ERROR_PREFIX = "cookidoo_push_error:"

log = logging.getLogger(__name__)

PushState = Literal["sending", "error", "pending", "stale", "ok"]


@dataclass(frozen=True)
class PushStatus:
    state: PushState
    message: str = ""


class CookidooPlanApi(Protocol):
    def calendar_week(self, day: date) -> dict[date, set[str]]: ...

    def calendar_add(self, day: date, recipe_ids: list[str]) -> None: ...

    def calendar_remove(self, day: date, recipe_id: str) -> None: ...

    def item_ids(self) -> set[str]: ...

    def add_items(self, names: list[str]) -> list[str]: ...

    def remove_items(self, ids: list[str]) -> None: ...


# nowy klient na jeden sync; wyjście z kontekstu zamyka sesję
PlanClientFactory = Callable[[], AbstractContextManager[CookidooPlanApi]]
# dzień → [(id przepisu Cookidoo, lokalne id przepisu)]
Calendar = dict[date, list[tuple[str, int]]]


def _signature(sessions: list[PlanSession]) -> str:
    return json.dumps(sorted((s.slot, s.start_day, s.days, s.recipe_id) for s in sessions))


def _past_week(week: date, today: date) -> bool:
    return today >= week + timedelta(days=WEEK_DAYS)


class CookidooPusher:
    def __init__(
        self,
        store: Store,
        settings: Settings,
        client_factory: PlanClientFactory,
        *,
        today: Callable[[], date] = date.today,
    ) -> None:
        self._store = store
        self._settings = settings
        self._factory = client_factory
        self._today = today
        self._lock = threading.Lock()  # jeden sync naraz
        self._pending_lock = threading.Lock()  # osobny: ``submit`` nie czeka na trwający sync
        self._pending: Counter[date] = Counter()

    @property
    def enabled(self) -> bool:
        return self._settings.cookidoo_configured

    def submit(self, week: date, *, push: bool) -> Callable[[], None]:
        """Oznacza tydzień „w toku” od razu; zwraca zadanie do uruchomienia w tle."""
        if not self.enabled:
            return lambda: None
        with self._pending_lock:
            self._pending[week] += 1

        def run() -> None:
            try:
                self.sync(week, push=push)
            finally:
                with self._pending_lock:
                    self._pending[week] -= 1

        return run

    def has_removable(self, week: date) -> bool:
        """Czy są nasze wpisy, które sync by usunął (pozycje i kalendarz od dziś)."""
        return bool(self._removable(week, self._today()))

    def status(self, week: date) -> PushStatus | None:
        if not self.enabled:
            return None
        with self._pending_lock:
            if self._pending[week] > 0:
                return PushStatus("sending")
        error = self._store.get_meta(ERROR_PREFIX + week.isoformat())
        if error is not None:
            return PushStatus("error", error)
        today = self._today()
        plan = self._store.plan(week)
        if plan is None or plan.status != "approved":
            return PushStatus("stale") if self._removable(week, today) else None
        sent = self._store.get_meta(SIG_PREFIX + week.isoformat())
        if sent == _signature(self._store.plan_sessions(plan.id)):
            return PushStatus("ok")
        return None if _past_week(week, today) else PushStatus("pending")

    def sync(self, week: date, *, push: bool) -> None:
        """Usuwa nasze wpisy tygodnia i (``push``, plan zatwierdzony) zapisuje aktualne. Nie rzuca."""
        if not self.enabled:
            return
        key = week.isoformat()
        with self._lock:
            try:
                signature = self._sync(week, push)
            except CookidooError as exc:  # komunikat bezpieczny (bez sekretów)
                self._fail(key, str(exc))
            except Exception as exc:  # tylko typ: komunikaty mogą zawierać tokeny i adresy
                log.error("Cookidoo: zapis planu przerwany (%s)", type(exc).__name__)
                self._fail(key, f"nieoczekiwany błąd ({type(exc).__name__})")
            else:
                if signature is None:
                    self._store.delete_meta(SIG_PREFIX + key)
                else:
                    self._store.set_meta(SIG_PREFIX + key, signature)
                self._store.delete_meta(ERROR_PREFIX + key)

    def _fail(self, key: str, message: str) -> None:
        self._store.set_meta(ERROR_PREFIX + key, message)
        self._store.delete_meta(SIG_PREFIX + key)

    def _removable(self, week: date, today: date) -> list[CookidooPush]:
        """Przeszłe dni kalendarza zostają (i w Cookidoo, i w bazie)."""
        return [
            r
            for r in self._store.cookidoo_pushes(week)
            if r.kind == "item" or (r.day is not None and r.day >= today.isoformat())
        ]

    def _sync(self, week: date, push: bool) -> str | None:
        """Zwraca podpis wypchniętego planu albo None, gdy nic nie wypychano."""
        today = self._today()
        removable = self._removable(week, today)
        signature: str | None = None
        calendar: Calendar = {}
        names: list[str] = []
        plan = self._store.plan(week)
        if push and plan is not None and plan.status == "approved" and not _past_week(week, today):
            sessions = self._store.plan_sessions(plan.id)
            signature = _signature(sessions)
            calendar = self._calendar(week, today, sessions)
            names = self._item_names(week, today)
        if not (removable or calendar or names):
            return signature
        # restart w trakcie zapisu nie może zostawić starego „Plan jest w Cookidoo”
        self._store.delete_meta(SIG_PREFIX + week.isoformat())
        with self._factory() as client:
            self._remove(client, removable)
            self._add_calendar(client, week, calendar)
            self._add_items(client, week, names)
        return signature

    def _calendar(self, week: date, today: date, sessions: list[PlanSession]) -> Calendar:
        found: Calendar = {}
        for session in sessions:
            day = week + timedelta(days=session.start_day)
            if day < today:
                continue
            recipe = self._store.recipe(session.recipe_id, {}, DEFAULT_BASICS)
            if recipe is None or recipe.source != "cookidoo":
                continue
            found.setdefault(day, []).append((recipe.url.removeprefix(URL_PREFIX), recipe.id))
        return dict(sorted(found.items()))

    def _item_names(self, week: date, today: date) -> list[str]:
        lst = shopping_list(self._store, self._settings, week, today)
        names: list[str] = []
        for line in (*lst.to_buy, *lst.unpriced):
            title, qty = line_title(line.name), line_qty(line)
            names.append(title if qty is None else f"{title} — {qty}")
        return names

    def _remove(self, client: CookidooPlanApi, rows: list[CookidooPush]) -> None:
        """Najpierw odczyt: skasowane ręcznie tracą tylko wiersz; wiersz znika po udanym usunięciu."""
        planned: dict[date, set[str]] = {}
        for row in rows:
            if row.kind != "calendar" or row.day is None:
                continue
            day = date.fromisoformat(row.day)
            if day not in planned:
                planned[day] = client.calendar_week(day).get(day, set())
            if row.cookidoo_id in planned[day]:
                client.calendar_remove(day, row.cookidoo_id)
                planned[day].discard(row.cookidoo_id)
            self._store.delete_cookidoo_push([row.id])
        items = [r for r in rows if r.kind == "item"]
        if not items:
            return
        existing = client.item_ids()
        self._store.delete_cookidoo_push([r.id for r in items if r.cookidoo_id not in existing])
        present = [r for r in items if r.cookidoo_id in existing]
        if present:
            client.remove_items([r.cookidoo_id for r in present])
            self._store.delete_cookidoo_push([r.id for r in present])

    def _add_calendar(self, client: CookidooPlanApi, week: date, calendar: Calendar) -> None:
        for day, recipes in calendar.items():
            taken = client.calendar_week(day).get(day, set())  # obecny przepis = wpis użytkownika
            new = {cookidoo_id: local for cookidoo_id, local in recipes if cookidoo_id not in taken}
            if not new:
                continue
            client.calendar_add(day, list(new))
            for cookidoo_id, local in new.items():
                self._store.add_cookidoo_push(week, "calendar", cookidoo_id, recipe_id=str(local), day=day)

    def _add_items(self, client: CookidooPlanApi, week: date, names: list[str]) -> None:
        if not names:
            return
        before = client.item_ids()
        for item_id in client.add_items(names):
            if item_id not in before:
                self._store.add_cookidoo_push(week, "item", item_id)
