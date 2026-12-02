import dataclasses
import json
from datetime import date
from pathlib import Path

import pytest

from dieta import plan_service as svc
from dieta.settings import Settings
from dieta.sources.base import RawIngredient, Recipe
from dieta.store import NewPlanMeal, NewPlanSession, Profile, RecipeMeta, Store

WEEK = date(2026, 11, 23)  # poniedziałek
PREV_WEEK = date(2026, 11, 16)


def _recipe(sid: str, title: str, kcal: float = 400.0, names: tuple[str, ...] = ("ryż", "kurczak")) -> Recipe:
    return Recipe(
        source="respo",
        source_id=sid,
        title=title,
        url=f"https://example.org/{sid}",
        image=None,
        servings=2,
        kcal=kcal,
        protein=25,
        carbs=40,
        fat=12,
        minutes=30,
        tags=(),
        category_hint=None,
        ingredients=tuple(RawIngredient(f"1 {n}", 1, None, n) for n in names),
    )


def _profile(person_id: int) -> Profile:
    return Profile(
        person_id, "f", date(date.today().year - 30, 1, 1), 165.0, 2, "maintain", 0.0, None, None, 0.3
    )


def _setup(tmp_path: Path, people: tuple[int, ...] = (1, 2)) -> tuple[Store, Settings, list[int]]:
    settings = Settings(data_dir=tmp_path, log_level="info", dev=True)
    store = Store(settings.db_path)
    for pid in people:
        store.save_profile(_profile(pid))
        store.add_weight(pid, date(2026, 11, 1), 70.0)
    ids: list[int] = []
    layout = (
        ("lunch", 4, 380.0),
        ("dinner", 4, 420.0),
        ("breakfast", 2, 300.0),
    )
    for category, count, kcal in layout:
        for i in range(count):
            rid = store.upsert_recipe(
                _recipe(f"{category}{i}", f"{category} {i}", kcal + 10 * i),
                RecipeMeta(category, 3, True, "rule"),
            )
            ids.append(rid)
    return store, settings, ids


def test_monday_of_normalizes_any_day_and_bad_input() -> None:
    assert svc.monday_of("2026-11-25", date(2026, 11, 1)) == WEEK
    assert svc.monday_of("2026-11-23", date(2026, 11, 1)) == WEEK
    assert svc.monday_of("", WEEK) == WEEK
    assert svc.monday_of("nie-data", WEEK) == WEEK


def test_pool_skips_dismissed_and_uncategorized(tmp_path: Path) -> None:
    store, settings, ids = _setup(tmp_path, people=())
    store.set_flag(ids[0], "dismissed", True)
    store.upsert_recipe(_recipe("bez", "Bez kategorii", 300.0), RecipeMeta(None, None, None, "pending"))
    pool = svc.build_pool(store, settings)
    got = {c.id for c in pool.items}
    assert ids[0] not in got
    assert ids[1] in got
    assert all(c.title != "Bez kategorii" for c in pool.items)
    assert all(not c.dismissed for c in pool.items)


def test_pool_keeps_dismissed_plan_recipe_for_swaps(tmp_path: Path) -> None:
    store, settings, ids = _setup(tmp_path, people=())
    store.set_flag(ids[0], "dismissed", True)
    pool = svc.build_pool(store, settings, extra_ids=[ids[0]])
    dismissed = [c for c in pool.items if c.id == ids[0]]
    assert len(dismissed) == 1 and dismissed[0].dismissed


def test_generate_save_read_roundtrip(tmp_path: Path) -> None:
    store, settings, _ = _setup(tmp_path)
    out = svc.generate(store, settings, WEEK, seed=1)
    assert out.notice == svc.NOTICE_GENERATED
    plan = store.plan(WEEK)
    assert plan is not None and plan.status == "draft"
    view = svc.view(store, settings, WEEK)
    meals = [m for d in view.days for m in d.meals]
    assert meals, "plan z danych demo nie ma posiłków"
    assert all(m.p1 is not None and 0.6 <= m.p1 <= 1.8 for m in meals)
    assert view.has_target == (True, True)
    assert all(m.session_days >= 1 for m in meals)


