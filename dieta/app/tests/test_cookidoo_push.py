"""Zapis planu do Cookidoo (``dieta.cookidoo_push``): tylko nasze pozycje, bez dubli, bez sieci."""

import logging
import threading
from collections.abc import Callable
from dataclasses import replace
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
EMAIL = "osoba@example.org"
MON, THU, FRI, SAT = (WEEK + timedelta(days=n) for n in (0, 3, 4, 5))


class FakeCloud:
    """Fałszywe konto Cookidoo i klient w jednym; ``fail[op]`` = numer wywołania, które ma paść."""

    def __init__(self) -> None:
        self.calendar: dict[date, set[str]] = {}
        self.stored: dict[str, str] = {}
        self.lost: set[str] = set()  # operacje, które się udają, a potem rzucają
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

    def _lose(self, name: str) -> None:
        if name in self.lost:
            self.lost.discard(name)
            raise self.error

    def calendar_week(self, day: date) -> dict[date, set[str]]:
        self._op("calendar_week")
        return {d: set(ids) for d, ids in self.calendar.items() if ids}

    def calendar_add(self, day: date, recipe_ids: list[str]) -> None:
        self._op("calendar_add")
        self.calendar.setdefault(day, set()).update(recipe_ids)
        self._lose("calendar_add")

    def calendar_remove(self, day: date, recipe_id: str) -> None:
        self._op("calendar_remove")
        self.calendar[day].remove(recipe_id)

    def items(self) -> dict[str, str]:
        self._op("items")
        return dict(self.stored)

    def add_items(self, names: list[str]) -> list[str]:
        self._op("add_items")
        added = []
        for name in names:
            self._next += 1
            self.stored[f"i{self._next}"] = name
            added.append(f"i{self._next}")
        self._lose("add_items")
        return added

    def remove_items(self, ids: list[str]) -> None:
        self._op("remove_items")
        for item in ids:
            del self.stored[item]


