"""Lokalny magazyn SQLite: profile osób i historia wagi.

Połączenie otwierane na każdą operację (krótkie, bez współdzielenia między wątkami FastAPI).
Schemat wersjonowany przez ``PRAGMA user_version``; kolejne migracje dopisujemy na końcu listy.
"""

import calendar
import itertools
import json
import re
import shutil
import sqlite3
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import closing
from dataclasses import dataclass, field, fields
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, ClassVar, Literal, cast

from dieta.dictionary import Durability, normalize_name
from dieta.match import Familiarity, familiarity
from dieta.profile import IngredientStat
from dieta.sources.base import Recipe
from dieta.zakupy_client import CatalogItem, Purchase, ShelfItem

PERSON_IDS = (1, 2)
ING_PREFIX = "ing:"  # kod mapowania składnika przepisu (bez zakupu)
CatalogStatus = Literal["rule", "ai", "pending", "approved", "excluded"]
MappingStatus = Literal["rule", "seed", "ai", "pending", "approved", "excluded"]
PRICED_MAPPING_STATUSES: tuple[MappingStatus, ...] = ("rule", "seed", "ai", "approved")  # liczące się
MetaStatus = Literal["rule", "ai", "pending", "approved"]
RecipeFlag = Literal["liked", "dismissed"]
EstStatus = Literal["auto", "pending", "approved"]
NutritionSource = Literal["table", "off", "llm", "manual"]
MEAL_CATEGORIES = ("breakfast", "lunch", "dinner", "snack", "dessert")

_PROFILE_COLUMNS = (
    "person_id",
    "sex",
    "age",
    "birth_date",
    "birth_date_approx",
    "height_cm",
    "pal_level",
    "goal",
    "pace_kg_week",
    "kcal_override",
    "protein_g_kg",
    "fat_pct",
)

# Migracja i-ta (od 1) podnosi user_version do i. Nie wolno edytować istniejących wpisów.
_MIGRATIONS: list[str] = [
    """
    CREATE TABLE profile (
        person_id INTEGER PRIMARY KEY CHECK(person_id IN (1,2)),
        sex TEXT NOT NULL,
        age INTEGER NOT NULL,
        height_cm REAL NOT NULL,
        pal_level INTEGER NOT NULL,
        goal TEXT NOT NULL,
        pace_kg_week REAL NOT NULL,
        kcal_override INTEGER,
        protein_g_kg REAL,
        fat_pct REAL NOT NULL
    );
    CREATE TABLE weight (
        person_id INTEGER NOT NULL,
        day TEXT NOT NULL,
        kg REAL NOT NULL,
        PRIMARY KEY (person_id, day)
    );
    """,
    """
    CREATE TABLE purchase (
        code TEXT PRIMARY KEY,
        chain TEXT NOT NULL,
        name TEXT NOT NULL,
        names_json TEXT NOT NULL,
        purchases INTEGER NOT NULL,
        spend REAL NOT NULL,
        first TEXT NOT NULL,
        last TEXT NOT NULL,
        dates_json TEXT NOT NULL,
        category TEXT NOT NULL,
        fetched_at TEXT NOT NULL
    );
    CREATE TABLE ingredient (
        id INTEGER PRIMARY KEY,
        name TEXT NOT NULL UNIQUE,
        durability TEXT CHECK(durability IN ('fresh','chilled','dry','frozen'))
    );
    CREATE TABLE mapping (
        code TEXT PRIMARY KEY,
        ingredient_id INTEGER REFERENCES ingredient(id),
        status TEXT NOT NULL CHECK(status IN ('rule','seed','ai','pending','approved','excluded')),
        source_name TEXT NOT NULL DEFAULT ''
    );
    CREATE TABLE meta (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL
    );
    """,
    """
    CREATE TABLE recipe (
        id INTEGER PRIMARY KEY,
        source TEXT NOT NULL,
        source_id TEXT NOT NULL,
        title TEXT NOT NULL,
        url TEXT NOT NULL,
        image TEXT,
        servings REAL,
        kcal REAL,
        protein REAL,
        carbs REAL,
        fat REAL,
        minutes INTEGER,
        tags_json TEXT NOT NULL,
        meal_category TEXT CHECK(meal_category IN ('breakfast','lunch','dinner','snack','dessert')),
        storage_days INTEGER,
        freezable INTEGER,
        has_nutrition INTEGER NOT NULL,
        meta_status TEXT NOT NULL CHECK(meta_status IN ('rule','ai','pending','approved')),
        fetched_at TEXT NOT NULL,
        UNIQUE(source, source_id)
    );
    CREATE TABLE recipe_ingredient (
        recipe_id INTEGER NOT NULL REFERENCES recipe(id),
        pos INTEGER NOT NULL,
        text TEXT NOT NULL,
        amount REAL,
        unit TEXT,
        name TEXT NOT NULL,
        ingredient_id INTEGER REFERENCES ingredient(id),
        PRIMARY KEY (recipe_id, pos)
    );
    CREATE INDEX idx_recipe_ingredient_name ON recipe_ingredient(name);
    CREATE INDEX idx_recipe_source ON recipe(source);
    CREATE TABLE recipe_flag (
        recipe_id INTEGER PRIMARY KEY REFERENCES recipe(id),
        liked INTEGER NOT NULL DEFAULT 0,
        dismissed INTEGER NOT NULL DEFAULT 0
    );
    """,
    # v4 (E3c): szacunek kcal ze składników. Tylko dodaje tabelę i kolumny (stary kod je ignoruje).
    """
    CREATE TABLE ingredient_nutrition (
        ingredient_id INTEGER PRIMARY KEY REFERENCES ingredient(id),
        kcal REAL,
        protein REAL,
        carbs REAL,
        fat REAL,
        piece_g REAL,
        source TEXT CHECK(source IN ('table','off','llm','manual')),
        confidence TEXT CHECK(confidence IN ('high','low')),
        status TEXT CHECK(status IN ('auto','pending','approved')),
        updated_at TEXT
    );
    ALTER TABLE recipe ADD COLUMN kcal_source TEXT CHECK(kcal_source IN ('source','estimate'));
    ALTER TABLE recipe ADD COLUMN kcal_100g REAL;
    ALTER TABLE recipe ADD COLUMN est_coverage REAL;
    ALTER TABLE recipe ADD COLUMN est_status TEXT CHECK(est_status IN ('auto','pending','approved'));
    ALTER TABLE recipe ADD COLUMN servings_estimated INTEGER;
    ALTER TABLE recipe ADD COLUMN est_unknown_json TEXT;
    ALTER TABLE recipe ADD COLUMN est_assumed INTEGER;
    ALTER TABLE recipe_ingredient ADD COLUMN grams_assumed REAL;
    UPDATE recipe SET kcal_source = 'source' WHERE has_nutrition = 1;
    """,
    """
    CREATE TABLE plan (
        id INTEGER PRIMARY KEY,
        week_start TEXT NOT NULL UNIQUE,
        status TEXT NOT NULL CHECK(status IN ('draft','approved')),
        seed INTEGER NOT NULL,
        params_json TEXT NOT NULL,
        created_at TEXT NOT NULL,
        approved_at TEXT
    );
    CREATE TABLE plan_session (
        id INTEGER PRIMARY KEY,
        plan_id INTEGER NOT NULL REFERENCES plan(id) ON DELETE CASCADE,
        slot TEXT NOT NULL CHECK(slot IN ('breakfast','lunch','dinner','snack1','snack2')),
        recipe_id INTEGER NOT NULL REFERENCES recipe(id),
        start_day INTEGER NOT NULL CHECK(start_day BETWEEN 0 AND 6),
        days INTEGER NOT NULL CHECK(days BETWEEN 1 AND 7)
    );
    CREATE TABLE plan_meal (
        plan_id INTEGER NOT NULL REFERENCES plan(id) ON DELETE CASCADE,
        day INTEGER NOT NULL CHECK(day BETWEEN 0 AND 6),
        slot TEXT NOT NULL,
        session_id INTEGER NOT NULL REFERENCES plan_session(id) ON DELETE CASCADE,
        p1_portions REAL,
        p2_portions REAL,
        PRIMARY KEY (plan_id, day, slot)
    );
    CREATE TABLE plan_undo (
        plan_id INTEGER PRIMARY KEY REFERENCES plan(id) ON DELETE CASCADE,
        snapshot_json TEXT NOT NULL,
        created_at TEXT NOT NULL
    );
    """,
    """
    CREATE TABLE meal_log (
        day TEXT NOT NULL,
        person_id INTEGER NOT NULL CHECK(person_id IN (1,2)),
        slot TEXT NOT NULL CHECK(slot IN ('breakfast','lunch','dinner','snack1','snack2')),
        status TEXT NOT NULL CHECK(status IN ('eaten','skipped','substitute')),
        recipe_id INTEGER,
        title TEXT NOT NULL,
        portions REAL,
        kcal REAL NOT NULL DEFAULT 0,
        protein REAL,
        fat REAL,
        carbs REAL,
        updated_at TEXT NOT NULL,
        PRIMARY KEY (day, person_id, slot)
    );
    """,
    """
    ALTER TABLE purchase ADD COLUMN unit_price REAL;
    ALTER TABLE purchase ADD COLUMN is_weight INTEGER;
    ALTER TABLE purchase ADD COLUMN last_unit_price REAL;
    CREATE TABLE shopping_state (
        week_start TEXT NOT NULL,
        ingredient_id INTEGER NOT NULL,
        state TEXT NOT NULL CHECK(state IN ('force','checked','sent')),
        PRIMARY KEY (week_start, ingredient_id, state)
    );
    """,
    """
    CREATE TABLE catalog_item (
        ean TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        brand TEXT,
        size REAL,
        size_unit TEXT,
        price REAL NOT NULL,
        observed_at TEXT NOT NULL,
        fetched_at TEXT NOT NULL
    );
    CREATE TABLE catalog_map (
        ean TEXT PRIMARY KEY,
        ingredient_id INTEGER REFERENCES ingredient(id),
        status TEXT NOT NULL CHECK(status IN ('rule','ai','pending','approved','excluded')),
        source_name TEXT NOT NULL DEFAULT ''
    );
    """,
    # v9 (E6b.3): snapshot cache cen Biedronki (`/api/v1/shelf` Zakupów); tylko dodaje tabelę.
    """
    CREATE TABLE shelf_item (
        ean TEXT PRIMARY KEY,
        name TEXT,
        size REAL,
        size_unit TEXT,
        price REAL NOT NULL,
        regular REAL,
        promo_from TEXT,
        promo_to TEXT,
        is_promotion INTEGER NOT NULL,
        card_only INTEGER NOT NULL,
        fetched_at TEXT NOT NULL,
        store TEXT
    );
    """,
    # v10 (E7a): nazwy osób wpisywane w UI; tylko dodaje tabelę.
    """
    CREATE TABLE person (person_id INTEGER PRIMARY KEY CHECK(person_id IN (1,2)), name TEXT NOT NULL);
    """,
    # v11 (E7b): data urodzenia zamiast wieku; stare profile dostają datę przybliżoną (1 lipca).
    """
    ALTER TABLE profile ADD COLUMN birth_date TEXT;
    ALTER TABLE profile ADD COLUMN birth_date_approx INTEGER NOT NULL DEFAULT 0;
    UPDATE profile SET birth_date = (CAST(strftime('%Y','now') AS INTEGER) - age
        - (strftime('%m-%d','now') < '07-01')) || '-07-01',
        birth_date_approx = 1;
    """,
    # v12 (E8b): pomiary Zepp; ręczny wpis wagi wygrywa z importem (weight.source).
    # body_measurement.muscle_pct mimo nazwy to masa mięśni w kg (Zepp ``muscleRate``).
    """
    ALTER TABLE weight ADD COLUMN source TEXT NOT NULL DEFAULT 'manual';
    CREATE TABLE zepp_account (
        person_id INTEGER PRIMARY KEY CHECK(person_id IN (1,2)),
        device_id TEXT NOT NULL, cookies_json TEXT NOT NULL DEFAULT '{}',
        user_id TEXT, app_token TEXT, fuid INTEGER,
        status TEXT NOT NULL CHECK(status IN ('pending_otp','linked','reconnect')),
        last_sync_ts INTEGER, last_error TEXT
    );
    CREATE TABLE body_measurement (
        person_id INTEGER NOT NULL CHECK(person_id IN (1,2)), ts INTEGER NOT NULL, source TEXT NOT NULL,
        weight_kg REAL, fat_pct REAL, muscle_pct REAL, water_pct REAL, bone_kg REAL, visceral REAL,
        bmr_kcal REAL, bmi REAL, impedance REAL, body_score REAL, metabolic_age REAL, raw_json TEXT,
        PRIMARY KEY (person_id, ts, source)
    );
    """,
    # v13 (E10a): sloty „własne” w profilu, przekąski, składniki wpisów i szablony; same nowe tabele.
    """
    CREATE TABLE own_slot (
        person_id INTEGER NOT NULL CHECK(person_id IN (1,2)),
        slot TEXT NOT NULL CHECK(slot IN ('breakfast','lunch','dinner','snack1','snack2')),
        PRIMARY KEY (person_id, slot)
    );
    CREATE TABLE snack (
        id INTEGER PRIMARY KEY,
        day TEXT NOT NULL,
        person_id INTEGER NOT NULL CHECK(person_id IN (1,2)),
        title TEXT NOT NULL,
        kcal REAL NOT NULL DEFAULT 0,
        protein REAL,
        fat REAL,
        carbs REAL,
        updated_at TEXT NOT NULL
    );
    CREATE TABLE snack_item (
        snack_id INTEGER NOT NULL REFERENCES snack(id) ON DELETE CASCADE,
        pos INTEGER NOT NULL,
        ingredient_id INTEGER NOT NULL REFERENCES ingredient(id),
        amount REAL NOT NULL,
        unit TEXT NOT NULL CHECK(unit IN ('g','szt')),
        grams REAL NOT NULL,
        PRIMARY KEY (snack_id, pos)
    );
    CREATE TABLE meal_log_item (
        day TEXT NOT NULL,
        person_id INTEGER NOT NULL CHECK(person_id IN (1,2)),
        slot TEXT NOT NULL CHECK(slot IN ('breakfast','lunch','dinner','snack1','snack2')),
        pos INTEGER NOT NULL,
        ingredient_id INTEGER NOT NULL REFERENCES ingredient(id),
        amount REAL NOT NULL,
        unit TEXT NOT NULL CHECK(unit IN ('g','szt')),
        grams REAL NOT NULL,
        PRIMARY KEY (day, person_id, slot, pos)
    );
    CREATE TABLE own_meal (
        id INTEGER PRIMARY KEY,
        name TEXT NOT NULL UNIQUE,
        slot TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );
    CREATE TABLE own_meal_item (
        own_meal_id INTEGER NOT NULL REFERENCES own_meal(id) ON DELETE CASCADE,
        pos INTEGER NOT NULL,
        ingredient_id INTEGER NOT NULL REFERENCES ingredient(id),
        amount REAL NOT NULL,
        unit TEXT NOT NULL CHECK(unit IN ('g','szt')),
        PRIMARY KEY (own_meal_id, pos)
    );
    """,
    """
    CREATE TABLE cookidoo_account (
        id INTEGER PRIMARY KEY CHECK(id = 1),
        email TEXT NOT NULL, token_json TEXT,
        status TEXT NOT NULL CHECK(status IN ('ok','auth_error')),
        last_error TEXT, blocked_day TEXT
    );
    CREATE TABLE cookidoo_push (
        id INTEGER PRIMARY KEY,
        email TEXT NOT NULL,
        week_start TEXT NOT NULL,
        kind TEXT NOT NULL CHECK(kind IN ('calendar','item')),
        cookidoo_id TEXT NOT NULL, recipe_id TEXT, date TEXT
    );
    """,
    # v15 (E13c): konto Garmin i dni aktywności; same nowe tabele.
    """
    CREATE TABLE garmin_account (
        person_id INTEGER PRIMARY KEY CHECK(person_id IN (1,2)),
        api_key TEXT NOT NULL, token TEXT, token_exp_ts INTEGER,
        status TEXT NOT NULL CHECK(status IN ('linked','reconnect')),
        last_sync_ts INTEGER, last_error TEXT
    );
    CREATE TABLE activity_day (
        person_id INTEGER NOT NULL CHECK(person_id IN (1,2)), day TEXT NOT NULL,
        total_kcal INTEGER, active_kcal INTEGER, bmr_kcal INTEGER, steps INTEGER, active_minutes INTEGER,
        wellness INTEGER NOT NULL, data_until TEXT, complete INTEGER NOT NULL, synced_ts INTEGER NOT NULL,
        PRIMARY KEY (person_id, day)
    );
    """,
    # v16 (E16e): zapis ważeń do Garmin Connect (tokeny i wysłane pomiary); same nowe tabele.
    """
    CREATE TABLE garmin_write_account (
        person_id INTEGER PRIMARY KEY CHECK(person_id IN (1,2)),
        tokens_json TEXT NOT NULL,
        status TEXT NOT NULL CHECK(status IN ('linked','relogin')),
        last_error TEXT, linked_ts INTEGER NOT NULL, last_push_ts INTEGER
    );
    CREATE TABLE garmin_weight_push (
        person_id INTEGER NOT NULL CHECK(person_id IN (1,2)), ts INTEGER NOT NULL,
        pushed_ts INTEGER NOT NULL,
        PRIMARY KEY (person_id, ts)
    );
    """,
    # v17 (0.12.0): dzienny cel kroków z Garmina.
    """
    ALTER TABLE activity_day ADD COLUMN steps_goal INTEGER;
    """,
]
# migracje v8 (Frisco), v9 (Biedronka), v10 (nazwy), v11 (data ur.), v12 (Zepp), v13 (własne posiłki),
# v14 (Cookidoo), v15 (Garmin), v16 (zapis do Garmina), v17 (cel kroków): kopia bazy przed startem
BACKUP_BEFORE_VERSIONS = (8, 9, 10, 11, 12, 13, 14, 15, 16, 17)