def _meal_keys(store: Store) -> list[tuple[int, str, int, float | None]]:
    plan = store.plan(WEEK)
    assert plan is not None
    sessions = {s.id: s for s in store.plan_sessions(plan.id)}
    return [
        (m.day, m.slot, sessions[m.session_id].recipe_id, m.p1_portions) for m in store.plan_meals(plan.id)
    ]


def test_generation_is_deterministic_for_same_seed(tmp_path: Path) -> None:
    store, settings, _ = _setup(tmp_path)
    svc.generate(store, settings, WEEK, seed=7)
    first = _meal_keys(store)
    svc.generate(store, settings, WEEK, seed=7)
    assert first == _meal_keys(store)


def test_no_profiles_means_no_plan(tmp_path: Path) -> None:
    store, settings, _ = _setup(tmp_path, people=())
    assert svc.generate(store, settings, WEEK).notice == svc.NOTICE_NO_PROFILES
    assert store.plan(WEEK) is None


def test_one_person_only_plans_for_that_person(tmp_path: Path) -> None:
    store, settings, _ = _setup(tmp_path, people=(2,))
    assert svc.generate(store, settings, WEEK, seed=3).notice == svc.NOTICE_GENERATED
    view = svc.view(store, settings, WEEK)
    assert view.has_target == (False, True)
    assert all(m.p1 is None and m.p2 is not None for d in view.days for m in d.meals)


def test_undo_restores_previous_contents(tmp_path: Path) -> None:
    store, settings, _ = _setup(tmp_path)
    svc.generate(store, settings, WEEK, seed=1)
    plan = store.plan(WEEK)
    assert plan is not None
    before = (store.plan_sessions(plan.id), store.plan_meals(plan.id))
    session = store.plan_sessions(plan.id)[0]
    svc.swap_session(store, settings, WEEK, session.id, "random")
    assert svc.undo(store, WEEK).notice == svc.NOTICE_UNDONE
    assert (store.plan_sessions(plan.id), store.plan_meals(plan.id)) == before
    assert svc.undo(store, WEEK).notice == svc.NOTICE_NOTHING_TO_UNDO


def _contents(store: Store) -> tuple[str, object, object]:
    plan = store.plan(WEEK)
    assert plan is not None
    return plan.status, store.plan_sessions(plan.id), store.plan_meals(plan.id)


def test_undo_after_approve_returns_plan_to_draft(tmp_path: Path) -> None:
    store, settings, _ = _setup(tmp_path)
    svc.generate(store, settings, WEEK, seed=1)
    draft = _contents(store)
    svc.approve(store, WEEK)
    assert svc.undo(store, WEEK).notice == svc.NOTICE_APPROVAL_UNDONE
    assert _contents(store)[0] == "draft"
    assert len(_contents(store)[2]) == len(draft[2])  # type: ignore[arg-type]
    assert svc.undo(store, WEEK).notice == svc.NOTICE_NOTHING_TO_UNDO


def test_undo_of_approved_plan_without_snapshot_only_changes_status(tmp_path: Path) -> None:
    store, settings, _ = _setup(tmp_path)
    svc.generate(store, settings, WEEK, seed=1)
    plan = store.plan(WEEK)
    assert plan is not None
    store.set_plan_status(plan.id, "approved")  # jak plan zatwierdzony przed 0.10.0
    before = _contents(store)
    assert svc.undo(store, WEEK).notice == svc.NOTICE_APPROVAL_UNDONE
    assert _contents(store) == ("draft", before[1], before[2])
    assert svc.undo(store, WEEK).notice == svc.NOTICE_NOTHING_TO_UNDO


def test_approve_undo_approve_works_again(tmp_path: Path) -> None:
    store, settings, _ = _setup(tmp_path)
    svc.generate(store, settings, WEEK, seed=1)
    for _ in range(2):
        assert svc.approve(store, WEEK).notice == svc.NOTICE_APPROVED
        assert _contents(store)[0] == "approved"
        assert svc.undo(store, WEEK).notice == svc.NOTICE_APPROVAL_UNDONE
        assert _contents(store)[0] == "draft"


