from dataclasses import replace
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

from dieta import nutrition
from dieta.settings import Settings
from dieta.store import ActivityDay, BodyRow, GarminAccount, Profile, Store
from dieta.targets import kcal_suggestion, person_targets, tdee_off_key
from dieta.web.app import build_card


def _settings(tmp_path: Path) -> Settings:
    return Settings(data_dir=tmp_path, log_level="info", dev=True)


def _profile(person_id: int, **kw: object) -> Profile:
    base: dict[str, object] = {
        "person_id": person_id, "sex": "f",
        "birth_date": date(date.today().year - 35, 1, 1), "height_cm": 168.0, "pal_level": 3,
        "goal": "lose", "pace_kg_week": 0.4, "kcal_override": None, "protein_g_kg": None, "fat_pct": 0.3,
    }  # fmt: skip
    base.update(kw)
    return Profile(**base)  # type: ignore[arg-type]


def test_none_without_profile_or_weight(tmp_path: Path) -> None:
    store = Store(tmp_path / "d.db")
    s = _settings(tmp_path)
    assert person_targets(store, s, 1) is None
    store.save_profile(_profile(1))
    assert person_targets(store, s, 1) is None  # brak wagi
    store.add_weight(2, date(2026, 11, 1), 70.0)
    assert person_targets(store, s, 2) is None  # brak profilu


def test_targets_match_direct_nutrition_computation(tmp_path: Path) -> None:
    store = Store(tmp_path / "d.db")
    store.save_profile(_profile(1))
    store.add_weight(1, date(2026, 11, 1), 70.0)
    t = person_targets(store, _settings(tmp_path), 1)
    assert t is not None
    bmr = nutrition.bmr_mifflin("f", 35, 168.0, 70.0)
    auto = nutrition.target_kcal(nutrition.tdee(bmr, 3), "lose", 0.4)
    m = nutrition.macros(round(auto), 70.0, "lose", None, 0.3)
    assert (t.kcal, t.protein_g, t.fat_g, t.carb_g) == (round(auto), m.protein_g, m.fat_g, m.carb_g)


def test_build_card_equivalent_with_and_without_override(tmp_path: Path) -> None:
    store = Store(tmp_path / "d.db")
    s = _settings(tmp_path)
    store.save_profile(_profile(1))
    store.save_profile(_profile(2, sex="m", kcal_override=2400, protein_g_kg=1.8))
    for pid, kg in ((1, 70.0), (2, 90.0)):
        store.add_weight(pid, date(2026, 11, 1), kg)
    for pid in (1, 2):
        card = build_card(store, s, pid)
        t = person_targets(store, s, pid)
        assert t is not None
        profile = store.profile(pid)
        weight = store.latest_weight(pid)
        assert profile is not None and weight is not None
        bmr = nutrition.bmr_mifflin(profile.sex, profile.age_on(date.today()), profile.height_cm, weight)
        total = nutrition.tdee(bmr, profile.pal_level)
        auto = nutrition.target_kcal(total, profile.goal, profile.pace_kg_week)
        kcal = profile.kcal_override or round(auto)
        assert (card.bmr, card.tdee, card.auto_kcal, card.kcal) == (
            round(bmr),
            round(total),
            round(auto),
            kcal,
        )
        assert card.macros == nutrition.macros(
            kcal, weight, profile.goal, profile.protein_g_kg, profile.fat_pct
        )
    assert build_card(store, s, 2).kcal == 2400


def test_build_card_without_data_has_no_targets(tmp_path: Path) -> None:
    card = build_card(Store(tmp_path / "d.db"), _settings(tmp_path), 1)
    assert card.kcal is None and card.macros is None and card.bmr is None


def _body_ts(day: date) -> int:
    return int(datetime(day.year, day.month, day.day, 12).timestamp())


def _body(day: date, fat_pct: float | None = 20.0) -> BodyRow:
    return BodyRow(ts=_body_ts(day), source="zepp", weight_kg=70.0, fat_pct=fat_pct)


