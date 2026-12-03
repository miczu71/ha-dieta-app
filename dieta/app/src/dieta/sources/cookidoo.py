"""Cookidoo (cookidoo.pl): kolekcje użytkownika i serwisu, wyszukiwanie po kategoriach i składnikach.

Sieć wyłącznie przez wstrzyknięty klient (``dieta.cookidoo.CookidooClient``); „strona” przepisu to JSON
ze szczegółami, a kcal i makro pochodzą ze źródła. Wyjątki klienta są tutaj, żeby konektor nie importował
aiohttp.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from functools import partial
from itertools import zip_longest
from typing import Any, Protocol

from dieta.catalog import skipped_urls
from dieta.fetcher import FetchError
from dieta.sources.base import Fetch, RawIngredient, Recipe, SourceAbort
from dieta.sources.jsonld import split_amount_unit
from dieta.store import Store

URL_PREFIX = "https://cookidoo.pl/recipes/recipe/pl/"
SEARCH_CATEGORIES = tuple(
    f"VrkNavCategory-RPF-{n}" for n in ("019", "002", "004", "005", "006", "001", "020")
)
CURSOR_KEY = "cookidoo_search_page"
STALL_KEY = "cookidoo_search_stall"
MAX_STALL_RUNS = 3  # trwale zepsuta kategoria nie może zatrzymać kursora na zawsze
MAX_LEVELS = 3  # tyle stron wyszukiwania (po wszystkich kategoriach albo składnikach) na przebieg
TARGET_RATINGS = "4,5"  # wyszukiwanie po często kupowanych składnikach
FAIL_PREFIX = "cookidoo_fail:"  # + id przepisu; wartość „<liczba różnych dni>:<ostatni dzień ISO>”
MAX_FAIL_DAYS = 3  # po tylu różnych dniach z błędem przepis trafia do ``crawl_skip``

_ID_RE = re.compile(r"r\d+")  # własne przepisy użytkownika mają inne identyfikatory
_NUMBER = r"(?:\d+(?:[.,/]\d+)?|[½¼¾⅓⅔])"
_RANGE_RE = re.compile(rf"^(\s*{_NUMBER})\s*[-–]\s*{_NUMBER}")


class CookidooError(FetchError):
    """Błąd klienta Cookidoo. Komunikat jest bezpieczny do zapisu w meta/logu."""


class CookidooAbort(CookidooError, SourceAbort):
    """Przerwij przebieg: blokada logowania albo kolejne nieudane zapytania."""


class CookidooQueryAbort(CookidooAbort):
    """Przerwane po serii nieudanych zapytań (logowanie działa)."""


class CookidooLoginBlocked(CookidooAbort):
    """Logowanie nieudane albo zablokowane na dziś — to nie jest błąd przepisu."""


OnError = Callable[[CookidooError], None]


@dataclass(frozen=True)
class SearchHit:
    id: str
    name: str
    thumbnail: str | None
    url: str


def is_recipe_id(value: str) -> bool:
    return _ID_RE.fullmatch(value) is not None


class CookidooApi(Protocol):
    def custom_recipe_ids(self, on_error: OnError | None = None) -> list[str]:
        """``on_error`` dostaje błąd pojedynczej strony (reszta stron dochodzi); None = błąd leci dalej."""
        ...

    def managed_recipe_ids(self, on_error: OnError | None = None) -> list[str]: ...

    def search_ids(self, category_id: str, page: int) -> list[str]: ...

    def search(self, query: str, page: int = 0, *, ratings: str | None = None) -> list[SearchHit]:
        """Wyszukiwanie frazą; tylko przepisy serwisu."""
        ...

    def details(self, recipe_id: str) -> dict[str, Any]: ...


def _interleave(*lists: list[str]) -> list[str]:
    return [item for row in zip_longest(*lists) for item in row if item is not None]


def _category_hint(categories: list[str]) -> str | None:
    for name in categories:
        if name == "Śniadanie":
            return "śniadanie"
        if name == "Zupy" or name.startswith("Dania główne"):
            return "obiad"
        if name == "Przekąski":
            return "przekąska"
        if name in ("Desery i słodycze", "Wypieki - słodkie"):
            return "deser"
    return None


def _nutrition(data: dict[str, Any]) -> tuple[dict[str, float], float | None]:
    """(wartości na jednostkę wg typu, kcal na 100 g); wartości na jednostkę mają pierwszeństwo."""
    kcal_100g: float | None = None
    for group in data.get("nutrition_groups") or []:
        for entry in group.get("recipe_nutritions") or []:
            values = {str(n["type"]): float(n["number"]) for n in entry.get("nutritions") or []}
            quantity, unit = entry.get("quantity"), entry.get("unit_notation")
            # 1 + dowolna jednostka poza gramem („porcję”, „kromkę”…) = wartości na jedną sztukę
            if quantity == 1 and unit != "g" and "kcal" in values:
                return values, None
            if quantity == 100 and unit == "g":
                kcal_100g = values.get("kcal", kcal_100g)
    return {}, kcal_100g


def _ingredient(item: dict[str, Any]) -> RawIngredient | None:
    full = " ".join(str(item.get("name") or "").split())
    name = full.split(",", 1)[0].strip()
    if not name:
        return None
    description = " ".join(str(item.get("description") or "").split())
    amount, unit, _ = split_amount_unit(_RANGE_RE.sub(r"\1", description))  # zakres: dolna wartość
    return RawIngredient(text=f"{description} {full}".strip(), amount=amount, unit=unit, name=name)


class CookidooSource:
    name = "cookidoo"

    def __init__(self, client: CookidooApi, store: Store, *, today: date | None = None) -> None:
        self._client = client
        self._store = store
        self._today = today or date.today()

    def prefetched(self, url: str) -> str | None:
        return None

    def list_urls(self, *, fetch: Fetch) -> list[str]:
        """Kolekcje własne, potem kolekcje serwisu na przemian z wyszukiwaniem (``fetch`` nieużywany).

        Gdy są nieznane przepisy z często kupowanymi składnikami, idą na przemian z nieznanymi z kolekcji
        serwisu i kategorii (dzienny limit dzieli się mniej więcej po połowie), a znane na końcu.
        Przepisy z wcześniejszym błędem pobrania idą na koniec. Błąd części zapytań (poza abortem; przy
        wyszukiwaniu po składnikach poza blokadą logowania) zostaje w ``last_crawl_error``, a lista zawiera
        resztę; gdy nie ma nic, błąd leci dalej.
        """
        errors: list[CookidooError] = []

        def attempt(call: Callable[[], list[str]]) -> list[str]:
            try:
                return call()
            except CookidooAbort:
                raise
            except CookidooError as exc:
                errors.append(exc)
                return []

        custom = self._valid(attempt(lambda: self._client.custom_recipe_ids(errors.append)))
        managed = self._valid(attempt(lambda: self._client.managed_recipe_ids(errors.append)))
        stored = self._store.recipe_source_ids(self.name)
        # wyszukiwanie liczy wszystkie ``crawl_skip``; wygasłe crawl pobierze ponownie, więc nie są „znane”
        search = self._search(attempt, errors, stored | skipped_urls(self._store, self.name, None))
        rest = list(dict.fromkeys(_interleave(managed, search)))
        known = stored | skipped_urls(self._store, self.name, self._today)
        taken = known | {URL_PREFIX + rid for rid in custom}
        targeted = self._targeted(errors, taken)
        if targeted:
            fresh = [rid for rid in rest if URL_PREFIX + rid not in taken]
            rest = [*_interleave(targeted, fresh), *(rid for rid in rest if URL_PREFIX + rid in known)]
        ids = list(dict.fromkeys([*custom, *rest]))
        if errors:
            if not ids:
                raise errors[0]
            self._store.set_meta(
                f"last_crawl_error:{self.name}",
                f"list_urls: nieudane zapytania: {len(errors)}; {errors[0]}"[:300],
            )
        failed = self._store.meta_keys(FAIL_PREFIX)
        ids.sort(key=lambda rid: FAIL_PREFIX + rid in failed)  # sortowanie stabilne
        return [URL_PREFIX + rid for rid in ids]

    def fetch(self, url: str) -> str:
        recipe_id = url.removeprefix(URL_PREFIX)
        try:
            details = self._client.details(recipe_id)
        except CookidooAbort:  # sieć albo logowanie, nie wina przepisu
            raise
        except CookidooError as exc:
            self._record_failure(url, recipe_id, str(exc))
            raise
        return json.dumps(details, ensure_ascii=False)

    def _record_failure(self, url: str, recipe_id: str, reason: str) -> None:
        """Liczy różne dni z błędem; po ``MAX_FAIL_DAYS`` pomija przepis jak crawl (``SKIP_TTL_DAYS``)."""
        key = FAIL_PREFIX + recipe_id
        count, _, last = (self._store.get_meta(key) or "").partition(":")
        days = int(count) if count.isdigit() else 0
        today = self._today.isoformat()
        if last != today:
            days += 1
            self._store.set_meta(key, f"{days}:{today}")
        if days >= MAX_FAIL_DAYS:
            self._store.set_meta(f"crawl_skip:{self.name}:{url}", f"{today} {reason}"[:200])

    def parse(self, url: str, html: str) -> Recipe | None:
        """Błąd parsowania liczy się jak błąd pobrania; dopiero udane parsowanie czyści licznik."""
        recipe_id = url.removeprefix(URL_PREFIX)
        try:
            recipe = self._recipe(url, html)
        except Exception as exc:
            self._record_failure(url, recipe_id, type(exc).__name__)
            raise
        self._store.delete_meta(FAIL_PREFIX + recipe_id)
        return recipe

    def _recipe(self, url: str, html: str) -> Recipe | None:
        data = json.loads(html)
        ingredients = tuple(i for i in map(_ingredient, data.get("ingredients") or []) if i is not None)
        if not ingredients:
            return None
        values, kcal_100g = _nutrition(data)
        categories = [str(c["name"]) for c in data.get("categories") or []]
        seconds = data.get("total_time")
        return Recipe(
            source=self.name,
            source_id=url,
            title=str(data["name"]).strip(),
            url=url,
            image=data.get("image") or None,
            servings=data.get("serving_size") or None,
            kcal=values.get("kcal"),
            protein=values.get("protein"),
            carbs=values.get("carb2"),
            fat=values.get("fat"),
            minutes=int(seconds) // 60 or None if seconds else None,
            tags=("thermomix", *categories),
            category_hint=_category_hint(categories),
            ingredients=ingredients,
            kcal_100g=kcal_100g,
        )

    def _valid(self, ids: list[str]) -> list[str]:
        return [i for i in ids if is_recipe_id(i)]

    def _targeted(self, errors: list[CookidooError], taken: set[str]) -> list[str]:
        """Przepisy spoza ``taken`` dla często kupowanych składników, przeplatane po składnikach.

        Bez kursora: od strony 0, następna tylko gdy cała poprzednia nie dała nic nowego. Składnik z pustą
        stroną nie jest pytany o następne. Pierwszy błąd kończy pytanie (kolejne dobiłyby do limitu błędów
        klienta); poza blokadą logowania nie przerywa listowania, a jego opis idzie na początek ``errors``.
        """
        names = self._store.top_ingredients(today=self._today)
        if not names:
            return []

        def hit_ids(query: str, page: int) -> list[str]:
            return [hit.id for hit in self._client.search(query, page, ratings=TARGET_RATINGS)]

        for page in range(MAX_LEVELS):
            per_name: list[list[str]] = []
            more: list[str] = []  # składniki warte pytania o następną stronę
            failed = False
            for name in names:
                try:
                    per_name.append(hit_ids(name, page))
                except CookidooLoginBlocked:
                    raise
                except CookidooError as exc:  # także zwykły abort: zebrane listy muszą zostać
                    # na początku, bo ``last_crawl_error`` pokazuje tylko pierwszy błąd
                    errors.insert(0, CookidooError(f"wyszukiwanie po składnikach: {exc}"))
                    failed = True
                    break
                if per_name[-1]:
                    more.append(name)
            names = more
            level = dict.fromkeys(self._valid(_interleave(*per_name)))
            found = [rid for rid in level if URL_PREFIX + rid not in taken]
            if found or failed or not names:
                return found
        return []

    def _search(
        self,
        attempt: Callable[[Callable[[], list[str]]], list[str]],
        errors: list[CookidooError],
        known: set[str],
    ) -> list[str]:
        """Strony wyszukiwania od kursora; kursor mija tylko stronę, której wszystkie id są już znane.

        Po błędzie wyszukiwania kursor stoi, ale najwyżej przez ``MAX_STALL_RUNS`` - 1 przebiegów z rzędu.
        """
        raw = self._store.get_meta(CURSOR_KEY) or ""
        page = int(raw) if raw.isdigit() else 0
        found: list[str] = []
        for _ in range(MAX_LEVELS):
            before = len(errors)  # błędy kolekcji nie wstrzymują wyszukiwania
            per_category = [
                attempt(partial(self._client.search_ids, category, page)) for category in SEARCH_CATEGORIES
            ]
            failed = len(errors) > before
            if not any(per_category):  # koniec wyników: następny przebieg od początku
                if not failed:
                    self._store.set_meta(CURSOR_KEY, "0")
                break
            level = self._valid(_interleave(*per_category))
            found.extend(level)
            if failed:
                raw = self._store.get_meta(STALL_KEY) or ""
                stalled = (int(raw) if raw.isdigit() else 0) + 1
                if stalled < MAX_STALL_RUNS:
                    self._store.set_meta(STALL_KEY, str(stalled))
                    break
            self._store.delete_meta(STALL_KEY)
            if any(URL_PREFIX + rid not in known for rid in level):
                break
            page += 1
            self._store.set_meta(CURSOR_KEY, str(page))
        return found