def test_approving_twice_keeps_the_draft_snapshot(tmp_path: Path) -> None:
    store, settings, _ = _setup(tmp_path)
    svc.generate(store, settings, WEEK, seed=1)
    svc.approve(store, WEEK)
    svc.approve(store, WEEK)
    plan = store.plan(WEEK)
    assert plan is not None
    snapshot = store.pop_undo(plan.id)
    assert snapshot is not None and json.loads(snapshot)["status"] == "draft"
    store.save_undo(plan.id, snapshot)
    assert svc.undo(store, WEEK).notice == svc.NOTICE_APPROVAL_UNDONE
    assert _contents(store)[0] == "draft"


def test_undo_swap_on_approved_plan_then_undo_approval(tmp_path: Path) -> None:
    store, settings, _ = _setup(tmp_path)
    svc.generate(store, settings, WEEK, seed=1)
    svc.approve(store, WEEK)
    approved = _contents(store)
    plan = store.plan(WEEK)
    assert plan is not None
    for session in store.plan_sessions(plan.id):
        if svc.swap_session(store, settings, WEEK, session.id, "random").notice == svc.NOTICE_SWAPPED:
            break
    else:
        pytest.fail("żadna sesja się nie wymieniła")
    assert svc.undo(store, WEEK).notice == svc.NOTICE_UNDONE
    restored = _contents(store)
    assert restored[0] == "approved"
    assert len(restored[2]) == len(approved[2])  # type: ignore[arg-type]
    assert svc.undo(store, WEEK).notice == svc.NOTICE_APPROVAL_UNDONE
    after = _contents(store)
    assert after == ("draft", restored[1], restored[2])


def test_swap_changes_contents_or_reports_unchanged(tmp_path: Path) -> None:
    store, settings, _ = _setup(tmp_path)
    svc.generate(store, settings, WEEK, seed=1)
    plan = store.plan(WEEK)
    assert plan is not None
    before = store.plan_sessions(plan.id)
    out = svc.swap_day(store, settings, WEEK, 0, "lunch", "random")
    assert out.notice in (svc.NOTICE_SWAPPED, svc.NOTICE_UNCHANGED)
    if out.notice == svc.NOTICE_UNCHANGED:
        assert store.plan_sessions(plan.id) == before


def test_swap_session_unknown_id_changes_nothing(tmp_path: Path) -> None:
    store, settings, _ = _setup(tmp_path)
    svc.generate(store, settings, WEEK, seed=1)
    plan = store.plan(WEEK)
    assert plan is not None
    before = store.plan_meals(plan.id)
    assert svc.swap_session(store, settings, WEEK, 999_999, "random").notice == svc.NOTICE_NOT_FOUND
    assert store.plan_meals(plan.id) == before


def test_approved_week_needs_confirm_to_regenerate(tmp_path: Path) -> None:
    store, settings, _ = _setup(tmp_path)
    svc.generate(store, settings, WEEK, seed=1)
    assert svc.approve(store, WEEK).notice == svc.NOTICE_APPROVED
    plan = store.plan(WEEK)
    assert plan is not None and plan.status == "approved"
    before = store.plan_meals(plan.id)
    assert svc.generate(store, settings, WEEK, seed=2).notice == svc.NOTICE_NEEDS_CONFIRM
    assert store.plan_meals(plan.id) == before
    assert store.plan(WEEK).status == "approved"  # type: ignore[union-attr]
    assert svc.generate(store, settings, WEEK, confirm=True, seed=2).notice == svc.NOTICE_GENERATED
    assert store.plan(WEEK).status == "draft"  # type: ignore[union-attr]
    assert store.plan(WEEK).seed == 2  # type: ignore[union-attr]


def test_approve_without_plan(tmp_path: Path) -> None:
    store, _, _ = _setup(tmp_path)
    assert svc.approve(store, WEEK).notice == svc.NOTICE_NO_PLAN


def test_swap_allowed_after_approval(tmp_path: Path) -> None:
    store, settings, _ = _setup(tmp_path)
    svc.generate(store, settings, WEEK, seed=1)
    svc.approve(store, WEEK)
    session = store.plan_sessions(store.plan(WEEK).id)[0]  # type: ignore[union-attr]
    out = svc.swap_session(store, settings, WEEK, session.id, "random")
    assert out.notice in (svc.NOTICE_SWAPPED, svc.NOTICE_UNCHANGED)
    assert store.plan(WEEK).status == "approved"  # type: ignore[union-attr]


