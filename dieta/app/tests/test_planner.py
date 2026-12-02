import json
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path

import pytest

from dieta.planner import (
    Candidate,
    Meal,
    PersonTarget,
    PlanConfig,
    PlanResult,
    Targets,
    evaluate,
    generate,
    swap_day,
    swap_session,
)

WEEK = date(2026, 11, 23)  # poniedziałek
FIXTURE = Path(__file__).parent / "fixtures" / "plan_pool.json"


def _pool() -> list[Candidate]:
    return [Candidate(**d) for d in json.loads(FIXTURE.read_text(encoding="utf-8"))]


POOL = _pool()
BY_ID = {c.id: c for c in POOL}
T1 = PersonTarget(1900, 100, 63, 238)
T2 = PersonTarget(2600, 140, 87, 325)
TARGETS = Targets(T1, T2)
CFG = PlanConfig()


def _gen(
    pool: list[Candidate] | None = None,
    targets: Targets = TARGETS,
    config: PlanConfig = CFG,
    history: dict[int, date] | None = None,
    seed: int = 1,
) -> PlanResult:
    return generate(POOL if pool is None else pool, targets, config, history or {}, seed, WEEK)


def _key(plan: PlanResult) -> tuple[tuple[object, ...], ...]:
    return tuple((s.slot, s.recipe_id, s.start_day, s.days) for s in plan.sessions)


def _swap_s(plan: PlanResult, slot: str, start: int, mode: str = "random", seed: int = 1) -> PlanResult:
    return swap_session(plan, POOL, TARGETS, CFG, {}, seed, WEEK, slot, start, mode)


def test_a_day_kcal_within_10pct_two_targets() -> None:
    for t1, t2 in ((1900, 2600), (2600, 1900)):
        targets = Targets(PersonTarget(t1, 100, 60, 240), PersonTarget(t2, 140, 85, 320))
        plan = _gen(targets=targets)
        assert not plan.warnings
        for bal in evaluate(plan, POOL, targets, CFG):
            assert bal.p1 and bal.p2
            assert bal.p1.within_tolerance and bal.p2.within_tolerance
            assert bal.p1.kcal > 0 and bal.p2.kcal > 0


def test_b_week_average_within_5pct() -> None:
    plan = _gen()
    bal = evaluate(plan, POOL, TARGETS, CFG)
    for i, t in ((1, T1), (2, T2)):
        got = sum((b.p1 if i == 1 else b.p2).kcal for b in bal if (b.p1 if i == 1 else b.p2)) / 7
        assert abs(got - t.kcal * 0.9) / (t.kcal * 0.9) <= 0.05


def test_c_no_repeat_with_history() -> None:
    first = _gen()
    history = {s.recipe_id: WEEK - timedelta(days=1) for s in first.sessions}
    history[BY_ID[2].id] = WEEK - timedelta(days=20)  # stare: nie blokuje
    plan = _gen(history=history)
    used = {s.recipe_id for s in plan.sessions}
    assert not (used & {s.recipe_id for s in first.sessions}) - {2}
    assert len(used) == len(plan.sessions)  # raz w tygodniu


def test_d_no_dismissed() -> None:
    dismissed = {c.id for c in POOL if c.dismissed}
    assert dismissed
    for seed in range(1, 6):
        assert not {s.recipe_id for s in _gen(seed=seed).sessions} & dismissed


def test_e_determinism() -> None:
    assert _gen(seed=1) == _gen(seed=1)
    assert any(_key(_gen(seed=s)) != _key(_gen(seed=1)) for s in range(2, 8))


def test_f_discovery_counts() -> None:
    thr = CFG.familiar_threshold
    for seed in (1, 2, 3):
        p0 = _gen(config=replace(CFG, discovery=0), seed=seed)
        assert all(BY_ID[s.recipe_id].familiarity >= thr for s in p0.sessions)
        assert not p0.warnings
        p2 = _gen(config=replace(CFG, discovery=2), seed=seed)
        assert sum(BY_ID[s.recipe_id].familiarity < thr for s in p2.sessions) == 2


