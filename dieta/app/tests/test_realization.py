from datetime import date, timedelta
from pathlib import Path

import pytest
from test_web_plan import _demo

from dieta import plan_service as svc
from dieta import realization as rz
from dieta.settings import Settings
from dieta.store import ActivityDay, GarminAccount, NewPlanMeal, NewPlanSession, Store

WEEK = date(2026, 11, 23)  # poniedziałek
TODAY = date(2026, 11, 25)  # środa


def _setup(
    tmp_path: Path, *, approve: bool = True, people: tuple[int, ...] = (1, 2)
) -> tuple[Store, Settings]:
    settings = Settings(
        data_dir=tmp_path, log_level="info", dev=True, person_1_name="Ala", person_2_name="Olek"
    )
    store = Store(settings.db_path)
    _demo(store, people)
    svc.generate(store, settings, WEEK, seed=1)
    if approve:
        svc.approve(store, WEEK)
    return store, settings


def _meal(store: Store, day: date, slot: str):  # type: ignore[no-untyped-def]
    plan = store.plan(WEEK)
    assert plan is not None
    return next(m for m in store.plan_meals(plan.id) if m.day == day.weekday() and m.slot == slot)


def test_eaten_stores_snapshot_from_recipe(tmp_path: Path) -> None:
    store, settings = _setup(tmp_path)
    out = rz.mark(store, settings, WEEK, 1, "lunch", "eaten", TODAY)
    assert out.notice == rz.NOTICE_OK
    (row,) = store.meal_log(WEEK, WEEK)
    portions = _meal(store, WEEK, "lunch").p1_portions
    assert row.status == "eaten"
    assert row.portions == portions
    assert row.title.startswith("Danie lunch")
    assert portions is not None
    # przepisy demo: kcal 380..410 na porcję, białko 25, tłuszcz 12, węgle 40
    assert row.kcal == pytest.approx(portions * 380, abs=portions * 40)
    assert row.protein == pytest.approx(portions * 25)
    assert row.fat == pytest.approx(portions * 12)
    assert row.carbs == pytest.approx(portions * 40)


def test_overwrite_and_clear(tmp_path: Path) -> None:
    store, settings = _setup(tmp_path)
    rz.mark(store, settings, WEEK, 1, "lunch", "eaten", TODAY)
    rz.mark(store, settings, WEEK, 1, "lunch", "skipped", TODAY)
    (row,) = store.meal_log(WEEK, WEEK)
    assert (row.status, row.kcal, row.protein) == ("skipped", 0.0, None)
    assert rz.clear(store, WEEK, 1, "lunch", TODAY).notice == rz.NOTICE_OK
    assert store.meal_log(WEEK, WEEK) == []
    assert rz.clear(store, WEEK, 1, "lunch", TODAY).notice == rz.NOTICE_OK


def test_snapshot_survives_plan_change(tmp_path: Path) -> None:
    store, settings = _setup(tmp_path)
    rz.mark(store, settings, WEEK, 1, "lunch", "eaten", TODAY)
    before = rz.day_log(store, settings, WEEK, TODAY).people[0]
    plan = store.plan(WEEK)
    assert plan is not None
    # wymiana sesji: ten sam slot dostaje inny przepis, stary plan_meal znika
    store.replace_plan_contents(
        plan.id,
        [NewPlanSession("lunch", 1, 0, 1)],
        [NewPlanMeal(0, "lunch", 0, 1.0, 1.0)],
    )
    after = rz.day_log(store, settings, WEEK, TODAY).people[0]
    assert before is not None and after is not None
    assert after.eaten_kcal == before.eaten_kcal > 0
    assert rz.week_balance(store, settings, WEEK, TODAY).people[0].eaten_kcal == before.eaten_kcal  # type: ignore[union-attr]


