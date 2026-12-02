"""Serwis planu tygodnia: pula przepisów, historia, generacja → zapis → odczyt, undo, zatwierdzenie.

Klej między ``planner`` (czysty algorytm) a ``store``; bez HTTP. Wszystkie zmiany planu zapisują
migawkę przed zmianą (``save_undo``), żeby „Cofnij” cofało jeden krok. Dotyczy to także zatwierdzenia;
zatwierdzony plan bez migawki „Cofnij” przywraca do szkicu bez zmiany treści.
"""

from __future__ import annotations

import json
import random
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, replace
from datetime import date, timedelta

from . import planner
from .match import DEFAULT_BASICS
from .names import person_name
from .profile import IngredientStat
from .settings import WEEKDAYS, Settings
from .shopping import Context, build_context, line_grams
from .store import PERSON_IDS, NewPlanMeal, NewPlanSession, PlanRow, RecipeLine, RecipeRow, Store
from .sync import stats
from .targets import person_targets

DAY_NAMES = ("Pn", "Wt", "Śr", "Cz", "Pt", "Sb", "Nd")

# Kategoria katalogu → sloty (PLAN_E4 decyzja 4). Wartość = premia; obecność klucza = slot dozwolony.
# Premia 0,5 dla „cudzej” kategorii (obiad z dinner, kolacja z lunch): decyzja interpretacyjna W3.
CATEGORY_SLOTS: Mapping[str, Mapping[str, float]] = {
    "breakfast": {"breakfast": 1.0},
    "lunch": {"lunch": 1.0, "dinner": 0.5},
    "dinner": {"dinner": 1.0, "lunch": 0.5},
    "snack": {"snack1": 1.0, "snack2": 1.0},
    "dessert": {"snack1": 1.0, "snack2": 1.0},
}

# Outcome.notice — kod dla routera (komunikat wybiera szablon).
NOTICE_GENERATED = "generated"
NOTICE_NEEDS_CONFIRM = "needs_confirm"
NOTICE_NO_PROFILES = "no_profiles"
NOTICE_NO_PLAN = "no_plan"
NOTICE_APPROVED = "approved"
NOTICE_UNDONE = "undone"
NOTICE_APPROVAL_UNDONE = "approval_undone"
NOTICE_NOTHING_TO_UNDO = "nothing_to_undo"
NOTICE_SWAPPED = "swapped"
NOTICE_UNCHANGED = "unchanged"
NOTICE_NOT_FOUND = "not_found"


@dataclass(frozen=True)
class Outcome:
    notice: str
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True)
class Pool:
    items: list[planner.Candidate]
    estimated: frozenset[int]  # przepisy, których kcal to szacunek


@dataclass(frozen=True)
class PersonBalance:
    label: str
    kcal: int
    target: int
    ok: bool


@dataclass(frozen=True)
class MealView:
    day: int
    slot: str
    slot_label: str
    session_id: int
    session_first: bool  # pierwszy dzień sesji — tu stoją przyciski wymiany sesji
    session_start: int
    session_days: int
    recipe_id: int
    title: str
    p1: float | None
    p2: float | None
    kcal1: int | None
    kcal2: int | None
    estimated: bool
    minutes: int | None
    storage_days: int | None
    liked: bool


@dataclass(frozen=True)
class DayView:
    index: int  # 0 = poniedziałek
    name: str
    date: date
    people: tuple[PersonBalance | None, PersonBalance | None]
    meals: tuple[MealView, ...]


@dataclass(frozen=True)
class PlanView:
    week_start: date
    prev_week: date
    next_week: date
    plan: PlanRow | None
    person_labels: tuple[str, str]
    has_target: tuple[bool, bool]
    days: tuple[DayView, ...]


def monday(day: date) -> date:
    return day - timedelta(days=day.weekday())


