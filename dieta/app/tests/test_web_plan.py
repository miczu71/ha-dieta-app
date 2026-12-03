import threading
from contextlib import suppress
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient
from test_cookidoo_push import FakeCloud

from dieta import planner
from dieta.cookidoo_push import CookidooPusher
from dieta.match import DEFAULT_BASICS
from dieta.settings import Settings
from dieta.sources.base import RawIngredient, Recipe
from dieta.sources.cookidoo import URL_PREFIX
from dieta.store import NewPlanMeal, NewPlanSession, Profile, RecipeMeta, Store
from dieta.web.app import create_app
from dieta.zakupy_client import Purchase

WEEK = "2026-11-23"  # poniedziałek


def _recipe(sid: str, title: str, kcal: float) -> Recipe:
    return Recipe(
        source="respo",
        source_id=sid,
        title=title,
        url=f"https://example.org/{sid}",
        image=None,
        servings=2,
        kcal=kcal,
        protein=25,
        carbs=40,
        fat=12,
        minutes=30,
        tags=(),
        category_hint=None,
        ingredients=(RawIngredient("400 g ryż", 400, "g", "ryż"),),
    )


def _client(tmp_path: Path) -> tuple[TestClient, Store]:
    s = Settings(data_dir=tmp_path, log_level="info", dev=True)
    store = Store(s.db_path)
    app = create_app(s, sync_runner=lambda: 0, crawl_runner=lambda src: {})
    return TestClient(app, follow_redirects=False), store


def _demo(store: Store, people: tuple[int, ...] = (1, 2)) -> None:
    for pid in people:
        store.save_profile(
            Profile(pid, "f", date(date.today().year - 30, 1, 1), 165.0, 2, "maintain", 0.0, None, None, 0.3)
        )
        store.add_weight(pid, date(2026, 11, 1), 70.0)
    for category, base in (("lunch", 380.0), ("dinner", 420.0), ("breakfast", 300.0)):
        for i in range(4):
            store.upsert_recipe(
                _recipe(f"{category}{i}", f"Danie {category} {i}", base + 10 * i),
                RecipeMeta(category, 3, True, "rule"),
            )


def _location(resp) -> dict[str, list[str]]:  # type: ignore[no-untyped-def]
    return parse_qs(urlsplit(resp.headers["location"]).query)


def test_empty_screen_without_profiles(tmp_path: Path) -> None:
    client, _ = _client(tmp_path)
    resp = client.get("/plan")
    assert resp.status_code == 200
    assert "Uzupełnij profile" in resp.text


def test_nav_has_plan_tab(tmp_path: Path) -> None:
    client, _ = _client(tmp_path)
    assert 'href="plan"' in client.get("/katalog").text


def test_generate_without_profiles_reports_and_saves_nothing(tmp_path: Path) -> None:
    client, store = _client(tmp_path)
    resp = client.post("/plan/generuj", data={"tydzien": WEEK})
    assert resp.status_code == 303
    assert resp.headers["location"].startswith("../plan?")
    assert _location(resp)["notice"] == ["no_profiles"]
    assert store.plan(date(2026, 11, 23)) is None


def test_generate_shows_plan_and_redirects(tmp_path: Path) -> None:
    client, store = _client(tmp_path)
    _demo(store)
    resp = client.post("/plan/generuj", data={"tydzien": WEEK})
    assert resp.status_code == 303
    loc = _location(resp)
    assert loc["notice"] == ["generated"]
    assert loc["tydzien"] == [WEEK]
    page = client.get(f"/plan?tydzien={WEEK}&notice=generated")
    assert page.status_code == 200
    assert "Plan wygenerowany" in page.text
    assert "dz-meal" in page.text
    assert "Danie" in page.text


def test_non_monday_is_normalized_to_monday(tmp_path: Path) -> None:
    client, _ = _client(tmp_path)
    assert "2026-11-23" in client.get("/plan?tydzien=2026-11-25").text


