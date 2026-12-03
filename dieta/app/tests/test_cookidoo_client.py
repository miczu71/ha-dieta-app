"""Fasada ``dieta.cookidoo``: token, blokada logowania, przerywanie przebiegu, brak sekretów (bez sieci)."""

import asyncio
import json
import logging
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest
from cookidoo_api import (
    CookidooAuthData,
    CookidooAuthException,
    CookidooParseException,
    CookidooRequestException,
)

from dieta.cookidoo import (
    CookidooAbort,
    CookidooClient,
    CookidooError,
    CookidooLoginBlocked,
    CookidooQueryAbort,
    default_api,
)
from dieta.fetcher import FetchError
from dieta.sources.base import SourceAbort
from dieta.sources.cookidoo import SearchHit
from dieta.store import CookidooAccount, Store

TODAY = date(2026, 12, 2)
EMAIL = "osoba@example.org"
PASSWORD = "SENTINEL-HASLO"
SENTINEL = "SENTINEL"


@dataclass
class FakeDetails:
    id: str
    name: str


@dataclass
class Item:
    id: str


@dataclass
class Chapter:
    recipes: list[Item]


@dataclass
class Collection:
    chapters: list[Chapter]


@dataclass
class SearchResult:
    recipes: list[Item]


@dataclass
class Hit:
    id: str
    name: str
    thumbnail: str | None = None
    image: str | None = None
    url: str = ""


@dataclass
class Day:
    id: str
    recipes: list[Item]
    customer_recipe_ids: list[str]


@dataclass
class Named:
    id: str
    name: str


class Fake:
    """Fabryka i API w jednym; ``login_errors``/``query_errors`` są zużywane po kolei (None = sukces)."""

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.created = 0
        self.closed = 0
        self.logins = 0
        self.applied: list[CookidooAuthData] = []
        self.login_errors: list[Exception | None] = []
        self.query_errors: list[Exception | None] = []
        self.rotate_on_query = False
        self.pages = 1
        self.search_args: list[dict[str, Any]] = []
        self.hits: list[Any] | None = None
        self.loops: set[int] = set()
        self.on_update: Any = None
        self.calendar_days: list[Day] = []
        self.additional: list[Item] = []
        self.writes: list[tuple[Any, ...]] = []

    async def factory(self, email: str, password: str, on_update: Any) -> tuple[Any, Any]:
        self.created += 1
        self.on_update = on_update
        return self, self.aclose

    async def aclose(self) -> None:
        self.closed += 1

    def _token(self, tag: str) -> CookidooAuthData:
        return CookidooAuthData(f"{SENTINEL}-AT-{tag}", f"{SENTINEL}-RT-{tag}", 2_000_000_000.0)

    async def login(self) -> None:
        self.calls.append("login")
        error = self.login_errors.pop(0) if self.login_errors else None
        if error is not None:
            raise error
        self.logins += 1
        self.on_update(self._token(f"login{self.logins}"))

    def apply_auth_data(self, data: CookidooAuthData) -> None:
        self.applied.append(data)

    def _query(self, name: str) -> None:
        self.calls.append(name)
        self.loops.add(id(asyncio.get_running_loop()))
        error = self.query_errors.pop(0) if self.query_errors else None
        if error is not None:
            raise error
        if self.rotate_on_query:
            self.on_update(self._token("rotated"))

    async def get_recipe_details(self, rid: str) -> FakeDetails:
        self._query(f"details:{rid}")
        return FakeDetails(rid, "Zupa A")

    async def search_recipes(self, **kwargs: Any) -> SearchResult:
        self.search_args.append(kwargs)
        self._query("search")
        if self.hits is not None:
            return SearchResult(self.hits)
        return SearchResult([Item("r1"), Item("r2")])

    async def count_custom_collections(self) -> tuple[int, int]:
        self._query("count_custom")
        return 3, self.pages

    async def get_custom_collections(self, page: int) -> list[Collection]:
        self._query(f"custom:{page}")
        return [Collection([Chapter([Item(f"r{page}"), Item("r999")])])]

    async def count_managed_collections(self) -> tuple[int, int]:
        self._query("count_managed")
        return 1, self.pages

    async def get_managed_collections(self, page: int) -> list[Collection]:
        self._query(f"managed:{page}")
        return [Collection([Chapter([Item(f"r{100 + page}")]), Chapter([Item("r200")])])]

    async def get_recipes_in_calendar_week(self, day: date) -> list[Day]:
        self._query(f"week:{day.isoformat()}")
        return self.calendar_days

    async def add_recipes_to_calendar(self, day: date, recipe_ids: list[str]) -> None:
        self._query("calendar_add")
        self.writes.append(("add", day, recipe_ids))

    async def remove_recipe_from_calendar(self, day: date, recipe_id: str) -> None:
        self._query("calendar_remove")
        self.writes.append(("remove", day, recipe_id))

    async def get_additional_items(self) -> list[Item]:
        self._query("items")
        return self.additional

    async def add_additional_items(self, names: list[str]) -> list[Item]:
        self._query("add_items")
        self.writes.append(("add_items", names))
        return [Item(f"i{n}") for n in range(len(names))]

    async def remove_additional_items(self, ids: list[str]) -> None:
        self._query("remove_items")
        self.writes.append(("remove_items", ids))