def test_without_body_composition_uses_mifflin(tmp_path: Path) -> None:
    store = Store(tmp_path / "d.db")
    store.save_profile(_profile(1))
    store.add_weight(1, date(2026, 11, 20), 70.0)
    t = person_targets(store, _settings(tmp_path), 1, today=date(2026, 11, 20))
    assert t is not None and t.bmr_formula == "mifflin" and t.body_age_days is None


def test_body_composition_14_days_old_uses_katch(tmp_path: Path) -> None:
    store = Store(tmp_path / "d.db")
    store.save_profile(_profile(1))
    store.add_weight(1, date(2026, 11, 20), 70.0)
    store.add_body_measurements(1, [_body(date(2026, 11, 6))])
    t = person_targets(store, _settings(tmp_path), 1, today=date(2026, 11, 20))
    assert t is not None and t.bmr_formula == "katch" and t.body_age_days == 14
    # lbm = 70 * 0,8 = 56 kg; 370 + 21,6 * 56 = 1579,6
    assert t.bmr == 1580


def test_body_composition_15_days_old_uses_mifflin(tmp_path: Path) -> None:
    store = Store(tmp_path / "d.db")
    store.save_profile(_profile(1))
    store.add_weight(1, date(2026, 11, 20), 70.0)
    store.add_body_measurements(1, [_body(date(2026, 11, 5))])
    t = person_targets(store, _settings(tmp_path), 1, today=date(2026, 11, 20))
    assert t is not None and t.bmr_formula == "mifflin" and t.body_age_days is None


def test_body_row_without_fat_is_ignored(tmp_path: Path) -> None:
    store = Store(tmp_path / "d.db")
    store.save_profile(_profile(1))
    store.add_weight(1, date(2026, 11, 20), 70.0)
    store.add_body_measurements(1, [_body(date(2026, 11, 19), fat_pct=None)])
    t = person_targets(store, _settings(tmp_path), 1, today=date(2026, 11, 20))
    assert t is not None and t.bmr_formula == "mifflin"


def test_suggestion_lose_too_slow_reduces_kcal() -> None:
    # oczekiwane -0,5; trend -0,2 → delta 0,3 → 2200 - 330 = 1870
    assert kcal_suggestion("lose", 0.5, 2200, -0.2) == 1870


def test_suggestion_lose_on_track_is_none() -> None:
    assert kcal_suggestion("lose", 0.5, 2200, -0.5) is None


def test_suggestion_maintain_drifting_up_reduces_kcal() -> None:
    # delta 0,5 → 2000 - 550 = 1450 → zaokrąglenie do 10: 1450
    assert kcal_suggestion("maintain", 0.0, 2000, 0.5) == 1450


def test_suggestion_gain_too_slow_increases_kcal() -> None:
    # oczekiwane +0,25; trend 0 → delta -0,25 → granica, brak zmiany
    assert kcal_suggestion("gain", 0.25, 2500, 0.0) is None
    # oczekiwane +0,5; trend 0 → delta -0,5 → 2500 + 550 = 3050
    assert kcal_suggestion("gain", 0.5, 2500, 0.0) == 3050


def test_suggestion_none_without_trend() -> None:
    assert kcal_suggestion("lose", 0.5, 2200, None) is None


def test_suggestion_threshold_is_inclusive() -> None:
    # |delta| == 0,25 → None; 0,26 → zmiana
    assert kcal_suggestion("maintain", 0.0, 2000, 0.25) is None
    assert kcal_suggestion("maintain", 0.0, 2000, 0.26) == 1710


@pytest.mark.parametrize("fat", [0.0, 1.0, 61.0, 100.0, 120.0, -5.0])
def test_implausible_fat_pct_falls_back_to_mifflin(tmp_path: Path, fat: float) -> None:
    store = Store(tmp_path / "d.db")
    store.save_profile(_profile(1))
    store.add_weight(1, date(2026, 11, 20), 70.0)
    store.add_body_measurements(1, [_body(date(2026, 11, 19), fat_pct=fat)])
    t = person_targets(store, _settings(tmp_path), 1, today=date(2026, 11, 20))
    assert t is not None and t.bmr_formula == "mifflin"