@dataclass(frozen=True)
class Profile:
    person_id: int
    sex: Literal["m", "f"]
    birth_date: date
    height_cm: float
    pal_level: int
    goal: Literal["lose", "maintain", "gain"]
    pace_kg_week: float
    kcal_override: int | None
    protein_g_kg: float | None
    fat_pct: float
    birth_date_approx: bool = False

    def age_on(self, day: date) -> int:
        """Pełne lata w dniu ``day``; 29 lutego w latach nieprzestępnych obchodzi 1 marca."""
        b = self.birth_date
        had = (day.month, day.day) >= (b.month, b.day)
        if (b.month, b.day) == (2, 29) and not calendar.isleap(day.year):
            had = day.month >= 3
        return day.year - b.year - (0 if had else 1)


@dataclass(frozen=True)
class ZeppAccount:
    person_id: int
    device_id: str
    cookies_json: str = field(repr=False)
    user_id: str | None
    app_token: str | None = field(repr=False)
    fuid: int | None
    status: Literal["pending_otp", "linked", "reconnect"]
    last_sync_ts: int | None
    last_error: str | None


@dataclass(frozen=True)
class GarminAccount:
    person_id: int
    api_key: str = field(repr=False)
    token: str | None = field(repr=False)
    token_exp_ts: int | None
    status: Literal["linked", "reconnect"]
    last_sync_ts: int | None
    last_error: str | None


GarminWriteStatus = Literal["linked", "relogin"]


@dataclass(frozen=True)
class GarminWriteAccount:
    """Konto do zapisu ważeń (nieoficjalne API); hasło ani e-mail nie są zapisywane."""

    person_id: int
    tokens_json: str = field(repr=False)
    status: GarminWriteStatus
    last_error: str | None
    linked_ts: int  # pierwsze połączenie: od niego liczy się okno zaległych ważeń
    last_push_ts: int | None


@dataclass(frozen=True)
class ActivityDay:
    day: date
    total_kcal: int | None
    active_kcal: int | None
    bmr_kcal: int | None
    steps: int | None
    active_minutes: int | None
    wellness: bool
    data_until: str | None
    complete: bool
    synced_ts: int
    steps_goal: int | None = None

    @property
    def burned_kcal(self) -> int | None:
        """Spalone kcal, gdy dzień ma dane (zegarek noszony i suma > 0)."""
        return self.total_kcal if self.wellness and self.total_kcal and self.total_kcal > 0 else None

    @property
    def worn_steps(self) -> int | None:
        """Kroki, gdy zegarek był noszony."""
        return self.steps if self.wellness else None


@dataclass(frozen=True)
class CookidooAccount:
    email: str
    token_json: str | None = field(repr=False)
    status: Literal["ok", "auth_error"]
    last_error: str | None
    blocked_day: str | None  # data ISO nieudanego logowania: tego dnia bez kolejnych prób


@dataclass(frozen=True)
class CookidooPush:
    """Wpis zapisany przez Dietę w Cookidoo; tylko takie wolno nam potem usuwać."""

    id: int
    week_start: str
    kind: Literal["calendar", "item"]
    cookidoo_id: str  # id przepisu (calendar) albo pozycji listy (item)
    recipe_id: str | None
    day: str | None  # kolumna ``date`` (ISO), tylko calendar


@dataclass(frozen=True)
class BodyRow:
    ts: int
    source: str
    weight_kg: float | None = None
    fat_pct: float | None = None
    muscle_pct: float | None = None  # mimo nazwy: masa mięśni w kg (Zepp ``muscleRate``)
    water_pct: float | None = None
    bone_kg: float | None = None
    visceral: float | None = None
    bmr_kcal: float | None = None
    bmi: float | None = None
    impedance: float | None = None
    body_score: float | None = None
    metabolic_age: float | None = None
    raw_json: str | None = None

    @property
    def muscle_share_pct(self) -> float | None:
        """Mięśnie w % wagi z tego samego pomiaru; ``None`` bez masy mięśni albo dodatniej wagi."""
        if self.muscle_pct is None or self.weight_kg is None or self.weight_kg <= 0:
            return None
        return self.muscle_pct / self.weight_kg * 100


_BODY_COLUMNS = tuple(f.name for f in fields(BodyRow))
_ZEPP_COLUMNS = tuple(f.name for f in fields(ZeppAccount))
_GARMIN_COLUMNS = tuple(f.name for f in fields(GarminAccount))
_ACTIVITY_COLUMNS = tuple(f.name for f in fields(ActivityDay))
_GARMIN_PENDING = (
    "FROM body_measurement b WHERE person_id = ? AND source = 'zepp' AND weight_kg > 0 AND ts >= ? "
    "AND NOT EXISTS (SELECT 1 FROM garmin_weight_push p WHERE p.person_id = b.person_id AND p.ts = b.ts)"
)
_GARMIN_WRITE_COLUMNS = tuple(f.name for f in fields(GarminWriteAccount))
_COOKIDOO_COLUMNS = tuple(f.name for f in fields(CookidooAccount))


@dataclass(frozen=True)
class MappingRow:
    code: str
    name: str | None
    status: MappingStatus
    ingredient: str | None
    durability: Durability | None
    source_name: str


@dataclass(frozen=True)
class CatalogMapRow:
    ean: str
    status: CatalogStatus
    ingredient: str | None
    source_name: str


@dataclass(frozen=True)
class PendingCatalog:
    ean: str
    name: str
    ingredient: str | None  # kandydat zaproponowany przy mapowaniu


@dataclass(frozen=True)
class RecipeMeta:
    """Metadane planera przepisu; ``None`` = brak (do uzupełnienia przez AI albo ręcznie)."""

    category: str | None
    storage_days: int | None
    freezable: bool | None
    status: MetaStatus


class SnackNotFound(LookupError):
    """Edytowana przekąska nie istnieje (albo nie należy do tego dnia i osoby)."""


_INFANT_PATTERN = r"\bBLW\b|niemowl"
_INFANT_TAG_RE = re.compile(_INFANT_PATTERN, re.IGNORECASE)
_KIDS_TITLE_RE = re.compile(_INFANT_PATTERN + r"|dla dzieci|dla malucha", re.IGNORECASE)


def is_kids(title: str, tags: Iterable[str]) -> bool:
    """Przepis dla dzieci/BLW. W tagach (każdy osobno) liczy się tylko BLW i niemowlęta: źródła tagują
    „Dla dzieci” także zwykłe dania; szersze frazy obowiązują w tytule."""
    return bool(_KIDS_TITLE_RE.search(title)) or any(_INFANT_TAG_RE.search(tag) for tag in tags)


@dataclass(frozen=True)
class RecipeRow:
    id: int
    source: str
    url: str
    title: str
    image: str | None
    servings: float | None
    kcal: float | None
    protein: float | None
    carbs: float | None
    fat: float | None
    minutes: int | None
    tags: tuple[str, ...]
    meal_category: str | None
    storage_days: int | None
    freezable: bool | None
    has_nutrition: bool
    meta_status: MetaStatus
    liked: bool
    dismissed: bool
    familiarity: Familiarity
    kcal_source: Literal["source", "estimate"] | None = None
    kcal_100g: float | None = None
    est_coverage: float | None = None
    est_status: EstStatus | None = None
    servings_estimated: bool = False
    est_unknown: tuple[str, ...] = ()
    est_assumed: int = 0

    @property
    def is_kids(self) -> bool:
        return is_kids(self.title, self.tags)


@dataclass(frozen=True)
class IngredientNutrition:
    """Wartości na 100 g składnika słownika (E3c)."""

    ingredient_id: int
    name: str
    kcal: float | None
    protein: float | None
    carbs: float | None
    fat: float | None
    piece_g: float | None
    source: NutritionSource | None
    confidence: Literal["high", "low"] | None
    status: EstStatus | None
    updated_at: str | None


@dataclass(frozen=True)
class RecipeLine:
    """Linia przepisu do estymacji; ``ingredient_name`` = nazwa słownika (None, gdy niepowiązana)."""

    recipe_id: int
    pos: int
    text: str
    amount: float | None
    unit: str | None
    name: str
    ingredient_id: int | None
    ingredient_name: str | None
    grams_assumed: float | None
    recipe_title: str = ""


@dataclass(frozen=True)
class RecipeToEstimate:
    id: int
    title: str
    servings: float | None
    kcal_100g: float | None


@dataclass(frozen=True)
class PendingRecipeMeta:
    id: int
    title: str
    meal_category: str | None
    storage_days: int | None
    freezable: bool | None


_RECIPE_COLUMNS = (
    "r.id, r.source, r.url, r.title, r.image, r.servings, r.kcal, r.protein, r.carbs, r.fat, r.minutes, "
    "r.tags_json, r.meal_category, r.storage_days, r.freezable, r.has_nutrition, r.meta_status, "
    "COALESCE(f.liked, 0), COALESCE(f.dismissed, 0), "
    "r.kcal_source, r.kcal_100g, r.est_coverage, r.est_status, r.servings_estimated, r.est_unknown_json, "
    "r.est_assumed"
)

# Przepis do szacowania: bez kcal ze źródła i bez ręcznie zatwierdzonego szacunku.
_ESTIMABLE_SQL = "kcal_source IS NOT 'source' AND est_status IS NOT 'approved'"
_ESTIMABLE_R_SQL = _ESTIMABLE_SQL.replace("kcal_source", "r.kcal_source").replace(
    "est_status", "r.est_status"
)

# Szacunek czekający na decyzję; odrzucone (``dismissed``) wypadają z kolejki.
_PENDING_VISIBLE_SQL = "r.est_status = 'pending' AND COALESCE(f.dismissed, 0) = 0"


PlanStatus = Literal["draft", "approved"]


@dataclass(frozen=True)
class PlanRow:
    id: int
    week_start: date
    status: PlanStatus
    seed: int
    params_json: str
    created_at: str
    approved_at: str | None


