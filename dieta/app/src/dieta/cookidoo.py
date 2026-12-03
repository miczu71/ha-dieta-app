"""Synchroniczna fasada nieoficjalnego API Cookidoo (``cookidoo-api``, aiohttp); wywoływana w wątku.

Jedna pętla asyncio i jedna sesja na cały przebieg, odstęp ≥ 1 s między wywołaniami biblioteki.
Logowanie leniwe; token (zmienia się przy każdym odświeżeniu) zapisywany w bazie.

Sekrety: komunikaty wyjątków biblioteki mogą zawierać tokeny i adresy, więc nigdy nie trafiają do naszych
komunikatów ani logów (tylko własny tekst i nazwa typu), a logger biblioteki jest wyciszony.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import asdict, replace
from datetime import date
from typing import Any

import aiohttp
from cookidoo_api import (
    Cookidoo,
    CookidooAuthData,
    CookidooAuthException,
    CookidooConfig,
    CookidooParseException,
    get_localization_options,
)

from dieta.sources.cookidoo import (
    URL_PREFIX,
    CookidooAbort,
    CookidooError,
    CookidooLoginBlocked,
    CookidooQueryAbort,
    OnError,
    SearchHit,
    is_recipe_id,
)
from dieta.store import CookidooAccount, Store

MIN_INTERVAL_S = 1.0
TIMEOUT_S = 30
MAX_FAILURES = 3  # tyle kolejnych nieudanych zapytań przerywa przebieg
MAX_COLLECTION_PAGES = 10
# złe hasło: komunikat biblioteki 0.18.4 albo (sonda C0) przekierowanie poza host logowania
CREDENTIAL_MARKERS = ("invalid credentials", "redirected off the authentication host")

log = logging.getLogger(__name__)

__all__ = ["CookidooAbort", "CookidooClient", "CookidooError", "CookidooLoginBlocked", "default_api"]

OnAuthData = Callable[[CookidooAuthData], None]
Close = Callable[[], Awaitable[None]]
# (e-mail, hasło, callback tokenu) → (klient biblioteki, zamknięcie sesji)
ApiFactory = Callable[[str, str, OnAuthData], Awaitable[tuple[Any, Close]]]


async def default_api(email: str, password: str, on_auth_data: OnAuthData) -> tuple[Any, Close]:
    """Prawdziwy klient biblioteki (sesja z ciasteczkami między domenami — wymóg logowania)."""
    localization = (await get_localization_options(country="pl", language="pl"))[0]
    session = aiohttp.ClientSession(
        cookie_jar=aiohttp.CookieJar(unsafe=True), timeout=aiohttp.ClientTimeout(total=TIMEOUT_S)
    )
    config = CookidooConfig(localization=localization, email=email, password=password)
    return Cookidoo(session, config, on_auth_data_update=on_auth_data), session.close


def _load_token(raw: str | None) -> CookidooAuthData | None:
    try:
        data = json.loads(raw or "")
        return CookidooAuthData(
            str(data["access_token"]), str(data["refresh_token"]), float(data["expires_at"])
        )
    except (ValueError, KeyError, TypeError):
        return None


def _credentials_rejected(exc: Exception) -> bool:
    """Biblioteka rzuca ten sam typ dla złego hasła i każdego statusu != 200; komunikatu nie pokazujemy."""
    text = str(exc)
    return isinstance(exc, CookidooAuthException) and any(m in text for m in CREDENTIAL_MARKERS)


def _chapter_ids(collections: Iterable[Any]) -> list[str]:
    return [str(r.id) for c in collections for chapter in c.chapters for r in chapter.recipes]


class CookidooClient:
    def __init__(
        self,
        store: Store,
        email: str,
        password: str,
        *,
        today: date,
        api_factory: ApiFactory = default_api,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        logging.getLogger("cookidoo_api").setLevel(logging.CRITICAL)  # debug/warning ujawniają dane logowania
        self._store = store
        self._email = email
        self._password = password
        self._today = today
        self._factory = api_factory
        self._sleep = sleep
        self._clock = clock
        self._loop: asyncio.AbstractEventLoop | None = None
        self._api: Any = None
        self._close_session: Close | None = None
        self._ready = False  # klient ma token (zapisany albo z logowania)
        self._from_saved = False  # token z bazy: błąd autoryzacji uzasadnia jedno logowanie
        self._failures = 0
        self._aborted: CookidooAbort | None = None
        self._last_call = float("-inf")

    def __enter__(self) -> CookidooClient:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def close(self) -> None:
        loop = self._loop
        if loop is None:
            return
        try:
            if self._close_session is not None:
                loop.run_until_complete(self._close_session())
            loop.run_until_complete(loop.shutdown_default_executor())
        except Exception as exc:
            log.warning("Cookidoo: błąd zamykania sesji (%s)", type(exc).__name__)
        finally:
            loop.close()
            self._loop = self._api = self._close_session = None
            self._ready = False

    # --- zapytania ----------------------------------------------------------------------------------

    def custom_recipe_ids(self, on_error: OnError | None = None) -> list[str]:
        return self._collection_ids(
            "count_custom_collections", "get_custom_collections", "kolekcje własne", on_error
        )

    def managed_recipe_ids(self, on_error: OnError | None = None) -> list[str]:
        return self._collection_ids(
            "count_managed_collections", "get_managed_collections", "kolekcje Cookidoo", on_error
        )

    def search_ids(self, category_id: str, page: int) -> list[str]:
        async def op(api: Any) -> list[str]:
            found = await api.search_recipes(categories=category_id, languages="pl", page=page)
            return [str(r.id) for r in found.recipes]

        return self._call("wyszukiwanie", op)

    def search(self, query: str, page: int = 0, *, ratings: str | None = None) -> list[SearchHit]:
        extra = {} if ratings is None else {"ratings": ratings}

        async def op(api: Any) -> list[SearchHit]:
            found = await api.search_recipes(query=query, languages="pl", page=page, **extra)
            hits: list[SearchHit] = []
            for r in found.recipes:
                recipe_id = str(r.id)
                if not is_recipe_id(recipe_id):
                    continue
                image = str(r.thumbnail or r.image or "")
                thumbnail = image if image.startswith("https://") else None
                hits.append(SearchHit(recipe_id, str(r.name), thumbnail, URL_PREFIX + recipe_id))
            return hits

        return self._call("wyszukiwanie", op, targeted=ratings is not None)

    def details(self, recipe_id: str) -> dict[str, Any]:
        async def op(api: Any) -> dict[str, Any]:
            return asdict(await api.get_recipe_details(recipe_id))

        return self._call("szczegóły przepisu", op)

    # --- kalendarz „Mój tydzień” i dodatkowe pozycje listy zakupów (zapis tylko z ``cookidoo_push``) ------

    def calendar_week(self, day: date) -> dict[date, set[str]]:
        async def op(api: Any) -> dict[date, set[str]]:
            return {
                date.fromisoformat(d.id): {str(r.id) for r in d.recipes}
                | {str(i) for i in d.customer_recipe_ids}
                for d in await api.get_recipes_in_calendar_week(day)
            }

        return self._call("odczyt kalendarza", op)

    def calendar_add(self, day: date, recipe_ids: list[str]) -> None:
        async def op(api: Any) -> None:
            await api.add_recipes_to_calendar(day, recipe_ids)

        self._call("dodanie do kalendarza", op)

    def calendar_remove(self, day: date, recipe_id: str) -> None:
        async def op(api: Any) -> None:
            await api.remove_recipe_from_calendar(day, recipe_id)

        self._call("usunięcie z kalendarza", op)

    def items(self) -> dict[str, str]:
        """Dodatkowe pozycje listy: id → nazwa."""

        async def op(api: Any) -> dict[str, str]:
            return {str(i.id): str(i.name) for i in await api.get_additional_items()}

        return self._call("odczyt listy zakupów", op)

    def add_items(self, names: list[str]) -> list[str]:
        async def op(api: Any) -> list[str]:
            return [str(i.id) for i in await api.add_additional_items(names)]

        return self._call("dodanie pozycji zakupów", op)

    def remove_items(self, ids: list[str]) -> None:
        async def op(api: Any) -> None:
            await api.remove_additional_items(ids)

        self._call("usunięcie pozycji zakupów", op)

    def _collection_ids(self, count: str, get: str, action: str, on_error: OnError | None) -> list[str]:
        async def count_pages(api: Any) -> int:
            _, pages = await getattr(api, count)()
            return int(pages)

        found: list[str] = []
        pages = self._call(action, count_pages)
        if pages > MAX_COLLECTION_PAGES:
            log.warning("Cookidoo: %s — stron %d, czytamy tylko %d", action, pages, MAX_COLLECTION_PAGES)
        for page in range(min(pages, MAX_COLLECTION_PAGES)):

            async def one_page(api: Any, number: int = page) -> list[str]:
                return _chapter_ids(await getattr(api, get)(number))

            try:
                found.extend(self._call(action, one_page))
            except CookidooAbort:
                raise
            except CookidooError as exc:
                if on_error is None:
                    raise
                on_error(exc)
        return list(dict.fromkeys(found))

    # --- sesja i logowanie --------------------------------------------------------------------------

    def _call[T](self, action: str, op: Callable[[Any], Awaitable[T]], *, targeted: bool = False) -> T:
        if self._aborted is not None:
            raise type(self._aborted)(str(self._aborted))
        try:
            return self._call_once(action, op)
        except CookidooAbort as exc:
            if targeted and isinstance(exc, CookidooQueryAbort):
                # przerwane zapytanie celowane nie kładzie klienta: następne w przebiegu próbuje od nowa
                self._aborted = None
                self._failures = 0
            raise

    def _call_once[T](self, action: str, op: Callable[[Any], Awaitable[T]]) -> T:
        try:
            result = self._attempt(op)
        except CookidooAbort:
            raise
        except Exception as exc:
            kind = type(exc).__name__
            self._failures += 1
            if self._failures >= MAX_FAILURES:
                raise self._abort(
                    CookidooQueryAbort(
                        f"Cookidoo: {MAX_FAILURES} nieudane zapytania z rzędu, przerwano ({kind})"
                    )
                ) from None
            raise CookidooError(f"Cookidoo: {action} — nieudane zapytanie ({kind})") from None
        self._failures = 0
        try:  # poza ``try`` zapytania: udany zapis w Cookidoo nie może wyglądać na błąd
            self._mark_ok()
        except Exception as exc:
            log.warning("Cookidoo: nie udało się zapisać stanu konta (%s)", type(exc).__name__)
        return result

    def _attempt[T](self, op: Callable[[Any], Awaitable[T]]) -> T:
        self._prepare()
        try:
            return self._run(op)
        except CookidooAuthException:
            if not self._from_saved:
                raise
            self._login()
            return self._run(op)

    def _run[T](self, op: Callable[[Any], Awaitable[T]]) -> T:
        assert self._loop is not None
        wait = MIN_INTERVAL_S - (self._clock() - self._last_call)
        if wait > 0:
            self._sleep(wait)
        self._last_call = self._clock()
        return self._loop.run_until_complete(op(self._api))

    def _prepare(self) -> None:
        if self._ready:
            return
        account = self._store.cookidoo_account()
        if account is not None and account.email != self._email:
            account = None
        if account is not None and account.blocked_day == self._today.isoformat():
            raise self._abort(
                CookidooLoginBlocked(
                    "Cookidoo: logowanie nieudane dziś, kolejna próba jutro albo po zmianie opcji"
                )
            )
        if self._api is None:
            if self._loop is None:
                self._loop = asyncio.new_event_loop()
            self._api, self._close_session = self._loop.run_until_complete(
                self._factory(self._email, self._password, self._save_token)
            )
        token = _load_token(account.token_json) if account is not None else None
        if token is None:
            self._login()
        else:
            self._api.apply_auth_data(token)
            self._ready = self._from_saved = True

    def _login(self) -> None:
        self._ready = self._from_saved = False  # błąd sieci: następne zapytanie zaczyna od nowa
        try:
            self._run(lambda api: api.login())
        except (CookidooAuthException, CookidooParseException) as exc:
            if not _credentials_rejected(exc):  # np. 503/429: token zostaje, dnia nie blokujemy
                raise self._abort(
                    CookidooAbort(
                        f"Cookidoo: logowanie chwilowo niemożliwe ({type(exc).__name__}), spróbuj później"
                    )
                ) from None
            reason = (
                f"Cookidoo: logowanie nieudane ({type(exc).__name__}), "
                "kolejna próba jutro albo po zmianie opcji"
            )
            self._store.save_cookidoo_account(
                CookidooAccount(self._email, None, "auth_error", reason, self._today.isoformat())
            )
            log.warning("%s", reason)
            raise self._abort(CookidooLoginBlocked(reason)) from None
        self._ready = True

    def _abort(self, error: CookidooAbort) -> CookidooAbort:
        self._aborted = error
        return error

    def _save_token(self, auth: CookidooAuthData) -> None:
        """Callback biblioteki; wyjątek zostałby przez nią zalogowany z tracebackiem, więc łapiemy tutaj."""
        try:
            token = json.dumps(
                {
                    "access_token": auth.access_token,
                    "refresh_token": auth.refresh_token,
                    "expires_at": auth.expires_at,
                }
            )
            self._store.save_cookidoo_account(CookidooAccount(self._email, token, "ok", None, None))
        except Exception as exc:
            log.error("Cookidoo: nie udało się zapisać tokenu (%s)", type(exc).__name__)

    def _mark_ok(self) -> None:
        account = self._store.cookidoo_account()
        if account is None or account.email != self._email:
            self._store.save_cookidoo_account(CookidooAccount(self._email, None, "ok", None, None))
        elif (account.status, account.last_error, account.blocked_day) != ("ok", None, None):
            self._store.save_cookidoo_account(
                replace(account, status="ok", last_error=None, blocked_day=None)
            )