def test_suggestion_is_clamped_to_kcal_range() -> None:
    low = kcal_suggestion("lose", 0.5, 1500, 1.5)
    assert low == 800
    high = kcal_suggestion("gain", 0.5, 5900, -2.0)
    assert high == 6000
    assert kcal_suggestion("lose", 0.5, 800, 1.5) is None  # już na dolnej granicy → brak propozycji


# --- TDEE z Garmina --------------------------------------------------------------------------------

TODAY = date(2026, 11, 20)


def _day(
    offset: int, total: int | None = 2500, *, complete: bool = True, wellness: bool = True
) -> ActivityDay:
    """Dzień ``TODAY - offset`` z danymi syntetycznymi."""
    return ActivityDay(
        day=TODAY - timedelta(days=offset),
        total_kcal=total,
        active_kcal=None,
        bmr_kcal=None,
        steps=None,
        active_minutes=None,
        wellness=wellness,
        data_until=None,
        complete=complete,
        synced_ts=0,
    )


def _account(person_id: int = 1, status: str = "linked") -> GarminAccount:
    return GarminAccount(person_id, "SYNTH-KEY", None, None, status, None, None)  # type: ignore[arg-type]


def _garmin_store(tmp_path: Path, days: list[ActivityDay], *, account: bool = True) -> Store:
    store = Store(tmp_path / "d.db")
    store.save_profile(_profile(1))
    store.add_weight(1, TODAY, 70.0)
    if account:
        store.save_garmin_account(_account())
    store.upsert_activity_days(1, days)
    return store


def _target(store: Store, tmp_path: Path, person_id: int = 1):  # type: ignore[no-untyped-def]
    t = person_targets(store, _settings(tmp_path), person_id, today=TODAY)
    assert t is not None
    return t


def _pal_tdee(store: Store) -> int:
    profile = store.profile(1)
    assert profile is not None
    bmr = nutrition.bmr_mifflin("f", profile.age_on(TODAY), 168.0, 70.0)
    return round(nutrition.tdee(bmr, 3))


def test_garmin_days_without_account_use_pal(tmp_path: Path) -> None:
    store = _garmin_store(tmp_path, [_day(i) for i in range(1, 15)], account=False)
    t = _target(store, tmp_path)
    assert (t.tdee_source, t.tdee_days, t.tdee) == ("pal", None, _pal_tdee(store))


def test_nine_garmin_days_use_pal(tmp_path: Path) -> None:
    store = _garmin_store(tmp_path, [_day(i) for i in range(1, 10)])
    t = _target(store, tmp_path)
    assert (t.tdee_source, t.tdee_days, t.tdee) == ("pal", None, _pal_tdee(store))


def test_ten_garmin_days_use_mean_total(tmp_path: Path) -> None:
    store = _garmin_store(tmp_path, [_day(i, 2400 + i * 10) for i in range(1, 11)])
    t = _target(store, tmp_path)
    assert (t.tdee_source, t.tdee_days, t.tdee) == ("garmin", 10, 2455)
    profile = store.profile(1)
    assert profile is not None
    auto = nutrition.target_kcal(2455, profile.goal, profile.pace_kg_week)
    assert t.auto_kcal == t.kcal == round(auto)
    m = nutrition.macros(t.kcal, 70.0, profile.goal, profile.protein_g_kg, profile.fat_pct)
    assert t.macros == m
    bmr = nutrition.bmr_mifflin("f", profile.age_on(TODAY), 168.0, 70.0)
    assert t.bmr == round(bmr)


def test_garmin_window_bounds(tmp_path: Path) -> None:
    days = [_day(i, 2000) for i in range(1, 10)]  # 9 dni, w tym today-1
    days += [_day(0, 9000), _day(15, 9000)]  # dziś i today-15 poza oknem
    store = _garmin_store(tmp_path, days)
    assert _target(store, tmp_path).tdee_source == "pal"
    store.upsert_activity_days(1, [_day(14, 3000)])
    t = _target(store, tmp_path)
    assert (t.tdee_source, t.tdee_days, t.tdee) == ("garmin", 10, 2100)