def test_g_sessions_start_on_cook_days_and_limits() -> None:
    cfg = replace(CFG, cook_days=(5, 6, 2), session_days_max=4)
    for seed in (1, 2, 3):
        plan = _gen(config=cfg, seed=seed)
        for s in plan.sessions:
            c = BY_ID[s.recipe_id]
            assert s.start_day in {0, 2, 5, 6}
            assert s.days <= min(c.storage_days or 1, cfg.session_days_max)
            assert s.start_day + s.days <= 7
        for slot in ("breakfast", "lunch", "dinner"):
            assert sorted(m.day for m in plan.meals if m.slot == slot) == list(range(7))


def test_h_disabled_slot_has_no_meals() -> None:
    plan = _gen()
    assert {m.slot for m in plan.meals} == {"breakfast", "lunch", "dinner"}
    cfg = replace(CFG, slot_pct={"breakfast": 0, "lunch": 40, "dinner": 30, "snack1": 10, "snack2": 0})
    plan = _gen(config=cfg)
    assert {m.slot for m in plan.meals} == {"lunch", "dinner", "snack1"}
    assert all(b.p1 and b.p1.within_tolerance for b in evaluate(plan, POOL, TARGETS, cfg))


def test_i_single_person() -> None:
    targets = Targets(None, T2)
    plan = _gen(targets=targets)
    assert plan.meals and all(m.p1_portions is None and m.p2_portions for m in plan.meals)
    bal = evaluate(plan, POOL, targets, CFG)
    assert all(b.p1 is None and b.p2 and b.p2.within_tolerance for b in bal)
    assert _gen(targets=Targets(None, None)).meals == ()


def test_j_empty_slot_pool_warns() -> None:
    pool = [c for c in POOL if "breakfast" not in c.slot_affinity]
    plan = _gen(pool=pool)
    assert any("śniadanie" in w for w in plan.warnings)
    assert {m.slot for m in plan.meals} == {"lunch", "dinner"}


def test_j_small_pool_lowers_threshold() -> None:
    # tylko 1 znajomy obiad/kolacja (>=50%), reszta poniżej progu
    keep = {c.id for c in POOL if "breakfast" in c.slot_affinity}
    pool = [replace(c, familiarity=0.2) if c.id not in keep else c for c in POOL]
    plan = _gen(pool=pool, config=replace(CFG, discovery=0))
    assert any("próg znajomości obniżony" in w for w in plan.warnings)
    assert {m.slot for m in plan.meals} == {"breakfast", "lunch", "dinner"}


def test_k_swap_session_random() -> None:
    plan = _gen()
    for sess in plan.sessions:
        res = _swap_s(plan, sess.slot, sess.start_day)
        if res.sessions == plan.sessions and res.meals == plan.meals:
            assert res.warnings
            continue
        new = next(s for s in res.sessions if s.slot == sess.slot and s.start_day == sess.start_day)
        assert new.recipe_id != sess.recipe_id
        old_c, new_c = BY_ID[sess.recipe_id], BY_ID[new.recipe_id]
        assert abs(new_c.kcal - old_c.kcal) / old_c.kcal <= 0.15
        ids = [s.recipe_id for s in res.sessions]
        assert len(ids) == len(set(ids))
        for bal in evaluate(res, POOL, TARGETS, CFG):
            assert bal.p1 and bal.p2
            assert abs(bal.p1.kcal - bal.p1.target_kcal) / bal.p1.target_kcal <= 0.15
            assert abs(bal.p2.kcal - bal.p2.target_kcal) / bal.p2.target_kcal <= 0.15


def test_k_swap_session_liked() -> None:
    plan = _gen()
    changed = 0
    for sess in plan.sessions:
        res = _swap_s(plan, sess.slot, sess.start_day, "liked")
        new = next(s for s in res.sessions if s.slot == sess.slot and s.start_day == sess.start_day)
        if new.recipe_id != sess.recipe_id:
            changed += 1
            assert BY_ID[new.recipe_id].liked
    assert changed
    nolike = [replace(c, liked=False) for c in POOL]
    plan2 = generate(nolike, TARGETS, CFG, {}, 1, WEEK)
    s0 = plan2.sessions[0]
    res = swap_session(plan2, nolike, TARGETS, CFG, {}, 1, WEEK, s0.slot, s0.start_day, "liked")
    assert res.sessions == plan2.sessions and res.meals == plan2.meals
    assert res.warnings


