"""Zapis planu do Cookidoo (``dieta.cookidoo_push``): tylko nasze pozycje, bez dubli, bez sieci."""

import logging
from collections.abc import Callable
from datetime import date, timedelta
from pathlib import Path

import pytest

from dieta.cookidoo_push import CookidooPusher, PushStatus
from dieta.settings import Settings
from dieta.sources.base import RawIngredient, Recipe
from dieta.sources.cookidoo import URL_PREFIX, CookidooError
from dieta.store import NewPlanMeal, NewPlanSession, RecipeMeta, Store

WEEK = date(2026, 11, 30)  # poniedziałek
TODAY = date(2026, 12, 2)  # środa
MON, THU, FRI, SAT = (WEEK + timedelta(days=n) for n in (0, 3, 4, 5))


class FakeCloud:
    """Fałszywe konto Cookidoo i klient w jednym; ``fail[op]`` = numer wywołania, które ma paść."""

    def __init__(self) -> None:
        self.calendar: dict[date, set[str]] = {}
        self.items: dict[str, str] = {}
        self.calls: list[str] = []
        self.opened = 0
        self.closed = 0
        self.fail: dict[str, int] = {}
        self.error: Exception = CookidooError("Cookidoo: bezpieczny komunikat")
        self._next = 0

    def __call__(self) -> "FakeCloud":
        self.opened += 1
        return self

    def __enter__(self) -> "FakeCloud":
        return self

    def __exit__(self, *exc: object) -> None:
        self.closed += 1

    def _op(self, name: str) -> None:
        self.calls.append(name)
        if self.fail.get(name) == self.calls.count(name):
            raise self.error

    def calendar_week(self, day: date) -> dict[date, set[str]]:
        self._op("calendar_week")
        return {d: set(ids) for d, ids in self.calendar.items() if ids}

    def calendar_add(self, day: date, recipe_ids: list[str]) -> None:
        self._op("calendar_add")
        self.calendar.setdefault(day, set()).update(recipe_ids)

    def calendar_remove(self, day: date, recipe_id: str) -> None:
        self._op("calendar_remove")
        self.calendar[day].remove(recipe_id)

    def item_ids(self) -> set[str]:
        self._op("item_ids")
        return set(self.items)

    def add_items(self, names: list[str]) -> list[str]:
        self._op("add_items")
        added = []
        for name in names:
            self._next += 1
            self.items[f"i{self._next}"] = name
            added.append(f"i{self._next}")
        return added

    def remove_items(self, ids: list[str]) -> None:
        self._op("remove_items")
        for item in ids:
            del self.items[item]


def _settings(tmp_path: Path, *, login: bool = True) -> Settings:
    return Settings(
        data_dir=tmp_path,
        log_level="info",
        dev=True,
        cookidoo_email="osoba@example.org" if login else "",
        cookidoo_password="haslo-testowe" if login else "",
    )


def _recipe(store: Store, sid: str, source: str = "cookidoo", ingredient: str = "ryż") -> int:
    url = URL_PREFIX + sid if source == "cookidoo" else f"https://example.org/{sid}"
    rid = store.upsert_recipe(
        Recipe(
            source=source,
            source_id=url,
            title=f"Danie {sid}",
            url=url,
            image=None,
            servings=2,
            kcal=400,
            protein=25,
            carbs=40,
            fat=12,
            minutes=30,
            tags=(),
            category_hint=None,
            ingredients=(RawIngredient(f"200 g {ingredient}", 200, "g", ingredient),),
        ),
        RecipeMeta("lunch", 3, True, "rule"),
    )
    store.link_recipe_ingredient(ingredient, ingredient, "dry")
    return rid


def _plan(store: Store, recipes: list[tuple[int, int]], status: str = "approved", week: date = WEEK) -> int:
    """``recipes``: (dzień startu, id przepisu); każda sesja jednodniowa, po 1 porcji na osobę."""
    sessions = [NewPlanSession("lunch", rid, day, 1) for day, rid in recipes]
    meals = [NewPlanMeal(day, "lunch", i, 1.0, 1.0) for i, (day, _) in enumerate(recipes)]
    return store.save_plan(week, status, 1, "{}", sessions, meals)  # type: ignore[arg-type]


def _setup(
    tmp_path: Path, *, login: bool = True, today: date = TODAY
) -> tuple[Store, FakeCloud, CookidooPusher]:
    settings = _settings(tmp_path, login=login)
    store = Store(settings.db_path)
    cloud = FakeCloud()
    return store, cloud, CookidooPusher(store, settings, cloud, today=lambda: today)


def _standard(store: Store) -> int:
    """Pn (przeszły) i Cz z Cookidoo, Pt spoza Cookidoo."""
    return _plan(
        store, [(0, _recipe(store, "r1")), (3, _recipe(store, "r2")), (4, _recipe(store, "x", "respo"))]
    )


def _state(pusher: CookidooPusher, week: date = WEEK) -> str | None:
    status = pusher.status(week)
    return None if status is None else status.state