def test_approve_then_regenerate_needs_confirm(tmp_path: Path) -> None:
    client, store = _client(tmp_path)
    _demo(store)
    client.post("/plan/generuj", data={"tydzien": WEEK})
    resp = client.post("/plan/zatwierdz", data={"tydzien": WEEK})
    assert _location(resp)["notice"] == ["approved"]
    plan = store.plan(date(2026, 11, 23))
    assert plan is not None and plan.status == "approved"
    before = store.plan_meals(plan.id)
    resp = client.post("/plan/generuj", data={"tydzien": WEEK})
    assert _location(resp)["notice"] == ["needs_confirm"]
    assert store.plan_meals(plan.id) == before
    resp = client.post("/plan/generuj", data={"tydzien": WEEK, "potwierdz": "1"})
    assert _location(resp)["notice"] == ["generated"]
    assert store.plan(date(2026, 11, 23)).status == "draft"  # type: ignore[union-attr]


def test_swap_session_then_undo(tmp_path: Path) -> None:
    client, store = _client(tmp_path)
    _demo(store)
    client.post("/plan/generuj", data={"tydzien": WEEK})
    plan = store.plan(date(2026, 11, 23))
    assert plan is not None
    session = store.plan_sessions(plan.id)[0]
    resp = client.post(
        "/plan/wymien", data={"tydzien": WEEK, "zakres": "sesja", "tryb": "los", "id": str(session.id)}
    )
    assert resp.status_code == 303
    assert _location(resp)["notice"][0] in ("swapped", "unchanged")
    resp = client.post("/plan/cofnij", data={"tydzien": WEEK})
    assert _location(resp)["notice"][0] in ("undone", "nothing_to_undo")


def test_swap_day_with_liked_mode_and_undo_round_trip(tmp_path: Path) -> None:
    client, store = _client(tmp_path)
    _demo(store)
    client.post("/plan/generuj", data={"tydzien": WEEK})
    plan = store.plan(date(2026, 11, 23))
    assert plan is not None
    before = store.plan_meals(plan.id)
    resp = client.post(
        "/plan/wymien", data={"tydzien": WEEK, "zakres": "dzien", "tryb": "polubione", "id": "0:lunch"}
    )
    assert resp.status_code == 303
    if _location(resp)["notice"] == ["swapped"]:
        client.post("/plan/cofnij", data={"tydzien": WEEK})
        assert store.plan_meals(plan.id) == before


def test_invalid_swap_requests_change_nothing(tmp_path: Path) -> None:
    client, store = _client(tmp_path)
    _demo(store)
    client.post("/plan/generuj", data={"tydzien": WEEK})
    plan = store.plan(date(2026, 11, 23))
    assert plan is not None
    before = store.plan_meals(plan.id)
    bad = [
        {"zakres": "tydzien", "tryb": "los", "id": "1"},
        {"zakres": "sesja", "tryb": "zly", "id": "1"},
        {"zakres": "sesja", "tryb": "los", "id": "abc"},
        {"zakres": "dzien", "tryb": "los", "id": "9:lunch"},
        {"zakres": "dzien", "tryb": "los", "id": "1:snack9"},
    ]
    for fields in bad:
        resp = client.post("/plan/wymien", data={"tydzien": WEEK, **fields})
        assert _location(resp)["notice"] == ["bad"], fields
    assert store.plan_meals(plan.id) == before


def test_undo_without_history_is_reported(tmp_path: Path) -> None:
    client, store = _client(tmp_path)
    _demo(store)
    client.post("/plan/generuj", data={"tydzien": WEEK})
    resp = client.post("/plan/cofnij", data={"tydzien": WEEK})
    assert _location(resp)["notice"] == ["nothing_to_undo"]


def test_warnings_and_notice_are_shown_escaped(tmp_path: Path) -> None:
    client, _ = _client(tmp_path)
    page = client.get(f"/plan?tydzien={WEEK}&notice=generated&w=Ostrze%C5%BCenie&w=%3Cb%3Ex%3C%2Fb%3E")
    assert "Plan wygenerowany" in page.text
    assert "Ostrzeżenie" in page.text
    assert "&lt;b&gt;x&lt;/b&gt;" in page.text
    assert "<b>x</b>" not in page.text


