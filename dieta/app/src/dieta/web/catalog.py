"""Ekran „Katalog”: przepisy z kcal/makro na porcję, znajomość względem zakupów, serce/odrzuć, odświeżanie."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Mapping
from datetime import date
from urllib.parse import parse_qs, urlencode

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import RedirectResponse, Response
from fastapi.templating import Jinja2Templates

from ..catalog import meta_from_rules
from ..match import DEFAULT_BASICS
from ..pipeline import SOURCE_LABELS, CookidooClientFactory, CrawlRunner
from ..profile import IngredientStat
from ..settings import Settings
from ..sources.cookidoo import (
    URL_PREFIX,
    CookidooApi,
    CookidooError,
    CookidooSource,
    SearchHit,
    is_recipe_id,
)
from ..store import MEAL_CATEGORIES, RecipeRow, Store
from ..sync import stats
from .kupujemy import MEAL_LABELS, queue_size

log = logging.getLogger(__name__)

MISSING_SHOWN = 4
PAGE_SIZE = 50
KCAL_MODES = ("zrodlo", "szacunek", "niepelny")
QUERY_MAX = 100
BUSY_MESSAGE = "Trwa import, spróbuj za chwilę."
NO_INGREDIENTS_MESSAGE = "Nie dodano: ten przepis nie ma listy składników."


def _kcal_match(r: RecipeRow, mode: str) -> bool:
    """Filtr „kcal”: ze źródła / szacunki auto+approved / niepełne szacunki (pending)."""
    if mode == "zrodlo":
        return r.kcal_source == "source"
    if mode == "szacunek":
        return r.kcal_source == "estimate" and r.est_status in ("auto", "approved")
    if mode == "niepelny":
        return r.est_status == "pending"
    return True


def _page_no(raw: str) -> int:
    """Numer strony z parametru `strona`; śmieć albo wartość < 1 → strona 1 (górna granica w widoku)."""
    try:
        return max(1, int(raw))
    except ValueError:
        return 1


def make_catalog_router(
    settings: Settings,
    store: Store,
    templates: Jinja2Templates,
    crawler: CrawlRunner,
    cookidoo_client: CookidooClientFactory,
    import_lock: threading.Lock,
) -> APIRouter:
    router = APIRouter()
    running: str | None = None
    lock = threading.Lock()
    cookidoo_enabled = settings.cookidoo_configured and "cookidoo" in settings.sources

    def stat_map() -> Mapping[str, IngredientStat]:
        return {s.ingredient: s for s in stats(store, settings, date.today())}

    def filters(
        prog: str, kat: str, zrodlo: str, polubione: str, odrzucone: str, kcal: str = ""
    ) -> dict[str, str | int | bool]:
        try:
            threshold = int(prog)
        except ValueError:
            threshold = settings.familiar_threshold
        return {
            "prog": min(100, max(0, threshold)),
            "kat": kat if kat in MEAL_CATEGORIES else "",
            "zrodlo": zrodlo if zrodlo in SOURCE_LABELS else "",
            "polubione": polubione == "1",
            "odrzucone": odrzucone == "1",
            "kcal": kcal if kcal in KCAL_MODES else "",
        }

    def query(f: dict[str, str | int | bool]) -> str:
        pairs = {k: ("1" if v is True else v) for k, v in f.items() if v not in ("", False)}
        pairs["prog"] = f["prog"]
        return urlencode(pairs)

    def ordered(f: dict[str, str | int | bool]) -> list[RecipeRow]:
        """Przepisy po filtrach, posortowane; memoizowane do kolejnego zapisu w bazie."""

        def build() -> list[RecipeRow]:
            rows = store.recipes(
                stat_map(),
                DEFAULT_BASICS,
                min_familiarity=int(f["prog"]) / 100,
                category=str(f["kat"]) or None,
                source=str(f["zrodlo"]) or None,
                liked_only=bool(f["polubione"]),
                show_dismissed=bool(f["odrzucone"]),
            )
            return [r for r in rows if _kcal_match(r, str(f["kcal"]))]

        return store.memo("katalog", (date.today(), tuple(f.items())), build)

    def page(request: Request, name: str, **ctx: object) -> Response:
        base = {
            "version": request.app.state.version,
            "queue_size": queue_size(store),
            "meal_labels": MEAL_LABELS,
            "source_labels": SOURCE_LABELS,
            "section": "katalog",
        }
        return templates.TemplateResponse(request, name, {**base, **ctx})

    @router.get("/katalog")
    def catalog(
        request: Request,
        prog: str = "",
        kat: str = "",
        zrodlo: str = "",
        polubione: str = "",
        odrzucone: str = "",
        notice: str = "",
        kcal: str = "",
        strona: str = "",
    ) -> Response:
        f = filters(prog, kat, zrodlo, polubione, odrzucone, kcal)
        found = ordered(f)
        total = len(found)
        pages = max(1, -(-total // PAGE_SIZE))
        pg = min(pages, _page_no(strona))
        start = (pg - 1) * PAGE_SIZE
        rows = found[start : start + PAGE_SIZE]
        sources = [
            {
                "name": name,
                "label": SOURCE_LABELS[name],
                "count": store.recipe_count(name),
                "last": store.get_meta(f"last_crawl_at:{name}"),
                "error": store.get_meta(f"last_crawl_error:{name}") or "",
                "errors": store.get_meta(f"last_crawl_errors:{name}") or "0",
                "skipped": store.get_meta(f"last_crawl_skipped:{name}") or "0",
                "running": running in ("*", name),
            }
            for name in settings.sources
            if name in SOURCE_LABELS and (name != "cookidoo" or settings.cookidoo_configured)
        ]
        account = store.cookidoo_account() if any(s["name"] == "cookidoo" for s in sources) else None
        cookidoo_auth_error = (
            account is not None
            and account.email == settings.cookidoo_email
            and account.status == "auth_error"
        )
        return page(
            request,
            "katalog.html",
            page_title="Katalog",
            root="",
            rows=rows,
            f=f,
            qs=query(f),
            pg=pg,
            pages=pages,
            total=total,
            first=start + 1 if total else 0,
            last=start + len(rows),
            sources=sources,
            cookidoo_enabled=cookidoo_enabled,
            query_max=QUERY_MAX,
            cookidoo_auth_error=cookidoo_auth_error,
            notice=notice,
            missing_shown=MISSING_SHOWN,
        )

    def _safe_qs(qs: str) -> str:
        """Filtry i strona z formularza przez ``filters`` i ``_page_no`` (nigdy surowy tekst)."""
        given = parse_qs(qs)
        safe = filters(
            *(given.get(k, [""])[0] for k in ("prog", "kat", "zrodlo", "polubione", "odrzucone", "kcal"))
        )
        page_qs = f"&strona={_page_no(given['strona'][0])}" if "strona" in given else ""
        return query(safe) + page_qs

    def _flag(recipe_id: int, flag: str, qs: str, to_detail: bool) -> Response:
        flags = store.recipe_flags(recipe_id)
        if flags is None:
            raise HTTPException(404)
        current = flags[0] if flag == "liked" else flags[1]
        store.set_flag(recipe_id, "liked" if flag == "liked" else "dismissed", not current)
        if to_detail:
            target = f"../{recipe_id}?{_safe_qs(qs)}" if qs else f"../{recipe_id}"
            return RedirectResponse(target, status_code=303)
        return RedirectResponse(f"../../katalog?{_safe_qs(qs)}", status_code=303)

    @router.post("/katalog/{recipe_id}/serce")
    def like(recipe_id: int, qs: str = Form(""), detail: str = Form("")) -> Response:
        return _flag(recipe_id, "liked", qs, detail == "1")

    @router.post("/katalog/{recipe_id}/odrzuc")
    def dismiss(recipe_id: int, qs: str = Form(""), detail: str = Form("")) -> Response:
        return _flag(recipe_id, "dismissed", qs, detail == "1")

    def _require_cookidoo() -> None:
        if not cookidoo_enabled:
            raise HTTPException(404)

    def _with_cookidoo[T](call: Callable[[CookidooApi], T]) -> tuple[T | None, str]:
        """Zapytanie własnym klientem pod blokadą importu: (wynik, "") albo (None, komunikat błędu)."""
        if not import_lock.acquire(blocking=False):
            return None, BUSY_MESSAGE
        try:
            with cookidoo_client() as client:
                return call(client), ""
        except CookidooError as exc:  # nasz komunikat, bezpieczny
            return None, str(exc)
        except Exception as exc:  # noqa: BLE001 — tylko typ (komunikat może zawierać tokeny i adresy)
            log.warning("Cookidoo: błąd zapytania z katalogu (%s)", type(exc).__name__)
            return None, f"Cookidoo: nieoczekiwany błąd ({type(exc).__name__})"
        finally:
            import_lock.release()

    def _search_page(
        request: Request,
        q: str,
        hits: list[SearchHit] | None,
        error: str,
        notice: str = "",
        root: str = "../",
    ) -> Response:
        return page(
            request,
            "cookidoo.html",
            page_title="Szukaj w Cookidoo",
            root=root,
            q=q,
            hits=hits,
            known=store.recipe_ids_by_source_id("cookidoo") if hits else {},
            error=error,
            notice=notice,
            query_max=QUERY_MAX,
        )

    # przed ``/katalog/{recipe_id}``; ``def``, bo klient Cookidoo ma własną pętlę asyncio
    @router.get("/katalog/cookidoo")
    def cookidoo_search(request: Request, q: str = "", notice: str = "") -> Response:
        _require_cookidoo()
        q = q.strip()[:QUERY_MAX]
        hits, error = _with_cookidoo(lambda client: client.search(q)) if q else (None, "")
        return _search_page(request, q, hits, error, notice)

    @router.post("/katalog/cookidoo/dodaj")
    def cookidoo_add(request: Request, recipe_id: str = Form(""), q: str = Form("")) -> Response:
        """Ręczne dodanie przepisu z sercem; poza dziennym limitem importu."""
        _require_cookidoo()
        if not is_recipe_id(recipe_id):
            raise HTTPException(404)
        q = q.strip()[:QUERY_MAX]
        url = URL_PREFIX + recipe_id

        def back(code: str) -> Response:
            return RedirectResponse(f"../cookidoo?{urlencode({'q': q, 'notice': code})}", status_code=303)

        def add(client: CookidooApi) -> bool:
            """False = przepis bez składników."""
            source = CookidooSource(client, store)
            recipe = source.parse(url, source.fetch(url))
            if recipe is None:
                return False
            store.set_flag(store.upsert_recipe(recipe, meta_from_rules(recipe)), "liked", True)
            return True

        existing = store.recipe_ids_by_source_id("cookidoo").get(url)
        if existing is not None:  # bez sieci i bez blokady
            store.set_flag(existing, "liked", True)
            return back("jest")
        done, error = _with_cookidoo(add)
        if not done:
            # strona renderowana pod ``…/cookidoo/dodaj``: o poziom głębiej niż wyniki
            return _search_page(request, q, None, error or NO_INGREDIENTS_MESSAGE, root="../../")
        return back("dodano")

    @router.get("/katalog/{recipe_id}")
    def detail(
        request: Request,
        recipe_id: int,
        prog: str = "",
        kat: str = "",
        zrodlo: str = "",
        polubione: str = "",
        odrzucone: str = "",
        kcal: str = "",
        strona: str = "",
    ) -> Response:
        by_name = stat_map()
        # powrót do listy z tymi samymi filtrami i stroną; bez parametrów zwykły „Katalog”
        back = ""
        if any((prog, kat, zrodlo, polubione, odrzucone, kcal, strona)):
            f = filters(prog, kat, zrodlo, polubione, odrzucone, kcal)
            back = query(f) + (f"&strona={_page_no(strona)}" if strona else "")
        row = store.recipe(recipe_id, by_name, DEFAULT_BASICS)
        if row is None:
            raise HTTPException(404)
        items = []
        for text, name in store.recipe_ingredient_names(recipe_id):
            if name is None:
                state = "unknown"
            elif name in DEFAULT_BASICS:
                state = "basic"
            elif name not in by_name:
                state = "missing"
            elif by_name[name].at_home:
                state = "home"
            else:
                state = "known"
            items.append({"text": text, "name": name, "state": state})
        return page(
            request,
            "przepis.html",
            page_title=row.title,
            root="../",
            r=row,
            items=items,
            qs=back,
        )

    @router.post("/katalog/odswiez")
    async def refresh(zrodlo: str = "") -> Response:
        if zrodlo and zrodlo not in settings.sources:
            return RedirectResponse("../katalog?notice=zrodlo", status_code=303)
        key = zrodlo or "*"
        nonlocal running
        with lock:
            if running is not None:
                return RedirectResponse("../katalog?notice=trwa", status_code=303)
            running = key

        def work() -> None:
            try:
                crawler(zrodlo or None)
            except Exception as exc:  # noqa: BLE001 — logujemy tylko typ (komunikat może zawierać adresy z tokenem)
                log.warning("odświeżenie katalogu zakończone błędem: %s", type(exc).__name__)
            finally:
                nonlocal running
                with lock:
                    running = None

        threading.Thread(target=work, name="catalog-refresh", daemon=True).start()
        return RedirectResponse("../katalog?notice=start", status_code=303)

    return router