def test_window(tmp_path: Path) -> None:
    store, settings = _setup(tmp_path)
    assert rz.mark(store, settings, TODAY - timedelta(days=1), 1, "lunch", "skipped", TODAY).notice == "ok"
    assert (
        rz.mark(store, settings, TODAY - timedelta(days=8), 1, "lunch", "skipped", TODAY).notice
        == "out_of_window"
    )
    assert (
        rz.mark(store, settings, TODAY + timedelta(days=1), 1, "lunch", "skipped", TODAY).notice
        == "out_of_window"
    )
    assert rz.clear(store, TODAY + timedelta(days=1), 1, "lunch", TODAY).notice == "out_of_window"


def test_draft_and_no_plan(tmp_path: Path) -> None:
    store, settings = _setup(tmp_path, approve=False)
    assert rz.mark(store, settings, WEEK, 1, "lunch", "eaten", TODAY).notice == rz.NOTICE_NOT_APPROVED
    assert store.meal_log(WEEK, WEEK) == []
    prev = WEEK - timedelta(days=3)  # niedziela poprzedniego tygodnia, bez planu
    assert rz.mark(store, settings, prev, 1, "lunch", "eaten", TODAY).notice == rz.NOTICE_NO_PLAN
    assert rz.day_log(store, settings, WEEK, TODAY).editable is False


def test_person_without_portions_is_no_meal(tmp_path: Path) -> None:
    store, settings = _setup(tmp_path, people=(1,))
    assert rz.mark(store, settings, WEEK, 1, "lunch", "eaten", TODAY).notice == "ok"
    assert rz.mark(store, settings, WEEK, 2, "lunch", "eaten", TODAY).notice == rz.NOTICE_NO_MEAL
    assert rz.mark(store, settings, WEEK, 1, "snack1", "eaten", TODAY).notice == rz.NOTICE_NO_MEAL


@pytest.mark.parametrize(
    "kwargs",
    [
        {"status": "bogus"},
        {"person_id": 3},
        {"slot": "brunch"},
        {"status": "substitute"},
        {"status": "substitute", "name": "  ", "kcal": 100.0},
        {"status": "substitute", "name": "x" * 81, "kcal": 100.0},
        {"status": "substitute", "name": "Kanapka"},
        {"status": "substitute", "name": "Kanapka", "kcal": -1.0},
        {"status": "substitute", "name": "Kanapka", "kcal": 5001.0},
        {"status": "substitute", "name": "Kanapka", "kcal": float("nan")},
        {"status": "substitute", "name": "Kanapka", "kcal": 100.0, "protein": 1001.0},
        {"status": "substitute", "name": "Kanapka", "kcal": 100.0, "fat": -2.0},
    ],
)
def test_bad_input_writes_nothing(tmp_path: Path, kwargs: dict[str, object]) -> None:
    store, settings = _setup(tmp_path)
    args: dict[str, object] = {"person_id": 1, "slot": "lunch", "status": "eaten"}
    args.update(kwargs)
    out = rz.mark(store, settings, WEEK, today=TODAY, **args)  # type: ignore[arg-type]
    assert out.notice == rz.NOTICE_BAD
    assert store.meal_log(WEEK, WEEK) == []


def test_substitute_keeps_planned_recipe_and_values(tmp_path: Path) -> None:
    store, settings = _setup(tmp_path)
    out = rz.mark(
        store, settings, WEEK, 2, "dinner", "substitute", TODAY, name=" Kanapka ", kcal=450.0, protein=20.0
    )
    assert out.notice == "ok"
    (row,) = store.meal_log(WEEK, WEEK)
    assert (row.title, row.kcal, row.protein, row.fat) == ("Kanapka", 450.0, 20.0, None)
    assert row.recipe_id is not None
    assert row.portions == _meal(store, WEEK, "dinner").p2_portions