def test_plan_recipe_titles_are_escaped(tmp_path: Path) -> None:
    client, store = _client(tmp_path)
    _demo(store)
    store.upsert_recipe(_recipe("xss", "<i>Zupa</i>", 350.0), RecipeMeta("lunch", 3, True, "rule"))
    client.post("/plan/generuj", data={"tydzien": WEEK})
    assert "<i>Zupa</i>" not in client.get(f"/plan?tydzien={WEEK}").text


def test_week_navigation_links(tmp_path: Path) -> None:
    client, _ = _client(tmp_path)
    text = client.get(f"/plan?tydzien={WEEK}").text
    prev = (date(2026, 11, 23) - timedelta(days=7)).isoformat()
    assert f"plan?tydzien={prev}" in text


def test_swap_rejects_unicode_digits_without_500(tmp_path: Path) -> None:
    client, _ = _client(tmp_path)
    for bad in ("²", "٣:lunch", "9:lunch"):
        zakres = "sesja" if ":" not in bad else "dzien"
        r = client.post(
            "/plan/wymien",
            data={"zakres": zakres, "tryb": "los", "id": bad, "tydzien": "2026-11-23"},
            follow_redirects=False,
        )
        assert r.status_code == 303


def _approved_plan(client: TestClient) -> None:
    client.post("/plan/generuj", data={"tydzien": WEEK})
    client.post("/plan/zatwierdz", data={"tydzien": WEEK})


def test_cost_bar_without_prices_shows_single_line(tmp_path: Path) -> None:
    client, store = _client(tmp_path)
    _demo(store)
    _approved_plan(client)
    resp = client.get("/plan", params={"tydzien": WEEK})
    assert resp.status_code == 200
    assert "Brak cen z Zakupów" in resp.text
    assert "Koszt tygodnia" not in resp.text


def test_cost_bar_with_prices_shows_total_coverage_and_session(tmp_path: Path) -> None:
    client, store = _client(tmp_path)
    _demo(store)
    store.link_recipe_ingredient("ryż", "ryż", "dry")  # type: ignore[arg-type]
    store.upsert_ingredient("ryż", None)
    store.replace_purchases(
        [
            Purchase(
                code="r1",
                chain="lidl",
                name="Ryż biały 400g",
                names=("Ryż biały 400g",),
                purchases=1,
                spend=3.2,
                first=date(2026, 11, 1),
                last=date(2026, 11, 1),
                dates=(date(2026, 11, 1),),
                category="food",
                unit_price=3.2,
                is_weight=False,
            )
        ]
    )
    store.set_mapping("r1", "approved", "ryż", "dry", "x")
    _approved_plan(client)
    resp = client.get("/plan", params={"tydzien": WEEK})
    assert resp.status_code == 200
    assert "Koszt tygodnia" in resp.text
    assert "pokrycie cen" in resp.text
    assert "zł/porcja" in resp.text


