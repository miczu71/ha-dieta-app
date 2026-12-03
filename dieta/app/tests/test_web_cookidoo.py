"""Katalog → „Szukaj w Cookidoo”: wyniki, dodawanie przepisu, wspólna blokada z importem (fałszywy klient)."""

import html
import re
import threading
from datetime import date, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlsplit

import pytest
from fastapi.testclient import TestClient
from test_cookidoo_push import FakeCloud, _plan, _recipe

from dieta import pipeline
from dieta.cookidoo import CookidooAbort, CookidooError, CookidooLoginBlocked
from dieta.match import DEFAULT_BASICS
from dieta.plan_service import build_pool
from dieta.settings import Settings
from dieta.sources.base import Recipe
from dieta.sources.cookidoo import URL_PREFIX, SearchHit
from dieta.store import RecipeMeta, Store
from dieta.web.app import create_app

BUSY = "Trwa import albo wysyłka do Cookidoo, spróbuj za chwilę"
ADD = "/katalog/cookidoo/dodaj"


def _details(rid: str) -> dict[str, Any]:
    return {
        "id": rid,
        "name": "Zupa A",
        "image": None,
        "serving_size": 4,
        "total_time": 1800,
        "categories": [{"name": "Zupy"}],
        "ingredients": [{"name": "marchewki", "description": "600 g"}],
        "nutrition_groups": [],
    }


class FakeClient:
    def __init__(self) -> None:
        self.created = 0
        self.closed = 0
        self.queries: list[str] = []
        self.fetched: list[str] = []
        self.hits = [
            SearchHit("r1", "Zupa A", "https://example.org/a.jpg", URL_PREFIX + "r1"),
            SearchHit("r2", "Zupa B", None, URL_PREFIX + "r2"),
        ]
        self.error: Exception | None = None
        self.data: dict[str, Any] | None = None

    def __call__(self) -> "FakeClient":
        self.created += 1
        return self

    def __enter__(self) -> "FakeClient":
        return self

    def __exit__(self, *exc: object) -> None:
        self.closed += 1

    def search(self, query: str, page: int = 0, *, ratings: str | None = None) -> list[SearchHit]:
        self.queries.append(query)
        if self.error is not None:
            raise self.error
        return self.hits

    def details(self, recipe_id: str) -> dict[str, Any]:
        self.fetched.append(recipe_id)
        if self.error is not None:
            raise self.error
        return self.data if self.data is not None else _details(recipe_id)


class App:
    def __init__(self, tmp_path: Path, **over: Any) -> None:
        options: dict[str, Any] = {
            "cookidoo_email": "osoba@example.org",
            "cookidoo_password": "haslo",
            **over,
        }
        self.settings = Settings(data_dir=tmp_path, log_level="info", dev=True, **options)
        self.store = Store(self.settings.db_path)
        self.fake = FakeClient()
        self.lock = threading.Lock()
        app = create_app(
            self.settings,
            sync_runner=lambda: 0,
            crawl_runner=lambda src: {},
            cookidoo_client=self.fake,  # type: ignore[arg-type]
            import_lock=self.lock,
        )
        self.web = TestClient(app, follow_redirects=False)

    def search(self, q: str = "zupa") -> str:
        response = self.web.get("/katalog/cookidoo", params={"q": q})
        assert response.status_code == 200
        return html.unescape(response.text)

    def add(self, rid: str = "r1", q: str = "zupa") -> Any:
        return self.web.post(ADD, data={"recipe_id": rid, "q": q})

    def recipes(self) -> list[Any]:
        return self.store.recipes({}, DEFAULT_BASICS, show_dismissed=True)


@pytest.fixture
def app(tmp_path: Path) -> App:
    return App(tmp_path)


def test_catalog_shows_search_form_without_creating_client(app: App) -> None:
    page = app.web.get("/katalog").text
    assert 'action="katalog/cookidoo"' in page and "Szukaj w Cookidoo" in page
    assert app.fake.created == 0


@pytest.mark.parametrize("q", [None, "", "   "])
def test_empty_query_does_not_touch_network(app: App, q: str | None) -> None:
    response = app.web.get("/katalog/cookidoo", params={} if q is None else {"q": q})
    assert response.status_code == 200
    assert "Brak wyników" not in response.text
    assert app.fake.created == 0


def test_search_lists_hits(app: App) -> None:
    page = app.search("  zupa  ")
    assert app.fake.queries == ["zupa"]
    assert (app.fake.created, app.fake.closed) == (1, 1)
    assert "Zupa A" in page and "Zupa B" in page
    assert 'src="https://example.org/a.jpg"' in page
    assert f'href="{URL_PREFIX}r1"' in page and 'rel="noopener noreferrer"' in page
    assert 'action="../katalog/cookidoo/dodaj"' in page and 'value="r2"' in page
    assert "już w katalogu" not in page
    assert app.lock.acquire(blocking=False)


def test_query_is_truncated(app: App) -> None:
    app.search("a" * 300)
    assert app.fake.queries == ["a" * 100]