@dataclass(frozen=True)
class NewPlanSession:
    slot: str
    recipe_id: int
    start_day: int
    days: int


@dataclass(frozen=True)
class NewPlanMeal:
    """Posiłek planu; ``session_index`` = indeks sesji na liście przekazanej razem z nim."""

    day: int
    slot: str
    session_index: int
    p1_portions: float | None
    p2_portions: float | None


@dataclass(frozen=True)
class PlanSession:
    id: int
    plan_id: int
    slot: str
    recipe_id: int
    start_day: int
    days: int


@dataclass(frozen=True)
class PlanMeal:
    plan_id: int
    day: int
    slot: str
    session_id: int
    p1_portions: float | None
    p2_portions: float | None


@dataclass(frozen=True)
class MealLogEntry:
    """Odhaczenie posiłku (osoba × dzień × slot); migawka niezależna od ``plan_meal``."""

    day: date
    person_id: int
    slot: str
    status: str  # eaten | skipped | substitute
    recipe_id: int | None
    title: str
    portions: float | None
    kcal: float
    protein: float | None
    fat: float | None
    carbs: float | None


@dataclass(frozen=True)
class EntryItem:
    """Składnik własnego wpisu albo przekąski (``name`` = nazwa składnika w słowniku)."""

    name: str
    amount: float
    unit: str  # g | szt
    grams: float


@dataclass(frozen=True)
class SnackEntry:
    """Przekąska poza slotami; ``id=None`` = nowa."""

    id: int | None
    day: date
    person_id: int
    title: str
    kcal: float
    protein: float | None
    fat: float | None
    carbs: float | None


@dataclass(frozen=True)
class MealTemplate:
    """Szablon „Moje posiłki” (wspólny dla obu osób)."""

    id: int
    name: str
    slot: str  # slot planu albo ``przekaska``


@dataclass(frozen=True)
class TemplateItem:
    """Składnik szablonu; gramy liczone dopiero przy użyciu (z bieżącej wagi sztuki)."""

    name: str
    amount: float
    unit: str  # g | szt


@dataclass(frozen=True)
class NutritionWrite:
    """Wartości na 100 g do zapisania razem z wpisem."""

    name: str
    kcal: float
    protein: float | None
    carbs: float | None
    fat: float | None
    piece_g: float | None
    source: NutritionSource
    confidence: Literal["high", "low"]
    status: EstStatus


def _check_person(person_id: int) -> None:
    if person_id not in PERSON_IDS:
        raise ValueError(f"person_id must be one of {PERSON_IDS}, got {person_id}")


_WRITE_ACTIONS = frozenset({sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE, sqlite3.SQLITE_DELETE})


class _CountingConnection(sqlite3.Connection):
    """Połączenie liczące zatwierdzone bloki ``with conn`` (zapisy), do unieważniania cache.

    Zapisywane tabele zgłasza sam SQLite (authorizer przy kompilacji zapytania), więc żadna metoda
    zapisu nie musi ich deklarować; po commicie każda dostaje nowy, niepowtarzalny stempel.
    """

    commits = 0
    table_stamps: ClassVar[dict[str, int]] = {}
    _ticks: ClassVar[Iterator[int]] = itertools.count(1)

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        written: set[str] = set()

        def note(action: int, table: str | None, *_: str | None) -> int:
            if action in _WRITE_ACTIONS and table is not None:
                written.add(table)
            return sqlite3.SQLITE_OK

        self._written = written
        self.set_authorizer(note)

    def __exit__(self, *args: Any) -> Literal[False]:
        super().__exit__(*args)
        _CountingConnection.commits += 1
        for table in self._written:
            _CountingConnection.table_stamps[table] = next(_CountingConnection._ticks)
        return False


def _migrate(conn: sqlite3.Connection) -> None:
    current = conn.execute("PRAGMA user_version").fetchone()[0]
    for version, script in enumerate(_MIGRATIONS, start=1):
        if version <= current:
            continue
        conn.executescript(f"BEGIN;{script}PRAGMA user_version = {version};COMMIT;")