def _manual_plan(cand: Candidate, start: int, days: int, slot: str = "lunch") -> PlanResult:
    from dieta.planner import Meal, Session

    cfg = CFG
    from dieta.planner import _ctx, _fit  # noqa: PLC0415

    fit = _fit(_ctx(POOL, TARGETS, cfg, {}, WEEK), cand, slot)
    assert fit
    return PlanResult(
        (Session(slot, cand.id, start, days),),
        tuple(Meal(d, slot, cand.id, fit.p1, fit.p2) for d in range(start, start + days)),
    )


def test_l_swap_day_moves_freed_portion() -> None:
    cand = next(c for c in POOL if "lunch" in c.slot_affinity and (c.storage_days or 0) >= 4)
    plan = _manual_plan(cand, 1, 2)  # dni 1-2, po sesji wolne dni 3..6
    res = swap_day(plan, POOL, TARGETS, CFG, {}, 1, WEEK, "lunch", 2, "random")
    days_old = sorted(m.day for m in res.meals if m.recipe_id == cand.id)
    assert days_old == [1, 3]
    new_meal = next(m for m in res.meals if m.day == 2)
    assert new_meal.recipe_id != cand.id
    sess = next(s for s in res.sessions if s.recipe_id == cand.id)
    assert (sess.start_day, sess.days) == (1, 3)
    assert not res.warnings


def test_l_swap_day_drops_portion() -> None:
    # przekroczenie storage_days
    cand = next(c for c in POOL if "lunch" in c.slot_affinity and c.storage_days == 2)
    plan = _manual_plan(cand, 1, 2)
    res = swap_day(plan, POOL, TARGETS, CFG, {}, 1, WEEK, "lunch", 2, "random")
    assert [m.day for m in res.meals if m.recipe_id == cand.id] == [1]
    assert res.warnings and "porzucona" in res.warnings[0]
    # brak wolnego dnia (sesja do niedzieli)
    cand2 = next(c for c in POOL if "lunch" in c.slot_affinity and (c.storage_days or 0) >= 3)
    plan2 = _manual_plan(cand2, 5, 2)
    res2 = swap_day(plan2, POOL, TARGETS, CFG, {}, 1, WEEK, "lunch", 6, "random")
    assert [m.day for m in res2.meals if m.recipe_id == cand2.id] == [5]
    assert res2.warnings


def test_m_portions_in_range() -> None:
    for targets in (TARGETS, Targets(PersonTarget(1200, 80, 40, 150), PersonTarget(3200, 160, 100, 400))):
        for seed in (1, 2, 3):
            plan = _gen(targets=targets, seed=seed)
            for m in plan.meals:
                for p in (m.p1_portions, m.p2_portions):
                    assert p is not None and 0.6 <= p <= 1.8


def test_n_low_protein_penalised() -> None:
    base = dict(
        slot_affinity={"lunch": 1.0},
        kcal=700.0,
        carbs=70.0,
        fat=31.0,
        minutes=30,
        storage_days=7,
        familiarity=0.8,
        main_ingredient=None,
    )
    low = Candidate(id=1, title="niskie", protein=5.0, **base)  # type: ignore[arg-type]
    high = Candidate(id=2, title="wysokie", protein=50.0, **base)  # type: ignore[arg-type]
    cfg = PlanConfig(
        slot_pct={"breakfast": 0, "lunch": 35, "dinner": 0, "snack1": 0, "snack2": 0},
        cook_days=(0,),
        session_days_max=7,
        discovery=0,
    )
    targets = Targets(PersonTarget(2000, 150, 66, 250), None)
    for pool in ([low, high], [high, low]):
        for seed in range(1, 6):
            plan = generate(pool, targets, cfg, {}, seed, WEEK)
            assert [s.recipe_id for s in plan.sessions] == [2]


@pytest.mark.parametrize("mode", ["random", "liked"])
def test_swap_unknown_session_does_nothing(mode: str) -> None:
    plan = _gen()
    res = _swap_s(plan, "snack1", 0, mode)
    assert res.sessions == plan.sessions and res.warnings


# --- tryb „taniej” (home_ratio) ---