def test_day_balance_and_unanswered(tmp_path: Path) -> None:
    store, settings = _setup(tmp_path)
    day = WEEK
    log0 = rz.day_log(store, settings, day, TODAY)
    assert len(log0.meals) == 3
    assert log0.people[0] is not None and log0.people[0].unanswered == 3
    assert log0.people[0].eaten_kcal == 0
    rz.mark(store, settings, day, 1, "breakfast", "eaten", TODAY)
    rz.mark(store, settings, day, 1, "lunch", "skipped", TODAY)
    rz.mark(store, settings, day, 1, "dinner", "substitute", TODAY, name="Pizza", kcal=700.0)
    log = rz.day_log(store, settings, day, TODAY)
    p1, p2 = log.people
    assert p1 is not None and p2 is not None
    portions = _meal(store, day, "breakfast").p1_portions
    assert portions is not None
    assert p1.unanswered == 0
    assert (
        p1.eaten_kcal == pytest.approx(portions * 300, abs=portions * 40 + 700 + 1) and p1.eaten_kcal >= 700
    )
    assert p1.eaten_protein == pytest.approx(portions * 25)  # tylko eaten; zamiennik bez makro
    assert p2.unanswered == 3 and p2.eaten_kcal == 0
    assert log.editable is True
    by_slot = {m.slot: m for m in log.meals}
    assert by_slot["lunch"].per_person[0].status == "skipped"  # type: ignore[union-attr]
    assert by_slot["dinner"].per_person[0].sub_name == "Pizza"  # type: ignore[union-attr]
    assert by_slot["lunch"].per_person[1].status is None  # type: ignore[union-attr]
    assert rz.unanswered_for(store, day, TODAY) == {1: 0, 2: 3}
    assert rz.unanswered_for(store, TODAY + timedelta(days=1), TODAY) == {1: 0, 2: 0}


def test_day_log_without_profile_has_no_person(tmp_path: Path) -> None:
    store, settings = _setup(tmp_path, people=(1,))
    assert rz.day_log(store, settings, WEEK, TODAY).people[1] is None


def test_week_balance_targets_only_up_to_today_and_leftovers(tmp_path: Path) -> None:
    store, settings = _setup(tmp_path)
    plan = store.plan(WEEK)
    assert plan is not None
    multi = {s.recipe_id for s in store.plan_sessions(plan.id) if s.days > 1}
    assert multi, "demo plan powinien mieć sesje wielodniowe"
    lunch_portions = _meal(store, WEEK, "lunch").p1_portions
    rz.mark(store, settings, WEEK, 1, "lunch", "skipped", TODAY)
    rz.mark(store, settings, WEEK, 1, "dinner", "substitute", TODAY, name="Pizza", kcal=600.0)
    bal = rz.week_balance(store, settings, WEEK, TODAY)
    p1 = bal.people[0]
    assert p1 is not None and bal.plan_status == "approved"
    assert len(p1.days) == 7
    assert [d.future for d in p1.days] == [False, False, False, True, True, True, True]
    target = p1.days[0].target_kcal
    assert p1.target_kcal == pytest.approx(3 * target)
    assert p1.eaten_kcal == 600.0
    dinner_portions = _meal(store, WEEK, "dinner").p1_portions
    assert lunch_portions is not None and dinner_portions is not None
    assert p1.leftover_portions == pytest.approx(lunch_portions + dinner_portions)
    # bez odpowiedzi: dni <= dziś (3 dni x 3 posiłki) minus 2 odhaczone
    assert p1.unanswered == 9 - 2
    assert bal.prev_week == WEEK - timedelta(days=7) and bal.next_week == WEEK + timedelta(days=7)
    assert p1.days[0].name == "Pn"


def test_week_balance_without_plan(tmp_path: Path) -> None:
    store, settings = _setup(tmp_path)
    bal = rz.week_balance(store, settings, WEEK + timedelta(days=7), WEEK + timedelta(days=7))
    assert bal.plan_status is None
    assert bal.people[0] is not None and bal.people[0].leftover_portions == 0
    assert bal.people[0].unanswered == 0


def _own_setup(tmp_path: Path, *, approve: bool = True) -> tuple[Store, Settings]:
    """Osoba 1 je własne śniadanie (plan wygenerowany już z tym ustawieniem)."""
    settings = Settings(data_dir=tmp_path, log_level="info", dev=True)
    store = Store(settings.db_path)
    _demo(store, (1, 2))
    store.set_own_slots(1, ["breakfast"])
    svc.generate(store, settings, WEEK, seed=1)
    if approve:
        svc.approve(store, WEEK)
    return store, settings