def monday_of(raw: str | None, today: date) -> date:
    """Poniedziałek tygodnia zawierającego ``raw`` (ISO); brak albo zły format → tydzień ``today``."""
    try:
        day = date.fromisoformat(raw) if raw else today
    except ValueError:
        day = today
    return monday(day)


def _kcal_ok(r: RecipeRow) -> bool:
    if r.kcal_source == "source":
        source_ok = True
    else:
        source_ok = r.kcal_source == "estimate" and r.est_status in ("auto", "approved")
    return source_ok and None not in (r.kcal, r.protein, r.carbs, r.fat)


def _main_ingredient(names: Iterable[tuple[str, str | None]]) -> str | None:
    for _text, name in names:
        if name is not None and name not in DEFAULT_BASICS:
            return name
    return None


def _home_ratio(recipe_lines: Iterable[RecipeLine], ctx: Context, home: frozenset[str]) -> float:
    """Udział masy linii „w domu” w masie wszystkich linii przepisu z masą; bez mas — udział liczby linii."""
    lines: list[tuple[bool, float | None]] = []
    for ln in recipe_lines:
        got = line_grams(ln, ctx)
        if got is not None:
            lines.append((got[1] in home, got[2]))
    if not lines:
        return 0.0
    massed = [(h, g) for h, g in lines if g is not None and g > 0]
    if massed:
        return sum(g for h, g in massed if h) / sum(g for _, g in massed)
    return sum(1 for h, _ in lines if h) / len(lines)


def _candidate(r: RecipeRow, main_ingredient: str | None, home_ratio: float) -> planner.Candidate:
    return planner.Candidate(
        id=r.id,
        title=r.title,
        slot_affinity=CATEGORY_SLOTS.get(r.meal_category or "", {}),
        kcal=float(r.kcal or 0.0),
        protein=float(r.protein or 0.0),
        carbs=float(r.carbs or 0.0),
        fat=float(r.fat or 0.0),
        minutes=r.minutes,
        storage_days=r.storage_days,
        familiarity=r.familiarity.ratio,
        liked=r.liked,
        main_ingredient=main_ingredient,
        dismissed=r.dismissed,
        home_ratio=home_ratio,
        cookidoo=r.source == "cookidoo",
    )


def _home_ratio_fn(
    store: Store, settings: Settings, stat_map: Mapping[str, IngredientStat], recipe_ids: Iterable[int] = ()
) -> Callable[[int], float]:
    """Udział „w domu” liczony tylko w trybie „taniej” (planner czyta go wyłącznie wtedy)."""
    if not settings.cheaper_mode:
        return lambda _rid: 0.0
    ctx = build_context(store)
    home = frozenset(n for n, s in stat_map.items() if s.at_home)
    loaded = store.recipe_lines_many(recipe_ids)

    def ratio(rid: int) -> float:
        return _home_ratio(loaded[rid] if rid in loaded else store.recipe_lines(rid), ctx, home)

    return ratio


def _stat_map(store: Store, settings: Settings) -> dict[str, IngredientStat]:
    return {s.ingredient: s for s in stats(store, settings, date.today())}


def _pool(
    store: Store, settings: Settings, stat_map: Mapping[str, IngredientStat], rows: Sequence[RecipeRow]
) -> Pool:
    """Kandydaci z wierszy przepisów (w ich kolejności); składniki czytane wsadowo dla całej puli."""
    ids = [r.id for r in rows]
    names = store.recipe_ingredient_names_many(ids)
    home_of = _home_ratio_fn(store, settings, stat_map, ids)
    return Pool(
        [_candidate(r, _main_ingredient(names[r.id]), home_of(r.id)) for r in rows],
        frozenset(r.id for r in rows if r.kcal_source == "estimate"),
    )


def _recipe_rows(
    store: Store, stat_map: Mapping[str, IngredientStat], recipe_ids: Iterable[int]
) -> list[RecipeRow]:
    rows = (store.recipe(rid, stat_map, DEFAULT_BASICS) for rid in recipe_ids)
    return [row for row in rows if row is not None]


