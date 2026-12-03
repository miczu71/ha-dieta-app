"""Zapis planu tygodnia do Cookidoo: przepisy w kalendarzu „Mój tydzień” i brakujące składniki na liście.

Usuwamy WYŁĄCZNIE to, co sami zapisaliśmy w ``cookidoo_push``; wpisy użytkownika zostają. Pozycje listy
wysyłamy różnicowo: niezmienione zostają nietknięte (odhaczenie przeżywa ponowny zapis). ``sync`` uruchamia
się tylko po kliknięciu (Zatwierdź, Cofnij, „Wyślij ponownie”) i nie rzuca: błąd trafia do ``meta``.
"""

from __future__ import annotations

import json
import logging
import threading
import traceback
from collections import Counter
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Literal, Protocol

from dieta.match import DEFAULT_BASICS
from dieta.settings import Settings
from dieta.shopping import is_past_week, line_qty, line_title, shopping_list
from dieta.sources.cookidoo import URL_PREFIX, CookidooError
from dieta.store import CookidooPush, PlanSession, Store

SIG_PREFIX = "cookidoo_push_sig:"
ERROR_PREFIX = "cookidoo_push_error:"
PENDING_PREFIX = "cookidoo_push_pending:"  # pozycje wysłane, których id jeszcze nie znamy

log = logging.getLogger(__name__)

PushState = Literal["sending", "error", "pending", "stale", "ok", "empty"]


@dataclass(frozen=True)
class PushStatus:
    state: PushState
    message: str = ""


class CookidooPlanApi(Protocol):
    def calendar_week(self, day: date) -> dict[date, set[str]]: ...

    def calendar_add(self, day: date, recipe_ids: list[str]) -> None: ...

    def calendar_remove(self, day: date, recipe_id: str) -> None: ...

    def items(self) -> dict[str, str]: ...

    def add_items(self, names: list[str]) -> list[str]: ...

    def remove_items(self, ids: list[str]) -> None: ...


# nowy klient na jeden sync; wyjście z kontekstu zamyka sesję
PlanClientFactory = Callable[[], AbstractContextManager[CookidooPlanApi]]
# dzień → [(id przepisu Cookidoo, lokalne id przepisu)]
Calendar = dict[date, list[tuple[str, int]]]


def _signature(email: str, sessions: list[PlanSession]) -> str:
    return json.dumps([email, sorted((s.slot, s.start_day, s.days, s.recipe_id) for s in sessions)])