def _settings(tmp_path: Path, *, login: bool = True) -> Settings:
    return Settings(
        data_dir=tmp_path,
        log_level="info",
        dev=True,
        cookidoo_email=EMAIL if login else "",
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
    assert list(cloud.stored.values()) == ["Ryż — 400 g"]  # bez przeszłego poniedziałku
    rows = store.cookidoo_pushes(WEEK, EMAIL)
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
    assert list(cloud.stored.values()) == ["Kapusta"]


def test_second_sync_does_not_duplicate(tmp_path: Path) -> None:
    store, cloud, pusher = _setup(tmp_path)
    _standard(store)
    pusher.sync(WEEK, push=True)
    pusher.sync(WEEK, push=True)
    assert cloud.calendar == {THU: {"r2"}}
    assert len(cloud.stored) == 1
    assert sorted(r.kind for r in store.cookidoo_pushes(WEEK, EMAIL)) == ["calendar", "item"]


def test_undo_to_draft_removes_only_ours(tmp_path: Path) -> None:
    store, cloud, pusher = _setup(tmp_path)
    plan_id = _standard(store)
    cloud.stored = {"obcy": "Mleko"}
    cloud.calendar = {THU: {"r999"}}
    pusher.sync(WEEK, push=True)
    store.set_plan_status(plan_id, "draft")
    assert _state(pusher) == "stale"
    pusher.sync(WEEK, push=True)
    assert cloud.stored == {"obcy": "Mleko"}
    assert cloud.calendar == {THU: {"r999"}}
    assert store.cookidoo_pushes(WEEK, EMAIL) == []
    assert _state(pusher) is None


def test_users_own_entry_of_same_recipe_is_not_recorded_or_removed(tmp_path: Path) -> None:
    store, cloud, pusher = _setup(tmp_path)
    plan_id = _standard(store)
    cloud.calendar = {THU: {"r2"}}
    pusher.sync(WEEK, push=True)
    assert "calendar_add" not in cloud.calls
    assert [r.kind for r in store.cookidoo_pushes(WEEK, EMAIL)] == ["item"]
    store.set_plan_status(plan_id, "draft")
    pusher.sync(WEEK, push=True)
    assert cloud.calendar == {THU: {"r2"}}


def test_entries_deleted_by_user_drop_rows_without_error(tmp_path: Path) -> None:
    store, cloud, pusher = _setup(tmp_path)
    _standard(store)
    pusher.sync(WEEK, push=True)
    cloud.stored.clear()
    cloud.calendar.clear()
    cloud.calls.clear()
    pusher.sync(WEEK, push=False)
    assert "remove_items" not in cloud.calls and "calendar_remove" not in cloud.calls
    assert store.cookidoo_pushes(WEEK, EMAIL) == []
    assert store.get_meta(f"cookidoo_push_error:{WEEK.isoformat()}") is None


def test_failed_removal_keeps_the_row(tmp_path: Path) -> None:
    store, cloud, pusher = _setup(tmp_path)
    _standard(store)
    pusher.sync(WEEK, push=True)
    cloud.fail = {"remove_items": 1}
    pusher.sync(WEEK, push=False)
    assert [r.kind for r in store.cookidoo_pushes(WEEK, EMAIL)] == ["item"]
    assert _state(pusher) == "error"


def test_failure_midway_keeps_saved_rows_and_retry_finishes(tmp_path: Path) -> None:
    store, cloud, pusher = _setup(tmp_path)
    _plan(store, [(3, _recipe(store, "r1")), (5, _recipe(store, "r2"))])
    cloud.fail = {"calendar_add": 2}
    pusher.sync(WEEK, push=True)
    # r2 zapisany przed wysłaniem: gdyby jednak doszedł, mamy go czym usunąć
    assert [r.cookidoo_id for r in store.cookidoo_pushes(WEEK, EMAIL)] == ["r1", "r2"]
    assert pusher.status(WEEK) == PushStatus("error", "Cookidoo: bezpieczny komunikat")
    assert store.get_meta(f"cookidoo_push_sig:{WEEK.isoformat()}") is None
    cloud.fail = {}
    pusher.sync(WEEK, push=True)
    assert cloud.calendar == {THU: {"r1"}, SAT: {"r2"}}
    assert len(cloud.stored) == 1
    assert sorted(r.kind for r in store.cookidoo_pushes(WEEK, EMAIL)) == ["calendar", "calendar", "item"]
    assert _state(pusher) == "ok"


def test_past_days_are_left_alone(tmp_path: Path) -> None:
    store, cloud, pusher = _setup(tmp_path)
    plan_id = _standard(store)
    cloud.calendar = {MON: {"r1"}}
    store.add_cookidoo_push(WEEK, "calendar", "r1", recipe_id="1", day=MON, email=EMAIL)
    store.set_plan_status(plan_id, "draft")
    assert _state(pusher) is None
    pusher.sync(WEEK, push=True)
    assert cloud.calendar == {MON: {"r1"}}
    assert [r.day for r in store.cookidoo_pushes(WEEK, EMAIL)] == [MON.isoformat()]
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
    assert "add_items" not in cloud.calls and "items" not in cloud.calls


def test_returned_ids_that_existed_before_are_not_recorded(tmp_path: Path) -> None:
    store, cloud, pusher = _setup(tmp_path)
    _standard(store)
    cloud.stored = {"obcy": "Ryż"}
    cloud.add_items = lambda names: ["obcy"]  # type: ignore[method-assign]
    pusher.sync(WEEK, push=True)
    assert [r.kind for r in store.cookidoo_pushes(WEEK, EMAIL)] == ["calendar"]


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
    cloud.fail = {"items": cloud.calls.count("items") + 1}
    pusher.sync(WEEK, push=True)
    assert _state(pusher) == "error"


def test_has_removable_ignores_past_calendar_rows(tmp_path: Path) -> None:
    store, _, pusher = _setup(tmp_path)
    store.add_cookidoo_push(WEEK, "calendar", "r1", recipe_id="1", day=MON, email=EMAIL)
    assert not pusher.has_removable(WEEK)
    store.add_cookidoo_push(WEEK, "item", "i1", email=EMAIL)
    assert pusher.has_removable(WEEK)
    assert not pusher.has_removable(WEEK + timedelta(days=7))


# --- poprawki z przeglądu przed wydaniem ---------------------------------------------------------


@pytest.mark.parametrize("operation", ["add_items", "calendar_add"])
def test_write_applied_but_call_raised_is_not_duplicated_or_orphaned(tmp_path: Path, operation: str) -> None:
    store, cloud, pusher = _setup(tmp_path)
    _standard(store)
    cloud.stored = {"obcy": "Mleko"}
    cloud.lost = {operation}
    pusher.sync(WEEK, push=True)
    assert _state(pusher) == "error"
    pusher.sync(WEEK, push=True)
    assert sorted(cloud.stored.values()) == ["Mleko", "Ryż — 400 g"]
    assert cloud.calendar == {THU: {"r2"}}
    pusher.sync(WEEK, push=False)
    assert cloud.stored == {"obcy": "Mleko"}
    assert not any(cloud.calendar.values())


def test_lost_item_response_is_cleaned_by_undo_alone(tmp_path: Path) -> None:
    store, cloud, pusher = _setup(tmp_path)
    _plan(store, [(4, _recipe(store, "x", "respo"))])
    cloud.lost = {"add_items"}
    pusher.sync(WEEK, push=True)
    assert pusher.has_removable(WEEK)
    pusher.sync(WEEK, push=False)
    assert cloud.stored == {}
    assert not pusher.has_removable(WEEK)


def test_other_account_entries_are_never_removed(tmp_path: Path) -> None:
    store, cloud, pusher = _setup(tmp_path)
    _standard(store)
    pusher.sync(WEEK, push=True)
    other = replace(_settings(tmp_path), cookidoo_email="inna@example.org")
    second = FakeCloud()
    second.calendar = {THU: {"r2"}}
    second.stored = {"i1": "Chleb"}
    switched = CookidooPusher(store, other, second, today=lambda: TODAY)
    assert _state(switched) == "pending"
    switched.sync(WEEK, push=False)
    assert second.calendar == {THU: {"r2"}} and second.stored == {"i1": "Chleb"}


def test_failed_calendar_removal_keeps_the_row_for_retry(tmp_path: Path) -> None:
    store, cloud, pusher = _setup(tmp_path)
    _standard(store)
    pusher.sync(WEEK, push=True)
    cloud.fail = {"calendar_remove": 1}
    pusher.sync(WEEK, push=False)
    assert _state(pusher) == "error"
    assert "calendar" in [r.kind for r in store.cookidoo_pushes(WEEK, EMAIL)]
    pusher.sync(WEEK, push=False)
    assert not any(cloud.calendar.values()) and store.cookidoo_pushes(WEEK, EMAIL) == []


def test_concurrent_syncs_leave_one_set_of_items(tmp_path: Path) -> None:
    store, cloud, pusher = _setup(tmp_path)
    _standard(store)
    entered, release = threading.Event(), threading.Event()
    original = cloud.add_items

    def slow(names: list[str]) -> list[str]:
        entered.set()
        assert release.wait(5)
        return original(names)

    cloud.add_items = slow  # type: ignore[method-assign]
    first = threading.Thread(target=pusher.sync, args=(WEEK,), kwargs={"push": True})
    second = threading.Thread(target=pusher.sync, args=(WEEK,), kwargs={"push": True})
    first.start()
    assert entered.wait(5)
    second.start()
    second.join(0.2)
    release.set()
    first.join(5)
    second.join(5)
    assert len(cloud.stored) == 1


def test_restart_during_resync_does_not_keep_ok(tmp_path: Path) -> None:
    store, cloud, pusher = _setup(tmp_path)
    _standard(store)
    pusher.sync(WEEK, push=True)
    cloud.stored.clear()  # coś do dodania: niezmienionych pozycji nie wysyłamy ponownie
    cloud.error = KeyboardInterrupt()  # type: ignore[assignment]
    cloud.fail = {"add_items": 2}
    with pytest.raises(KeyboardInterrupt):
        pusher.sync(WEEK, push=True)
    assert _state(CookidooPusher(store, _settings(tmp_path), cloud, today=lambda: TODAY)) == "pending"


def test_cooking_day_is_first_remaining_meal_of_session(tmp_path: Path) -> None:
    store, cloud, pusher = _setup(tmp_path)
    rid = _recipe(store, "r1")
    # sesja od czwartku, ale posiłek czwartkowy wymieniony: gotowanie w piątek
    store.save_plan(
        WEEK,
        "approved",
        1,
        "{}",
        [NewPlanSession("lunch", rid, 3, 2)],
        [NewPlanMeal(4, "lunch", 0, 1.0, 1.0)],
    )
    pusher.sync(WEEK, push=True)
    assert cloud.calendar == {FRI: {"r1"}}


def test_nothing_to_send_is_not_reported_as_sent(tmp_path: Path) -> None:
    store, _, pusher = _setup(tmp_path)
    _plan(store, [(0, _recipe(store, "r1"))])  # tylko przeszły dzień
    pusher.sync(WEEK, push=True)
    assert _state(pusher) == "empty"


# --- różnicowa wysyłka i wspólna blokada ---------------------------------------------------------

RICE = "Ryż — 400 g"  # ``_standard``: dwie sesje z ryżem
RICE_ONE = "Ryż — 200 g"  # ``_two_ingredients``: jedna


def _two_ingredients(store: Store) -> int:
    """Cz: ryż, Pt: kasza (dwie pozycje listy)."""
    return _plan(store, [(3, _recipe(store, "r1")), (4, _recipe(store, "r2", ingredient="kasza"))])


def _item_ids(store: Store) -> list[str]:
    return sorted(r.cookidoo_id for r in store.cookidoo_pushes(WEEK, EMAIL) if r.kind == "item")


def test_unchanged_item_keeps_its_id_on_resync(tmp_path: Path) -> None:
    store, cloud, pusher = _setup(tmp_path)
    _standard(store)
    pusher.sync(WEEK, push=True)
    before = dict(cloud.stored)
    cloud.calls.clear()
    pusher.sync(WEEK, push=True)
    assert cloud.stored == before and _item_ids(store) == sorted(before)
    assert cloud.calls.count("items") == 1
    assert "add_items" not in cloud.calls and "remove_items" not in cloud.calls
    assert _state(pusher) == "ok"


def test_obsolete_item_is_removed_and_missing_added(tmp_path: Path) -> None:
    store, cloud, pusher = _setup(tmp_path)
    plan_id = _two_ingredients(store)
    pusher.sync(WEEK, push=True)
    kept = next(i for i, name in cloud.stored.items() if name == RICE_ONE)
    gone = next(i for i in cloud.stored if i != kept)
    store.replace_plan_contents(
        plan_id,
        [
            NewPlanSession("lunch", _recipe(store, "r1"), 3, 1),
            NewPlanSession("lunch", _recipe(store, "r3", ingredient="mleko"), 4, 1),
        ],
        [NewPlanMeal(3, "lunch", 0, 1.0, 1.0), NewPlanMeal(4, "lunch", 1, 1.0, 1.0)],
    )
    pusher.sync(WEEK, push=True)
    assert cloud.stored[kept] == RICE_ONE and gone not in cloud.stored
    assert sorted(cloud.stored.values()) == ["Mleko — 200 g", RICE_ONE]
    assert _item_ids(store) == sorted(cloud.stored)


def test_item_deleted_by_user_is_added_again_and_only_it(tmp_path: Path) -> None:
    store, cloud, pusher = _setup(tmp_path)
    _two_ingredients(store)
    pusher.sync(WEEK, push=True)
    kept = next(i for i, name in cloud.stored.items() if name == RICE_ONE)
    del cloud.stored[next(i for i in cloud.stored if i != kept)]
    pusher.sync(WEEK, push=True)
    assert cloud.stored[kept] == RICE_ONE and len(cloud.stored) == 2
    assert _item_ids(store) == sorted(cloud.stored)


@pytest.mark.parametrize(("ours", "expected"), [(2, 1), (1, 1), (0, 1)])
def test_equal_names_follow_multiplicity(tmp_path: Path, ours: int, expected: int) -> None:
    store, cloud, pusher = _setup(tmp_path)
    _standard(store)  # cel: jedna pozycja RICE
    for n in range(ours):
        cloud.stored[f"n{n}"] = RICE
        store.add_cookidoo_push(WEEK, "item", f"n{n}", email=EMAIL)
    pusher.sync(WEEK, push=True)
    assert list(cloud.stored.values()) == [RICE] * expected
    assert _item_ids(store) == sorted(cloud.stored)
    if ours:
        assert list(cloud.stored) == ["n0"]


def test_two_equal_target_names_add_only_the_missing_one(tmp_path: Path) -> None:
    store, cloud, pusher = _setup(tmp_path)
    _standard(store)
    pusher._item_names = lambda week, today: [RICE, RICE]  # type: ignore[method-assign]
    cloud.stored = {"n0": RICE}
    store.add_cookidoo_push(WEEK, "item", "n0", email=EMAIL)
    pusher.sync(WEEK, push=True)
    assert list(cloud.stored.values()) == [RICE, RICE] and "n0" in cloud.stored
    assert _item_ids(store) == sorted(cloud.stored)


def test_users_item_with_same_name_is_neither_ours_nor_removed(tmp_path: Path) -> None:
    store, cloud, pusher = _setup(tmp_path)
    _standard(store)
    cloud.stored = {"obcy": RICE}
    pusher.sync(WEEK, push=True)
    assert list(cloud.stored.values()) == [RICE, RICE]
    assert "obcy" not in _item_ids(store) and len(_item_ids(store)) == 1
    pusher.sync(WEEK, push=True)
    assert len(cloud.stored) == 2
    pusher.sync(WEEK, push=False)
    assert cloud.stored == {"obcy": RICE}


def test_sync_waits_for_busy_cloud_lock(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    store, cloud, lock = Store(settings.db_path), FakeCloud(), threading.Lock()
    pusher = CookidooPusher(store, settings, cloud, today=lambda: TODAY, cloud_lock=lock)
    _standard(store)
    run = pusher.submit(WEEK, push=True)
    thread = threading.Thread(target=run, daemon=True)
    with lock:
        thread.start()
        thread.join(0.3)
        assert thread.is_alive() and cloud.opened == 0
        assert _state(pusher) == "sending"
    thread.join(5)
    assert not thread.is_alive()
    assert _state(pusher) == "ok" and list(cloud.stored.values()) == [RICE]
    assert lock.acquire(blocking=False)


def test_queued_syncs_follow_the_latest_request_regardless_of_order(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    store, cloud = Store(settings.db_path), FakeCloud()
    pusher = CookidooPusher(store, settings, cloud, today=lambda: TODAY)
    _standard(store)
    first = pusher.submit(WEEK, push=True)
    undo = pusher.submit(WEEK, push=False)
    again = pusher.submit(WEEK, push=True)
    for run in (first, again, undo):  # cofnięcie startuje ostatnie
        run()
    assert _state(pusher) == "ok" and list(cloud.stored.values()) == [RICE]