def _pool_for(store: Store, settings: Settings, recipe_ids: Iterable[int]) -> Pool:
    """Pula tylko z podanych przepisów (także odrzuconych), bez ładowania całego katalogu."""
    stat_map = _stat_map(store, settings)
    return _pool(store, settings, stat_map, _recipe_rows(store, stat_map, set(recipe_ids)))


def candidates_for(
    store: Store, settings: Settings, recipe_ids: Iterable[int]
) -> dict[int, planner.Candidate]:
    """Kandydaci tylko dla podanych przepisów (bilans/odhaczanie), bez ładowania całego katalogu."""
    return {c.id: c for c in _pool_for(store, settings, recipe_ids).items}


def build_pool(store: Store, settings: Settings, extra_ids: Iterable[int] = ()) -> Pool:
    """Pula do planera. ``extra_ids`` (przepisy już w planie) dołączane zawsze, nawet gdy odrzucone,
    żeby wymiana i bilans nie padały na przepisie, który później odrzucono w katalogu."""
    stat_map = _stat_map(store, settings)
    rows = [
        r
        for r in store.recipes(stat_map, DEFAULT_BASICS)
        if r.meal_category in CATEGORY_SLOTS and _kcal_ok(r) and not (r.is_kids and not r.liked)
    ]
    known = {r.id for r in rows}
    rows += _recipe_rows(store, stat_map, sorted(set(extra_ids) - known))
    return _pool(store, settings, stat_map, rows)


def history(store: Store, week_start: date) -> dict[int, date]:
    """Przepisy z zatwierdzonych planów z ostatnich 14 dni. Wpisy z tego tygodnia pomijamy:
    przy regeneracji zatwierdzonego tygodnia nie mogą blokować własnych dań."""
    since = week_start - timedelta(days=planner.REPEAT_DAYS)
    week_end = week_start + timedelta(days=planner.WEEK_DAYS)
    return {
        recipe_id: eaten
        for recipe_id, eaten in store.approved_recipe_history(since).items()
        if not week_start <= eaten < week_end
    }


def _person_target(store: Store, settings: Settings, person_id: int) -> planner.PersonTarget | None:
    t = person_targets(store, settings, person_id)
    if t is None:
        return None
    return planner.PersonTarget(
        float(t.kcal), float(t.protein_g), float(t.fat_g), float(t.carb_g), store.own_slots(person_id)
    )


def build_targets(store: Store, settings: Settings) -> planner.Targets:
    return planner.Targets(
        _person_target(store, settings, PERSON_IDS[0]),
        _person_target(store, settings, PERSON_IDS[1]),
    )


def plan_config(settings: Settings) -> planner.PlanConfig:
    return planner.PlanConfig(
        slot_pct={
            "breakfast": settings.slot_breakfast_pct,
            "lunch": settings.slot_lunch_pct,
            "dinner": settings.slot_dinner_pct,
            "snack1": settings.slot_snack1_pct,
            "snack2": settings.slot_snack2_pct,
        },
        cook_days=tuple(sorted(WEEKDAYS.index(d) for d in settings.cook_days)),
        max_minutes_weekday=settings.max_minutes_weekday,
        session_days_max=settings.session_days_max,
        discovery=settings.discovery,
        familiar_threshold=settings.familiar_threshold / 100,
        cheaper=settings.cheaper_mode,
        cookidoo_min=settings.cookidoo_min_per_week
        if "cookidoo" in settings.sources and settings.cookidoo_configured
        else 0,
    )


OwnSlots = list[list[str]]  # sloty „własne” osoby 1 i 2


def _params_json(config: planner.PlanConfig, targets: planner.Targets, own: OwnSlots) -> str:
    return json.dumps(
        {"config": asdict(config), "targets": asdict(targets), "own_slots": own}, sort_keys=True
    )


def _profile_own_slots(store: Store) -> OwnSlots:
    return [list(store.own_slots(pid)) for pid in PERSON_IDS]