class CookidooPusher:
    def __init__(
        self,
        store: Store,
        settings: Settings,
        client_factory: PlanClientFactory,
        *,
        today: Callable[[], date] = date.today,
        cloud_lock: threading.Lock | None = None,
    ) -> None:
        self._store = store
        self._settings = settings
        self._factory = client_factory
        self._today = today
        self._lock = threading.Lock()  # jeden sync naraz
        # wspólna z importem i katalogiem: jedna rozmowa z Cookidoo naraz. Kolejność: ``_lock``, potem
        # ``_cloud_lock``; import i katalog biorą tylko ``_cloud_lock``, więc zakleszczenie jest niemożliwe
        self._cloud_lock = cloud_lock or threading.Lock()
        self._pending_lock = threading.Lock()  # osobny: ``submit`` nie czeka na trwający sync
        self._pending: Counter[date] = Counter()
        self._wanted: dict[date, bool] = {}  # ostatnie zlecenie tygodnia; kolejność wątków nie jest FIFO

    @property
    def enabled(self) -> bool:
        return self._settings.cookidoo_configured

    def submit(self, week: date, *, push: bool) -> Callable[[], None]:
        """Oznacza tydzień „w toku” od razu; zwraca zadanie do uruchomienia w tle."""
        if not self.enabled:
            return lambda: None
        with self._pending_lock:
            self._pending[week] += 1
            self._wanted[week] = push

        def run() -> None:
            try:
                self.sync(week, push=push, latest=True)
            finally:
                with self._pending_lock:
                    self._pending[week] -= 1

        return run

    def can_push(self, week: date) -> bool:
        """Plan zatwierdzony i tydzień jeszcze trwa (albo przed nami)."""
        plan = self._store.plan(week)
        return plan is not None and plan.status == "approved" and not is_past_week(week, self._today())

    def has_removable(self, week: date) -> bool:
        """Czy są nasze wpisy, które sync by usunął (pozycje i kalendarz od dziś)."""
        return self.enabled and self._has_ours(week, self._today())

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
            return PushStatus("stale") if self._has_ours(week, today) else None
        sent = self._store.get_meta(SIG_PREFIX + week.isoformat())
        if sent == _signature(self._settings.cookidoo_email, self._store.plan_sessions(plan.id)):
            return PushStatus("ok" if self._pushes(week) else "empty")
        return None if is_past_week(week, today) else PushStatus("pending")

    def sync(self, week: date, *, push: bool, latest: bool = False) -> None:
        """Uzgadnia nasze wpisy tygodnia z planem (``push``, plan zatwierdzony) albo je usuwa. Nie rzuca.

        Czeka, aż zwolni się ``cloud_lock`` (np. trwa import katalogu). ``latest``: po doczekaniu się
        obowiązuje ostatnie zlecenie z ``submit``, nie to, z którym wątek wystartował.
        """
        if not self.enabled:
            return
        key = week.isoformat()
        with self._lock, self._cloud_lock:
            if latest:
                with self._pending_lock:
                    push = self._wanted[week]
            try:
                signature = self._sync(week, push)
            except CookidooError as exc:  # komunikat bezpieczny (bez sekretów)
                log.warning("Cookidoo: zapis planu %s przerwany: %s", key, exc)
                self._fail(key, str(exc))
            except Exception as exc:  # tylko typ: komunikaty mogą zawierać tokeny i adresy
                frames = " <- ".join(  # same miejsca w kodzie, bez treści wyjątku i linii
                    f"{f.filename}:{f.lineno} {f.name}"
                    for f in reversed(traceback.extract_tb(exc.__traceback__))
                )
                log.error("Cookidoo: zapis planu %s przerwany (%s)\n%s", key, type(exc).__name__, frames)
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

    def _pushes(self, week: date) -> list[CookidooPush]:
        return self._store.cookidoo_pushes(week, self._settings.cookidoo_email)

    def _pending_items(self, week: date) -> tuple[set[str], list[str]] | None:
        """(id sprzed zapisu, wysłane nazwy) po przerwanym dodawaniu na obecnym koncie."""
        raw = self._store.get_meta(PENDING_PREFIX + week.isoformat())
        if raw is None:
            return None
        data = json.loads(raw)
        if data["email"] != self._settings.cookidoo_email:
            return None
        return set(data["before"]), list(data["names"])

    def _has_ours(self, week: date, today: date) -> bool:
        return bool(self._removable(week, today)) or self._pending_items(week) is not None

    def _removable(self, week: date, today: date) -> list[CookidooPush]:
        """Przeszłe dni kalendarza zostają (i w Cookidoo, i w bazie)."""
        return [
            r
            for r in self._pushes(week)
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
        if push and plan is not None and plan.status == "approved" and not is_past_week(week, today):
            sessions = self._store.plan_sessions(plan.id)
            signature = _signature(self._settings.cookidoo_email, sessions)
            calendar = self._calendar(week, plan.id, today, sessions)
            names = self._item_names(week, today)
        pending = self._pending_items(week)
        if not (removable or pending or calendar or names):
            return signature
        # restart w trakcie zapisu nie może zostawić starego „Plan jest w Cookidoo”
        self._store.delete_meta(SIG_PREFIX + week.isoformat())
        with self._factory() as client:
            if pending is not None:
                self._adopt(client, week, *pending)
            rows = self._removable(week, today)
            self._remove_calendar(client, rows)
            present, missing = self._prune_items(client, [r for r in rows if r.kind == "item"], names)
            self._add_calendar(client, week, calendar)
            self._add_items(client, week, missing, present)
        return signature

    def _calendar(self, week: date, plan_id: int, today: date, sessions: list[PlanSession]) -> Calendar:
        # dzień gotowania = pierwszy posiłek sesji; po wymianie dnia ``start_day`` może być już pusty
        first: dict[int, int] = {}
        for meal in self._store.plan_meals(plan_id):
            first[meal.session_id] = min(meal.day, first.get(meal.session_id, meal.day))
        found: Calendar = {}
        for session in sessions:
            day = week + timedelta(days=first.get(session.id, session.start_day))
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

    def _remove_calendar(self, client: CookidooPlanApi, rows: list[CookidooPush]) -> None:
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

    def _prune_items(
        self, client: CookidooPlanApi, rows: list[CookidooPush], names: list[str]
    ) -> tuple[set[str], list[str]]:
        """Usuwa nasze zbędne pozycje: (id obecne na liście po usunięciu, nazwy do dodania).

        ``rows`` to nasze pozycje, ``names`` cel. Dopasowanie po nazwie z chmury, z krotnością; dopasowana
        pozycja i jej wiersz zostają nietknięte. Skasowane ręcznie tracą tylko wiersz.
        """
        if not (rows or names):
            return set(), []
        existing = client.items()
        wanted = Counter(names)
        gone: list[CookidooPush] = []
        surplus: list[CookidooPush] = []
        for row in rows:
            name = existing.get(row.cookidoo_id)
            if name is None:
                gone.append(row)
            elif wanted[name] > 0:
                wanted[name] -= 1
            else:
                surplus.append(row)
        self._store.delete_cookidoo_push([r.id for r in gone])
        if surplus:
            client.remove_items([r.cookidoo_id for r in surplus])
            self._store.delete_cookidoo_push([r.id for r in surplus])  # wiersz znika po udanym usunięciu
        missing: list[str] = []
        for name in names:
            if wanted[name] > 0:
                wanted[name] -= 1
                missing.append(name)
        return set(existing) - {r.cookidoo_id for r in surplus}, missing

    def _add_calendar(self, client: CookidooPlanApi, week: date, calendar: Calendar) -> None:
        for day, recipes in calendar.items():
            taken = client.calendar_week(day).get(day, set())  # obecny przepis = wpis użytkownika
            new = {cookidoo_id: local for cookidoo_id, local in recipes if cookidoo_id not in taken}
            if not new:
                continue
            # wiersze PRZED zapisem: utracona odpowiedź nie osieroci wpisu, a ``_remove`` i tak najpierw czyta
            for cookidoo_id, local in new.items():
                self._store.add_cookidoo_push(
                    week,
                    "calendar",
                    cookidoo_id,
                    email=self._settings.cookidoo_email,
                    recipe_id=str(local),
                    day=day,
                )
            client.calendar_add(day, list(new))

    def _add_items(self, client: CookidooPlanApi, week: date, names: list[str], before: set[str]) -> None:
        """Dodaje brakujące pozycje; ``before`` = id obecne na liście przed dodaniem."""
        if not names:
            return
        key = PENDING_PREFIX + week.isoformat()
        pending = {"email": self._settings.cookidoo_email, "before": sorted(before), "names": names}
        self._store.set_meta(key, json.dumps(pending))
        for item_id in client.add_items(names):
            if item_id not in before:
                self._add_item_row(week, item_id)
        self._store.delete_meta(key)

    def _adopt(self, client: CookidooPlanApi, week: date, before: set[str], names: list[str]) -> None:
        """Po przerwanym dodawaniu: nowe pozycje o naszych nazwach uznajemy za nasze (dalej jak inne)."""
        wanted = Counter(names)
        known = {r.cookidoo_id for r in self._pushes(week)}
        for item_id, name in client.items().items():
            if item_id not in before and item_id not in known and wanted[name] > 0:
                wanted[name] -= 1
                self._add_item_row(week, item_id)
        self._store.delete_meta(PENDING_PREFIX + week.isoformat())

    def _add_item_row(self, week: date, item_id: str) -> None:
        self._store.add_cookidoo_push(week, "item", item_id, email=self._settings.cookidoo_email)