def test_own_slot_counts_as_unanswered_only_in_approved_week(tmp_path: Path) -> None:
    store, settings = _own_setup(tmp_path)
    assert rz.unanswered_for(store, WEEK, TODAY) == {1: 3, 2: 3}
    log = rz.day_log(store, settings, WEEK, TODAY)
    (own,) = log.own
    assert (own.person_id, own.slot, own.own, own.status) == (1, "breakfast", True, None)
    p1 = log.people[0]
    assert p1 is not None and p1.unanswered == 3
    assert own.budget_kcal == pytest.approx(p1.target_kcal * settings.slot_breakfast_pct / 100)
    week = rz.week_balance(store, settings, WEEK, TODAY).people[0]
    assert week is not None and week.unanswered == 9

    assert rz.mark(store, settings, WEEK, 1, "breakfast", "skipped", TODAY).notice == "ok"
    assert rz.unanswered_for(store, WEEK, TODAY) == {1: 2, 2: 3}

    plan = store.plan(WEEK)
    assert plan is not None
    store.set_plan_status(plan.id, "draft")
    assert rz.unanswered_for(store, WEEK + timedelta(days=1), TODAY) == {1: 0, 2: 0}


def test_own_slot_without_plan_skip_and_clear(tmp_path: Path) -> None:
    store, settings = _own_setup(tmp_path)
    day = WEEK - timedelta(days=3)  # tydzień bez planu: sloty własne z profilu
    assert [(o.person_id, o.slot) for o in rz.day_log(store, settings, day, TODAY).own] == [(1, "breakfast")]
    assert rz.mark(store, settings, day, 1, "breakfast", "skipped", TODAY).notice == "ok"
    (row,) = store.meal_log(day, day)
    assert (row.status, row.recipe_id, row.title, row.kcal) == ("skipped", None, "śniadanie", 0.0)
    assert rz.mark(store, settings, day, 1, "breakfast", "eaten", TODAY).notice == rz.NOTICE_NO_PLAN
    assert rz.mark(store, settings, day, 2, "breakfast", "skipped", TODAY).notice == rz.NOTICE_NO_PLAN
    assert rz.clear(store, day, 1, "breakfast", TODAY).notice == "ok"
    assert store.meal_log(day, day) == []


def test_entry_target_rules(tmp_path: Path) -> None:
    store, settings = _own_setup(tmp_path, approve=False)
    assert rz.entry_target(store, settings, WEEK, 1, "breakfast", TODAY) == ("ok", rz.Target())
    assert rz.entry_target(store, settings, WEEK, 1, "lunch", TODAY)[0] == rz.NOTICE_NOT_APPROVED
    assert rz.entry_target(store, settings, WEEK, 1, "przekaska", TODAY) == ("ok", rz.Target())
    old = TODAY - timedelta(days=8)
    assert rz.entry_target(store, settings, old, 1, "przekaska", TODAY)[0] == rz.NOTICE_OUT_OF_WINDOW
    assert rz.entry_target(store, settings, WEEK, 1, "przekaska", TODAY, snack_id=7)[0] == rz.NOTICE_BAD
    svc.approve(store, WEEK)
    notice, target = rz.entry_target(store, settings, WEEK, 2, "breakfast", TODAY)
    assert notice == "ok" and target is not None
    assert target.recipe_id is not None
    assert target.portions == _meal(store, WEEK, "breakfast").p2_portions
    assert rz.entry_target(store, settings, WEEK, 2, "snack1", TODAY)[0] == rz.NOTICE_NO_MEAL


def test_logged_row_stays_visible_after_own_mode_off(tmp_path: Path) -> None:
    store, settings = _own_setup(tmp_path)
    day = WEEK - timedelta(days=3)
    rz.mark(store, settings, day, 1, "breakfast", "skipped", TODAY)
    store.set_own_slots(1, [])
    (row,) = rz.day_log(store, settings, day, TODAY).own
    assert (row.own, row.status, row.budget_kcal) == (False, "skipped", None)