def _home_pool() -> tuple[Candidate, list[Candidate]]:
    base = next(c for c in POOL if "lunch" in c.slot_affinity and (c.storage_days or 0) >= 4)
    clones = [
        replace(base, id=9001, title="Bez zapasów", home_ratio=0.0),
        replace(base, id=9002, title="Z zapasów", home_ratio=1.0),
        replace(base, id=9003, title="Z zapasów 2", home_ratio=0.9),
    ]
    return base, clones


def _lunch_only() -> PlanConfig:
    return PlanConfig(slot_pct={"breakfast": 0, "lunch": 100, "dinner": 0, "snack1": 0, "snack2": 0})


def test_cheaper_off_ignores_home_ratio() -> None:
    plain = [replace(c, home_ratio=0.0) for c in POOL]
    homey = [replace(c, home_ratio=1.0 if c.id % 2 else 0.3) for c in POOL]
    for seed in (1, 2, 3):
        assert _key(_gen(plain, seed=seed)) == _key(_gen(homey, seed=seed))
        assert _gen(plain, seed=seed).meals == _gen(homey, seed=seed).meals


def test_cheaper_on_prefers_higher_home_ratio() -> None:
    _, clones = _home_pool()
    cfg = replace(_lunch_only(), cheaper=True)
    for seed in range(1, 6):
        plan = _gen(clones, config=cfg, seed=seed)
        assert plan.sessions[0].recipe_id in (9002, 9003)
        assert plan.sessions[0].recipe_id == 9002


def test_cheaper_off_does_not_prefer_home_for_sure() -> None:
    _, clones = _home_pool()
    picks = {_gen(clones, config=_lunch_only(), seed=s).sessions[0].recipe_id for s in range(1, 30)}
    assert 9001 in picks  # bez premii jitter decyduje, nie home_ratio


def test_cheaper_swap_uses_home_bonus() -> None:
    base, clones = _home_pool()
    pool = [base, *clones]
    cfg = replace(CFG, cheaper=True)
    plan = _manual_plan(base, 0, 2)
    for seed in range(1, 6):
        s = swap_session(plan, pool, TARGETS, cfg, {}, seed, WEEK, "lunch", 0, "random")
        assert s.sessions[0].recipe_id == 9002
        d = swap_day(plan, pool, TARGETS, cfg, {}, seed, WEEK, "lunch", 1, "random")
        assert next(m for m in d.meals if m.day == 1).recipe_id == 9002


# --- sloty „własne” (E10a) ---

OWN_P1 = Targets(replace(T1, own_slots=("breakfast",)), T2)
OWN_BOTH = Targets(replace(T1, own_slots=("breakfast",)), replace(T2, own_slots=("breakfast",)))


def _breakfasts(plan: PlanResult) -> list[Meal]:
    return [m for m in plan.meals if m.slot == "breakfast"]


def test_own_slot_one_person_gets_no_portion_there() -> None:
    plan = _gen(targets=OWN_P1)
    assert _breakfasts(plan)
    assert all(m.p1_portions is None and m.p2_portions is not None for m in _breakfasts(plan))
    assert all(m.p1_portions is not None for m in plan.meals if m.slot != "breakfast")
    for bal in evaluate(plan, POOL, OWN_P1, CFG):
        assert bal.p1 and bal.p2
        assert bal.p1.target_kcal == pytest.approx(T1.kcal * 0.65)
        assert bal.p2.target_kcal == pytest.approx(T2.kcal * 0.90)
        assert bal.p1.within_tolerance and bal.p2.within_tolerance


def test_own_slot_of_everyone_drops_the_slot_like_zero_pct() -> None:
    plan = _gen(targets=OWN_BOTH)
    zero = replace(CFG, slot_pct={**CFG.slot_pct, "breakfast": 0})
    assert not _breakfasts(plan)
    assert not [s for s in plan.sessions if s.slot == "breakfast"]
    assert plan == _gen(config=zero)
    for got, want in zip(
        evaluate(plan, POOL, OWN_BOTH, CFG), evaluate(plan, POOL, TARGETS, zero), strict=True
    ):
        assert got == want


def test_own_slot_of_only_person_with_target_drops_the_slot() -> None:
    plan = _gen(targets=Targets(replace(T1, own_slots=("breakfast",)), None))
    assert plan.meals and not _breakfasts(plan)
    assert not plan.warnings