def test_history_blocks_recent_approved_recipes_only_outside_own_week(tmp_path: Path) -> None:
    store, _, ids = _setup(tmp_path, people=())
    sessions = [NewPlanSession("lunch", ids[0], 0, 1)]
    meals = [NewPlanMeal(0, "lunch", 0, 1.0, 1.0)]
    store.save_plan(PREV_WEEK, "approved", 1, "{}", sessions, meals)
    hist = svc.history(store, WEEK)
    assert hist == {ids[0]: PREV_WEEK}
    own = [NewPlanSession("lunch", ids[1], 0, 1)]
    own_meals = [NewPlanMeal(0, "lunch", 0, 1.0, 1.0)]
    store.save_plan(WEEK, "approved", 2, "{}", own, own_meals)
    assert ids[1] not in svc.history(store, WEEK)


def test_snapshot_records_status(tmp_path: Path) -> None:
    store, settings, _ = _setup(tmp_path)
    svc.generate(store, settings, WEEK, seed=1)
    plan = store.plan(WEEK)
    assert plan is not None
    snap = svc._snapshot(store, plan)
    assert '"status": "draft"' in snap


def _link_with_home(store: Store, monkeypatch: pytest.MonkeyPatch, home: set[str]) -> None:
    from dieta.profile import IngredientStat

    for name in ("ryż", "kurczak"):
        store.link_recipe_ingredient(name, name, "dry")  # type: ignore[arg-type]
        store.upsert_ingredient(name, None)
    stats = {
        n: IngredientStat(n, 1, 1.0, date(2026, 11, 20), 1.0, n in home, None) for n in ("ryż", "kurczak")
    }
    monkeypatch.setattr(svc, "_stat_map", lambda store, settings: stats)


def _ratio(store: Store, settings: Settings, rid: int) -> float:
    cheaper = dataclasses.replace(settings, cheaper_mode=True)  # home_ratio liczony tylko w trybie „taniej”
    return next(c for c in svc.build_pool(store, cheaper).items if c.id == rid).home_ratio