def test_approved_plan_goes_to_calendar_and_items(tmp_path: Path) -> None:
    store, cloud, pusher = _setup(tmp_path)
    _standard(store)
    pusher.sync(WEEK, push=True)
    assert cloud.calendar == {THU: {"r2"}}
    assert list(cloud.items.values()) == ["Ryż — 400 g"]  # bez przeszłego poniedziałku
    rows = store.cookidoo_pushes(WEEK)
    assert [(r.kind, r.cookidoo_id, r.day) for r in rows if r.kind == "calendar"] == [
        ("calendar", "r2", THU.isoformat())
    ]
    assert [(r.cookidoo_id, r.recipe_id, r.day) for r in rows if r.kind == "item"] == [("i1", None, None)]
    assert _state(pusher) == "ok"
    assert (cloud.opened, cloud.closed) == (1, 1)


def test_item_without_quantity_is_just_the_name(tmp_path: Path) -> None:
    store, cloud, pusher = _setup(tmp_path)
    url = "https://example.org/bez"
    rid = store.upsert_recipe(
        Recipe(
            "respo",
            "bez",
            "Danie",
            url,
            None,
            2,
            400,
            25,
            40,
            12,
            30,
            (),
            None,
            (RawIngredient("kapusta", None, None, "kapusta"),),
        ),
        RecipeMeta("lunch", 3, True, "rule"),
    )
    store.link_recipe_ingredient("kapusta", "kapusta", "fresh")
    _plan(store, [(3, rid)])
    pusher.sync(WEEK, push=True)
    assert list(cloud.items.values()) == ["Kapusta"]


def test_second_sync_does_not_duplicate(tmp_path: Path) -> None:
    store, cloud, pusher = _setup(tmp_path)
    _standard(store)
    pusher.sync(WEEK, push=True)
    pusher.sync(WEEK, push=True)
    assert cloud.calendar == {THU: {"r2"}}
    assert len(cloud.items) == 1
    assert sorted(r.kind for r in store.cookidoo_pushes(WEEK)) == ["calendar", "item"]


def test_undo_to_draft_removes_only_ours(tmp_path: Path) -> None:
    store, cloud, pusher = _setup(tmp_path)
    plan_id = _standard(store)
    cloud.items = {"obcy": "Mleko"}
    cloud.calendar = {THU: {"r999"}}
    pusher.sync(WEEK, push=True)
    store.set_plan_status(plan_id, "draft")
    assert _state(pusher) == "stale"
    pusher.sync(WEEK, push=True)
    assert cloud.items == {"obcy": "Mleko"}
    assert cloud.calendar == {THU: {"r999"}}
    assert store.cookidoo_pushes(WEEK) == []
    assert _state(pusher) is None


def test_users_own_entry_of_same_recipe_is_not_recorded_or_removed(tmp_path: Path) -> None:
    store, cloud, pusher = _setup(tmp_path)
    plan_id = _standard(store)
    cloud.calendar = {THU: {"r2"}}
    pusher.sync(WEEK, push=True)
    assert "calendar_add" not in cloud.calls
    assert [r.kind for r in store.cookidoo_pushes(WEEK)] == ["item"]
    store.set_plan_status(plan_id, "draft")
    pusher.sync(WEEK, push=True)
    assert cloud.calendar == {THU: {"r2"}}


def test_entries_deleted_by_user_drop_rows_without_error(tmp_path: Path) -> None:
    store, cloud, pusher = _setup(tmp_path)
    _standard(store)
    pusher.sync(WEEK, push=True)
    cloud.items.clear()
    cloud.calendar.clear()
    cloud.calls.clear()
    pusher.sync(WEEK, push=False)
    assert "remove_items" not in cloud.calls and "calendar_remove" not in cloud.calls
    assert store.cookidoo_pushes(WEEK) == []
    assert store.get_meta(f"cookidoo_push_error:{WEEK.isoformat()}") is None


def test_failed_removal_keeps_the_row(tmp_path: Path) -> None:
    store, cloud, pusher = _setup(tmp_path)
    _standard(store)
    pusher.sync(WEEK, push=True)
    cloud.fail = {"remove_items": 1}
    pusher.sync(WEEK, push=False)
    assert [r.kind for r in store.cookidoo_pushes(WEEK)] == ["item"]
    assert _state(pusher) == "error"


def test_failure_midway_keeps_saved_rows_and_retry_finishes(tmp_path: Path) -> None:
    store, cloud, pusher = _setup(tmp_path)
    _plan(store, [(3, _recipe(store, "r1")), (5, _recipe(store, "r2"))])
    cloud.fail = {"calendar_add": 2}
    pusher.sync(WEEK, push=True)
    assert [r.cookidoo_id for r in store.cookidoo_pushes(WEEK)] == ["r1"]
    assert pusher.status(WEEK) == PushStatus("error", "Cookidoo: bezpieczny komunikat")
    assert store.get_meta(f"cookidoo_push_sig:{WEEK.isoformat()}") is None
    cloud.fail = {}
    pusher.sync(WEEK, push=True)
    assert cloud.calendar == {THU: {"r1"}, SAT: {"r2"}}
    assert len(cloud.items) == 1
    assert sorted(r.kind for r in store.cookidoo_pushes(WEEK)) == ["calendar", "calendar", "item"]
    assert _state(pusher) == "ok"