def frozen_setup(plan: PlanRow) -> tuple[OwnSlots, dict[str, int]]:
    """Sloty „własne” i udziały slotów z chwili generacji; plany sprzed E10 nie mają „własnych”."""
    params = json.loads(plan.params_json)
    own: OwnSlots = params.get("own_slots", [[], []])
    pct: dict[str, int] = params.get("config", {}).get("slot_pct", {})
    return own, pct


def _frozen_own_slots(plan: PlanRow) -> OwnSlots:
    return frozen_setup(plan)[0]


def _plan_targets(store: Store, settings: Settings, plan: PlanRow) -> planner.Targets:
    """Aktualne cele, ale sloty „własne” z planu, nie z profilu (zmiana działa od następnej generacji)."""
    now = build_targets(store, settings)
    own1, own2 = _frozen_own_slots(plan)
    return planner.Targets(
        None if now.p1 is None else replace(now.p1, own_slots=tuple(own1)),
        None if now.p2 is None else replace(now.p2, own_slots=tuple(own2)),
    )


def _to_result(store: Store, plan_id: int) -> planner.PlanResult:
    sessions = store.plan_sessions(plan_id)
    by_id = {s.id: s for s in sessions}
    return planner.PlanResult(
        tuple(planner.Session(s.slot, s.recipe_id, s.start_day, s.days) for s in sessions),
        tuple(
            planner.Meal(m.day, m.slot, by_id[m.session_id].recipe_id, m.p1_portions, m.p2_portions)
            for m in store.plan_meals(plan_id)
        ),
    )


def _contents(result: planner.PlanResult) -> tuple[list[NewPlanSession], list[NewPlanMeal]]:
    """Sesje i posiłki w formie zapisu. Posiłek łączy się z sesją po (slot, recipe_id); przepis
    występuje w planie najwyżej raz, więc para jest jednoznaczna."""
    sessions = [NewPlanSession(s.slot, s.recipe_id, s.start_day, s.days) for s in result.sessions]
    index = {(s.slot, s.recipe_id): i for i, s in enumerate(result.sessions)}
    meals = [
        NewPlanMeal(m.day, m.slot, index[(m.slot, m.recipe_id)], m.p1_portions, m.p2_portions)
        for m in result.meals
    ]
    return sessions, meals


def _snapshot(store: Store, plan: PlanRow) -> str:
    sessions = store.plan_sessions(plan.id)
    index = {s.id: i for i, s in enumerate(sessions)}
    data = {
        "status": plan.status,
        "own_slots": _frozen_own_slots(plan),
        "sessions": [
            {"slot": s.slot, "recipe_id": s.recipe_id, "start_day": s.start_day, "days": s.days}
            for s in sessions
        ],
        "meals": [
            {
                "day": m.day,
                "slot": m.slot,
                "session_index": index[m.session_id],
                "p1_portions": m.p1_portions,
                "p2_portions": m.p2_portions,
            }
            for m in store.plan_meals(plan.id)
        ],
    }
    return json.dumps(data, sort_keys=True)


def _random_seed() -> int:
    return random.randrange(1, 2**31)


def generate(
    store: Store,
    settings: Settings,
    week_start: date,
    *,
    confirm: bool = False,
    seed: int | None = None,
) -> Outcome:
    """Generuje plan tygodnia. Zatwierdzony tydzień zmienia się tylko z ``confirm=True``."""
    targets = build_targets(store, settings)
    if targets.p1 is None and targets.p2 is None:
        return Outcome(NOTICE_NO_PROFILES)
    plan = store.plan(week_start)
    if plan is not None and plan.status == "approved" and not confirm:
        return Outcome(NOTICE_NEEDS_CONFIRM)
    config = plan_config(settings)
    seed = _random_seed() if seed is None else seed
    pool = build_pool(store, settings)
    result = planner.generate(pool.items, targets, config, history(store, week_start), seed, week_start)
    sessions, meals = _contents(result)
    params = _params_json(config, targets, _profile_own_slots(store))
    if plan is None:
        store.save_plan(week_start, "draft", seed, params, sessions, meals)
    else:
        store.save_undo(plan.id, _snapshot(store, plan))
        store.replace_plan_contents(plan.id, sessions, meals)
        store.update_plan_params(plan.id, seed, params)
        if plan.status == "approved":
            store.set_plan_status(plan.id, "draft")
    return Outcome(NOTICE_GENERATED, result.warnings)