class Store:
    def __init__(self, path: Path) -> None:
        self._path = path
        self.cache: dict[str, Any] = {}  # wyniki liczone z bazy, kluczowane ``data_version``
        path.parent.mkdir(parents=True, exist_ok=True)
        existed = path.exists() and path.stat().st_size > 0
        with closing(self._connect()) as conn:
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            for target in BACKUP_BEFORE_VERSIONS:
                backup = path.with_name(path.name + f".pre-v{target}")
                if existed and 0 < version < target and not backup.exists():
                    shutil.copy2(path, backup)
            _migrate(conn)

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self._path, factory=_CountingConnection)

    @property
    def data_version(self) -> int:
        """Licznik zapisów (commitów) w tym procesie; klucz cache wyników liczonych z bazy.

        Poprawne tylko przy jednym procesie: `__main__.serve` woła `uvicorn.run` bez `workers`,
        więc każdy zapis przechodzi przez ten sam licznik. Drugi worker miałby własny licznik
        i cache nie widziałby cudzych zapisów.
        """
        return _CountingConnection.commits

    def memo[T](self, slot: str, key: tuple[object, ...], build: Callable[[], T]) -> T:
        """Jednomiejscowy cache wyniku liczonego z bazy; unieważnia go każdy zapis i zmiana ``key``."""
        full_key = (self.data_version, *key)
        cached = self.cache.get(slot)
        if cached is not None and cached[0] == full_key:
            return cast(T, cached[1])
        value = build()
        self.cache[slot] = (full_key, value)
        return value

    def _cached_rows[T](self, slot: str, tables: tuple[str, ...], build: Callable[[], list[T]]) -> list[T]:
        """Wiersze (niemutowalne) pamiętane do zapisu w którejś z ``tables``; zwraca kopię listy.

        ``tables`` musi zawierać wszystkie tabele czytane przez ``build``. Ten sam warunek jednego
        procesu co przy ``data_version``.
        """
        key = tuple(_CountingConnection.table_stamps.get(t, 0) for t in tables)
        cached = self.cache.get(slot)
        if cached is None or cached[0] != key:
            cached = self.cache[slot] = (key, build())
        return list(cached[1])

    def person_names(self) -> dict[int, str]:
        """Nazwy wpisane w UI (tylko istniejące wpisy)."""
        with closing(self._connect()) as conn:
            return {int(r[0]): str(r[1]) for r in conn.execute("SELECT person_id, name FROM person")}

    def set_person_name(self, person_id: int, name: str) -> None:
        """Zapisuje nazwę osoby; pusta nazwa kasuje wpis (wraca opcja add-onu albo „Osoba N”)."""
        _check_person(person_id)
        with closing(self._connect()) as conn, conn:
            if name == "":
                conn.execute("DELETE FROM person WHERE person_id = ?", (person_id,))
            else:
                conn.execute(
                    "INSERT INTO person (person_id, name) VALUES (?, ?)"
                    " ON CONFLICT(person_id) DO UPDATE SET name = excluded.name",
                    (person_id, name),
                )

    def own_slots(self, person_id: int) -> tuple[str, ...]:
        """Sloty, w których osoba je własne rzeczy (planer ich dla niej nie planuje)."""
        _check_person(person_id)
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT slot FROM own_slot WHERE person_id = ? ORDER BY slot", (person_id,)
            ).fetchall()
        return tuple(str(r[0]) for r in rows)

    def set_own_slots(self, person_id: int, slots: Iterable[str]) -> None:
        """Podmienia cały zbiór; nieznany slot → ``sqlite3.IntegrityError`` i nic się nie zmienia."""
        _check_person(person_id)
        with closing(self._connect()) as conn, conn:
            conn.execute("DELETE FROM own_slot WHERE person_id = ?", (person_id,))
            conn.executemany(
                "INSERT INTO own_slot (person_id, slot) VALUES (?, ?)", [(person_id, s) for s in set(slots)]
            )

    def profile(self, person_id: int) -> Profile | None:
        _check_person(person_id)
        sql = f"SELECT {', '.join(_PROFILE_COLUMNS)} FROM profile WHERE person_id = ?"
        with closing(self._connect()) as conn:
            row = conn.execute(sql, (person_id,)).fetchone()
        if row is None:
            return None
        return Profile(
            person_id=row[0],
            sex=cast(Literal["m", "f"], row[1]),
            birth_date=date.fromisoformat(row[3]),
            birth_date_approx=bool(row[4]),
            height_cm=row[5],
            pal_level=row[6],
            goal=cast(Literal["lose", "maintain", "gain"], row[7]),
            pace_kg_week=row[8],
            kcal_override=row[9],
            protein_g_kg=row[10],
            fat_pct=row[11],
        )

    def save_profile(self, profile: Profile) -> None:
        _check_person(profile.person_id)
        values = (
            profile.person_id,
            profile.sex,
            profile.age_on(date.today()),
            profile.birth_date.isoformat(),
            int(profile.birth_date_approx),
            profile.height_cm,
            profile.pal_level,
            profile.goal,
            profile.pace_kg_week,
            profile.kcal_override,
            profile.protein_g_kg,
            profile.fat_pct,
        )
        placeholders = ", ".join("?" * len(_PROFILE_COLUMNS))
        updates = ", ".join(f"{c} = excluded.{c}" for c in _PROFILE_COLUMNS[1:])
        sql = (
            f"INSERT INTO profile ({', '.join(_PROFILE_COLUMNS)}) VALUES ({placeholders}) "
            f"ON CONFLICT(person_id) DO UPDATE SET {updates}"
        )
        with closing(self._connect()) as conn, conn:
            conn.execute(sql, values)

    def add_weight(self, person_id: int, day: date, kg: float) -> None:
        _check_person(person_id)
        sql = (
            "INSERT INTO weight (person_id, day, kg, source) VALUES (?, ?, ?, 'manual') "
            "ON CONFLICT(person_id, day) DO UPDATE SET kg = excluded.kg, source = 'manual'"
        )
        with closing(self._connect()) as conn, conn:
            conn.execute(sql, (person_id, day.isoformat(), kg))

    def add_weight_if_not_manual(self, person_id: int, day: date, kg: float) -> bool:
        """Zapis ``source='zepp'`` tylko gdy dnia nie ma albo wpis też pochodzi z Zepp."""
        _check_person(person_id)
        sql = (
            "INSERT INTO weight (person_id, day, kg, source) VALUES (?, ?, ?, 'zepp') "
            "ON CONFLICT(person_id, day) DO UPDATE SET kg = excluded.kg WHERE weight.source = 'zepp'"
        )
        with closing(self._connect()) as conn, conn:
            return conn.execute(sql, (person_id, day.isoformat(), kg)).rowcount > 0

    # --- Cookidoo: konto (migracja v14) ---

    def cookidoo_account(self) -> CookidooAccount | None:
        sql = f"SELECT {', '.join(_COOKIDOO_COLUMNS)} FROM cookidoo_account WHERE id = 1"
        with closing(self._connect()) as conn:
            row = conn.execute(sql).fetchone()
        return None if row is None else CookidooAccount(*row)

    def save_cookidoo_account(self, account: CookidooAccount) -> None:
        placeholders = ", ".join("?" * len(_COOKIDOO_COLUMNS))
        updates = ", ".join(f"{c} = excluded.{c}" for c in _COOKIDOO_COLUMNS)
        sql = (
            f"INSERT INTO cookidoo_account (id, {', '.join(_COOKIDOO_COLUMNS)}) VALUES (1, {placeholders}) "
            f"ON CONFLICT(id) DO UPDATE SET {updates}"
        )
        values = tuple(getattr(account, c) for c in _COOKIDOO_COLUMNS)
        with closing(self._connect()) as conn, conn:
            conn.execute(sql, values)

    def clear_cookidoo_block(self) -> None:
        """Zdejmuje blokadę logowania na dziś (status i komunikat zostają do udanego logowania)."""
        with closing(self._connect()) as conn, conn:
            conn.execute("UPDATE cookidoo_account SET blocked_day = NULL WHERE id = 1")

    def forget_cookidoo_account(self, *, keep_email: str | None) -> None:
        """Token konta, którego nie ma już w opcjach, nie zostaje w bazie (ani w backupach HA)."""
        with closing(self._connect()) as conn, conn:
            conn.execute("DELETE FROM cookidoo_account WHERE email IS NOT ?", (keep_email,))

    # --- Cookidoo: nasze wpisy (migracja v14) ---

    def cookidoo_pushes(self, week_start: date, email: str) -> list[CookidooPush]:
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT id, week_start, kind, cookidoo_id, recipe_id, date FROM cookidoo_push "
                "WHERE week_start = ? AND email = ? ORDER BY id",
                (week_start.isoformat(), email),
            ).fetchall()
        return [CookidooPush(*r) for r in rows]

    def add_cookidoo_push(
        self,
        week_start: date,
        kind: Literal["calendar", "item"],
        cookidoo_id: str,
        *,
        email: str,
        recipe_id: str | None = None,
        day: date | None = None,
    ) -> None:
        with closing(self._connect()) as conn, conn:
            conn.execute(
                "INSERT INTO cookidoo_push (email, week_start, kind, cookidoo_id, recipe_id, date) "
                "VALUES (?,?,?,?,?,?)",
                (
                    email,
                    week_start.isoformat(),
                    kind,
                    cookidoo_id,
                    recipe_id,
                    day.isoformat() if day else None,
                ),
            )

    def delete_cookidoo_push(self, ids: Iterable[int]) -> None:
        with closing(self._connect()) as conn, conn:
            conn.executemany("DELETE FROM cookidoo_push WHERE id = ?", [(i,) for i in ids])

    # --- Zepp: konto i pomiary ciała (migracja v12) ---

    def zepp_account(self, person_id: int) -> ZeppAccount | None:
        _check_person(person_id)
        sql = f"SELECT {', '.join(_ZEPP_COLUMNS)} FROM zepp_account WHERE person_id = ?"
        with closing(self._connect()) as conn:
            row = conn.execute(sql, (person_id,)).fetchone()
        return None if row is None else ZeppAccount(*row)

    def save_zepp_account(self, account: ZeppAccount) -> None:
        _check_person(account.person_id)
        placeholders = ", ".join("?" * len(_ZEPP_COLUMNS))
        updates = ", ".join(f"{c} = excluded.{c}" for c in _ZEPP_COLUMNS[1:])
        sql = (
            f"INSERT INTO zepp_account ({', '.join(_ZEPP_COLUMNS)}) VALUES ({placeholders}) "
            f"ON CONFLICT(person_id) DO UPDATE SET {updates}"
        )
        values = tuple(getattr(account, c) for c in _ZEPP_COLUMNS)
        with closing(self._connect()) as conn, conn:
            conn.execute(sql, values)

    def delete_zepp_tokens(self, person_id: int) -> None:
        _check_person(person_id)
        with closing(self._connect()) as conn, conn:
            conn.execute(
                "UPDATE zepp_account SET cookies_json = '{}', app_token = NULL, status = 'reconnect'"
                " WHERE person_id = ?",
                (person_id,),
            )

    def purge_zepp(self, person_id: int) -> None:
        """Kasuje pomiary i wagi z Zepp tej osoby (ręczne zostają) i zeruje kursor synchronizacji."""
        _check_person(person_id)
        with closing(self._connect()) as conn, conn:
            conn.execute("DELETE FROM body_measurement WHERE person_id = ? AND source = 'zepp'", (person_id,))
            conn.execute("DELETE FROM weight WHERE person_id = ? AND source = 'zepp'", (person_id,))
            conn.execute("UPDATE zepp_account SET last_sync_ts = NULL WHERE person_id = ?", (person_id,))

    def set_zepp_status(self, person_id: int, status: str, *, last_error: str | None = None) -> None:
        _check_person(person_id)
        with closing(self._connect()) as conn, conn:
            conn.execute(
                "UPDATE zepp_account SET status = ?, last_error = ? WHERE person_id = ?",
                (status, last_error, person_id),
            )

    def set_zepp_last_sync(self, person_id: int, ts: int) -> None:
        _check_person(person_id)
        with closing(self._connect()) as conn, conn:
            conn.execute("UPDATE zepp_account SET last_sync_ts = ? WHERE person_id = ?", (ts, person_id))

    # --- Garmin: konto i dni aktywności (migracja v15) ---

    def garmin_account(self, person_id: int) -> GarminAccount | None:
        _check_person(person_id)
        sql = f"SELECT {', '.join(_GARMIN_COLUMNS)} FROM garmin_account WHERE person_id = ?"
        with closing(self._connect()) as conn:
            row = conn.execute(sql, (person_id,)).fetchone()
        return None if row is None else GarminAccount(*row)

    def save_garmin_account(self, account: GarminAccount) -> None:
        _check_person(account.person_id)
        placeholders = ", ".join("?" * len(_GARMIN_COLUMNS))
        updates = ", ".join(f"{c} = excluded.{c}" for c in _GARMIN_COLUMNS[1:])
        sql = (
            f"INSERT INTO garmin_account ({', '.join(_GARMIN_COLUMNS)}) VALUES ({placeholders}) "
            f"ON CONFLICT(person_id) DO UPDATE SET {updates}"
        )
        values = tuple(getattr(account, c) for c in _GARMIN_COLUMNS)
        with closing(self._connect()) as conn, conn:
            conn.execute(sql, values)

    def set_garmin_token(self, person_id: int, token: str | None, exp_ts: int | None) -> None:
        _check_person(person_id)
        with closing(self._connect()) as conn, conn:
            conn.execute(
                "UPDATE garmin_account SET token = ?, token_exp_ts = ? WHERE person_id = ?",
                (token, exp_ts, person_id),
            )

    def set_garmin_status(
        self, person_id: int, status: Literal["linked", "reconnect"], *, last_error: str | None = None
    ) -> None:
        _check_person(person_id)
        with closing(self._connect()) as conn, conn:
            conn.execute(
                "UPDATE garmin_account SET status = ?, last_error = ? WHERE person_id = ?",
                (status, last_error, person_id),
            )

    def set_garmin_last_sync(self, person_id: int, ts: int) -> None:
        _check_person(person_id)
        with closing(self._connect()) as conn, conn:
            conn.execute(
                "UPDATE garmin_account SET last_sync_ts = ?, last_error = NULL WHERE person_id = ?",
                (ts, person_id),
            )

    def delete_garmin_account(self, person_id: int) -> None:
        """Kasuje konto (klucz i token); dni aktywności zostają jako historia."""
        _check_person(person_id)
        with closing(self._connect()) as conn, conn:
            conn.execute("DELETE FROM garmin_account WHERE person_id = ?", (person_id,))

    def upsert_activity_days(self, person_id: int, rows: Sequence[ActivityDay]) -> None:
        """Jedna transakcja; ten sam (osoba, dzień) nadpisuje wszystkie kolumny."""
        _check_person(person_id)
        if not rows:
            return
        updates = ", ".join(f"{c} = excluded.{c}" for c in _ACTIVITY_COLUMNS[1:])
        sql = (
            f"INSERT INTO activity_day (person_id, {', '.join(_ACTIVITY_COLUMNS)}) "
            f"VALUES (?, {', '.join('?' * len(_ACTIVITY_COLUMNS))}) "
            f"ON CONFLICT(person_id, day) DO UPDATE SET {updates}"
        )
        values = [
            (person_id, row.day.isoformat(), *(getattr(row, c) for c in _ACTIVITY_COLUMNS[1:]))
            for row in rows
        ]
        with closing(self._connect()) as conn, conn:
            conn.executemany(sql, values)

    def activity_days(self, person_id: int, start: date, end: date) -> list[ActivityDay]:
        """Dni z domkniętego zakresu ``start``..``end``, rosnąco."""
        _check_person(person_id)
        sql = (
            f"SELECT {', '.join(_ACTIVITY_COLUMNS)} FROM activity_day "
            "WHERE person_id = ? AND day BETWEEN ? AND ? ORDER BY day"
        )
        with closing(self._connect()) as conn:
            rows = conn.execute(sql, (person_id, start.isoformat(), end.isoformat())).fetchall()
        result = []
        for row in rows:
            values = dict(zip(_ACTIVITY_COLUMNS, row, strict=True))
            values["day"] = date.fromisoformat(values["day"])
            values["wellness"] = bool(values["wellness"])
            values["complete"] = bool(values["complete"])
            result.append(ActivityDay(**values))
        return result

    def activity_day_count(self, person_id: int) -> int:
        """Dni z danymi (jak ``ActivityDay.burned_kcal``): zegarek noszony i suma > 0."""
        _check_person(person_id)
        sql = "SELECT COUNT(*) FROM activity_day WHERE person_id = ? AND wellness = 1 AND total_kcal > 0"
        with closing(self._connect()) as conn:
            return int(conn.execute(sql, (person_id,)).fetchone()[0])

    # --- Garmin: zapis ważeń (migracja v16) ---

    def garmin_write_account(self, person_id: int) -> GarminWriteAccount | None:
        _check_person(person_id)
        sql = f"SELECT {', '.join(_GARMIN_WRITE_COLUMNS)} FROM garmin_write_account WHERE person_id = ?"
        with closing(self._connect()) as conn:
            row = conn.execute(sql, (person_id,)).fetchone()
        if row is None:
            return None
        return GarminWriteAccount(**dict(zip(_GARMIN_WRITE_COLUMNS, row, strict=True)))

    def save_garmin_write_account(self, account: GarminWriteAccount) -> None:
        _check_person(account.person_id)
        placeholders = ", ".join("?" * len(_GARMIN_WRITE_COLUMNS))
        updates = ", ".join(f"{c} = excluded.{c}" for c in _GARMIN_WRITE_COLUMNS[1:])
        sql = (
            f"INSERT INTO garmin_write_account ({', '.join(_GARMIN_WRITE_COLUMNS)}) VALUES ({placeholders}) "
            f"ON CONFLICT(person_id) DO UPDATE SET {updates}"
        )
        values = tuple(getattr(account, c) for c in _GARMIN_WRITE_COLUMNS)
        with closing(self._connect()) as conn, conn:
            conn.execute(sql, values)

    def set_garmin_write_result(
        self,
        person_id: int,
        *,
        expected_tokens: str,
        tokens: str,
        status: GarminWriteStatus,
        last_error: str | None,
    ) -> bool:
        """Wynik przebiegu, tylko gdy konto ma wciąż ``expected_tokens`` (nie odłączone, nie podmienione)."""
        _check_person(person_id)
        with closing(self._connect()) as conn, conn:
            cursor = conn.execute(
                "UPDATE garmin_write_account SET tokens_json = ?, status = ?, last_error = ? "
                "WHERE person_id = ? AND tokens_json = ?",
                (tokens, status, last_error, person_id, expected_tokens),
            )
            return cursor.rowcount == 1

    def record_garmin_weight_push(
        self, person_id: int, ts: int, pushed_ts: int, *, expected_tokens: str, tokens: str
    ) -> bool:
        """Jedna transakcja: aktualne tokeny, czas ostatniej wysyłki i znacznik wysłanego pomiaru.

        ``False`` (bez zapisu), gdy konto odłączone albo podmienione.
        """
        _check_person(person_id)
        with closing(self._connect()) as conn, conn:
            cursor = conn.execute(
                "UPDATE garmin_write_account SET tokens_json = ?, last_push_ts = ? "
                "WHERE person_id = ? AND tokens_json = ?",
                (tokens, pushed_ts, person_id, expected_tokens),
            )
            if cursor.rowcount != 1:
                return False
            conn.execute(
                "INSERT OR REPLACE INTO garmin_weight_push (person_id, ts, pushed_ts) VALUES (?, ?, ?)",
                (person_id, ts, pushed_ts),
            )
            return True

    def garmin_pending_weights(self, person_id: int, since_ts: int) -> list[BodyRow]:
        """Ważenia z Zepp od ``since_ts`` jeszcze niewysłane do Garmina, od najstarszego."""
        _check_person(person_id)
        sql = f"SELECT {', '.join(_BODY_COLUMNS)} {_GARMIN_PENDING} ORDER BY ts"
        with closing(self._connect()) as conn:
            rows = conn.execute(sql, (person_id, since_ts)).fetchall()
        return [BodyRow(*r) for r in rows]

    def garmin_pending_count(self, person_id: int, since_ts: int) -> int:
        _check_person(person_id)
        with closing(self._connect()) as conn:
            return int(
                conn.execute(f"SELECT COUNT(*) {_GARMIN_PENDING}", (person_id, since_ts)).fetchone()[0]
            )

    def garmin_pushed_count(self, person_id: int) -> int:
        _check_person(person_id)
        sql = "SELECT COUNT(*) FROM garmin_weight_push WHERE person_id = ?"
        with closing(self._connect()) as conn:
            return int(conn.execute(sql, (person_id,)).fetchone()[0])

    def delete_garmin_write_account(self, person_id: int) -> None:
        """Kasuje tokeny i znaczniki wysłanych (ponowne wysłanie tego samego czasu nie duplikuje)."""
        _check_person(person_id)
        with closing(self._connect()) as conn, conn:
            conn.execute("DELETE FROM garmin_write_account WHERE person_id = ?", (person_id,))
            conn.execute("DELETE FROM garmin_weight_push WHERE person_id = ?", (person_id,))

    def add_body_measurements(self, person_id: int, rows: Sequence[BodyRow]) -> int:
        """INSERT OR IGNORE po kluczu (osoba, ts, źródło); zwraca liczbę nowych wierszy."""
        _check_person(person_id)
        sql = (
            f"INSERT OR IGNORE INTO body_measurement (person_id, {', '.join(_BODY_COLUMNS)}) "
            f"VALUES (?, {', '.join('?' * len(_BODY_COLUMNS))})"
        )
        new = 0
        with closing(self._connect()) as conn, conn:
            for row in rows:
                values = (person_id, *(getattr(row, c) for c in _BODY_COLUMNS))
                new += conn.execute(sql, values).rowcount
        return new

    def body_measurements(self, person_id: int, since_ts: int | None = None) -> list[BodyRow]:
        _check_person(person_id)
        sql = (
            f"SELECT {', '.join(_BODY_COLUMNS)} FROM body_measurement "
            "WHERE person_id = ? AND ts >= ? ORDER BY ts"
        )
        with closing(self._connect()) as conn:
            rows = conn.execute(sql, (person_id, since_ts if since_ts is not None else 0)).fetchall()
        return [BodyRow(*r) for r in rows]

    def count_body(self, person_id: int) -> int:
        _check_person(person_id)
        with closing(self._connect()) as conn:
            return int(
                conn.execute(
                    "SELECT COUNT(*) FROM body_measurement WHERE person_id = ?", (person_id,)
                ).fetchone()[0]
            )

    def latest_body(self, person_id: int) -> BodyRow | None:
        _check_person(person_id)
        sql = (
            f"SELECT {', '.join(_BODY_COLUMNS)} FROM body_measurement "
            "WHERE person_id = ? ORDER BY ts DESC LIMIT 1"
        )
        with closing(self._connect()) as conn:
            row = conn.execute(sql, (person_id,)).fetchone()
        return None if row is None else BodyRow(*row)

    def latest_composition(self, person_id: int) -> BodyRow | None:
        """Najnowszy pomiar z tłuszczem i wagą (podstawa BMR Katch-McArdle)."""
        _check_person(person_id)
        sql = (
            f"SELECT {', '.join(_BODY_COLUMNS)} FROM body_measurement "
            "WHERE person_id = ? AND fat_pct IS NOT NULL AND weight_kg IS NOT NULL "
            "ORDER BY ts DESC LIMIT 1"
        )
        with closing(self._connect()) as conn:
            row = conn.execute(sql, (person_id,)).fetchone()
        return None if row is None else BodyRow(*row)

    def weights(self, person_id: int, days: int = 90) -> list[tuple[date, float]]:
        """Wpisy z ostatnich ``days`` dni (włącznie), liczone wstecz od najnowszego wpisu osoby."""
        _check_person(person_id)
        with closing(self._connect()) as conn:
            latest: str | None = conn.execute(
                "SELECT MAX(day) FROM weight WHERE person_id = ?", (person_id,)
            ).fetchone()[0]
            if latest is None:
                return []
            cutoff = date.fromisoformat(latest) - timedelta(days=days - 1)
            rows = conn.execute(
                "SELECT day, kg FROM weight WHERE person_id = ? AND day >= ? ORDER BY day",
                (person_id, cutoff.isoformat()),
            ).fetchall()
        return [(date.fromisoformat(day), float(kg)) for day, kg in rows]

    def latest_weight(self, person_id: int) -> float | None:
        _check_person(person_id)
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT kg FROM weight WHERE person_id = ? ORDER BY day DESC LIMIT 1",
                (person_id,),
            ).fetchone()
        return None if row is None else float(row[0])

    # --- Zakupy: snapshot, słownik, mapowanie, meta (migracja v2) ---

    def replace_purchases(self, purchases: Iterable[Purchase], fetched_at: str | None = None) -> None:
        """Zastępuje cały snapshot zakupów w jednej transakcji. Mapowania nie są ruszane."""
        stamp = fetched_at or datetime.now().isoformat(timespec="seconds")
        rows = [
            (
                p.code,
                p.chain,
                p.name,
                json.dumps(list(p.names), ensure_ascii=False),
                p.purchases,
                p.spend,
                p.first.isoformat(),
                p.last.isoformat(),
                json.dumps([d.isoformat() for d in p.dates]),
                p.category,
                stamp,
                p.unit_price,
                None if p.is_weight is None else int(p.is_weight),
                p.last_unit_price,
            )
            for p in purchases
        ]
        with closing(self._connect()) as conn, conn:
            conn.execute("DELETE FROM purchase")
            conn.executemany(
                "INSERT INTO purchase (code, chain, name, names_json, purchases, spend, first, last, "
                "dates_json, category, fetched_at, unit_price, is_weight, last_unit_price) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                rows,
            )

    def purchases(self) -> list[Purchase]:
        return self._cached_rows("purchases", ("purchase",), self._read_purchases)

    def _read_purchases(self) -> list[Purchase]:
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT code, chain, name, names_json, purchases, spend, first, last, dates_json, category, "
                "unit_price, is_weight, last_unit_price FROM purchase ORDER BY code"
            ).fetchall()
        return [
            Purchase(
                code=code,
                chain=chain,
                name=name,
                names=tuple(json.loads(names_json)),
                purchases=int(purchases_n),
                spend=float(spend),
                first=date.fromisoformat(first),
                last=date.fromisoformat(last),
                dates=tuple(date.fromisoformat(d) for d in json.loads(dates_json)),
                category=category,
                unit_price=unit_price,
                is_weight=None if is_weight is None else bool(is_weight),
                last_unit_price=last_unit_price,
            )
            for (
                code,
                chain,
                name,
                names_json,
                purchases_n,
                spend,
                first,
                last,
                dates_json,
                category,
                unit_price,
                is_weight,
                last_unit_price,
            ) in rows
        ]

    def mapped_codes(self) -> set[str]:
        with closing(self._connect()) as conn:
            return {row[0] for row in conn.execute("SELECT code FROM mapping").fetchall()}

    def ingredient_durability(self, name: str) -> Durability | None:
        with closing(self._connect()) as conn:
            row = conn.execute("SELECT durability FROM ingredient WHERE name = ?", (name,)).fetchone()
        return None if row is None or row[0] is None else cast(Durability, row[0])

    def upsert_ingredient(self, name: str, durability: Durability | None) -> int:
        """Dodaje składnik; ``durability=None`` zostawia istniejącą trwałość."""
        with closing(self._connect()) as conn, conn:
            return self._upsert_ingredient(conn, name, durability)

    @staticmethod
    def _upsert_ingredient(conn: sqlite3.Connection, name: str, durability: Durability | None) -> int:
        conn.execute(
            "INSERT INTO ingredient (name, durability) VALUES (?, ?) "
            "ON CONFLICT(name) DO UPDATE SET "
            "durability = COALESCE(excluded.durability, ingredient.durability)",
            (name, durability),
        )
        row = conn.execute("SELECT id FROM ingredient WHERE name = ?", (name,)).fetchone()
        return int(row[0])

    def ingredient_names(self) -> dict[int, str]:
        """Wszystkie składniki słownika po id."""
        with closing(self._connect()) as conn:
            rows = conn.execute("SELECT id, name FROM ingredient ORDER BY name").fetchall()
        return {int(r[0]): str(r[1]) for r in rows}

    def set_mapping(
        self,
        code: str,
        status: MappingStatus,
        ingredient_name: str | None,
        durability: Durability | None,
        source_name: str,
    ) -> None:
        ingredient_id = (
            self.upsert_ingredient(normalize_name(ingredient_name), durability) if ingredient_name else None
        )
        sql = (
            "INSERT INTO mapping (code, ingredient_id, status, source_name) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(code) DO UPDATE SET ingredient_id = excluded.ingredient_id, "
            "status = excluded.status, source_name = excluded.source_name"
        )
        with closing(self._connect()) as conn, conn:
            conn.execute(sql, (code, ingredient_id, status, source_name))

    def mappings(self) -> list[MappingRow]:
        return self._cached_rows("mappings", ("mapping", "purchase", "ingredient"), self._read_mappings)

    def _read_mappings(self) -> list[MappingRow]:
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT m.code, p.name, m.status, i.name, i.durability, m.source_name "
                "FROM mapping m "
                "LEFT JOIN purchase p ON p.code = m.code "
                "LEFT JOIN ingredient i ON i.id = m.ingredient_id "
                "ORDER BY m.code"
            ).fetchall()
        return [
            MappingRow(
                code=code,
                name=name,
                status=cast(MappingStatus, status),
                ingredient=ingredient,
                durability=None if durability is None else cast(Durability, durability),
                source_name=source_name,
            )
            for code, name, status, ingredient, durability, source_name in rows
        ]

    def pending(self) -> list[MappingRow]:
        """Kolejka zatwierdzania: wiersze ze statusem pending, których produkt jest w snapshocie."""
        return [r for r in self.mappings() if r.status == "pending" and r.name is not None]

    def top_ingredients(self, *, today: date, days: int = 30, n: int = 10) -> list[str]:
        """Najczęściej kupowane składniki: daty zakupu z ostatnich ``days`` dni, suma po produktach.

        Mapowania wykluczone i niezatwierdzone (pending) się nie liczą.
        """
        since = today - timedelta(days=days)
        ingredient_of = {
            m.code: m.ingredient
            for m in self.mappings()
            if m.ingredient and m.status in PRICED_MAPPING_STATUSES
        }
        counts: dict[str, int] = {}
        for purchase in self.purchases():
            name = ingredient_of.get(purchase.code)
            recent = sum(day > since for day in purchase.dates)
            if name and recent:
                counts[name] = counts.get(name, 0) + recent
        return sorted(counts, key=lambda name: (-counts[name], name))[:n]

    def _source_of(self, code: str) -> str:
        with closing(self._connect()) as conn:
            row = conn.execute("SELECT source_name FROM mapping WHERE code = ?", (code,)).fetchone()
        return "" if row is None else str(row[0])

    def approve(self, code: str, ingredient_name: str, durability: Durability) -> None:
        self.set_mapping(code, "approved", ingredient_name, durability, self._source_of(code))

    def exclude(self, code: str) -> None:
        self.set_mapping(code, "excluded", None, None, self._source_of(code))

    # --- Katalog Frisco (migracja v8) ---

    def upsert_catalog_items(self, items: Iterable[CatalogItem], fetched_at: str) -> None:
        rows = [
            (i.ean, i.name, i.brand, i.size, i.size_unit, i.price, i.observed_at, fetched_at) for i in items
        ]
        with closing(self._connect()) as conn, conn:
            conn.executemany(
                "INSERT INTO catalog_item "
                "(ean, name, brand, size, size_unit, price, observed_at, fetched_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(ean) DO UPDATE SET name = excluded.name, "
                "brand = excluded.brand, size = excluded.size, size_unit = excluded.size_unit, "
                "price = excluded.price, observed_at = excluded.observed_at, "
                "fetched_at = excluded.fetched_at",
                rows,
            )

    def catalog_items(self) -> list[CatalogItem]:
        return self._cached_rows("catalog_items", ("catalog_item",), self._read_catalog_items)

    def _read_catalog_items(self) -> list[CatalogItem]:
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT ean, name, brand, size, size_unit, price, observed_at FROM catalog_item ORDER BY ean"
            ).fetchall()
        return [CatalogItem(*row) for row in rows]

    # --- Cache Biedronki (migracja v9) ---

    def upsert_shelf_items(self, items: Iterable[ShelfItem], store: str | None = None) -> None:
        rows = [
            (
                i.ean,
                i.name,
                i.size,
                i.size_unit,
                i.price,
                i.regular,
                i.promo_from,
                i.promo_to,
                int(i.is_promotion),
                int(i.card_only),
                i.fetched_at,
                store,
            )
            for i in items
        ]
        with closing(self._connect()) as conn, conn:
            conn.executemany(
                "INSERT INTO shelf_item (ean, name, size, size_unit, price, regular, promo_from, promo_to, "
                "is_promotion, card_only, fetched_at, store) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(ean) DO UPDATE SET name = excluded.name, size = excluded.size, "
                "size_unit = excluded.size_unit, price = excluded.price, regular = excluded.regular, "
                "promo_from = excluded.promo_from, promo_to = excluded.promo_to, "
                "is_promotion = excluded.is_promotion, card_only = excluded.card_only, "
                "fetched_at = excluded.fetched_at, store = excluded.store",
                rows,
            )

    def shelf_items(self) -> list[ShelfItem]:
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT ean, name, size, size_unit, price, regular, promo_from, promo_to, is_promotion, "
                "card_only, fetched_at FROM shelf_item ORDER BY ean"
            ).fetchall()
        return [
            ShelfItem(r[0], r[1], r[2], r[3], r[4], r[5], r[6], r[7], bool(r[8]), bool(r[9]), r[10])
            for r in rows
        ]

    def catalog_map_rows(self) -> list[CatalogMapRow]:
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT m.ean, m.status, i.name, m.source_name FROM catalog_map m "
                "LEFT JOIN ingredient i ON i.id = m.ingredient_id ORDER BY m.ean"
            ).fetchall()
        return [CatalogMapRow(ean, cast(CatalogStatus, status), ing, src) for ean, status, ing, src in rows]

    def set_catalog_map(
        self, ean: str, status: CatalogStatus, ingredient_name: str | None, source_name: str
    ) -> None:
        ingredient_id = (
            self.upsert_ingredient(normalize_name(ingredient_name), None) if ingredient_name else None
        )
        with closing(self._connect()) as conn, conn:
            conn.execute(
                "INSERT INTO catalog_map (ean, ingredient_id, status, source_name) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(ean) DO UPDATE SET ingredient_id = excluded.ingredient_id, "
                "status = excluded.status, source_name = excluded.source_name",
                (ean, ingredient_id, status, source_name),
            )

    def pending_catalog(self) -> list[PendingCatalog]:
        """Kolejka: wpisy `pending` z nazwą produktu (z snapshotu) i kandydackim składnikiem."""
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT m.ean, c.name, i.name FROM catalog_map m "
                "JOIN catalog_item c ON c.ean = m.ean "
                "LEFT JOIN ingredient i ON i.id = m.ingredient_id "
                "WHERE m.status = 'pending' ORDER BY c.name"
            ).fetchall()
        return [PendingCatalog(ean, name, ing) for ean, name, ing in rows]

    def _catalog_source(self, ean: str) -> str:
        with closing(self._connect()) as conn:
            row = conn.execute("SELECT source_name FROM catalog_map WHERE ean = ?", (ean,)).fetchone()
        return "" if row is None else str(row[0])

    def approve_catalog(self, ean: str, ingredient_name: str) -> None:
        self.set_catalog_map(ean, "approved", ingredient_name, self._catalog_source(ean))

    def exclude_catalog(self, ean: str) -> None:
        self.set_catalog_map(ean, "excluded", None, self._catalog_source(ean))

    def used_ingredient_names(self) -> list[str]:
        """Składniki powiązane z liniami przepisów (kandydaci do mapowania katalogu)."""
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT DISTINCT i.name FROM recipe_ingredient ri "
                "JOIN ingredient i ON i.id = ri.ingredient_id ORDER BY i.name"
            ).fetchall()
        return [str(r[0]) for r in rows]

    def get_meta(self, key: str) -> str | None:
        with closing(self._connect()) as conn:
            row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return None if row is None else str(row[0])

    def set_meta(self, key: str, value: str) -> None:
        with closing(self._connect()) as conn, conn:
            conn.execute(
                "INSERT INTO meta (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value),
            )

    def delete_meta(self, key: str) -> None:
        """Kasuje klucz; brak klucza = bez zapisu (nie unieważnia cache)."""
        if self.get_meta(key) is None:
            return
        with closing(self._connect()) as conn, conn:
            conn.execute("DELETE FROM meta WHERE key = ?", (key,))

    # --- Katalog przepisów (migracja v3) ---

    def recipe_source_ids(self, source: str) -> set[str]:
        with closing(self._connect()) as conn:
            rows = conn.execute("SELECT source_id FROM recipe WHERE source = ?", (source,)).fetchall()
        return {row[0] for row in rows}

    def recipe_ids_by_source_id(self, source: str) -> dict[str, int]:
        with closing(self._connect()) as conn:
            rows = conn.execute("SELECT source_id, id FROM recipe WHERE source = ?", (source,)).fetchall()
        return {str(source_id): int(recipe_id) for source_id, recipe_id in rows}

    def recipe_count(self, source: str) -> int:
        with closing(self._connect()) as conn:
            return int(conn.execute("SELECT COUNT(*) FROM recipe WHERE source = ?", (source,)).fetchone()[0])

    def meta_keys(self, prefix: str) -> set[str]:
        """Wszystkie klucze ``meta`` zaczynające się od ``prefix`` (jedno zapytanie)."""
        return set(self.meta_items(prefix))

    def meta_items(self, prefix: str) -> dict[str, str]:
        """Pary klucz → wartość ``meta`` o kluczach zaczynających się od ``prefix`` (jedno zapytanie)."""
        pattern = prefix.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT key, value FROM meta WHERE key LIKE ? ESCAPE '\\'", (pattern,)
            ).fetchall()
        return {str(key): str(value) for key, value in rows}

    def recipe_flags(self, recipe_id: int) -> tuple[bool, bool] | None:
        """(liked, dismissed) przepisu albo None, gdy przepis nie istnieje."""
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT COALESCE(f.liked, 0), COALESCE(f.dismissed, 0) FROM recipe r "
                "LEFT JOIN recipe_flag f ON f.recipe_id = r.id WHERE r.id = ?",
                (recipe_id,),
            ).fetchone()
        return None if row is None else (bool(row[0]), bool(row[1]))

    def upsert_recipe(self, recipe: Recipe, meta: RecipeMeta, fetched_at: str | None = None) -> int:
        """Dodaje albo odświeża przepis; metadane ze statusem ``approved`` nigdy nie są nadpisywane."""
        stamp = fetched_at or datetime.now().isoformat(timespec="seconds")
        values = (
            recipe.title,
            recipe.url,
            recipe.image,
            recipe.servings,
            recipe.kcal,
            recipe.protein,
            recipe.carbs,
            recipe.fat,
            recipe.minutes,
            json.dumps(list(recipe.tags), ensure_ascii=False),
            int(recipe.kcal is not None),
            stamp,
        )
        freezable = None if meta.freezable is None else int(meta.freezable)
        kcal_source = "source" if recipe.kcal is not None else None
        with closing(self._connect()) as conn, conn:
            row = conn.execute(
                "SELECT id, meta_status, est_status FROM recipe WHERE source = ? AND source_id = ?",
                (recipe.source, recipe.source_id),
            ).fetchone()
            if row is None:
                cur = conn.execute(
                    "INSERT INTO recipe (title, url, image, servings, kcal, protein, carbs, fat, minutes, "
                    "tags_json, has_nutrition, fetched_at, source, source_id, meal_category, storage_days, "
                    "freezable, meta_status, kcal_source, kcal_100g) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        *values,
                        recipe.source,
                        recipe.source_id,
                        meta.category,
                        meta.storage_days,
                        freezable,
                        meta.status,
                        kcal_source,
                        recipe.kcal_100g,
                    ),
                )
                recipe_id = int(cur.lastrowid or 0)
            else:
                recipe_id = int(row[0])
                if recipe.kcal is None and row[2] == "approved":
                    # zatwierdzony szacunek przeżywa ponowny crawl bez kcal ze źródła
                    conn.execute(
                        "UPDATE recipe SET title=?, url=?, image=?, servings=?, minutes=?, tags_json=?, "
                        "fetched_at=?, kcal_100g=? WHERE id=?",
                        (
                            recipe.title,
                            recipe.url,
                            recipe.image,
                            recipe.servings,
                            recipe.minutes,
                            values[9],
                            stamp,
                            recipe.kcal_100g,
                            recipe_id,
                        ),
                    )
                else:
                    conn.execute(
                        "UPDATE recipe SET title=?, url=?, image=?, servings=?, kcal=?, protein=?, carbs=?, "
                        "fat=?, minutes=?, tags_json=?, has_nutrition=?, fetched_at=?, kcal_source=?, "
                        "kcal_100g=?, est_coverage=NULL, est_status=NULL, servings_estimated=NULL, "
                        "est_unknown_json=NULL, est_assumed=NULL WHERE id=?",
                        (*values, kcal_source, recipe.kcal_100g, recipe_id),
                    )
                if row[1] != "approved":
                    conn.execute(
                        "UPDATE recipe SET meal_category=?, storage_days=?, freezable=?, meta_status=? "
                        "WHERE id=?",
                        (meta.category, meta.storage_days, freezable, meta.status, recipe_id),
                    )
                conn.execute("DELETE FROM recipe_ingredient WHERE recipe_id = ?", (recipe_id,))
            conn.executemany(
                "INSERT INTO recipe_ingredient (recipe_id, pos, text, amount, unit, name) "
                "VALUES (?,?,?,?,?,?)",
                [
                    (recipe_id, pos, ing.text, ing.amount, ing.unit, ing.name)
                    for pos, ing in enumerate(recipe.ingredients)
                ],
            )
        return recipe_id

    def unlinked_ingredient_names(self) -> list[str]:
        """Różne nazwy składników przepisów, które nie mają jeszcze powiązania ze słownikiem."""
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT DISTINCT name FROM recipe_ingredient WHERE ingredient_id IS NULL ORDER BY name"
            ).fetchall()
        return [row[0] for row in rows]

    def link_recipe_ingredient(
        self, raw_name: str, ingredient_name: str, durability: Durability | None
    ) -> None:
        ingredient_id = self.upsert_ingredient(normalize_name(ingredient_name), durability)
        with closing(self._connect()) as conn, conn:
            conn.execute(
                "UPDATE recipe_ingredient SET ingredient_id = ? WHERE name = ? AND ingredient_id IS NULL",
                (ingredient_id, raw_name),
            )

    def recipe_ingredient_names(self, recipe_id: int) -> list[tuple[str, str | None]]:
        """(tekst składnika, nazwa ze słownika albo None) w kolejności przepisu."""
        return self.recipe_ingredient_names_many([recipe_id])[recipe_id]

    def recipe_ingredient_names_many(
        self, recipe_ids: Iterable[int]
    ) -> dict[int, list[tuple[str, str | None]]]:
        """``recipe_ingredient_names`` dla wielu przepisów jednym zapytaniem; klucz dla każdego id."""
        result: dict[int, list[tuple[str, str | None]]] = {rid: [] for rid in recipe_ids}
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT ri.recipe_id, ri.text, i.name FROM recipe_ingredient ri "
                "LEFT JOIN ingredient i ON i.id = ri.ingredient_id "
                "WHERE ri.recipe_id IN (SELECT value FROM json_each(?)) ORDER BY ri.recipe_id, ri.pos",
                (json.dumps(list(result)),),  # jeden parametr: bez limitu zmiennych SQLite
            ).fetchall()
        for recipe_id, text, name in rows:
            result[recipe_id].append((text, name))
        return result

    def _recipe_rows(
        self,
        where: str,
        params: tuple[object, ...],
        stats: Mapping[str, IngredientStat],
        basics: frozenset[str],
        recipe_ids: Sequence[int] | None = None,
    ) -> list[RecipeRow]:
        """``recipe_ids`` zawęża odczyt składników do przepisów, które wybiera ``where``."""
        ing_where = "" if recipe_ids is None else "WHERE ri.recipe_id IN (SELECT value FROM json_each(?)) "
        ing_params = () if recipe_ids is None else (json.dumps(list(recipe_ids)),)
        with closing(self._connect()) as conn:
            rows = conn.execute(
                f"SELECT {_RECIPE_COLUMNS} FROM recipe r LEFT JOIN recipe_flag f ON f.recipe_id = r.id "
                f"{where}",
                params,
            ).fetchall()
            ing_rows = conn.execute(
                "SELECT ri.recipe_id, i.name FROM recipe_ingredient ri "
                "LEFT JOIN ingredient i ON i.id = ri.ingredient_id "
                f"{ing_where}ORDER BY ri.recipe_id, ri.pos",
                ing_params,
            ).fetchall()
        by_recipe: dict[int, list[str | None]] = {}
        for recipe_id, name in ing_rows:
            by_recipe.setdefault(recipe_id, []).append(name)
        result: list[RecipeRow] = []
        for r in rows:
            result.append(
                RecipeRow(
                    id=r[0],
                    source=r[1],
                    url=r[2],
                    title=r[3],
                    image=r[4],
                    servings=r[5],
                    kcal=r[6],
                    protein=r[7],
                    carbs=r[8],
                    fat=r[9],
                    minutes=r[10],
                    tags=tuple(json.loads(r[11])),
                    meal_category=r[12],
                    storage_days=r[13],
                    freezable=None if r[14] is None else bool(r[14]),
                    has_nutrition=bool(r[15]),
                    meta_status=cast(MetaStatus, r[16]),
                    liked=bool(r[17]),
                    dismissed=bool(r[18]),
                    familiarity=familiarity(by_recipe.get(r[0], []), stats, basics=basics),
                    kcal_source=cast("Literal['source', 'estimate'] | None", r[19]),
                    kcal_100g=r[20],
                    est_coverage=r[21],
                    est_status=cast("EstStatus | None", r[22]),
                    servings_estimated=bool(r[23]),
                    est_unknown=tuple(json.loads(r[24])) if r[24] else (),
                    est_assumed=int(r[25] or 0),
                )
            )
        return result

    def recipe(
        self, recipe_id: int, stats: Mapping[str, IngredientStat], basics: frozenset[str]
    ) -> RecipeRow | None:
        rows = self.recipes_by_ids((recipe_id,), stats, basics)
        return rows[0] if rows else None

    def recipes_by_ids(
        self, recipe_ids: Iterable[int], stats: Mapping[str, IngredientStat], basics: frozenset[str]
    ) -> list[RecipeRow]:
        """Przepisy o podanych id jednym odczytem, w kolejności ``recipe_ids``; brakujące pominięte."""
        ids = list(recipe_ids)
        where = "WHERE r.id IN (SELECT value FROM json_each(?))"
        rows = self._recipe_rows(where, (json.dumps(ids),), stats, basics, ids)
        by_id = {r.id: r for r in rows}
        return [by_id[rid] for rid in ids if rid in by_id]

    def recipes(
        self,
        stats: Mapping[str, IngredientStat],
        basics: frozenset[str],
        *,
        min_familiarity: float = 0.0,
        category: str | None = None,
        source: str | None = None,
        liked_only: bool = False,
        show_dismissed: bool = False,
    ) -> list[RecipeRow]:
        """Katalog posortowany po znajomości (malejąco), potem po tytule; ``min_familiarity`` w 0..1."""
        clauses: list[str] = []
        params: list[object] = []
        if category is not None:
            clauses.append("r.meal_category = ?")
            params.append(category)
        if source is not None:
            clauses.append("r.source = ?")
            params.append(source)
        if liked_only:
            clauses.append("COALESCE(f.liked, 0) = 1")
        if not show_dismissed:
            clauses.append("COALESCE(f.dismissed, 0) = 0")
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = self._recipe_rows(where, tuple(params), stats, basics)
        rows = [r for r in rows if r.familiarity.ratio >= min_familiarity]
        rows.sort(key=lambda r: (-r.familiarity.ratio, -r.familiarity.known, r.title.lower()))
        return rows

    def recipes_by_est_status(
        self, status: EstStatus, stats: Mapping[str, IngredientStat], basics: frozenset[str]
    ) -> list[RecipeRow]:
        """Przepisy o danym statusie szacunku, bez odrzuconych; kolejność jak w ``recipes``."""
        rows = self._recipe_rows(
            "WHERE r.est_status = ? AND COALESCE(f.dismissed, 0) = 0", (status,), stats, basics
        )
        rows.sort(key=lambda r: (-r.familiarity.ratio, -r.familiarity.known, r.title.lower()))
        return rows

    def set_flag(self, recipe_id: int, flag: RecipeFlag, value: bool = True) -> None:
        if flag not in ("liked", "dismissed"):
            raise ValueError(f"unknown flag: {flag}")
        with closing(self._connect()) as conn, conn:
            conn.execute("INSERT OR IGNORE INTO recipe_flag (recipe_id) VALUES (?)", (recipe_id,))
            conn.execute(f"UPDATE recipe_flag SET {flag} = ? WHERE recipe_id = ?", (int(value), recipe_id))

    def pending_recipe_meta(self) -> list[PendingRecipeMeta]:
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT id, title, meal_category, storage_days, freezable FROM recipe "
                "WHERE meta_status = 'pending' ORDER BY id"
            ).fetchall()
        return [
            PendingRecipeMeta(id, title, category, days, None if frz is None else bool(frz))
            for id, title, category, days, frz in rows
        ]

    def set_recipe_meta(self, recipe_id: int, meta: RecipeMeta) -> None:
        """Zapis metadanych; nie rusza przepisów ``approved``."""
        with closing(self._connect()) as conn, conn:
            conn.execute(
                "UPDATE recipe SET meal_category=?, storage_days=?, freezable=?, meta_status=? "
                "WHERE id = ? AND meta_status != 'approved'",
                (
                    meta.category,
                    meta.storage_days,
                    None if meta.freezable is None else int(meta.freezable),
                    meta.status,
                    recipe_id,
                ),
            )

    def approve_recipe_meta(self, recipe_id: int, category: str, storage_days: int, freezable: bool) -> None:
        if category not in MEAL_CATEGORIES:
            raise ValueError(f"unknown meal category: {category}")
        with closing(self._connect()) as conn, conn:
            conn.execute(
                "UPDATE recipe SET meal_category=?, storage_days=?, freezable=?, meta_status='approved' "
                "WHERE id = ?",
                (category, storage_days, int(freezable), recipe_id),
            )

    # --- Szacunek kcal ze składników (migracja v4, E3c) ---

    def save_ingredient_nutrition(
        self,
        ingredient_id: int,
        *,
        kcal: float | None,
        protein: float | None,
        carbs: float | None,
        fat: float | None,
        piece_g: float | None,
        source: NutritionSource,
        confidence: Literal["high", "low"],
        status: EstStatus,
        updated_at: str | None = None,
    ) -> None:
        """Upsert wartości składnika; wpis ``approved`` nie jest nadpisywany przez automat."""
        stamp = updated_at or datetime.now().isoformat(timespec="seconds")
        with closing(self._connect()) as conn, conn:
            self._upsert_nutrition(
                conn,
                (ingredient_id, kcal, protein, carbs, fat, piece_g, source, confidence, status, stamp),
            )

    @staticmethod
    def _upsert_nutrition(conn: sqlite3.Connection, values: tuple[object, ...]) -> None:
        conn.execute(
            "INSERT INTO ingredient_nutrition (ingredient_id, kcal, protein, carbs, fat, piece_g, "
            "source, confidence, status, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(ingredient_id) DO UPDATE SET kcal=excluded.kcal, protein=excluded.protein, "
            "carbs=excluded.carbs, fat=excluded.fat, piece_g=excluded.piece_g, source=excluded.source, "
            "confidence=excluded.confidence, status=excluded.status, updated_at=excluded.updated_at "
            "WHERE ingredient_nutrition.status IS NOT 'approved' OR excluded.source = 'manual'",
            values,
        )

    def _nutrition_rows(self, where: str = "") -> list[IngredientNutrition]:
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT n.ingredient_id, i.name, n.kcal, n.protein, n.carbs, n.fat, n.piece_g, n.source, "
                "n.confidence, n.status, n.updated_at FROM ingredient_nutrition n "
                f"JOIN ingredient i ON i.id = n.ingredient_id {where} ORDER BY i.name"
            ).fetchall()
        return [
            IngredientNutrition(
                ingredient_id=r[0],
                name=r[1],
                kcal=r[2],
                protein=r[3],
                carbs=r[4],
                fat=r[5],
                piece_g=r[6],
                source=cast("NutritionSource | None", r[7]),
                confidence=cast("Literal['high', 'low'] | None", r[8]),
                status=cast("EstStatus | None", r[9]),
                updated_at=r[10],
            )
            for r in rows
        ]

    def ingredient_nutrition(self) -> dict[int, IngredientNutrition]:
        """Wszystkie wpisy po ``ingredient_id``."""
        return {n.ingredient_id: n for n in self._nutrition_rows()}

    def pending_ingredient_nutrition(self) -> list[IngredientNutrition]:
        return self._nutrition_rows("WHERE n.status = 'pending'")

    def ingredients_needing_nutrition(self) -> list[tuple[int, str]]:
        """(id, nazwa) składników bez wpisu, użytych w przepisach bez kcal ze źródła i niezatwierdzonych."""
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT DISTINCT i.id, i.name FROM recipe_ingredient ri "
                "JOIN recipe r ON r.id = ri.recipe_id "
                "JOIN ingredient i ON i.id = ri.ingredient_id "
                "LEFT JOIN ingredient_nutrition n ON n.ingredient_id = i.id "
                f"WHERE n.ingredient_id IS NULL AND {_ESTIMABLE_R_SQL} ORDER BY i.name"
            ).fetchall()
        return [(int(r[0]), str(r[1])) for r in rows]

    def recipes_to_estimate(self) -> list[RecipeToEstimate]:
        """Przepisy bez kcal ze źródła i bez ręcznie zatwierdzonego szacunku."""
        with closing(self._connect()) as conn:
            rows = conn.execute(
                f"SELECT id, title, servings, kcal_100g FROM recipe WHERE {_ESTIMABLE_SQL} ORDER BY id"
            ).fetchall()
        return [RecipeToEstimate(r[0], r[1], r[2], r[3]) for r in rows]

    def _line_rows(self, where: str, params: tuple[object, ...] = ()) -> list[RecipeLine]:
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT ri.recipe_id, ri.pos, ri.text, ri.amount, ri.unit, ri.name, ri.ingredient_id, "
                "i.name, ri.grams_assumed, r.title FROM recipe_ingredient ri "
                "JOIN recipe r ON r.id = ri.recipe_id "
                f"LEFT JOIN ingredient i ON i.id = ri.ingredient_id WHERE {where} "
                "ORDER BY ri.recipe_id, ri.pos",
                params,
            ).fetchall()
        return [RecipeLine(*r) for r in rows]

    def recipe_lines(self, recipe_id: int) -> list[RecipeLine]:
        return self._line_rows("ri.recipe_id = ?", (recipe_id,))

    def recipe_lines_many(self, recipe_ids: Iterable[int]) -> dict[int, list[RecipeLine]]:
        """``recipe_lines`` dla wielu przepisów jednym zapytaniem; klucz dla każdego id."""
        result: dict[int, list[RecipeLine]] = {rid: [] for rid in recipe_ids}
        where = "ri.recipe_id IN (SELECT value FROM json_each(?))"
        for line in self._line_rows(where, (json.dumps(list(result)),)):
            result[line.recipe_id].append(line)
        return result

    def lines_without_amount(self) -> list[RecipeLine]:
        """Linie bez ilości i bez ``grams_assumed`` w przepisach do estymacji."""
        return self._line_rows(f"ri.amount IS NULL AND ri.grams_assumed IS NULL AND {_ESTIMABLE_R_SQL}")

    def lines_with_amount_unassumed(self) -> list[RecipeLine]:
        """Linie z ilością i bez ``grams_assumed`` w przepisach do estymacji."""
        return self._line_rows(f"ri.amount IS NOT NULL AND ri.grams_assumed IS NULL AND {_ESTIMABLE_R_SQL}")

    def _count(self, sql: str) -> int:
        with closing(self._connect()) as conn:
            return int(conn.execute(sql).fetchone()[0])

    def count_pending_estimates(self) -> int:
        return self._count(
            "SELECT COUNT(*) FROM recipe r LEFT JOIN recipe_flag f ON f.recipe_id = r.id "
            f"WHERE {_PENDING_VISIBLE_SQL}"
        )

    def count_pending_recipe_meta(self) -> int:
        return self._count("SELECT COUNT(*) FROM recipe WHERE meta_status = 'pending'")

    def count_pending_ingredient_nutrition(self) -> int:
        return self._count(
            "SELECT COUNT(*) FROM ingredient_nutrition n "
            "JOIN ingredient i ON i.id = n.ingredient_id WHERE n.status = 'pending'"
        )

    def count_pending_catalog(self) -> int:
        return self._count(
            "SELECT COUNT(*) FROM catalog_map m JOIN catalog_item c ON c.ean = m.ean "
            "WHERE m.status = 'pending'"
        )

    def count_review_queue(self) -> int:
        """Liczba wierszy kolejki „Do decyzji” — ten sam warunek co ``web.kupujemy.review_queue``."""
        recipe_ing = f"substr(m.code, 1, {len(ING_PREFIX)}) = '{ING_PREFIX}'"
        return self._count(
            "SELECT COUNT(*) FROM mapping m "
            "LEFT JOIN purchase p ON p.code = m.code "
            "LEFT JOIN ingredient i ON i.id = m.ingredient_id "
            "WHERE (m.status = 'pending' AND (p.name IS NOT NULL "
            f"OR ({recipe_ing} AND COALESCE(m.source_name, '') <> ''))) "
            f"OR (NOT {recipe_ing} AND m.status IN ('rule', 'seed', 'ai') "
            "AND i.durability IS NULL AND p.name IS NOT NULL)"
        )

    def is_estimate_pending(self, recipe_id: int) -> bool:
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT 1 FROM recipe r LEFT JOIN recipe_flag f ON f.recipe_id = r.id "
                f"WHERE r.id = ? AND {_PENDING_VISIBLE_SQL}",
                (recipe_id,),
            ).fetchone()
        return row is not None

    def reset_llm_nutrition(self) -> int:
        """Usuwa wpisy ``source='llm'`` ze statusem ``auto``; pozostałe zostają."""
        with closing(self._connect()) as conn, conn:
            cur = conn.execute("DELETE FROM ingredient_nutrition WHERE source = 'llm' AND status = 'auto'")
            return cur.rowcount

    def set_grams_assumed(self, recipe_id: int, pos: int, grams: float) -> None:
        with closing(self._connect()) as conn, conn:
            conn.execute(
                "UPDATE recipe_ingredient SET grams_assumed = ? WHERE recipe_id = ? AND pos = ?",
                (grams, recipe_id, pos),
            )

    def save_recipe_estimate(
        self,
        recipe_id: int,
        *,
        kcal: float | None,
        protein: float | None,
        carbs: float | None,
        fat: float | None,
        servings_estimated: bool,
        coverage: float,
        status: EstStatus,
        unknown: Iterable[str],
        assumed: int,
    ) -> bool:
        """Zapis szacunku (kcal_source='estimate'); ``has_nutrition`` = 1 tylko dla auto/approved.

        Nie rusza przepisów z kcal ze źródła ani zatwierdzonych ręcznie; zwraca, czy zapisano.
        """
        with closing(self._connect()) as conn, conn:
            cur = conn.execute(
                "UPDATE recipe SET kcal=?, protein=?, carbs=?, fat=?, kcal_source='estimate', "
                "est_coverage=?, est_status=?, servings_estimated=?, est_unknown_json=?, est_assumed=?, "
                f"has_nutrition=? WHERE id=? AND {_ESTIMABLE_SQL}",
                (
                    kcal,
                    protein,
                    carbs,
                    fat,
                    coverage,
                    status,
                    int(servings_estimated),
                    json.dumps(list(unknown), ensure_ascii=False),
                    assumed,
                    int(status in ("auto", "approved")),
                    recipe_id,
                ),
            )
        return cur.rowcount > 0

    def set_recipe_estimate_status(self, recipe_id: int, status: EstStatus) -> bool:
        """Zmiana statusu szacunku (np. zatwierdzenie); ``has_nutrition`` podąża za statusem."""
        with closing(self._connect()) as conn, conn:
            cur = conn.execute(
                "UPDATE recipe SET est_status=?, has_nutrition=? "
                "WHERE id=? AND kcal_source = 'estimate' AND kcal IS NOT NULL",
                (status, int(status in ("auto", "approved")), recipe_id),
            )
        return cur.rowcount > 0

    # --- plan tygodnia (migracja v5) ------------------------------------------------------------

    def _connect_fk(self) -> sqlite3.Connection:
        """Połączenie z kluczami obcymi (kaskady planu); reszta store działa jak dotąd bez nich."""
        conn = self._connect()
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    @staticmethod
    def _insert_plan_contents(
        conn: sqlite3.Connection,
        plan_id: int,
        sessions: Sequence[NewPlanSession],
        meals: Sequence[NewPlanMeal],
    ) -> None:
        ids: list[int] = []
        for sess in sessions:
            cur = conn.execute(
                "INSERT INTO plan_session (plan_id, slot, recipe_id, start_day, days) VALUES (?,?,?,?,?)",
                (plan_id, sess.slot, sess.recipe_id, sess.start_day, sess.days),
            )
            assert cur.lastrowid is not None
            ids.append(cur.lastrowid)
        for meal in meals:
            conn.execute(
                "INSERT INTO plan_meal (plan_id, day, slot, session_id, p1_portions, p2_portions) "
                "VALUES (?,?,?,?,?,?)",
                (plan_id, meal.day, meal.slot, ids[meal.session_index], meal.p1_portions, meal.p2_portions),
            )

    def save_plan(
        self,
        week_start: date,
        status: PlanStatus,
        seed: int,
        params_json: str,
        sessions: Sequence[NewPlanSession],
        meals: Sequence[NewPlanMeal],
    ) -> int:
        """Nowy plan tygodnia; zwraca id. Drugi plan na ten sam tydzień → ``sqlite3.IntegrityError``."""
        now = datetime.now().isoformat(timespec="seconds")
        approved_at = now if status == "approved" else None
        with closing(self._connect_fk()) as conn, conn:
            cur = conn.execute(
                "INSERT INTO plan (week_start, status, seed, params_json, created_at, approved_at) "
                "VALUES (?,?,?,?,?,?)",
                (week_start.isoformat(), status, seed, params_json, now, approved_at),
            )
            assert cur.lastrowid is not None
            self._insert_plan_contents(conn, cur.lastrowid, sessions, meals)
            return cur.lastrowid

    def plan(self, week_start: date) -> PlanRow | None:
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT id, week_start, status, seed, params_json, created_at, approved_at "
                "FROM plan WHERE week_start = ?",
                (week_start.isoformat(),),
            ).fetchone()
        if row is None:
            return None
        return PlanRow(
            row[0], date.fromisoformat(row[1]), cast(PlanStatus, row[2]), row[3], row[4], row[5], row[6]
        )

    def plan_sessions(self, plan_id: int) -> list[PlanSession]:
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT id, plan_id, slot, recipe_id, start_day, days FROM plan_session "
                "WHERE plan_id = ? ORDER BY id",
                (plan_id,),
            ).fetchall()
        return [PlanSession(*r) for r in rows]

    def plan_meals(self, plan_id: int) -> list[PlanMeal]:
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT plan_id, day, slot, session_id, p1_portions, p2_portions FROM plan_meal "
                "WHERE plan_id = ? ORDER BY day, slot",
                (plan_id,),
            ).fetchall()
        return [PlanMeal(*r) for r in rows]

    def replace_plan_contents(
        self, plan_id: int, sessions: Sequence[NewPlanSession], meals: Sequence[NewPlanMeal]
    ) -> None:
        """Podmienia sesje i posiłki planu w jednej transakcji (wiersz ``plan`` zostaje)."""
        with closing(self._connect_fk()) as conn, conn:
            conn.execute("DELETE FROM plan_meal WHERE plan_id = ?", (plan_id,))
            conn.execute("DELETE FROM plan_session WHERE plan_id = ?", (plan_id,))
            self._insert_plan_contents(conn, plan_id, sessions, meals)

    def update_plan_params(self, plan_id: int, seed: int, params_json: str) -> None:
        """Zapisuje ziarno i migawkę opcji ostatniej generacji (regeneracja zmienia treść planu)."""
        with closing(self._connect()) as conn, conn:
            conn.execute(
                "UPDATE plan SET seed = ?, params_json = ? WHERE id = ?", (seed, params_json, plan_id)
            )

    def set_plan_status(self, plan_id: int, status: PlanStatus) -> bool:
        approved_at = datetime.now().isoformat(timespec="seconds") if status == "approved" else None
        with closing(self._connect()) as conn, conn:
            cur = conn.execute(
                "UPDATE plan SET status = ?, approved_at = ? WHERE id = ?", (status, approved_at, plan_id)
            )
        return cur.rowcount > 0

    def delete_plan(self, plan_id: int) -> None:
        with closing(self._connect_fk()) as conn, conn:
            conn.execute("DELETE FROM plan WHERE id = ?", (plan_id,))

    def save_undo(self, plan_id: int, snapshot_json: str) -> None:
        """Jeden krok cofania na plan: kolejny zapis nadpisuje poprzedni."""
        with closing(self._connect_fk()) as conn, conn:
            conn.execute(
                "INSERT OR REPLACE INTO plan_undo (plan_id, snapshot_json, created_at) VALUES (?,?,?)",
                (plan_id, snapshot_json, datetime.now().isoformat(timespec="seconds")),
            )

    def pop_undo(self, plan_id: int) -> str | None:
        with closing(self._connect()) as conn, conn:
            row = conn.execute("SELECT snapshot_json FROM plan_undo WHERE plan_id = ?", (plan_id,)).fetchone()
            if row is None:
                return None
            conn.execute("DELETE FROM plan_undo WHERE plan_id = ?", (plan_id,))
        return cast(str, row[0])

    def approved_recipe_history(self, since: date) -> dict[int, date]:
        """Przepis → najpóźniejszy dzień posiłku w zatwierdzonych planach, od ``since`` (włącznie)."""
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT s.recipe_id, p.week_start, m.day FROM plan_meal m "
                "JOIN plan p ON p.id = m.plan_id JOIN plan_session s ON s.id = m.session_id "
                "WHERE p.status = 'approved'"
            ).fetchall()
        history: dict[int, date] = {}
        for recipe_id, week_start, day in rows:
            eaten = date.fromisoformat(week_start) + timedelta(days=day)
            if eaten >= since and eaten > history.get(recipe_id, date.min):
                history[recipe_id] = eaten
        return history

    def set_meal_log(self, entry: MealLogEntry) -> None:
        """Zapis odhaczenia; ten sam (dzień, osoba, slot) nadpisuje poprzedni stan (i kasuje składniki)."""
        _check_person(entry.person_id)
        with closing(self._connect()) as conn, conn:
            self._write_meal_log(conn, entry)

    def _write_meal_log(self, conn: sqlite3.Connection, entry: MealLogEntry) -> None:
        self._delete_meal_log_items(conn, entry.day, entry.person_id, entry.slot)
        conn.execute(
            "INSERT OR REPLACE INTO meal_log (day, person_id, slot, status, recipe_id, title, portions, "
            "kcal, protein, fat, carbs, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                entry.day.isoformat(),
                entry.person_id,
                entry.slot,
                entry.status,
                entry.recipe_id,
                entry.title,
                entry.portions,
                entry.kcal,
                entry.protein,
                entry.fat,
                entry.carbs,
                datetime.now().isoformat(timespec="seconds"),
            ),
        )

    @staticmethod
    def _delete_meal_log_items(conn: sqlite3.Connection, day: date, person_id: int, slot: str) -> None:
        """Składniki żyją tylko razem z wierszem ``meal_log``; każdy jego zapis i usunięcie woła to."""
        conn.execute(
            "DELETE FROM meal_log_item WHERE day = ? AND person_id = ? AND slot = ?",
            (day.isoformat(), person_id, slot),
        )

    def clear_meal_log(self, day: date, person_id: int, slot: str) -> None:
        with closing(self._connect()) as conn, conn:
            self._delete_meal_log_items(conn, day, person_id, slot)
            conn.execute(
                "DELETE FROM meal_log WHERE day = ? AND person_id = ? AND slot = ?",
                (day.isoformat(), person_id, slot),
            )

    def meal_log(self, day_from: date, day_to: date) -> list[MealLogEntry]:
        """Odhaczenia z zakresu dni (włącznie), posortowane po dniu, osobie i slocie."""
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT day, person_id, slot, status, recipe_id, title, portions, kcal, protein, fat, carbs "
                "FROM meal_log WHERE day >= ? AND day <= ? ORDER BY day, person_id, slot",
                (day_from.isoformat(), day_to.isoformat()),
            ).fetchall()
        return [MealLogEntry(date.fromisoformat(r[0]), *r[1:]) for r in rows]

    # --- własne wpisy i przekąski (migracja v13) ---

    def save_entries(
        self,
        meals: Sequence[tuple[MealLogEntry, Sequence[EntryItem]]],
        snacks: Sequence[tuple[SnackEntry, Sequence[EntryItem]]],
        nutrition: Sequence[NutritionWrite] = (),
    ) -> None:
        """Wartości składników, wpisy dziennika i przekąski w jednej transakcji.

        Przekąska z ``id`` jest nadpisywana tylko, gdy należy do tego dnia i osoby (inaczej
        ``SnackNotFound`` i nic się nie zapisuje).
        """
        now = datetime.now().isoformat(timespec="seconds")
        with closing(self._connect_fk()) as conn, conn:
            conn.execute("BEGIN")
            ids: dict[str, int] = {}

            def ingredient_id(name: str) -> int:
                if name not in ids:
                    ids[name] = self._upsert_ingredient(conn, name, None)
                return ids[name]

            self._write_nutrition(conn, nutrition, ingredient_id, now)
            for entry, items in meals:
                _check_person(entry.person_id)
                self._write_meal_log(conn, entry)  # kasuje stare składniki, więc nowe dopiero po nim
                conn.executemany(
                    "INSERT INTO meal_log_item "
                    "(day, person_id, slot, pos, ingredient_id, amount, unit, grams) "
                    "VALUES (?,?,?,?,?,?,?,?)",
                    [
                        (entry.day.isoformat(), entry.person_id, entry.slot, pos)
                        + (ingredient_id(i.name), i.amount, i.unit, i.grams)
                        for pos, i in enumerate(items)
                    ],
                )
            for snack, items in snacks:
                _check_person(snack.person_id)
                values = (snack.title, snack.kcal, snack.protein, snack.fat, snack.carbs, now)
                snack_id = snack.id
                if snack_id is None:
                    cur = conn.execute(
                        "INSERT INTO snack (title, kcal, protein, fat, carbs, updated_at, day, person_id) "
                        "VALUES (?,?,?,?,?,?,?,?)",
                        (*values, snack.day.isoformat(), snack.person_id),
                    )
                    snack_id = cur.lastrowid
                else:
                    cur = conn.execute(
                        "UPDATE snack SET title=?, kcal=?, protein=?, fat=?, carbs=?, updated_at=? "
                        "WHERE id=? AND day=? AND person_id=?",
                        (*values, snack_id, snack.day.isoformat(), snack.person_id),
                    )
                    if cur.rowcount != 1:
                        raise SnackNotFound(f"snack {snack_id} not found for this day and person")
                    conn.execute("DELETE FROM snack_item WHERE snack_id = ?", (snack_id,))
                conn.executemany(
                    "INSERT INTO snack_item (snack_id, pos, ingredient_id, amount, unit, grams) "
                    "VALUES (?,?,?,?,?,?)",
                    [
                        (snack_id, pos, ingredient_id(i.name), i.amount, i.unit, i.grams)
                        for pos, i in enumerate(items)
                    ],
                )

    def _write_nutrition(
        self,
        conn: sqlite3.Connection,
        nutrition: Sequence[NutritionWrite],
        ingredient_id: Callable[[str], int],
        now: str,
    ) -> None:
        for n in nutrition:
            self._upsert_nutrition(
                conn,
                (
                    ingredient_id(n.name),
                    n.kcal,
                    n.protein,
                    n.carbs,
                    n.fat,
                    n.piece_g,
                    n.source,
                    n.confidence,
                    n.status,
                    now,
                ),
            )

    # --- szablony „Moje posiłki” (migracja v13) ---

    def save_own_meal(
        self,
        name: str,
        slot: str,
        items: Sequence[TemplateItem],
        nutrition: Sequence[NutritionWrite] = (),
    ) -> None:
        """Wartości składników i szablon w jednej transakcji.

        Szablon o tej samej nazwie (``casefold``, więc także polskie znaki) jest nadpisywany.
        """
        now = datetime.now().isoformat(timespec="seconds")
        with closing(self._connect_fk()) as conn, conn:
            conn.execute("BEGIN")

            def ingredient_id(ingredient: str) -> int:
                return self._upsert_ingredient(conn, ingredient, None)

            self._write_nutrition(conn, nutrition, ingredient_id, now)
            key = name.casefold()
            rows = conn.execute("SELECT id, name FROM own_meal").fetchall()
            meal_id = next((int(r[0]) for r in rows if str(r[1]).casefold() == key), None)
            if meal_id is None:
                cur = conn.execute(
                    "INSERT INTO own_meal (name, slot, updated_at) VALUES (?,?,?)", (name, slot, now)
                )
                meal_id = cur.lastrowid
            else:
                conn.execute(
                    "UPDATE own_meal SET name = ?, slot = ?, updated_at = ? WHERE id = ?",
                    (name, slot, now, meal_id),
                )
                conn.execute("DELETE FROM own_meal_item WHERE own_meal_id = ?", (meal_id,))
            conn.executemany(
                "INSERT INTO own_meal_item (own_meal_id, pos, ingredient_id, amount, unit) "
                "VALUES (?,?,?,?,?)",
                [(meal_id, pos, ingredient_id(i.name), i.amount, i.unit) for pos, i in enumerate(items)],
            )

    def own_meals(self) -> list[MealTemplate]:
        with closing(self._connect()) as conn:
            rows = conn.execute("SELECT id, name, slot FROM own_meal ORDER BY id").fetchall()
        return [MealTemplate(*r) for r in rows]

    def own_meal_items(self, meal_id: int) -> list[TemplateItem]:
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT i.name, t.amount, t.unit FROM own_meal_item t "
                "JOIN ingredient i ON i.id = t.ingredient_id WHERE t.own_meal_id = ? ORDER BY t.pos",
                (meal_id,),
            ).fetchall()
        return [TemplateItem(*r) for r in rows]

    def delete_own_meal(self, meal_id: int) -> bool:
        """Usuwa szablon z pozycjami; dziennika i przekąsek nie rusza."""
        with closing(self._connect_fk()) as conn, conn:
            cur = conn.execute("DELETE FROM own_meal WHERE id = ?", (meal_id,))
        return cur.rowcount > 0

    def _entry_items(self, table: str, where: str, params: tuple[object, ...]) -> list[EntryItem]:
        with closing(self._connect()) as conn:
            rows = conn.execute(
                f"SELECT i.name, t.amount, t.unit, t.grams FROM {table} t "
                f"JOIN ingredient i ON i.id = t.ingredient_id WHERE {where} ORDER BY t.pos",
                params,
            ).fetchall()
        return [EntryItem(*r) for r in rows]

    def meal_log_items(self, day: date, person_id: int, slot: str) -> list[EntryItem]:
        return self._entry_items(
            "meal_log_item",
            "t.day = ? AND t.person_id = ? AND t.slot = ?",
            (day.isoformat(), person_id, slot),
        )

    def meal_log_item_keys(self, day: date) -> set[tuple[int, str]]:
        """(osoba, slot) wpisów dnia, które mają zapisane składniki."""
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT DISTINCT person_id, slot FROM meal_log_item WHERE day = ?", (day.isoformat(),)
            ).fetchall()
        return {(int(r[0]), str(r[1])) for r in rows}

    def snack_items(self, snack_id: int) -> list[EntryItem]:
        return self._entry_items("snack_item", "t.snack_id = ?", (snack_id,))

    def snacks(self, day_from: date, day_to: date) -> list[SnackEntry]:
        """Przekąski z zakresu dni (włącznie), w kolejności dodania w obrębie dnia i osoby."""
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT id, day, person_id, title, kcal, protein, fat, carbs FROM snack "
                "WHERE day >= ? AND day <= ? ORDER BY day, person_id, id",
                (day_from.isoformat(), day_to.isoformat()),
            ).fetchall()
        return [SnackEntry(r[0], date.fromisoformat(r[1]), *r[2:]) for r in rows]

    def delete_snack(self, snack_id: int, day: date, person_id: int) -> bool:
        """Usuwa przekąskę (ze składnikami), tylko gdy należy do tego dnia i osoby."""
        with closing(self._connect_fk()) as conn, conn:
            cur = conn.execute(
                "DELETE FROM snack WHERE id = ? AND day = ? AND person_id = ?",
                (snack_id, day.isoformat(), person_id),
            )
        return cur.rowcount > 0

    # --- stan listy zakupów (migracja v7) ---

    def shopping_states(self, week_start: str) -> dict[str, set[int]]:
        """Stan → zbiór składników dla tygodnia (``force``/``checked``/``sent``); puste stany pomijane."""
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT state, ingredient_id FROM shopping_state WHERE week_start = ?", (week_start,)
            ).fetchall()
        result: dict[str, set[int]] = {}
        for state, ingredient_id in rows:
            result.setdefault(state, set()).add(int(ingredient_id))
        return result

    def set_shopping_state(self, week_start: str, ingredient_id: int, state: str) -> None:
        with closing(self._connect()) as conn, conn:
            conn.execute(
                "INSERT INTO shopping_state (week_start, ingredient_id, state) VALUES (?,?,?) "
                "ON CONFLICT DO NOTHING",
                (week_start, ingredient_id, state),
            )

    def clear_shopping_state(self, week_start: str, ingredient_id: int, state: str) -> None:
        with closing(self._connect()) as conn, conn:
            conn.execute(
                "DELETE FROM shopping_state WHERE week_start = ? AND ingredient_id = ? AND state = ?",
                (week_start, ingredient_id, state),
            )