def test_empty_result_has_message(app: App) -> None:
    app.fake.hits = []
    assert "Brak wyników" in app.search()


def test_add_saves_liked_recipe_outside_daily_limit(app: App) -> None:
    used = f"{date.today().isoformat()}:7"
    app.store.set_meta("crawl_used:cookidoo", used)
    response = app.add(q="zupa & krem")
    assert response.status_code == 303
    location = response.headers["location"]
    assert not location.startswith("/") and "://" not in location
    assert urljoin("http://h/prefix" + ADD, location) == (
        "http://h/prefix/katalog/cookidoo?q=zupa+%26+krem&notice=dodano"
    )
    (row,) = app.recipes()
    assert (row.title, row.source, row.liked) == ("Zupa A", "cookidoo", True)
    assert app.store.recipe_source_ids("cookidoo") == {URL_PREFIX + "r1"}
    assert app.store.get_meta("crawl_used:cookidoo") == used
    assert app.fake.fetched == ["r1"] and app.fake.closed == 1
    page = html.unescape(app.web.get("/katalog/cookidoo?q=zupa&notice=dodano").text)
    assert "Dodano przepis" in page
    assert "już w katalogu" in page and f'href="../katalog/{row.id}"' in page
    assert 'value="r1"' not in page


def test_add_existing_recipe_sets_heart_and_restores_dismissed(app: App) -> None:
    app.add()
    (row,) = app.recipes()
    app.store.set_flag(row.id, "liked", False)
    app.store.set_flag(row.id, "dismissed", True)
    created = app.fake.created
    response = app.add()
    assert response.status_code == 303 and response.headers["location"].endswith("notice=jest")
    assert app.fake.created == created and app.fake.fetched == ["r1"]
    assert app.store.recipe_flags(row.id) == (True, False)
    assert "już w katalogu" in app.web.get("/katalog/cookidoo?notice=jest").text


def test_add_new_recipe_clears_dismissed_flag(app: App, monkeypatch: pytest.MonkeyPatch) -> None:
    """Przepis pojawił się i został odrzucony między sprawdzeniem a zapisem."""
    original = app.fake.details

    def details(recipe_id: str) -> dict[str, Any]:
        url = URL_PREFIX + recipe_id
        recipe = Recipe("cookidoo", url, "Zupa A", url, None, 1, 1, 1, 1, 1, 1, (), None, ())
        recipe_id_db = app.store.upsert_recipe(recipe, RecipeMeta("lunch", 1, False, "rule"))
        app.store.set_flag(recipe_id_db, "dismissed")
        return original(recipe_id)

    monkeypatch.setattr(app.fake, "details", details)
    app.add()
    (row,) = app.recipes()
    assert (row.liked, row.dismissed) == (True, False)


def test_add_maps_ingredients(app: App) -> None:
    app.fake.data = {**_details("r1"), "ingredients": [{"name": "masło", "description": "20 g"}]}
    app.add()
    (row,) = app.recipes()
    names = [name for _, name in app.store.recipe_ingredient_names(row.id)]
    assert names and None not in names


def test_added_recipe_enters_planner_pool(app: App) -> None:
    app.fake.data = {
        **_details("r1"),
        "nutrition_groups": [
            {
                "recipe_nutritions": [
                    {
                        "quantity": 1,
                        "unit_notation": "porcję",
                        "nutritions": [
                            {"type": kind, "number": number}
                            for kind, number in (("kcal", 320), ("protein", 11), ("fat", 9), ("carb2", 40))
                        ],
                    }
                ]
            }
        ],
    }
    app.add()
    (row,) = app.recipes()
    assert [c.id for c in build_pool(app.store, app.settings).items] == [row.id]
    app.store.set_flag(row.id, "dismissed")
    assert build_pool(app.store, app.settings).items == []
    app.add()
    assert [c.id for c in build_pool(app.store, app.settings).items] == [row.id]


def test_client_error_is_logged(app: App, caplog: pytest.LogCaptureFixture) -> None:
    app.fake.error = CookidooError("Cookidoo: wyszukiwanie — nieudane zapytanie (X)")
    app.search()
    assert [r.levelname for r in caplog.records if "nieudane zapytanie (X)" in r.getMessage()] == ["WARNING"]


@pytest.mark.parametrize("rid", ["", "abc", "r1/../x", "r", "r1 "])
def test_add_rejects_bad_id_without_network(app: App, rid: str) -> None:
    assert app.add(rid).status_code == 404
    assert app.fake.created == 0 and app.recipes() == []


def test_add_recipe_without_ingredients_shows_banner(app: App) -> None:
    app.fake.data = {**_details("r1"), "ingredients": []}
    response = app.add()
    assert response.status_code == 200
    assert "nie ma listy składników" in response.text and 'role="alert"' in response.text
    assert app.recipes() == []
    assert app.lock.acquire(blocking=False)


def test_busy_lock_blocks_search_and_add(app: App) -> None:
    with app.lock:
        assert BUSY in app.search()
        response = app.add()
        assert response.status_code == 200 and BUSY in response.text
    assert app.fake.created == 0 and app.recipes() == []