def test_home_ratio_by_mass(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store, settings, _ = _setup(tmp_path)
    rid = store.upsert_recipe(
        Recipe(
            source="respo", source_id="mass", title="Masa", url="https://example.org/mass", image=None,
            servings=2, kcal=400.0, protein=25, carbs=40, fat=12, minutes=30, tags=(), category_hint=None,
            ingredients=(
                RawIngredient("300 g ryż", 300, "g", "ryż"),
                RawIngredient("100 g kurczak", 100, "g", "kurczak"),
            ),
        ),
        RecipeMeta("lunch", 3, True, "rule"),
    )  # fmt: skip
    _link_with_home(store, monkeypatch, {"ryż"})
    assert _ratio(store, settings, rid) == pytest.approx(0.75)


def test_home_ratio_falls_back_to_line_count(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store, settings, _ = _setup(tmp_path)
    rid = store.upsert_recipe(
        Recipe(
            source="respo", source_id="cnt", title="Liczba", url="https://example.org/cnt", image=None,
            servings=2, kcal=400.0, protein=25, carbs=40, fat=12, minutes=30, tags=(), category_hint=None,
            ingredients=(
                RawIngredient("ryż", None, None, "ryż"),
                RawIngredient("kurczak", None, None, "kurczak"),
            ),
        ),
        RecipeMeta("lunch", 3, True, "rule"),
    )  # fmt: skip
    _link_with_home(store, monkeypatch, {"ryż"})
    assert _ratio(store, settings, rid) == pytest.approx(0.5)


def test_home_ratio_zero_without_stats(tmp_path: Path) -> None:
    store, settings, ids = _setup(tmp_path)
    assert _ratio(store, settings, ids[0]) == 0.0


def test_plan_config_passes_cheaper_mode(tmp_path: Path) -> None:
    on = Settings(data_dir=tmp_path, log_level="info", dev=True, cheaper_mode=True)
    off = Settings(data_dir=tmp_path, log_level="info", dev=True)
    assert svc.plan_config(on).cheaper is True
    assert svc.plan_config(off).cheaper is False


# --- sloty „własne” (E10a) ---


def _own_setup(tmp_path: Path) -> tuple[Store, Settings]:
    """Setup z zapasem polubionych śniadań, żeby wymiana śniadania miała z czego wybierać."""
    store, settings, _ = _setup(tmp_path)
    for i in range(2, 10):
        store.upsert_recipe(
            _recipe(f"breakfast{i}", f"breakfast {i}", 300.0 + 5 * i),
            RecipeMeta("breakfast", 3, True, "rule"),
        )
    for c in svc.build_pool(store, settings).items:
        store.set_flag(c.id, "liked", True)
    return store, settings


def _breakfast_portions(store: Store) -> list[tuple[float | None, float | None]]:
    plan = store.plan(WEEK)
    assert plan is not None
    return [(m.p1_portions, m.p2_portions) for m in store.plan_meals(plan.id) if m.slot == "breakfast"]


def _swap_breakfast(store: Store, settings: Settings) -> None:
    plan = store.plan(WEEK)
    assert plan is not None
    session = next(s for s in store.plan_sessions(plan.id) if s.slot == "breakfast")
    assert svc.swap_session(store, settings, WEEK, session.id, "liked").notice == (svc.NOTICE_SWAPPED)


def test_build_targets_reads_own_slots(tmp_path: Path) -> None:
    store, settings, _ = _setup(tmp_path)
    store.set_own_slots(2, ["breakfast"])
    targets = svc.build_targets(store, settings)
    assert targets.p1 is not None and targets.p1.own_slots == ()
    assert targets.p2 is not None and targets.p2.own_slots == ("breakfast",)


def test_enabling_own_slot_after_generation_does_not_affect_swaps_or_view(tmp_path: Path) -> None:
    store, settings = _own_setup(tmp_path)
    svc.generate(store, settings, WEEK, seed=1)
    before = svc.view(store, settings, WEEK)
    store.set_own_slots(1, ["breakfast"])
    assert svc.view(store, settings, WEEK) == before
    _swap_breakfast(store, settings)
    assert all(p1 is not None for p1, _ in _breakfast_portions(store))


def test_disabling_own_slot_after_generation_does_not_affect_swaps_or_view(tmp_path: Path) -> None:
    store, settings = _own_setup(tmp_path)
    store.set_own_slots(1, ["breakfast"])
    svc.generate(store, settings, WEEK, seed=1)
    before = svc.view(store, settings, WEEK)
    store.set_own_slots(1, [])
    assert svc.view(store, settings, WEEK) == before
    _swap_breakfast(store, settings)
    assert _breakfast_portions(store)
    assert all(p1 is None and p2 is not None for p1, p2 in _breakfast_portions(store))


def test_own_slot_setting_of_person_without_profile_is_frozen_too(tmp_path: Path) -> None:
    store, settings, _ = _setup(tmp_path, people=(1,))
    store.set_own_slots(2, ["breakfast"])
    svc.generate(store, settings, WEEK, seed=1)
    store.save_profile(_profile(2))
    store.add_weight(2, date(2026, 11, 1), 70.0)
    store.set_own_slots(2, [])
    monday = svc.view(store, settings, WEEK).days[0]
    p1, p2 = monday.people
    assert p1 is not None and p2 is not None
    assert p2.target < p1.target  # te same profile, ale bez udziału śniadania


def test_old_plan_without_frozen_set_ignores_profile(tmp_path: Path) -> None:
    store, settings = _own_setup(tmp_path)
    svc.generate(store, settings, WEEK, seed=1)
    plan = store.plan(WEEK)
    assert plan is not None
    store.update_plan_params(plan.id, plan.seed, "{}")
    before = svc.view(store, settings, WEEK)
    store.set_own_slots(1, ["breakfast"])
    assert svc.view(store, settings, WEEK) == before
    _swap_breakfast(store, settings)
    assert all(p1 is not None for p1, _ in _breakfast_portions(store))


def test_undo_after_regeneration_restores_frozen_set(tmp_path: Path) -> None:
    store, settings = _own_setup(tmp_path)
    svc.generate(store, settings, WEEK, seed=1)
    before = svc.view(store, settings, WEEK)
    store.set_own_slots(1, ["breakfast"])
    svc.generate(store, settings, WEEK, seed=1)
    assert svc.undo(store, WEEK).notice == svc.NOTICE_UNDONE
    after = svc.view(store, settings, WEEK)
    assert [d.people for d in after.days] == [d.people for d in before.days]
    _swap_breakfast(store, settings)
    assert all(p1 is not None for p1, _ in _breakfast_portions(store))


# --- minimum posiłków z Cookidoo (E11/C2) ---


def test_plan_config_cookidoo_min_needs_login_and_source(tmp_path: Path) -> None:
    base = Settings(data_dir=tmp_path, log_level="info", dev=True, cookidoo_min_per_week=4)
    logged = dataclasses.replace(base, cookidoo_email="user@example.org", cookidoo_password="pass-test")
    assert svc.plan_config(logged).cookidoo_min == 4
    assert svc.plan_config(base).cookidoo_min == 0  # bez loginu
    no_source = dataclasses.replace(logged, sources=("respo", "lidl"))
    assert svc.plan_config(no_source).cookidoo_min == 0  # bez źródła cookidoo


def test_pool_marks_cookidoo_source(tmp_path: Path) -> None:
    store, settings, _ = _setup(tmp_path, people=())
    ck = dataclasses.replace(_recipe("ck1", "Przepis z Cookidoo"), source="cookidoo")
    store.upsert_recipe(ck, RecipeMeta("lunch", 3, True, "rule"))
    flags = {c.title: c.cookidoo for c in svc.build_pool(store, settings).items}
    assert flags["Przepis z Cookidoo"] is True
    assert flags["lunch 0"] is False


def test_is_kids_matches_tag_or_title_case_insensitive() -> None:
    from dieta.store import is_kids

    assert is_kids("Owsianka BLW", ())
    assert is_kids("Zupa z dynią", ("blw",))
    assert is_kids("Kaszka dla dzieci", ())
    assert is_kids("Mus dla niemowląt", ())
    assert is_kids("Obiad dla malucha", ())
    assert not is_kids("Obiad", ("dla", "dzieci"))  # każdy tag osobno, bez łączenia
    assert not is_kids("Kurczak z ryżem", ("obiad", "szybkie"))
    assert not is_kids("Blwa z sałatą", ())


@pytest.mark.parametrize("tag", ["Dla dzieci", "Potrawy dla dzieci", "dla malucha"])
def test_is_kids_ignores_broad_phrases_in_tags(tag: str) -> None:
    from dieta.store import is_kids

    assert not is_kids("Kurczak z ryżem", (tag,))


@pytest.mark.parametrize("tag", ["BLW", "Dla niemowląt", "Niemowlę", "dla niemowlaka"])
def test_is_kids_matches_blw_and_infant_tags(tag: str) -> None:
    from dieta.store import is_kids

    assert is_kids("Kurczak z ryżem", (tag,))


def test_pool_skips_kids_recipes_unless_liked(tmp_path: Path) -> None:
    store, settings, _ = _setup(tmp_path, people=())
    blw = store.upsert_recipe(
        _recipe("blw1", "Owsianka BLW", 300.0), RecipeMeta("breakfast", 3, True, "rule")
    )
    kids = store.upsert_recipe(
        _recipe("kid1", "Mus dla dzieci", 300.0), RecipeMeta("breakfast", 3, True, "rule")
    )
    got = {c.id for c in svc.build_pool(store, settings).items}
    assert blw not in got and kids not in got
    store.set_flag(blw, "liked")
    got = {c.id for c in svc.build_pool(store, settings).items}
    assert blw in got and kids not in got


def test_pool_skips_kids_recipe_matched_by_tag(tmp_path: Path) -> None:
    store, settings, ids = _setup(tmp_path, people=())
    tagged = dataclasses.replace(_recipe("tag1", "Zupa z dyni", 300.0), tags=("BLW",))
    rid = store.upsert_recipe(tagged, RecipeMeta("lunch", 3, True, "rule"))
    got = {c.id for c in svc.build_pool(store, settings).items}
    assert rid not in got
    assert ids[0] in got


def test_pool_keeps_kids_recipe_already_in_plan(tmp_path: Path) -> None:
    store, settings, _ = _setup(tmp_path, people=())
    kids = store.upsert_recipe(_recipe("blw3", "Zupka BLW", 300.0), RecipeMeta("lunch", 3, True, "rule"))
    got = {c.id for c in svc.build_pool(store, settings, extra_ids=[kids]).items}
    assert kids in got