def test_swaps_keep_own_slot_portion_empty() -> None:
    plan = _gen(targets=OWN_P1)
    swapped = 0
    for seed in range(1, 6):
        for s in [x for x in plan.sessions if x.slot == "breakfast"]:
            new = swap_session(plan, POOL, OWN_P1, CFG, {}, seed, WEEK, s.slot, s.start_day)
            swapped += new.sessions != plan.sessions
            assert all(m.p1_portions is None for m in _breakfasts(new))
        for m in _breakfasts(plan):
            new = swap_day(plan, POOL, OWN_P1, CFG, {}, seed, WEEK, m.slot, m.day)
            swapped += new.meals != plan.meals
            assert all(x.p1_portions is None for x in _breakfasts(new))
    assert swapped


# --- minimum posiłków z Cookidoo (E11/C2) ---


def _ck_pool(ids: set[int]) -> list[Candidate]:
    return [replace(c, cookidoo=c.id in ids) for c in POOL]


def _ck_count(plan: PlanResult, pool: list[Candidate]) -> int:
    by_id = {c.id: c for c in pool}
    return sum(1 for m in plan.meals if by_id[m.recipe_id].cookidoo)


EVEN_IDS = {c.id for c in POOL if c.id % 2 == 0}


def _fresh_ck_pool() -> list[Candidate]:
    """Znajome przepisy z Cookidoo, których nie ma w planie bazowym (bez flag)."""
    plain = generate(POOL, TARGETS, replace(CFG, discovery=0), {}, 1, WEEK)
    used = {s.recipe_id for s in plain.sessions}
    return _ck_pool({c.id for c in POOL if c.familiarity >= CFG.familiar_threshold and c.id not in used})


def test_cookidoo_min_reaches_minimum() -> None:
    pool = _fresh_ck_pool()
    base = generate(pool, TARGETS, replace(CFG, discovery=0), {}, 1, WEEK)
    plan = generate(pool, TARGETS, replace(CFG, cookidoo_min=6, discovery=0), {}, 1, WEEK)
    assert _ck_count(base, pool) == 0  # minimum realnie coś zmienia
    assert _ck_count(plan, pool) >= 6
    assert not any(w.startswith("Cookidoo:") for w in plan.warnings)


def test_cookidoo_min_zero_matches_plan_without_flags() -> None:
    flagged = _ck_pool(EVEN_IDS)
    plain = _ck_pool(set())
    for seed in (1, 2, 3):
        a = generate(flagged, TARGETS, CFG, {}, seed, WEEK)
        b = generate(plain, TARGETS, CFG, {}, seed, WEEK)
        assert (a.sessions, a.meals, a.warnings) == (b.sessions, b.meals, b.warnings)


def test_cookidoo_min_warns_when_no_cookidoo_candidates() -> None:
    plain = _ck_pool(set())
    plan = generate(plain, TARGETS, replace(CFG, cookidoo_min=3), {}, 1, WEEK)
    base = generate(plain, TARGETS, CFG, {}, 1, WEEK)
    assert (plan.sessions, plan.meals) == (base.sessions, base.meals)
    assert (
        "Cookidoo: w planie 0 z 3 posiłków — brak więcej przepisów pasujących kcal i znajomością."
        in plan.warnings
    )


def test_cookidoo_min_skips_unknown_dismissed_and_off_kcal() -> None:
    cfg = replace(CFG, cookidoo_min=6, discovery=0)
    plain = generate(POOL, TARGETS, replace(CFG, discovery=0), {}, 1, WEEK)
    used = {s.recipe_id for s in plain.sessions}
    unknown = {c.id for c in POOL if c.familiarity < CFG.familiar_threshold}
    dismissed = {c.id for c in POOL if c.dismissed}
    off_kcal = {c.id for c in POOL if c.id % 4 == 0}
    good = {c.id for c in POOL if c.familiarity >= CFG.familiar_threshold} - dismissed - off_kcal - used
    pool: list[Candidate] = []
    for c in POOL:
        if c.id in unknown or c.id in dismissed:
            pool.append(replace(c, cookidoo=True))
        elif c.id in off_kcal:
            pool.append(replace(c, cookidoo=True, kcal=c.kcal * 3))
        else:
            pool.append(replace(c, cookidoo=c.id in good))
    base = generate(pool, TARGETS, replace(CFG, discovery=0), {}, 1, WEEK)
    plan = generate(pool, TARGETS, cfg, {}, 1, WEEK)
    new_ids = {m.recipe_id for m in plan.meals} - {m.recipe_id for m in base.meals}
    assert new_ids
    assert not new_ids & (unknown | dismissed | off_kcal)