@pytest.mark.parametrize(
    "bad",
    [_day(10, complete=False), _day(10, wellness=False), _day(10, None), _day(10, 0)],
    ids=["incomplete", "no-wellness", "no-total", "zero-total"],
)
def test_unusable_garmin_day_is_skipped(tmp_path: Path, bad: ActivityDay) -> None:
    store = _garmin_store(tmp_path, [_day(i) for i in range(1, 10)] + [bad])
    assert _target(store, tmp_path).tdee_source == "pal"
    store.upsert_activity_days(1, [_day(11)])
    t = _target(store, tmp_path)
    assert (t.tdee_source, t.tdee_days, t.tdee) == ("garmin", 10, 2500)


def test_garmin_tdee_switch(tmp_path: Path) -> None:
    store = _garmin_store(tmp_path, [_day(i) for i in range(1, 11)])
    store.set_meta(tdee_off_key(1), "1")
    t = _target(store, tmp_path)
    assert (t.tdee_source, t.tdee_days, t.tdee) == ("pal", None, _pal_tdee(store))
    store.set_meta(tdee_off_key(1), "")
    assert _target(store, tmp_path).tdee_source == "garmin"


def test_reconnect_account_with_data_uses_garmin(tmp_path: Path) -> None:
    store = _garmin_store(tmp_path, [_day(i) for i in range(1, 11)])
    store.set_garmin_status(1, "reconnect")
    assert _target(store, tmp_path).tdee_source == "garmin"


def test_kcal_override_wins_over_garmin(tmp_path: Path) -> None:
    store = _garmin_store(tmp_path, [_day(i) for i in range(1, 11)])
    store.save_profile(_profile(1, kcal_override=1900))
    t = _target(store, tmp_path)
    assert (t.tdee_source, t.tdee, t.kcal) == ("garmin", 2500, 1900)
    assert t.auto_kcal == round(nutrition.target_kcal(2500, "lose", 0.4))


def test_garmin_of_one_person_does_not_affect_other(tmp_path: Path) -> None:
    store = _garmin_store(tmp_path, [_day(i) for i in range(1, 11)])
    store.save_profile(_profile(2))
    store.add_weight(2, TODAY, 70.0)
    store.save_garmin_account(_account(2))
    store.set_meta(tdee_off_key(2), "1")
    assert _target(store, tmp_path, 1).tdee_source == "garmin"
    t = _target(store, tmp_path, 2)
    assert (t.tdee_source, t.tdee_days, t.tdee) == ("pal", None, _pal_tdee(store))
    store.set_meta(tdee_off_key(2), "")
    assert _target(store, tmp_path, 2).tdee_source == "pal"  # brak własnych dni


def test_build_card_sets_tdee_days(tmp_path: Path) -> None:
    store = Store(tmp_path / "d.db")
    store.save_profile(_profile(1))
    store.add_weight(1, date.today(), 70.0)
    assert build_card(store, _settings(tmp_path), 1).tdee_days is None
    store.save_garmin_account(_account())
    shift = date.today() - TODAY
    store.upsert_activity_days(1, [replace(d, day=d.day + shift) for d in map(_day, range(1, 12))])
    card = build_card(store, _settings(tmp_path), 1)
    assert (card.tdee_days, card.tdee) == (11, 2500)


@pytest.mark.parametrize(
    ("garmin", "gap", "shown"),
    [(True, 30, False), (True, -49, False), (True, 50, True), (True, -50, True), (False, 30, True)],
)
def test_build_card_hides_small_suggestion_only_for_garmin(
    tmp_path: Path, garmin: bool, gap: int, shown: bool
) -> None:
    store = Store(tmp_path / "d.db")
    store.save_profile(_profile(1))
    today = date.today()
    for back in range(20, -1, -1):
        store.add_weight(1, today - timedelta(days=back), 70.0)
    if garmin:
        store.save_garmin_account(_account())
        shift = today - TODAY
        store.upsert_activity_days(1, [replace(d, day=d.day + shift) for d in map(_day, range(1, 12))])
    first = build_card(store, _settings(tmp_path), 1)
    assert (first.tdee_days is not None) is garmin
    proposal = first.suggestion
    assert proposal is not None
    store.save_profile(_profile(1, kcal_override=proposal + gap))
    assert build_card(store, _settings(tmp_path), 1).suggestion == (proposal if shown else None)
