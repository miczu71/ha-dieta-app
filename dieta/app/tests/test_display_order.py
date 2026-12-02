"""Kolejność wyświetlania slotów w ciągu dnia (DISPLAY_SLOTS), nie losowania planera (SLOTS)."""

import re
from datetime import date
from pathlib import Path

from fastapi.testclient import TestClient
from test_web_plan import _demo, _recipe

from dieta import plan_service as svc
from dieta import realization as rz
from dieta.planner import DISPLAY_SLOTS, SLOT_NAMES_PL, SLOTS
from dieta.settings import Settings
from dieta.store import RecipeMeta, Store
from dieta.web.app import create_app, enabled_slots

WEEK = date(2026, 11, 23)  # poniedziałek
TODAY = date(2026, 11, 25)  # środa
PCT = {
    "slot_breakfast_pct": 20,
    "slot_lunch_pct": 30,
    "slot_dinner_pct": 25,
    "slot_snack1_pct": 10,
    "slot_snack2_pct": 15,
}


def _settings(tmp_path: Path) -> Settings:
    return Settings(data_dir=tmp_path, log_level="info", dev=True, **PCT)  # type: ignore[arg-type]


def _snack_setup(tmp_path: Path) -> tuple[Store, Settings]:
    """Plan z przekąskami (kategoria „snack” → snack1/snack2), zatwierdzony."""
    settings = _settings(tmp_path)
    store = Store(settings.db_path)
    _demo(store, (1, 2))
    for i in range(4):
        store.upsert_recipe(
            _recipe(f"snack{i}", f"Przekąska {i}", 150.0 + 10 * i),
            RecipeMeta("snack", 3, True, "rule"),
        )
    svc.generate(store, settings, WEEK, seed=1)
    svc.approve(store, WEEK)
    return store, settings


def test_display_slots_is_a_reordering_and_slots_is_untouched() -> None:
    assert DISPLAY_SLOTS == ("breakfast", "snack1", "lunch", "snack2", "dinner")
    assert SLOTS == ("breakfast", "lunch", "dinner", "snack1", "snack2")


def test_enabled_slots_follows_display_order(tmp_path: Path) -> None:
    assert enabled_slots(_settings(tmp_path)) == list(DISPLAY_SLOTS)


def test_own_slots_in_day_log_follow_display_order(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    store = Store(settings.db_path)
    _demo(store, (1, 2))
    store.set_own_slots(1, ["dinner", "lunch", "snack1"])
    store.set_own_slots(2, ["snack1"])
    log = rz.day_log(store, settings, WEEK, TODAY)
    assert [(o.slot, o.person_id) for o in log.own] == [
        ("snack1", 1),
        ("snack1", 2),
        ("lunch", 1),
        ("dinner", 1),
    ]


def test_plan_view_and_day_log_meals_follow_display_order(tmp_path: Path) -> None:
    store, settings = _snack_setup(tmp_path)
    view = svc.view(store, settings, WEEK)
    seen: set[str] = set()
    for day in view.days:
        slots = [m.slot for m in day.meals]
        seen.update(slots)
        assert slots == sorted(slots, key=DISPLAY_SLOTS.index)
        log = rz.day_log(store, settings, day.date, TODAY)
        logged = [m.slot for m in log.meals]
        assert logged == sorted(logged, key=DISPLAY_SLOTS.index)
    assert {"snack1", "lunch"} <= seen  # przekąska przed obiadem tylko w tym porządku


def test_dzis_page_meals_follow_display_order(tmp_path: Path) -> None:
    _store, settings = _snack_setup(tmp_path)
    client = TestClient(
        create_app(settings, sync_runner=lambda: 0, crawl_runner=lambda src: {}),
        follow_redirects=False,
    )
    html = client.get(f"/dzis?dzien={WEEK.isoformat()}").text
    section = html[html.index('aria-label="Posiłki dnia"') :]
    order = [SLOT_NAMES_PL[s] for s in DISPLAY_SLOTS]
    found = [
        label for label in re.findall(r'dz-eyebrow">([^<·]+?)\s*(?:·|</span>)', section) if label in order
    ]
    assert SLOT_NAMES_PL["snack1"] in found and SLOT_NAMES_PL["lunch"] in found
    assert found == sorted(found, key=order.index)