def test_cookidoo_min_respects_storage_days() -> None:
    pool = _fresh_ck_pool()
    base = generate(pool, TARGETS, replace(CFG, discovery=0), {}, 1, WEEK)
    plan = generate(pool, TARGETS, replace(CFG, cookidoo_min=6, discovery=0), {}, 1, WEEK)
    base_ids = {s.recipe_id for s in base.sessions}
    new = [s for s in plan.sessions if s.recipe_id not in base_ids]
    assert new
    for s in new:
        assert (BY_ID[s.recipe_id].storage_days or 1) >= s.days


def test_cookidoo_min_keeps_discovery_sessions() -> None:
    pool = _ck_pool(EVEN_IDS)
    base = generate(pool, TARGETS, CFG, {}, 1, WEEK)
    discovered = [s for s in base.sessions if BY_ID[s.recipe_id].familiarity < CFG.familiar_threshold]
    assert discovered
    plan = generate(pool, TARGETS, replace(CFG, cookidoo_min=6), {}, 1, WEEK)
    for s in discovered:
        assert s in plan.sessions


def test_swap_session_keeps_cookidoo_minimum_when_replacement_exists() -> None:
    pool = _fresh_ck_pool()
    cfg = replace(CFG, cookidoo_min=3)
    plan = generate(pool, TARGETS, cfg, {}, 1, WEEK)
    assert _ck_count(plan, pool) >= 3
    by_id = {c.id: c for c in pool}
    swapped = 0
    for sess in plan.sessions:
        if not by_id[sess.recipe_id].cookidoo:
            continue
        res = swap_session(plan, pool, TARGETS, cfg, {}, 1, WEEK, sess.slot, sess.start_day, "random")
        if any("Po wymianie" in w for w in res.warnings):
            continue
        swapped += res.sessions != plan.sessions
        assert _ck_count(res, pool) >= 3
    assert swapped


def _ck_manual(cand: Candidate) -> tuple[list[Candidate], PlanResult]:
    ck = replace(cand, cookidoo=True)
    pool = [ck if c.id == cand.id else c for c in POOL]
    return pool, _manual_plan(ck, 1, 2)


def test_swap_session_warns_without_cookidoo_replacement() -> None:
    cand = next(c for c in POOL if "lunch" in c.slot_affinity and (c.storage_days or 0) >= 4)
    pool, plan = _ck_manual(cand)
    res = swap_session(plan, pool, TARGETS, replace(CFG, cookidoo_min=2), {}, 1, WEEK, "lunch", 1, "random")
    assert "Po wymianie mniej niż 2 posiłków z Cookidoo (brak zamiennika z Cookidoo)." in res.warnings


def test_swap_day_warns_without_cookidoo_replacement() -> None:
    cand = next(c for c in POOL if "lunch" in c.slot_affinity and c.storage_days == 2)
    pool, plan = _ck_manual(cand)
    res = swap_day(plan, pool, TARGETS, replace(CFG, cookidoo_min=2), {}, 1, WEEK, "lunch", 2, "random")
    assert "Po wymianie mniej niż 2 posiłków z Cookidoo (brak zamiennika z Cookidoo)." in res.warnings


def test_swap_day_moved_portion_does_not_force_cookidoo() -> None:
    cand = next(c for c in POOL if "lunch" in c.slot_affinity and (c.storage_days or 0) >= 4)
    pool, plan = _ck_manual(cand)
    by_id = {c.id: c for c in pool}
    picked: set[int] = set()
    for seed in range(1, 6):
        res = swap_day(
            plan, pool, TARGETS, replace(CFG, cookidoo_min=2), {}, seed, WEEK, "lunch", 2, "random"
        )
        assert not any("Po wymianie" in w for w in res.warnings)
        assert [m.day for m in res.meals if m.recipe_id == cand.id] == [1, 3]
        picked.add(next(m.recipe_id for m in res.meals if m.day == 2))
    assert any(not by_id[r].cookidoo for r in picked)