def test_session_chip_without_coverage_shows_dash(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from dieta.shopping import PlanCost, SessionCost

    client, store = _client(tmp_path)
    _demo(store)
    _approved_plan(client)
    plan = store.plan(date.fromisoformat(WEEK))
    assert plan is not None

    def fake(store_: Store, settings: Settings, week: date) -> PlanCost:
        sessions = tuple(
            SessionCost(s.id, s.recipe_id, "Test", 0.0, 0.0, 0.0) for s in store_.plan_sessions(plan.id)
        )
        return PlanCost(10.0, 0.5, sessions, coverage_by_source={"receipt": 0.5})

    monkeypatch.setattr("dieta.web.plan.plan_cost", fake)
    resp = client.get("/plan", params={"tydzien": WEEK})
    assert resp.status_code == 200
    assert "sesja —" in resp.text
    assert "w tym: paragony 50%" in resp.text


def _cloud_client(tmp_path: Path) -> tuple[TestClient, Store, FakeCloud]:
    s = Settings(
        data_dir=tmp_path,
        log_level="info",
        dev=True,
        cookidoo_email="osoba@example.org",
        cookidoo_password="haslo-testowe",
    )
    store = Store(s.db_path)
    cloud = FakeCloud()
    pusher = CookidooPusher(store, s, cloud, today=lambda: date.fromisoformat(WEEK))
    app = create_app(s, sync_runner=lambda: 0, crawl_runner=lambda src: {}, cookidoo_pusher=pusher)
    _demo(store)
    n = 0
    for category, base in (("lunch", 380.0), ("dinner", 420.0), ("breakfast", 300.0)):
        for i in range(4):
            n += 1
            url = f"{URL_PREFIX}r{n}"
            recipe = replace(
                _recipe(f"c{category}{i}", f"Cook {category} {i}", base),
                source="cookidoo",
                source_id=url,
                url=url,
            )
            store.upsert_recipe(recipe, RecipeMeta(category, 3, True, "rule"))
    # tylko Cookidoo w puli, żeby kalendarz na pewno miał wpisy
    for row in store.recipes({}, DEFAULT_BASICS):
        if row.source != "cookidoo":
            store.set_flag(row.id, "dismissed")
    store.link_recipe_ingredient("ryż", "ryż", "dry")
    return TestClient(app, follow_redirects=False), store, cloud


def test_approve_sends_plan_to_cookidoo(tmp_path: Path) -> None:
    client, store, cloud = _cloud_client(tmp_path)
    client.post("/plan/generuj", data={"tydzien": WEEK})
    assert cloud.opened == 0
    assert "Ten plan nie jest jeszcze w Cookidoo" not in client.get(f"/plan?tydzien={WEEK}").text
    resp = client.post("/plan/zatwierdz", data={"tydzien": WEEK})
    assert _location(resp)["notice"] == ["approved"]
    plan = store.plan(date.fromisoformat(WEEK))
    assert plan is not None
    sessions = store.plan_sessions(plan.id)
    assert sum(len(v) for v in cloud.calendar.values()) == len(sessions) > 0
    assert set(cloud.calendar) == {date.fromisoformat(WEEK) + timedelta(days=s.start_day) for s in sessions}
    assert len(cloud.stored) == 1
    assert "Plan jest w Cookidoo." in client.get(f"/plan?tydzien={WEEK}").text


def test_generate_and_swap_send_nothing_and_show_stale_banner(tmp_path: Path) -> None:
    client, store, cloud = _cloud_client(tmp_path)
    _approved_plan(client)
    before = list(cloud.calls)
    plan = store.plan(date.fromisoformat(WEEK))
    assert plan is not None
    session = store.plan_sessions(plan.id)[0]
    client.post(
        "/plan/wymien", data={"tydzien": WEEK, "zakres": "sesja", "tryb": "los", "id": str(session.id)}
    )
    # zmiana zatwierdzonego planu (jak po udanej wymianie): tylko baner, bez wysyłki
    sessions = store.plan_sessions(plan.id)
    index = {s.id: i for i, s in enumerate(sessions)}
    store.replace_plan_contents(
        plan.id,
        [NewPlanSession(s.slot, s.recipe_id, s.start_day, s.days) for s in sessions[1:]],
        [
            NewPlanMeal(m.day, m.slot, index[m.session_id] - 1, m.p1_portions, m.p2_portions)
            for m in store.plan_meals(plan.id)
            if index[m.session_id] > 0
        ],
    )
    page = client.get(f"/plan?tydzien={WEEK}").text
    assert "Ten plan nie jest jeszcze w Cookidoo." in page and "Wyślij ponownie" in page
    client.post("/plan/generuj", data={"tydzien": WEEK, "potwierdz": "1"})
    assert cloud.calls == before
    assert "W Cookidoo została poprzednia wersja planu." in client.get(f"/plan?tydzien={WEEK}").text


def test_undo_restoring_approved_plan_pushes_again(tmp_path: Path) -> None:
    client, _, cloud = _cloud_client(tmp_path)
    _approved_plan(client)
    client.post("/plan/generuj", data={"tydzien": WEEK, "potwierdz": "1"})
    opened = cloud.opened
    resp = client.post("/plan/cofnij", data={"tydzien": WEEK})
    assert _location(resp)["notice"] == ["undone"]
    assert cloud.opened == opened + 1
    assert "Plan jest w Cookidoo." in client.get(f"/plan?tydzien={WEEK}").text


def test_undo_of_approval_returns_to_draft_and_removes_our_entries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, store, cloud = _cloud_client(tmp_path)
    cloud.stored = {"obcy": "Mleko"}
    pushes: list[bool] = []
    submit = CookidooPusher.submit

    def spy(self: CookidooPusher, week: date, *, push: bool):  # type: ignore[no-untyped-def]
        pushes.append(push)
        return submit(self, week, push=push)

    monkeypatch.setattr(CookidooPusher, "submit", spy)
    _approved_plan(client)
    assert any(cloud.calendar.values()) and len(cloud.stored) > 1
    resp = client.post("/plan/cofnij", data={"tydzien": WEEK})
    notice = _location(resp)["notice"][0]
    assert pushes == [True, False]
    plan = store.plan(date.fromisoformat(WEEK))
    assert plan is not None and plan.status == "draft"
    assert cloud.stored == {"obcy": "Mleko"}
    assert not any(cloud.calendar.values())
    assert store.cookidoo_pushes(date.fromisoformat(WEEK), "osoba@example.org") == []
    page = client.get(f"/plan?tydzien={WEEK}&notice={notice}").text
    assert "Cofnięto zatwierdzenie." in page and 'action="plan/zatwierdz"' in page
    resp = client.post("/plan/zatwierdz", data={"tydzien": WEEK})
    assert _location(resp)["notice"] == ["approved"]
    assert any(cloud.calendar.values())
    assert "Plan jest w Cookidoo." in client.get(f"/plan?tydzien={WEEK}").text


def test_undo_of_approval_without_snapshot_removes_our_entries(tmp_path: Path) -> None:
    client, store, cloud = _cloud_client(tmp_path)
    _approved_plan(client)
    plan = store.plan(date.fromisoformat(WEEK))
    assert plan is not None
    store.pop_undo(plan.id)  # jak plan zatwierdzony przed 0.10.0
    resp = client.post("/plan/cofnij", data={"tydzien": WEEK})
    notice = _location(resp)["notice"][0]
    assert "Cofnięto zatwierdzenie." in client.get(f"/plan?tydzien={WEEK}&notice={notice}").text
    assert store.plan(date.fromisoformat(WEEK)).status == "draft"  # type: ignore[union-attr]
    assert not any(cloud.calendar.values()) and cloud.stored == {}


def test_undo_with_nothing_to_undo_removes_our_entries(tmp_path: Path) -> None:
    client, store, cloud = _cloud_client(tmp_path)
    cloud.stored = {"obcy": "Mleko"}
    _approved_plan(client)
    plan = store.plan(date.fromisoformat(WEEK))
    assert plan is not None
    store.set_plan_status(plan.id, "draft")  # szkic bez migawki, a w Cookidoo zostały nasze wpisy
    store.pop_undo(plan.id)
    resp = client.post("/plan/cofnij", data={"tydzien": WEEK})
    notice = _location(resp)["notice"][0]
    assert cloud.stored == {"obcy": "Mleko"}
    assert not any(cloud.calendar.values())
    assert store.cookidoo_pushes(date.fromisoformat(WEEK), "osoba@example.org") == []
    page = client.get(f"/plan?tydzien={WEEK}&notice={notice}").text
    assert "Nie ma czego cofnąć w planie; usuwam pozycje Diety z Cookidoo." in page
    resp = client.post("/plan/cofnij", data={"tydzien": WEEK})
    assert _location(resp)["notice"] == ["nothing_to_undo"]


def test_cookidoo_error_is_shown_and_resend_works(tmp_path: Path) -> None:
    client, _, cloud = _cloud_client(tmp_path)
    cloud.fail = {"calendar_week": 1}
    client.post("/plan/generuj", data={"tydzien": WEEK})
    resp = client.post("/plan/zatwierdz", data={"tydzien": WEEK})
    assert resp.status_code == 303
    page = client.get(f"/plan?tydzien={WEEK}").text
    assert "Nie zapisano do Cookidoo: Cookidoo: bezpieczny komunikat" in page
    assert 'action="plan/cookidoo"' in page and "Wyślij ponownie" in page
    resp = client.post("/plan/cookidoo", data={"tydzien": WEEK})
    assert resp.status_code == 303
    assert resp.headers["location"] == f"../plan?tydzien={WEEK}"
    assert "Plan jest w Cookidoo." in client.get(f"/plan?tydzien={WEEK}").text


def test_without_cookidoo_login_no_banner_and_default_pusher_is_idle(tmp_path: Path) -> None:
    client, store = _client(tmp_path)
    _demo(store)
    _approved_plan(client)
    assert client.post("/plan/cookidoo", data={"tydzien": WEEK}).status_code == 303
    assert "Cookidoo" not in client.get(f"/plan?tydzien={WEEK}").text


def test_undo_inside_a_draft_sends_nothing(tmp_path: Path) -> None:
    client, store, cloud = _cloud_client(tmp_path)
    _approved_plan(client)
    client.post("/plan/generuj", data={"tydzien": WEEK, "potwierdz": "1"})
    client.post("/plan/generuj", data={"tydzien": WEEK})
    calls = list(cloud.calls)
    resp = client.post("/plan/cofnij", data={"tydzien": WEEK})
    assert _location(resp)["notice"] == ["undone"]
    assert cloud.calls == calls and any(cloud.calendar.values())


def test_resend_on_a_draft_says_it_only_removes(tmp_path: Path) -> None:
    client, _, cloud = _cloud_client(tmp_path)
    _approved_plan(client)
    client.post("/plan/generuj", data={"tydzien": WEEK, "potwierdz": "1"})
    resp = client.post("/plan/cookidoo", data={"tydzien": WEEK})
    notice = _location(resp)["notice"][0]
    assert not any(cloud.calendar.values())
    page = client.get(f"/plan?tydzien={WEEK}&notice={notice}").text
    assert "usuwam tylko poprzednie wpisy z Cookidoo" in page


def test_concurrent_generate_of_empty_week_never_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, store = _client(tmp_path)
    _demo(store)
    barrier = threading.Barrier(2)
    original = planner.generate

    def meet(*args: Any, **kwargs: Any) -> planner.PlanResult:
        with suppress(threading.BrokenBarrierError):  # z blokadą drugi wątek tu nie dotrze
            barrier.wait(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(planner, "generate", meet)
    codes: list[int] = []

    def post() -> None:
        own = TestClient(client.app, follow_redirects=False, raise_server_exceptions=False)
        codes.append(own.post("/plan/generuj", data={"tydzien": WEEK}).status_code)

    threads = [threading.Thread(target=post) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)
    assert codes == [303, 303]
    assert store.plan(date.fromisoformat(WEEK)) is not None


def test_plan_writes_work_while_import_lock_is_busy(tmp_path: Path) -> None:
    s = Settings(
        data_dir=tmp_path,
        log_level="info",
        dev=True,
        cookidoo_email="osoba@example.org",
        cookidoo_password="haslo-testowe",
    )
    store, lock, cloud = Store(s.db_path), threading.Lock(), FakeCloud()
    week = date.fromisoformat(WEEK)
    pusher = CookidooPusher(store, s, cloud, today=lambda: week, cloud_lock=lock)
    app = create_app(
        s, sync_runner=lambda: 0, crawl_runner=lambda src: {}, cookidoo_pusher=pusher, import_lock=lock
    )
    client = TestClient(app, follow_redirects=False)
    _demo(store)

    def status() -> str | None:
        plan = store.plan(week)
        return None if plan is None else plan.status

    with lock:
        assert client.post("/plan/generuj", data={"tydzien": WEEK}).status_code == 303
        assert status() == "draft"
        # odpowiedź TestClienta wraca dopiero po zadaniu w tle, a to czeka na blokadę
        approve = threading.Thread(
            target=client.post, args=("/plan/zatwierdz",), kwargs={"data": {"tydzien": WEEK}}
        )
        approve.start()
        approve.join(0.5)
        assert approve.is_alive() and status() == "approved"
        other = TestClient(app, follow_redirects=False)
        undo = threading.Thread(target=other.post, args=("/plan/cofnij",), kwargs={"data": {"tydzien": WEEK}})
        undo.start()
        undo.join(0.5)
        assert status() == "draft"
        assert cloud.opened == 0
    approve.join(10)
    undo.join(10)
    assert not approve.is_alive() and not undo.is_alive()