def _activity(
    day: date,
    total: int | None = 2400,
    *,
    complete: bool = True,
    wellness: bool = True,
    until: str | None = None,
    steps: int | None = 9000,
    minutes: int | None = 45,
    goal: int | None = None,
) -> ActivityDay:
    return ActivityDay(day, total, None, None, steps, minutes, wellness, until, complete, 0, goal)


def _link(store: Store, person_id: int = 1, status: str = "linked") -> None:
    store.save_garmin_account(
        GarminAccount(person_id, "SYNTH-KEY", None, None, status, None, None)  # type: ignore[arg-type]
    )


def test_garmin_fields_empty_without_account(tmp_path: Path) -> None:
    store, settings = _setup(tmp_path)
    store.upsert_activity_days(1, [_activity(WEEK), _activity(TODAY, complete=False)])
    for day in (WEEK, TODAY):
        p1 = rz.day_log(store, settings, day, TODAY).people[0]
        assert p1 is not None
        assert (p1.garmin, p1.burned_kcal, p1.burned_partial) == (False, None, False)
        assert (p1.burned_until, p1.steps, p1.active_minutes) == (None, None, None)
    week = rz.week_balance(store, settings, WEEK, TODAY).people[0]
    assert week is not None
    assert (week.garmin, week.burned_kcal, week.burned_eaten_kcal, week.burned_days) == (False, None, 0, 0)
    assert all(d.burned_kcal is None for d in week.days)


def test_garmin_closed_day_and_second_person_untouched(tmp_path: Path) -> None:
    store, settings = _setup(tmp_path)
    _link(store)
    store.upsert_activity_days(1, [_activity(WEEK, until="2026-11-23T23:59:00", steps=0, minutes=0)])
    store.upsert_activity_days(2, [_activity(WEEK)])
    p1, p2 = rz.day_log(store, settings, WEEK, TODAY).people
    assert p1 is not None and p2 is not None
    assert (p1.garmin, p1.burned_kcal, p1.burned_partial, p1.burned_until) == (True, 2400, False, None)
    assert (p1.steps, p1.active_minutes) == (0, 0)
    assert (p2.garmin, p2.burned_kcal) == (False, None)
    w1, w2 = rz.week_balance(store, settings, WEEK, TODAY).people
    assert w1 is not None and w2 is not None
    assert [d.burned_kcal for d in w1.days] == [2400, None, None, None, None, None, None]
    assert (w2.garmin, w2.burned_kcal, w2.burned_days) == (False, None, 0)


@pytest.mark.parametrize(("wellness", "expected"), [(True, 7500), (False, None)])
def test_garmin_steps_goal_follows_steps(tmp_path: Path, wellness: bool, expected: int | None) -> None:
    store, settings = _setup(tmp_path)
    _link(store)
    store.upsert_activity_days(1, [_activity(WEEK, wellness=wellness, goal=7500)])
    p1, p2 = rz.day_log(store, settings, WEEK, TODAY).people
    assert p1 is not None and p2 is not None
    assert (p1.steps_goal, p2.steps_goal) == (expected, None)


def test_garmin_account_without_rows(tmp_path: Path) -> None:
    store, settings = _setup(tmp_path)
    _link(store)
    p1 = rz.day_log(store, settings, WEEK, TODAY).people[0]
    assert p1 is not None and (p1.garmin, p1.burned_kcal, p1.steps) == (True, None, None)
    week = rz.week_balance(store, settings, WEEK, TODAY).people[0]
    assert week is not None
    assert (week.garmin, week.burned_kcal, week.burned_eaten_kcal, week.burned_days) == (True, None, 0, 0)