@pytest.mark.parametrize(
    "error",
    [
        CookidooError("Cookidoo: wyszukiwanie — nieudane zapytanie (X)"),
        CookidooLoginBlocked("Cookidoo: logowanie nieudane dziś"),
        CookidooAbort("Cookidoo: przerwano"),
    ],
)
@pytest.mark.parametrize("action", ["search", "add"])
def test_client_errors_become_banner(app: App, error: Exception, action: str) -> None:
    app.fake.error = error
    response = app.web.get("/katalog/cookidoo?q=zupa") if action == "search" else app.add()
    assert response.status_code == 200
    page = html.unescape(response.text)
    assert str(error) in page and 'role="alert"' in page
    assert "Brak wyników" not in page and "Dodano przepis" not in page
    assert app.recipes() == [] and app.fake.closed == 1
    assert app.lock.acquire(blocking=False)


@pytest.mark.parametrize("action", ["search", "add"])
def test_unexpected_error_shows_only_type(app: App, action: str, caplog: pytest.LogCaptureFixture) -> None:
    app.fake.error = RuntimeError("SENTINEL")
    response = app.web.get("/katalog/cookidoo?q=zupa") if action == "search" else app.add()
    assert response.status_code == 200
    assert "RuntimeError" in response.text and "SENTINEL" not in response.text
    assert "RuntimeError" in caplog.text and "SENTINEL" not in caplog.text
    assert app.lock.acquire(blocking=False)


@pytest.mark.parametrize("over", [{"cookidoo_email": "", "cookidoo_password": ""}, {"sources": ("respo",)}])
def test_hidden_without_account_or_source(tmp_path: Path, over: dict[str, Any]) -> None:
    app = App(tmp_path, **over)
    assert "Szukaj w Cookidoo" not in app.web.get("/katalog").text
    assert app.web.get("/katalog/cookidoo?q=zupa").status_code == 404
    assert app.add().status_code == 404
    assert app.fake.created == 0


def test_crawl_runner_waits_on_shared_lock(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    settings = Settings(data_dir=tmp_path, log_level="info", dev=True)
    ran = threading.Event()

    def fake_run(*args: Any, **kwargs: Any) -> dict[str, Any]:
        ran.set()
        return {}

    monkeypatch.setattr(pipeline, "run_catalog", fake_run)
    monkeypatch.setattr(pipeline, "make_fetch", lambda: lambda url: "")
    lock = threading.Lock()
    runner = pipeline.default_crawl_runner(settings, Store(settings.db_path), lock)
    with lock:
        thread = threading.Thread(target=runner, args=(None,))
        thread.start()
        assert not ran.wait(0.1)
    thread.join(5)
    assert ran.is_set()


def test_app_shares_lock_with_default_crawl_runner(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from dieta.web import app as webapp

    seen: list[threading.Lock] = []

    def fake_runner(settings: Settings, store: Store, lock: threading.Lock) -> pipeline.CrawlRunner:
        seen.append(lock)
        return lambda source: {}

    monkeypatch.setattr(webapp, "default_crawl_runner", fake_runner)
    lock = threading.Lock()
    settings = Settings(data_dir=tmp_path, log_level="info", dev=True)
    webapp.create_app(settings, sync_runner=lambda: 0, import_lock=lock)
    assert seen == [lock]


def test_add_error_page_links_resolve_from_post_path(app: App) -> None:
    app.fake.data = {**_details("r1"), "ingredients": []}
    response = app.add()
    links = re.findall(r'(?:href|src|action)="([^"]+)"', response.text)
    paths = {urlsplit(urljoin("http://host/katalog/cookidoo/dodaj", link)).path for link in links}
    assert {"/static/app.css", "/katalog", "/katalog/cookidoo", "/plan"} <= paths
    assert not any(p.startswith(("/katalog/static", "/katalog/katalog", "/katalog/cookidoo/")) for p in paths)


def test_search_is_busy_while_plan_push_runs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """``create_app`` daje pusherowi blokadę importu."""
    from dieta.web import app as webapp

    cloud = FakeCloud()
    entered, release = threading.Event(), threading.Event()
    original = cloud.add_items

    def slow(names: list[str]) -> list[str]:
        entered.set()
        assert release.wait(5)
        return original(names)

    cloud.add_items = slow  # type: ignore[method-assign]
    monkeypatch.setattr(webapp, "cookidoo_client_factory", lambda settings, store: cloud)
    app = App(tmp_path)
    week = date.today() + timedelta(days=7 - date.today().weekday())
    _plan(app.store, [(0, _recipe(app.store, "r9"))], week=week)
    other = TestClient(app.web.app, follow_redirects=False)
    thread = threading.Thread(
        target=other.post, args=("/plan/cookidoo",), kwargs={"data": {"tydzien": week.isoformat()}}
    )
    thread.start()
    try:
        assert entered.wait(5)
        assert BUSY in app.search()
    finally:
        release.set()
        thread.join(5)
    assert not thread.is_alive()
    assert app.lock.acquire(blocking=False)