class Time:
    def __init__(self) -> None:
        self.now = 100.0
        self.slept: list[float] = []

    def clock(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds


@pytest.fixture
def store(tmp_path: Path) -> Store:
    return Store(tmp_path / "d.db")


def _client(store: Store, fake: Fake, *, email: str = EMAIL, today: date = TODAY) -> CookidooClient:
    t = Time()
    return CookidooClient(
        store, email, PASSWORD, today=today, api_factory=fake.factory, sleep=t.sleep, clock=t.clock
    )


def _account(store: Store) -> CookidooAccount:
    account = store.cookidoo_account()
    assert account is not None
    return account


def test_login_is_lazy_and_saves_token(store: Store) -> None:
    fake = Fake()
    with _client(store, fake) as client:
        assert fake.created == 0 and fake.calls == []
        assert client.details("r1") == {"id": "r1", "name": "Zupa A"}
        client.details("r2")
    assert fake.calls == ["login", "details:r1", "details:r2"]
    assert (fake.created, fake.closed, len(fake.loops)) == (1, 1, 1)
    account = _account(store)
    assert (account.email, account.status, account.blocked_day) == (EMAIL, "ok", None)
    assert json.loads(account.token_json or "")["refresh_token"] == f"{SENTINEL}-RT-login1"


def test_saved_token_is_used_without_login(store: Store) -> None:
    with _client(store, Fake()) as client:
        client.details("r1")
    fake = Fake()
    with _client(store, fake) as client:
        client.details("r2")
    assert fake.calls == ["details:r2"]
    assert [a.refresh_token for a in fake.applied] == [f"{SENTINEL}-RT-login1"]


def test_rotated_token_is_saved(store: Store) -> None:
    fake = Fake()
    fake.rotate_on_query = True
    with _client(store, fake) as client:
        client.details("r1")
    assert f"{SENTINEL}-RT-rotated" in (_account(store).token_json or "")


def test_token_of_other_email_is_ignored(store: Store) -> None:
    with _client(store, Fake()) as client:
        client.details("r1")
    fake = Fake()
    with _client(store, fake, email="inna@example.org") as client:
        client.details("r2")
    assert fake.calls == ["login", "details:r2"] and fake.applied == []
    assert _account(store).email == "inna@example.org"


@pytest.mark.parametrize(
    "error",
    [
        CookidooAuthException(f"Login failed: invalid credentials {SENTINEL}"),
        CookidooAuthException(f"Login flow redirected off the authentication host: {SENTINEL}"),
    ],
)
def test_failed_login_blocks_the_day(store: Store, error: Exception) -> None:
    fake = Fake()
    fake.login_errors = [error]
    with _client(store, fake) as client:
        with pytest.raises(CookidooLoginBlocked):
            client.details("r1")
        with pytest.raises(CookidooLoginBlocked):
            client.details("r2")
    assert fake.calls == ["login"]
    account = _account(store)
    assert (account.status, account.blocked_day, account.token_json) == (
        "auth_error",
        TODAY.isoformat(),
        None,
    )

    again = Fake()
    with _client(store, again) as client, pytest.raises(CookidooLoginBlocked):
        client.search_ids("x", 0)
    assert (again.created, again.calls) == (0, [])


def test_next_day_retries_and_success_clears_error(store: Store) -> None:
    store.save_cookidoo_account(CookidooAccount(EMAIL, None, "auth_error", "błąd", TODAY.isoformat()))
    fake = Fake()
    with _client(store, fake, today=TODAY + timedelta(days=1)) as client:
        client.details("r1")
    assert fake.calls == ["login", "details:r1"]
    account = _account(store)
    assert (account.status, account.last_error, account.blocked_day) == ("ok", None, None)


def test_block_of_other_email_does_not_apply(store: Store) -> None:
    store.save_cookidoo_account(CookidooAccount(EMAIL, None, "auth_error", "błąd", TODAY.isoformat()))
    fake = Fake()
    with _client(store, fake, email="inna@example.org") as client:
        client.details("r1")
    assert fake.calls == ["login", "details:r1"]


def test_clear_block_allows_retry(store: Store) -> None:
    store.save_cookidoo_account(CookidooAccount(EMAIL, None, "auth_error", "błąd", TODAY.isoformat()))
    store.clear_cookidoo_block()
    account = _account(store)
    assert (account.status, account.blocked_day) == ("auth_error", None)
    fake = Fake()
    with _client(store, fake) as client:
        client.details("r1")
    assert fake.calls == ["login", "details:r1"]


def test_network_error_on_login_does_not_block(store: Store) -> None:
    fake = Fake()
    fake.login_errors = [CookidooRequestException("timeout")]
    with _client(store, fake) as client:
        with pytest.raises(CookidooError) as caught:
            client.details("r1")
        assert not isinstance(caught.value, CookidooAbort)
        client.details("r1")
    assert fake.calls == ["login", "login", "details:r1"]
    assert _account(store).blocked_day is None


def test_auth_error_with_saved_token_logs_in_once_and_repeats(store: Store) -> None:
    with _client(store, Fake()) as client:
        client.details("r1")
    fake = Fake()
    fake.query_errors = [CookidooAuthException("expired")]
    with _client(store, fake) as client:
        assert client.details("r2")["id"] == "r2"
        fake.query_errors = [CookidooAuthException("expired")]
        with pytest.raises(CookidooError):
            client.details("r3")
    assert fake.calls == ["details:r2", "login", "details:r2", "details:r3"]


def test_network_error_on_relogin_tries_again_next_query(store: Store) -> None:
    with _client(store, Fake()) as client:
        client.details("r1")
    fake = Fake()
    fake.query_errors = [CookidooAuthException("expired"), CookidooAuthException("expired")]
    fake.login_errors = [CookidooRequestException("timeout")]
    with _client(store, fake) as client:
        with pytest.raises(CookidooError):
            client.details("r2")
        client.details("r3")
    assert fake.calls == ["details:r2", "login", "details:r3", "login", "details:r3"]


def test_three_failures_in_a_row_abort(store: Store) -> None:
    fake = Fake()
    boom = CookidooRequestException("x")
    fake.query_errors = [boom, boom, None, boom, boom, boom]
    with _client(store, fake) as client:
        for rid in ("r1", "r2"):
            with pytest.raises(CookidooError) as caught:
                client.details(rid)
            assert not isinstance(caught.value, CookidooAbort)
        client.details("r3")  # sukces zeruje licznik
        for rid in ("r4", "r5"):
            with pytest.raises(CookidooError) as caught:
                client.details(rid)
            assert not isinstance(caught.value, CookidooAbort)
        with pytest.raises(CookidooAbort) as aborted:
            client.details("r6")
        assert not isinstance(aborted.value, CookidooLoginBlocked)
        before = len(fake.calls)
        with pytest.raises(CookidooAbort):
            client.details("r7")
    assert len(fake.calls) == before


def test_error_types() -> None:
    assert issubclass(CookidooError, FetchError)
    assert issubclass(CookidooAbort, CookidooError) and issubclass(CookidooAbort, SourceAbort)
    assert CookidooError("x").permanent is False


def test_calls_are_spaced_by_one_second(store: Store) -> None:
    fake, t = Fake(), Time()
    with CookidooClient(
        store, EMAIL, PASSWORD, today=TODAY, api_factory=fake.factory, sleep=t.sleep, clock=t.clock
    ) as client:
        client.details("r1")  # login + details
        t.now += 0.25
        client.details("r2")
        t.now += 5
        client.details("r3")
    assert t.slept == [1.0, 0.75]


def test_collections_and_search(store: Store) -> None:
    fake = Fake()
    fake.pages = 12
    with _client(store, fake) as client:
        custom = client.custom_recipe_ids()
        managed = client.managed_recipe_ids()
        assert client.search_ids("VrkNavCategory-RPF-019", 2) == ["r1", "r2"]
    assert custom == ["r0", "r999", *[f"r{i}" for i in range(1, 10)]]
    assert managed == ["r100", "r200", *[f"r{i}" for i in range(101, 110)]]
    assert sum(c.startswith("custom:") for c in fake.calls) == 10
    assert sum(c.startswith("managed:") for c in fake.calls) == 10
    assert fake.search_args == [{"categories": "VrkNavCategory-RPF-019", "languages": "pl", "page": 2}]


def test_search_by_phrase_returns_hits_with_own_url(store: Store) -> None:
    fake = Fake()
    fake.hits = [
        Hit("r1", "Zupa A", "https://example.org/t.jpg", "https://example.org/i.jpg", "javascript:x"),
        Hit("r2", "Zupa B", None, "https://example.org/i2.jpg"),
        Hit("r3", "Zupa C", "http://example.org/t.jpg"),
        Hit("01ABC", "Przepis własny"),
        Hit("", "Bez id"),
    ]
    with _client(store, fake) as client:
        found = client.search("zupa")
        client.search("zupa", 2, ratings="4,5")
    base = "https://cookidoo.pl/recipes/recipe/pl/"
    assert found == [
        SearchHit("r1", "Zupa A", "https://example.org/t.jpg", base + "r1"),
        SearchHit("r2", "Zupa B", "https://example.org/i2.jpg", base + "r2"),
        SearchHit("r3", "Zupa C", None, base + "r3"),
    ]
    assert fake.search_args == [
        {"query": "zupa", "languages": "pl", "page": 0},
        {"query": "zupa", "languages": "pl", "page": 2, "ratings": "4,5"},
    ]


def test_search_error_has_safe_message(store: Store) -> None:
    fake = Fake()
    fake.query_errors = [CookidooRequestException(SENTINEL)]
    with _client(store, fake) as client, pytest.raises(CookidooError) as caught:
        client.search("zupa")
    assert SENTINEL not in str(caught.value)


def test_failed_collection_page_is_reported_and_rest_kept(store: Store) -> None:
    fake = Fake()
    fake.pages = 3
    fake.query_errors = [None, None, CookidooParseException("x")]  # count, strona 0, strona 1
    errors: list[CookidooError] = []
    with _client(store, fake) as client:
        assert client.custom_recipe_ids(errors.append) == ["r0", "r999", "r2"]
        assert len(errors) == 1
        fake.query_errors = [None, CookidooParseException("x")]
        with pytest.raises(CookidooError):
            client.managed_recipe_ids()  # bez odbiorcy błąd leci dalej


def test_abort_on_collection_page_is_not_swallowed(store: Store) -> None:
    fake = Fake()
    fake.pages = 5
    boom = CookidooRequestException("x")
    fake.query_errors = [None, boom, boom, boom]
    errors: list[CookidooError] = []
    with _client(store, fake) as client, pytest.raises(CookidooAbort):
        client.custom_recipe_ids(errors.append)
    assert len(errors) == 2


def test_no_secrets_in_repr_errors_meta_or_logs(store: Store, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    fake = Fake()
    leak = f"{SENTINEL} token=abc https://example.org/?code={SENTINEL}"
    fake.query_errors = [None, CookidooRequestException(leak), CookidooParseException(leak), ValueError(leak)]
    messages: list[str] = []
    with _client(store, fake) as client:
        client.details("r1")
        for rid in ("r2", "r3", "r4"):
            with pytest.raises(CookidooError) as caught:
                client.details(rid)
            assert caught.value.__cause__ is None and caught.value.__suppress_context__
            messages.append(str(caught.value))
        messages.append(repr(client))
        messages.append(repr(_account(store)))
    bad = Fake()
    bad.login_errors = [CookidooAuthException(leak)]
    with _client(store, bad, email="inna@example.org") as client:
        with pytest.raises(CookidooAbort) as aborted:
            client.details("r1")
        messages.append(str(aborted.value))
    messages.append(_account(store).last_error or "")
    messages.extend(store.get_meta(k) or "" for k in store.meta_keys(""))
    messages.append(caplog.text)
    assert "CookidooRequestException" in messages[0]
    assert not any(SENTINEL in m for m in messages)


def test_token_save_failure_logs_only_type(
    store: Store, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    caplog.set_level(logging.DEBUG)
    fake = Fake()
    with _client(store, fake) as client:
        client.details("r1")

        def broken(account: CookidooAccount) -> None:
            raise OSError(f"{SENTINEL} dysk")

        monkeypatch.setattr(store, "save_cookidoo_account", broken)
        fake.rotate_on_query = True
        client.details("r2")  # błąd zapisu tokenu nie psuje zapytania
    assert "OSError" in caplog.text and SENTINEL not in caplog.text


def test_library_logger_is_silenced(store: Store) -> None:
    logging.getLogger("cookidoo_api").setLevel(logging.NOTSET)
    _client(store, Fake()).close()
    assert logging.getLogger("cookidoo_api.cookidoo").getEffectiveLevel() == logging.CRITICAL


def test_default_api_builds_polish_client_without_network() -> None:
    async def build() -> str:
        api, close = await default_api(EMAIL, PASSWORD, lambda data: None)
        try:
            return str(api.localization.language)
        finally:
            await close()

    assert asyncio.run(build()) == "pl"


def test_calendar_week_maps_days_to_recipe_ids(store: Store) -> None:
    fake = Fake()
    fake.calendar_days = [Day("2026-12-03", [Item("r1")], ["c1"]), Day("2026-12-04", [], [])]
    with _client(store, fake) as client:
        found = client.calendar_week(date(2026, 12, 3))
    assert found == {date(2026, 12, 3): {"r1", "c1"}, date(2026, 12, 4): set()}
    assert fake.calls == ["login", "week:2026-12-03"]


def test_calendar_week_with_unreadable_day_id_is_an_error(store: Store) -> None:
    fake = Fake()
    fake.calendar_days = [Day("czwartek", [Item("r1")], [])]
    with _client(store, fake) as client, pytest.raises(CookidooError, match="ValueError"):
        client.calendar_week(date(2026, 12, 3))


def test_calendar_and_item_writes(store: Store) -> None:
    fake = Fake()
    fake.additional = [Named("a", "Mleko"), Named("b", "Chleb")]
    with _client(store, fake) as client:
        client.calendar_add(date(2026, 12, 3), ["r1", "r2"])
        client.calendar_remove(date(2026, 12, 3), "r1")
        assert client.items() == {"a": "Mleko", "b": "Chleb"}
        assert client.add_items(["Ryż", "Sól"]) == ["i0", "i1"]
        client.remove_items(["a"])
    assert fake.writes == [
        ("add", date(2026, 12, 3), ["r1", "r2"]),
        ("remove", date(2026, 12, 3), "r1"),
        ("add_items", ["Ryż", "Sól"]),
        ("remove_items", ["a"]),
    ]


def test_write_error_is_safe(store: Store) -> None:
    fake = Fake()
    fake.query_errors = [CookidooRequestException(f"{SENTINEL}-url")]
    with _client(store, fake) as client, pytest.raises(CookidooError) as caught:
        client.add_items(["Ryż"])
    assert SENTINEL not in str(caught.value)


@pytest.mark.parametrize(
    "error",
    [
        CookidooAuthException("Login flow failed: could not reach login page (status 503)."),
        CookidooAuthException("Token exchange failed (status 429)."),
        CookidooParseException("requestId missing"),
    ],
)
def test_unavailable_login_keeps_token_and_does_not_block(store: Store, error: Exception) -> None:
    token = json.dumps({"access_token": "a", "refresh_token": "r", "expires_at": 1.0})
    store.save_cookidoo_account(CookidooAccount(EMAIL, token, "ok", None, None))
    fake = Fake()
    fake.query_errors = [CookidooAuthException("Token refresh failed (status 503).")]
    fake.login_errors = [error]
    with _client(store, fake) as client, pytest.raises(CookidooAbort, match="chwilowo"):
        client.details("r1")
    account = _account(store)
    assert (account.status, account.token_json, account.blocked_day) == ("ok", token, None)


def test_account_state_write_failure_does_not_fail_a_successful_write(
    store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = Fake()
    with _client(store, fake) as client:
        client.details("r1")

        def locked(*args: object) -> None:
            raise RuntimeError("database is locked")

        monkeypatch.setattr(client, "_mark_ok", locked)
        client.calendar_add(date(2026, 12, 3), ["r1"])
    assert fake.writes == [("add", date(2026, 12, 3), ["r1"])]


@pytest.mark.parametrize(("keep", "left"), [(EMAIL, True), ("inna@example.org", False), (None, False)])
def test_forgotten_account_drops_its_token(store: Store, keep: str | None, left: bool) -> None:
    store.save_cookidoo_account(CookidooAccount(EMAIL, "{}", "ok", None, None))
    store.forget_cookidoo_account(keep_email=keep)
    assert (store.cookidoo_account() is not None) is left


def test_aborted_targeted_search_does_not_stick(store: Store) -> None:
    # seria nieudanych zapytań celowanych nie blokuje kolejnych zapytań przebiegu
    fake = Fake()
    fake.query_errors = [RuntimeError("503")] * 3
    with _client(store, fake) as client:
        for _ in range(2):
            with pytest.raises(CookidooError):
                client.search("ryż", 0, ratings="4,5")
        with pytest.raises(CookidooQueryAbort):
            client.search("ryż", 0, ratings="4,5")
        assert client.details("r1") == {"id": "r1", "name": "Zupa A"}


def test_aborted_targeted_login_stays_sticky(store: Store) -> None:
    # 503 przy logowaniu: w tym przebiegu bez drugiej próby logowania
    fake = Fake()
    fake.login_errors = [CookidooParseException("503 Service Unavailable")]
    with _client(store, fake) as client:
        with pytest.raises(CookidooAbort):
            client.search("ryż", 0, ratings="4,5")
        with pytest.raises(CookidooAbort):
            client.details("r1")
    assert fake.calls == ["login"]


def test_aborted_plain_search_stays_sticky(store: Store) -> None:
    # bez ratings (listowanie) abort nadal przerywa przebieg, jak dotąd
    fake = Fake()
    fake.login_errors = [CookidooParseException("503 Service Unavailable")]
    with _client(store, fake) as client:
        with pytest.raises(CookidooAbort):
            client.search("ryż", 0)
        with pytest.raises(CookidooAbort):
            client.details("r1")
    assert fake.calls == ["login"]