def approve(store: Store, week_start: date) -> Outcome:
    plan = store.plan(week_start)
    if plan is None:
        return Outcome(NOTICE_NO_PLAN)
    if plan.status != "approved":  # ponowne zatwierdzenie nie może nadpisać migawki szkicu
        store.save_undo(plan.id, _snapshot(store, plan))
        store.set_plan_status(plan.id, "approved")
    return Outcome(NOTICE_APPROVED)


SwapOp = Callable[
    [
        planner.PlanResult,
        list[planner.Candidate],
        planner.Targets,
        planner.PlanConfig,
        Mapping[int, date],
        int,
    ],
    planner.PlanResult,
]


def _apply(store: Store, settings: Settings, plan: PlanRow, op: SwapOp) -> Outcome:
    targets = _plan_targets(store, settings, plan)
    if targets.p1 is None and targets.p2 is None:
        return Outcome(NOTICE_NO_PROFILES)
    current = _to_result(store, plan.id)
    pool = build_pool(store, settings, extra_ids={s.recipe_id for s in current.sessions})
    config = plan_config(settings)
    new = op(current, pool.items, targets, config, history(store, plan.week_start), _random_seed())
    if new == current:
        return Outcome(NOTICE_UNCHANGED, new.warnings)
    store.save_undo(plan.id, _snapshot(store, plan))
    sessions, meals = _contents(new)
    store.replace_plan_contents(plan.id, sessions, meals)
    return Outcome(NOTICE_SWAPPED, new.warnings)


def swap_session(store: Store, settings: Settings, week_start: date, session_id: int, mode: str) -> Outcome:
    plan = store.plan(week_start)
    if plan is None:
        return Outcome(NOTICE_NO_PLAN)
    sess = next((s for s in store.plan_sessions(plan.id) if s.id == session_id), None)
    if sess is None:
        return Outcome(NOTICE_NOT_FOUND)

    def op(
        cur: planner.PlanResult,
        pool: list[planner.Candidate],
        targets: planner.Targets,
        config: planner.PlanConfig,
        hist: Mapping[int, date],
        seed: int,
    ) -> planner.PlanResult:
        return planner.swap_session(
            cur, pool, targets, config, hist, seed, plan.week_start, sess.slot, sess.start_day, mode
        )

    return _apply(store, settings, plan, op)


def swap_day(store: Store, settings: Settings, week_start: date, day: int, slot: str, mode: str) -> Outcome:
    plan = store.plan(week_start)
    if plan is None:
        return Outcome(NOTICE_NO_PLAN)

    def op(
        cur: planner.PlanResult,
        pool: list[planner.Candidate],
        targets: planner.Targets,
        config: planner.PlanConfig,
        hist: Mapping[int, date],
        seed: int,
    ) -> planner.PlanResult:
        return planner.swap_day(cur, pool, targets, config, hist, seed, plan.week_start, slot, day, mode)

    return _apply(store, settings, plan, op)