def test_past_days_are_left_alone(tmp_path: Path) -> None:
    store, cloud, pusher = _setup(tmp_path)
    plan_id = _standard(store)
    cloud.calendar = {MON: {"r1"}}
    store.add_cookidoo_push(WEEK, "calendar", "r1", recipe_id="1", day=MON)
    store.set_plan_status(plan_id, "draft")
    assert _state(pusher) is None
    pusher.sync(WEEK, push=True)
    assert cloud.calendar == {MON: {"r1"}}
    assert [r.day for r in store.cookidoo_pushes(WEEK)] == [MON.isoformat()]
    assert cloud.opened == 0


def test_past_week_sends_nothing(tmp_path: Path) -> None:
    store, cloud, pusher = _setup(tmp_path, today=WEEK + timedelta(days=7))
    _standard(store)
    assert _state(pusher) is None
    pusher.sync(WEEK, push=True)
    assert cloud.opened == 0 and cloud.calls == []


def test_nothing_to_do_creates_no_client(tmp_path: Path) -> None:
    store, cloud, pusher = _setup(tmp_path)
    _plan(store, [(3, _recipe(store, "r1"))], status="draft")
    pusher.sync(WEEK, push=True)
    pusher.sync(WEEK, push=False)
    assert cloud.opened == 0


def test_empty_shopping_list_is_not_sent(tmp_path: Path) -> None:
    store, cloud, pusher = _setup(tmp_path)
    rid = store.upsert_recipe(
        Recipe("cookidoo", "u", "Danie", URL_PREFIX + "r7", None, 2, 400, 25, 40, 12, 30, (), None, ()),
        RecipeMeta("lunch", 3, True, "rule"),
    )
    _plan(store, [(3, rid)])
    pusher.sync(WEEK, push=True)
    assert cloud.calendar == {THU: {"r7"}}
    assert "add_items" not in cloud.calls and "item_ids" not in cloud.calls


def test_returned_ids_that_existed_before_are_not_recorded(tmp_path: Path) -> None:
    store, cloud, pusher = _setup(tmp_path)
    _standard(store)
    cloud.items = {"obcy": "Ryż"}
    cloud.add_items = lambda names: ["obcy"]  # type: ignore[method-assign]
    pusher.sync(WEEK, push=True)
    assert [r.kind for r in store.cookidoo_pushes(WEEK)] == ["calendar"]


def test_without_login_nothing_happens(tmp_path: Path) -> None:
    store, cloud, pusher = _setup(tmp_path, login=False)
    _standard(store)
    assert not pusher.enabled
    pusher.submit(WEEK, push=True)()
    pusher.sync(WEEK, push=True)
    assert pusher.status(WEEK) is None
    assert cloud.opened == 0


def test_unexpected_error_reports_only_the_type(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    store, cloud, pusher = _setup(tmp_path)
    _standard(store)
    cloud.error = RuntimeError("SENTINEL-token")
    cloud.fail = {"calendar_week": 1}
    with caplog.at_level(logging.DEBUG):
        pusher.sync(WEEK, push=True)
    assert pusher.status(WEEK) == PushStatus("error", "nieoczekiwany błąd (RuntimeError)")
    assert "SENTINEL" not in caplog.text
    assert "RuntimeError" in caplog.text


def test_status_pending_sending_and_changed_plan(tmp_path: Path) -> None:
    store, _, pusher = _setup(tmp_path)
    plan_id = _standard(store)
    assert _state(pusher) == "pending"
    first: Callable[[], None] = pusher.submit(WEEK, push=True)
    second = pusher.submit(WEEK, push=True)
    assert _state(pusher) == "sending"
    first()
    assert _state(pusher) == "sending"
    second()
    assert _state(pusher) == "ok"
    store.replace_plan_contents(
        plan_id,
        [NewPlanSession("lunch", _recipe(store, "r5"), 5, 1)],
        [NewPlanMeal(5, "lunch", 0, 1.0, 1.0)],
    )
    assert _state(pusher) == "pending"


def test_error_has_priority_over_stale(tmp_path: Path) -> None:
    store, cloud, pusher = _setup(tmp_path)
    plan_id = _standard(store)
    pusher.sync(WEEK, push=True)
    store.set_plan_status(plan_id, "draft")
    cloud.fail = {"item_ids": cloud.calls.count("item_ids") + 1}
    pusher.sync(WEEK, push=True)
    assert _state(pusher) == "error"


def test_has_removable_ignores_past_calendar_rows(tmp_path: Path) -> None:
    store, _, pusher = _setup(tmp_path)
    store.add_cookidoo_push(WEEK, "calendar", "r1", recipe_id="1", day=MON)
    assert not pusher.has_removable(WEEK)
    store.add_cookidoo_push(WEEK, "item", "i1")
    assert pusher.has_removable(WEEK)
    assert not pusher.has_removable(WEEK + timedelta(days=7))
