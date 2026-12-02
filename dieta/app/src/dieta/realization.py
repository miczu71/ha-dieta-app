"""Realizacja planu: odhaczanie posiłków (osoba × dzień × slot) i bilans dnia/tygodnia.

Serwis bez HTTP. Dziennik (``meal_log``) jest niezależny od ``plan_meal``: przy odhaczeniu zapisujemy
migawkę przepisu i wartości, więc późniejsza regeneracja planu nie zmienia bilansu. Brak wiersza =
„bez odpowiedzi” (nie liczy się do bilansu). Sloty „własne” nie mają porcji w planie i nie wymagają planu
do wpisu; przekąski leżą osobno i tylko dodają się do bilansu.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, timedelta

from . import planner
from .names import person_name
from .plan_service import DAY_NAMES, candidates_for, frozen_setup, monday, plan_config
from .settings import Settings
from .store import (
    PERSON_IDS,
    ActivityDay,
    MealLogEntry,
    PlanMeal,
    PlanRow,
    PlanSession,
    SnackEntry,
    Store,
)
from .targets import person_targets

NOTICE_OK = "ok"
NOTICE_NO_PLAN = "no_plan"
NOTICE_NOT_APPROVED = "not_approved"
NOTICE_OUT_OF_WINDOW = "out_of_window"
NOTICE_NO_MEAL = "no_meal"
NOTICE_BAD = "bad"

WINDOW_DAYS = 7
STATUSES = ("eaten", "skipped", "substitute")
MAX_NAME_CHARS = 80
MAX_KCAL = 5000.0
MAX_MACRO = 1000.0
SNACK_SLOT = "przekaska"  # przekąska: wpis poza slotami planu
# ``data_until`` z Garmina: ``2030-01-02T23:59:00``, bywa też ze spacją i strefą (``2030-01-01 23:00 +01``)
_DATA_UNTIL = re.compile(
    r"\d{4}-\d{2}-\d{2}[T ]((?:[01]\d|2[0-3]):[0-5]\d)(?::\d{2}(?:\.\d+)?)?\s*(?:Z|[+-]\d{2}(?::?\d{2})?)?"
)


@dataclass(frozen=True)
class Outcome:
    notice: str


@dataclass(frozen=True)
class MealPerson:
    portions: float
    planned_kcal: float
    status: str | None  # None = bez odpowiedzi
    logged_kcal: float | None
    sub_name: str | None
    has_items: bool = False  # zamiennik ze składników (edycja w ``wpis``)


@dataclass(frozen=True)
class OwnMeal:
    """Slot bez zaplanowanej porcji osoby: „własny” albo sam wiersz dziennika."""

    person_id: int
    slot: str
    slot_label: str
    own: bool  # slot nadal jest własny (można wpisywać)
    budget_kcal: float | None
    status: str | None
    title: str | None
    kcal: float | None


@dataclass(frozen=True)
class MealLog:
    slot: str
    slot_label: str
    title: str
    recipe_id: int
    session_days: int
    per_person: tuple[MealPerson | None, MealPerson | None]


@dataclass(frozen=True)
class PersonDayLog:
    label: str
    target_kcal: float
    eaten_kcal: float
    eaten_protein: float
    eaten_fat: float
    eaten_carbs: float
    unanswered: int
    garmin: bool = False  # osoba ma konto Garmin
    burned_kcal: int | None = None
    burned_partial: bool = False  # dzień niedomknięty
    burned_until: str | None = None  # HH:MM, tylko dla cząstkowego
    steps: int | None = None
    active_minutes: int | None = None


@dataclass(frozen=True)
class DayLog:
    day: date
    editable: bool
    plan_status: str | None
    people: tuple[PersonDayLog | None, PersonDayLog | None]
    meals: tuple[MealLog, ...]
    own: tuple[OwnMeal, ...] = ()
    snacks: tuple[tuple[SnackEntry, ...], tuple[SnackEntry, ...]] = ((), ())
    in_window: bool = False  # własne wpisy i przekąski: tylko okno edycji, bez wymogu planu


@dataclass(frozen=True)
class PersonDayTotals:
    day: int  # 0 = poniedziałek
    name: str
    date: date
    eaten_kcal: float
    target_kcal: float
    unanswered: int
    future: bool
    burned_kcal: int | None = None  # tylko dzień zamknięty (przed dziś i pełny) z danymi


@dataclass(frozen=True)
class PersonWeek:
    label: str
    days: tuple[PersonDayTotals, ...]
    eaten_kcal: float
    target_kcal: float  # suma celów dni <= dziś
    unanswered: int
    leftover_portions: float
    garmin: bool = False  # osoba ma konto Garmin
    burned_kcal: int | None = None  # suma dni z ``burned_kcal``; None = żadnego
    burned_eaten_kcal: float = 0.0  # zjedzone tylko z tych samych dni
    burned_days: int = 0


@dataclass(frozen=True)
class WeekBalance:
    week_start: date
    prev_week: date
    next_week: date
    plan_status: str | None
    people: tuple[PersonWeek | None, PersonWeek | None]


def _in_window(day: date, today: date) -> bool:
    return today - timedelta(days=WINDOW_DAYS) <= day <= today


def _portions(meal: PlanMeal, person_id: int) -> float | None:
    return meal.p1_portions if person_id == PERSON_IDS[0] else meal.p2_portions


def _valid_number(value: float | None, high: float) -> bool:
    return value is not None and 0 <= value <= high


def _valid_input(
    person_id: int,
    slot: str,
    status: str,
    name: str,
    kcal: float | None,
    macros: tuple[float | None, float | None, float | None],
) -> bool:
    if status not in STATUSES or person_id not in PERSON_IDS or slot not in planner.SLOTS:
        return False
    if status != "substitute":
        return True
    clean = name.strip()
    if not clean or len(clean) > MAX_NAME_CHARS or not _valid_number(kcal, MAX_KCAL):
        return False
    return all(m is None or _valid_number(m, MAX_MACRO) for m in macros)


def _enabled_own(own: Sequence[Sequence[str]], pct: Mapping[str, float]) -> dict[int, tuple[str, ...]]:
    """Sloty własne osób zawężone do włączonych (udział > 0), w kolejności dnia."""
    return {
        pid: tuple(s for s in planner.SLOTS if s in own[i] and pct.get(s, 0) > 0)
        for i, pid in enumerate(PERSON_IDS)
    }


def _frozen_own(plan: PlanRow) -> dict[int, tuple[str, ...]]:
    """Włączone sloty własne zamrożone w planie (plany sprzed E10: brak)."""
    return _enabled_own(*frozen_setup(plan))


def _slot_setup(
    store: Store, settings: Settings, plan: PlanRow | None
) -> tuple[dict[int, tuple[str, ...]], Mapping[str, float]]:
    """Włączone sloty własne osób i udziały slotów: z planu tygodnia, a bez planu z profilu i opcji."""
    if plan is None:
        profile = [store.own_slots(pid) for pid in PERSON_IDS]
        pct = plan_config(settings).slot_pct
        return _enabled_own(profile, pct), pct
    own, pct = frozen_setup(plan)
    return _enabled_own(own, pct), pct


@dataclass(frozen=True)
class Target:
    """Do czego przypiąć własny wpis: przepis i porcje zaplanowanego posiłku (albo nic)."""

    recipe_id: int | None = None
    portions: float | None = None


def _planned_meal(store: Store, plan: PlanRow, day: date, person_id: int, slot: str) -> PlanMeal | None:
    """Posiłek planu, w którym ta osoba ma porcję."""
    return next(
        (
            m
            for m in store.plan_meals(plan.id)
            if m.day == day.weekday() and m.slot == slot and _portions(m, person_id) is not None
        ),
        None,
    )


def _plan_refusal(plan: PlanRow | None) -> str:
    if plan is None:
        return NOTICE_NO_PLAN
    return NOTICE_NOT_APPROVED if plan.status != "approved" else NOTICE_NO_MEAL


def entry_target(
    store: Store,
    settings: Settings,
    day: date,
    person_id: int,
    slot: str,
    today: date,
    *,
    snack_id: int | None = None,
) -> tuple[str, Target | None]:
    """Czy osoba może zapisać własny wpis (``slot`` = slot planu albo ``przekaska``).

    Zwraca (NOTICE_OK, cel) albo (powód odmowy, None).
    """
    if person_id not in PERSON_IDS or (slot != SNACK_SLOT and slot not in planner.SLOTS):
        return NOTICE_BAD, None
    if not _in_window(day, today):
        return NOTICE_OUT_OF_WINDOW, None
    if slot == SNACK_SLOT:
        if snack_id is not None and not any(
            s.id == snack_id and s.person_id == person_id for s in store.snacks(day, day)
        ):
            return NOTICE_BAD, None
        return NOTICE_OK, Target()
    plan = store.plan(monday(day))
    meal = None if plan is None else _planned_meal(store, plan, day, person_id, slot)
    if plan is not None and meal is not None:
        if plan.status != "approved":
            return NOTICE_NOT_APPROVED, None
        session = next((s for s in store.plan_sessions(plan.id) if s.id == meal.session_id), None)
        if session is None:
            return NOTICE_NO_MEAL, None
        return NOTICE_OK, Target(session.recipe_id, _portions(meal, person_id))
    if slot in _slot_setup(store, settings, plan)[0][person_id]:
        return NOTICE_OK, Target()
    return _plan_refusal(plan), None


def delete_snack(store: Store, day: date, person_id: int, snack_id: int, today: date) -> Outcome:
    if person_id not in PERSON_IDS:
        return Outcome(NOTICE_BAD)
    if not _in_window(day, today):
        return Outcome(NOTICE_OUT_OF_WINDOW)
    return Outcome(NOTICE_OK if store.delete_snack(snack_id, day, person_id) else NOTICE_BAD)


def mark(
    store: Store,
    settings: Settings,
    day: date,
    person_id: int,
    slot: str,
    status: str,
    today: date,
    *,
    name: str = "",
    kcal: float | None = None,
    protein: float | None = None,
    fat: float | None = None,
    carbs: float | None = None,
) -> Outcome:
    """Zapisuje stan posiłku osoby; ten sam (dzień, osoba, slot) nadpisuje poprzedni wpis."""
    if not _valid_input(person_id, slot, status, name, kcal, (protein, fat, carbs)):
        return Outcome(NOTICE_BAD)
    if not _in_window(day, today):
        return Outcome(NOTICE_OUT_OF_WINDOW)
    plan = store.plan(monday(day))
    meal = None if plan is None else _planned_meal(store, plan, day, person_id, slot)
    if meal is None and status == "skipped" and slot in _slot_setup(store, settings, plan)[0][person_id]:
        title = planner.SLOT_NAMES_PL[slot]
        store.set_meal_log(
            MealLogEntry(day, person_id, slot, status, None, title, None, 0.0, None, None, None)
        )
        return Outcome(NOTICE_OK)
    if plan is None or plan.status != "approved" or meal is None:
        return Outcome(_plan_refusal(plan))
    portions = _portions(meal, person_id)
    assert portions is not None  # ``_planned_meal``
    session = next((s for s in store.plan_sessions(plan.id) if s.id == meal.session_id), None)
    if session is None:
        return Outcome(NOTICE_NO_MEAL)
    cand = candidates_for(store, settings, {session.recipe_id}).get(session.recipe_id)
    if cand is None:
        return Outcome(NOTICE_NO_MEAL)

    macros: tuple[float | None, float | None, float | None]
    if status == "eaten":
        title, shown_kcal = cand.title, portions * cand.kcal
        macros = (portions * cand.protein, portions * cand.fat, portions * cand.carbs)
    elif status == "skipped":
        title, shown_kcal, macros = cand.title, 0.0, (None, None, None)
    else:  # substitute: kcal zwalidowane w _valid_input
        title, shown_kcal, macros = name.strip(), kcal or 0.0, (protein, fat, carbs)
    entry = MealLogEntry(day, person_id, slot, status, cand.id, title, portions, shown_kcal, *macros)
    store.set_meal_log(entry)
    return Outcome(NOTICE_OK)


def clear(store: Store, day: date, person_id: int, slot: str, today: date) -> Outcome:
    """Cofnięcie odhaczenia = usunięcie wiersza (brak wiersza też jest ``ok``)."""
    if person_id not in PERSON_IDS or slot not in planner.SLOTS:
        return Outcome(NOTICE_BAD)
    if not _in_window(day, today):
        return Outcome(NOTICE_OUT_OF_WINDOW)
    store.clear_meal_log(day, person_id, slot)
    return Outcome(NOTICE_OK)


def _approved(plan: PlanRow | None) -> PlanRow | None:
    return plan if plan is not None and plan.status == "approved" else None


def _unanswered(
    meals: list[PlanMeal],
    own: Mapping[int, tuple[str, ...]],
    day: date,
    logged: set[tuple[int, str]],
) -> dict[int, int]:
    """Posiłki i sloty własne dnia bez wiersza w dzienniku; puste ``meals`` i ``own`` = same zera."""
    expected = {
        (pid, m.slot)
        for m in meals
        if m.day == day.weekday()
        for pid in PERSON_IDS
        if _portions(m, pid) is not None
    }
    expected |= {(pid, slot) for pid, slots in own.items() for slot in slots}
    counts = {pid: 0 for pid in PERSON_IDS}
    for pid, _ in expected - logged:
        counts[pid] += 1
    return counts


def unanswered_for(store: Store, day: date, today: date) -> dict[int, int]:
    """Liczba posiłków i slotów własnych bez wiersza w dzienniku (plan zatwierdzony, dni <= dziś)."""
    plan = _approved(store.plan(monday(day)))
    if day > today or plan is None:
        return {pid: 0 for pid in PERSON_IDS}
    logged = {(e.person_id, e.slot) for e in store.meal_log(day, day)}
    return _unanswered(store.plan_meals(plan.id), _frozen_own(plan), day, logged)


def _activity(store: Store, person_id: int, start: date, end: date) -> dict[date, ActivityDay] | None:
    """Dni z danymi Garmina (zegarek i spalone > 0); None = osoba bez konta."""
    if store.garmin_account(person_id) is None:
        return None
    return {
        d.day: d
        for d in store.activity_days(person_id, start, end)
        if d.wellness and d.total_kcal and d.total_kcal > 0
    }


def _until_time(data_until: str | None) -> str | None:
    match = _DATA_UNTIL.fullmatch(data_until or "")
    return None if match is None else match[1]


def _with_burned(person: PersonDayLog, activity: ActivityDay | None) -> PersonDayLog:
    person = replace(person, garmin=True)
    if activity is None:
        return person
    return replace(
        person,
        burned_kcal=activity.total_kcal,
        burned_partial=not activity.complete,
        burned_until=None if activity.complete else _until_time(activity.data_until),
        steps=activity.steps,
        active_minutes=activity.active_minutes,
    )


def day_log(store: Store, settings: Settings, day: date, today: date) -> DayLog:
    plan = store.plan(monday(day))
    entries = {(e.person_id, e.slot): e for e in store.meal_log(day, day)}
    with_items = store.meal_log_item_keys(day)
    snacks = store.snacks(day, day)
    meals: list[MealLog] = []
    planned: set[tuple[int, str]] = set()
    all_meals = [] if plan is None else store.plan_meals(plan.id)
    if plan is not None:
        sessions: dict[int, PlanSession] = {s.id: s for s in store.plan_sessions(plan.id)}
        by_id = candidates_for(store, settings, {s.recipe_id for s in sessions.values()})
        plan_meals = [m for m in all_meals if m.day == day.weekday()]
        for m in sorted(plan_meals, key=lambda x: planner.SLOTS.index(x.slot)):
            sess = sessions.get(m.session_id)
            cand = None if sess is None else by_id.get(sess.recipe_id)
            if sess is None or cand is None:
                continue  # niespójny plan (brak sesji/przepisu) nie może wywracać widoku
            per: list[MealPerson | None] = []
            for pid in PERSON_IDS:
                portions = _portions(m, pid)
                if portions is None:
                    per.append(None)
                    continue
                planned.add((pid, m.slot))
                e = entries.get((pid, m.slot))
                per.append(
                    MealPerson(
                        portions,
                        portions * cand.kcal,
                        None if e is None else e.status,
                        None if e is None else e.kcal,
                        e.title if e is not None and e.status == "substitute" else None,
                        (pid, m.slot) in with_items,
                    )
                )
            meals.append(
                MealLog(
                    m.slot, planner.SLOT_NAMES_PL[m.slot], cand.title, cand.id, sess.days,
                    (per[0], per[1]),
                )
            )  # fmt: skip
    approved = _approved(plan)
    counted = approved is not None and day <= today
    unanswered = _unanswered(
        all_meals if counted else [],
        _frozen_own(approved) if approved is not None and counted else {},
        day,
        set(entries),
    )
    targets = {pid: person_targets(store, settings, pid) for pid in PERSON_IDS}
    own_slots, pct = _slot_setup(store, settings, plan)
    own_keys = {(pid, slot) for pid, slots in own_slots.items() for slot in slots}
    own: list[OwnMeal] = []
    for pid, slot in sorted(
        (own_keys | set(entries)) - planned, key=lambda k: (planner.SLOTS.index(k[1]), k[0])
    ):
        e = entries.get((pid, slot))
        target = targets[pid]
        is_own = (pid, slot) in own_keys
        own.append(
            OwnMeal(
                pid,
                slot,
                planner.SLOT_NAMES_PL[slot],
                is_own,
                float(target.kcal) * pct[slot] / 100 if is_own and target is not None else None,
                None if e is None else e.status,
                None if e is None else e.title,
                None if e is None else e.kcal,
            )
        )
    people: list[PersonDayLog | None] = []
    for pid in PERSON_IDS:
        target = targets[pid]
        if target is None:
            people.append(None)
            continue
        rows: list[MealLogEntry | SnackEntry] = [e for (p, _), e in entries.items() if p == pid]
        rows += [s for s in snacks if s.person_id == pid]
        person = PersonDayLog(
            person_name(store, settings, pid),
            float(target.kcal),
            sum(e.kcal for e in rows),
            sum(e.protein or 0.0 for e in rows),
            sum(e.fat or 0.0 for e in rows),
            sum(e.carbs or 0.0 for e in rows),
            unanswered[pid],
        )
        activity = _activity(store, pid, day, day)
        people.append(person if activity is None else _with_burned(person, activity.get(day)))
    return DayLog(
        day,
        approved is not None and _in_window(day, today),
        None if plan is None else plan.status,
        (people[0], people[1]),
        tuple(meals),
        tuple(own),
        (
            tuple(s for s in snacks if s.person_id == PERSON_IDS[0]),
            tuple(s for s in snacks if s.person_id == PERSON_IDS[1]),
        ),
        _in_window(day, today),
    )


def _leftover(store: Store, plan: PlanRow | None, rows: list[MealLogEntry]) -> dict[int, float]:
    """Porcje z posiłków skipped/substitute należących do sesji wielodniowych bieżącego planu."""
    totals = {pid: 0.0 for pid in PERSON_IDS}
    if plan is None:
        return totals
    multi = {s.recipe_id for s in store.plan_sessions(plan.id) if s.days > 1}
    for e in rows:
        if e.status in ("skipped", "substitute") and e.recipe_id in multi:
            totals[e.person_id] += e.portions or 0.0
    return totals


def week_balance(store: Store, settings: Settings, week_start: date, today: date) -> WeekBalance:
    plan = store.plan(week_start)
    rows = store.meal_log(week_start, week_start + timedelta(days=planner.WEEK_DAYS - 1))
    dates = [week_start + timedelta(days=i) for i in range(planner.WEEK_DAYS)]
    approved = _approved(plan)
    meals = [] if approved is None else store.plan_meals(approved.id)
    own = {} if approved is None else _frozen_own(approved)
    unanswered = {
        d: _unanswered(
            meals if d <= today else [],
            own if d <= today else {},
            d,
            {(e.person_id, e.slot) for e in rows if e.day == d},
        )
        for d in dates
    }
    eaten: list[MealLogEntry | SnackEntry] = [*rows, *store.snacks(week_start, dates[-1])]
    leftover = _leftover(store, plan, rows)
    people: list[PersonWeek | None] = []
    for pid in PERSON_IDS:
        target = person_targets(store, settings, pid)
        if target is None:
            people.append(None)
            continue
        activity = _activity(store, pid, week_start, dates[-1])
        closed = {
            d: a.total_kcal for d, a in (activity or {}).items() if d < today and a.complete and a.total_kcal
        }
        days = tuple(
            PersonDayTotals(
                i,
                DAY_NAMES[i],
                d,
                sum(e.kcal for e in eaten if e.person_id == pid and e.day == d),
                float(target.kcal),
                unanswered[d][pid],
                d > today,
                closed.get(d),
            )
            for i, d in enumerate(dates)
        )
        burned = [(t.burned_kcal, t.eaten_kcal) for t in days if t.burned_kcal is not None]
        people.append(
            PersonWeek(
                person_name(store, settings, pid),
                days,
                sum(t.eaten_kcal for t in days),
                sum(t.target_kcal for t in days if not t.future),
                sum(t.unanswered for t in days),
                leftover[pid],
                activity is not None,
                sum(b for b, _ in burned) if burned else None,
                sum(e for _, e in burned),
                len(burned),
            )
        )
    return WeekBalance(
        week_start,
        week_start - timedelta(days=planner.WEEK_DAYS),
        week_start + timedelta(days=planner.WEEK_DAYS),
        None if plan is None else plan.status,
        (people[0], people[1]),
    )