def undo(store: Store, week_start: date) -> Outcome:
    plan = store.plan(week_start)
    if plan is None:
        return Outcome(NOTICE_NO_PLAN)
    snapshot = store.pop_undo(plan.id)
    if snapshot is None:
        if plan.status != "approved":
            return Outcome(NOTICE_NOTHING_TO_UNDO)
        store.set_plan_status(plan.id, "draft")
        return Outcome(NOTICE_APPROVAL_UNDONE)
    data = json.loads(snapshot)
    store.replace_plan_contents(
        plan.id,
        [NewPlanSession(**s) for s in data["sessions"]],
        [NewPlanMeal(**m) for m in data["meals"]],
    )
    own = data.get("own_slots", [[], []])
    if own != _frozen_own_slots(plan):  # cofnięcie regeneracji przywraca też jej zbiór „własnych”
        params = {**json.loads(plan.params_json), "own_slots": own}
        store.update_plan_params(plan.id, plan.seed, json.dumps(params, sort_keys=True))
    if data["status"] != plan.status:
        store.set_plan_status(plan.id, data["status"])
    unapproved = plan.status == "approved" and data["status"] == "draft"
    return Outcome(NOTICE_APPROVAL_UNDONE if unapproved else NOTICE_UNDONE)


def view(store: Store, settings: Settings, week_start: date) -> PlanView:
    plan = store.plan(week_start)
    targets = build_targets(store, settings) if plan is None else _plan_targets(store, settings, plan)
    labels = (person_name(store, settings, PERSON_IDS[0]), person_name(store, settings, PERSON_IDS[1]))
    has_target = (targets.p1 is not None, targets.p2 is not None)
    prev_week = week_start - timedelta(days=planner.WEEK_DAYS)
    next_week = week_start + timedelta(days=planner.WEEK_DAYS)
    if plan is None:
        days = tuple(_empty_day(week_start, i) for i in range(planner.WEEK_DAYS))
        return PlanView(week_start, prev_week, next_week, None, labels, has_target, days)

    current = _to_result(store, plan.id)
    pool = _pool_for(store, settings, {s.recipe_id for s in current.sessions})
    by_id = {c.id: c for c in pool.items}
    config = plan_config(settings)
    balances = planner.evaluate(current, pool.items, targets, config)
    sessions = {s.id: s for s in store.plan_sessions(plan.id)}
    meals_by_day: dict[int, list[MealView]] = {i: [] for i in range(planner.WEEK_DAYS)}
    for m in store.plan_meals(plan.id):
        sess = sessions[m.session_id]
        cand = by_id[sess.recipe_id]
        meals_by_day[m.day].append(
            MealView(
                day=m.day,
                slot=m.slot,
                slot_label=planner.SLOT_NAMES_PL[m.slot],
                session_id=sess.id,
                session_first=sess.start_day == m.day,
                session_start=sess.start_day,
                session_days=sess.days,
                recipe_id=cand.id,
                title=cand.title,
                p1=m.p1_portions,
                p2=m.p2_portions,
                kcal1=_kcal(m.p1_portions, cand.kcal),
                kcal2=_kcal(m.p2_portions, cand.kcal),
                estimated=cand.id in pool.estimated,
                minutes=cand.minutes,
                storage_days=cand.storage_days,
                liked=cand.liked,
            )
        )
    days = tuple(
        DayView(
            index=bal.day,
            name=DAY_NAMES[bal.day],
            date=week_start + timedelta(days=bal.day),
            people=(_balance(bal.p1, labels[0]), _balance(bal.p2, labels[1])),
            meals=tuple(sorted(meals_by_day[bal.day], key=lambda x: planner.DISPLAY_SLOTS.index(x.slot))),
        )
        for bal in balances
    )
    return PlanView(week_start, prev_week, next_week, plan, labels, has_target, days)


def _kcal(portions: float | None, kcal_per_portion: float) -> int | None:
    return None if portions is None else round(portions * kcal_per_portion)


def _balance(person: planner.PersonDay | None, label: str) -> PersonBalance | None:
    if person is None:
        return None
    return PersonBalance(label, round(person.kcal), round(person.target_kcal), person.within_tolerance)


def _empty_day(week_start: date, index: int) -> DayView:
    return DayView(index, DAY_NAMES[index], week_start + timedelta(days=index), (None, None), ())