@pytest.mark.parametrize(
    ("until", "expected"),
    [
        ("2026-11-25T14:30:00", "14:30"),
        ("2026-11-25 23:00 +01", "23:00"),
        ("2026-11-25T08:05:00.0", "08:05"),
        ("smiec", None),
        ("2026-11-25T99:00:00", None),
        ("14:30", None),
        (None, None),
    ],
)
def test_garmin_partial_day_until(tmp_path: Path, until: str | None, expected: str | None) -> None:
    store, settings = _setup(tmp_path)
    _link(store)
    store.upsert_activity_days(1, [_activity(TODAY, 1100, complete=False, until=until)])
    p1 = rz.day_log(store, settings, TODAY, TODAY).people[0]
    assert p1 is not None
    assert (p1.burned_kcal, p1.burned_partial, p1.burned_until) == (1100, True, expected)


@pytest.mark.parametrize(("total", "wellness"), [(2400, False), (None, True), (0, True)])
def test_garmin_row_without_data(tmp_path: Path, total: int | None, wellness: bool) -> None:
    store, settings = _setup(tmp_path)
    _link(store)
    store.upsert_activity_days(
        1, [_activity(WEEK, total, wellness=wellness, complete=False, until="2026-11-23T10:00:00")]
    )
    p1 = rz.day_log(store, settings, WEEK, TODAY).people[0]
    assert p1 is not None
    assert (p1.burned_kcal, p1.burned_partial, p1.burned_until) == (None, False, None)
    assert (p1.steps, p1.active_minutes) == (None, None)
    week = rz.week_balance(store, settings, WEEK, TODAY).people[0]
    assert week is not None and (week.burned_kcal, week.burned_days) == (None, 0)


def test_garmin_week_sums_only_closed_days_with_data(tmp_path: Path) -> None:
    store, settings = _setup(tmp_path)
    _link(store, status="reconnect")  # stare dane nadal widoczne
    tuesday = WEEK + timedelta(days=1)
    rz.mark(store, settings, WEEK, 1, "dinner", "substitute", TODAY, name="Pizza", kcal=600.0)
    rz.mark(store, settings, tuesday, 1, "dinner", "substitute", TODAY, name="Pizza", kcal=700.0)
    rz.mark(store, settings, TODAY, 1, "dinner", "substitute", TODAY, name="Pizza", kcal=800.0)
    store.upsert_activity_days(
        1,
        [
            _activity(WEEK, 2400),
            _activity(tuesday, 1500, complete=False),  # przeszły, niedomknięty
            _activity(TODAY, 900),  # dziś, nawet z complete
            _activity(TODAY + timedelta(days=1), 100),
        ],
    )
    week = rz.week_balance(store, settings, WEEK, TODAY).people[0]
    assert week is not None
    assert [d.burned_kcal for d in week.days] == [2400, None, None, None, None, None, None]
    assert (week.burned_kcal, week.burned_eaten_kcal, week.burned_days) == (2400, 600.0, 1)
    assert week.eaten_kcal == 2100.0
    past = rz.day_log(store, settings, tuesday, TODAY).people[0]
    assert past is not None and (past.burned_kcal, past.burned_partial) == (1500, True)


def test_garmin_week_difference_skips_days_without_eaten(tmp_path: Path) -> None:
    store, settings = _setup(tmp_path)
    _link(store)
    tuesday = WEEK + timedelta(days=1)
    rz.mark(store, settings, tuesday, 1, "dinner", "substitute", TODAY, name="Pizza", kcal=700.0)
    store.upsert_activity_days(1, [_activity(WEEK, 2400)])
    week = rz.week_balance(store, settings, WEEK, TODAY).people[0]
    assert week is not None
    assert week.days[0].burned_kcal == 2400
    assert (week.burned_kcal, week.burned_eaten_kcal, week.burned_days) == (None, 0, 0)
    store.upsert_activity_days(1, [_activity(tuesday, 2000)])
    week = rz.week_balance(store, settings, WEEK, TODAY).people[0]
    assert week is not None
    assert (week.burned_kcal, week.burned_eaten_kcal, week.burned_days) == (2000, 700.0, 1)
